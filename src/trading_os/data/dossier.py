"""Two-stage anti-anchoring dossier builder and sector peer pack generator."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .vault import ResearchVault, _parse_ts


def _period_key(period: str) -> tuple[int, int]:
    order = {"Q1": 1, "H1": 2, "Q3": 3, "FY": 4}
    year_s, slot = period.split("-", 1)
    return int(year_s), order[slot]


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _load_pool_entry(root: Path, symbol: str) -> tuple[str, dict[str, Any] | None]:
    market = "hk" if symbol.startswith("HK:") else "cn-a"
    pool_path = root / f"screening/{market}/value-quality/pool.json"
    if not pool_path.is_file():
        return market, None
    data = json.loads(pool_path.read_text(encoding="utf-8"))
    entry = next((c for c in data.get("companies", []) if c.get("symbol") == symbol), None)
    return market, entry


def _resolve_industry_topic(
    root: Path,
    symbol: str,
    pool_entry: Mapping[str, Any] | None,
    state_entry: Mapping[str, Any] | None,
) -> str | None:
    if state_entry and isinstance(state_entry.get("decision_profile"), Mapping):
        topic = state_entry["decision_profile"].get("industry_topic")
        if topic:
            return str(topic)
    if pool_entry and pool_entry.get("industry_topic"):
        return str(pool_entry["industry_topic"])
    routes_path = root / "research/industries/topic-routes.json"
    if routes_path.is_file():
        routes = json.loads(routes_path.read_text(encoding="utf-8"))
        for key in ("symbolTopics", "routes", "companyRoutes"):
            mapping = routes.get(key)
            if isinstance(mapping, Mapping) and symbol in mapping:
                val = mapping[symbol]
                return str(val.get("topicId") if isinstance(val, Mapping) else val)
        if pool_entry:
            ind_map = routes.get("industryToTopic") or {}
            sec_map = routes.get("sectorToTopic") or {}
            for field in ("industry", "subindustry", "sector"):
                val = pool_entry.get(field)
                if val and val in ind_map:
                    return str(ind_map[val])
                if val and val in sec_map:
                    return str(sec_map[val])
    return None


def _slice_ah_bridge(root: Path, symbol: str) -> dict[str, Any] | None:
    bridge_path = root / "research/markets/ah-southbound-bridge.json"
    if not bridge_path.is_file():
        return None
    bridge = json.loads(bridge_path.read_text(encoding="utf-8"))
    for pair in bridge.get("ahPairs", []):
        if pair.get("aSymbol") == symbol or pair.get("hSymbol") == symbol:
            return dict(pair)
    for item in bridge.get("hkSingleListings", []):
        if item.get("symbol") == symbol or item.get("hSymbol") == symbol:
            return dict(item)
    pure_hk = bridge.get("pureHkDefaults")
    if symbol.startswith("HK:") and isinstance(pure_hk, Mapping):
        overrides = pure_hk.get("overrides") or {}
        if symbol in overrides:
            return {"symbol": symbol, "hSymbol": symbol, **overrides[symbol]}
        return {
            "symbol": symbol,
            "hSymbol": symbol,
            "southboundDividendTaxRate": pure_hk.get("defaultSouthboundDividendTaxRate"),
            "taxNote": pure_hk.get("defaultNote"),
        }
    return None


def _slice_global_leaders(
    root: Path, industry_topic: str | None, limit: int = 3
) -> list[dict[str, Any]]:
    leaders_path = root / "research/benchmarks/global-leaders.json"
    if not leaders_path.is_file():
        return []
    data = json.loads(leaders_path.read_text(encoding="utf-8"))
    items = data.get("leaders", [])
    if industry_topic:
        matched = [
            x
            for x in items
            if x.get("industryTopic") == industry_topic
            or industry_topic in (x.get("matchedTopics") or [])
        ]
        if matched:
            return matched[:limit]
    return []


def _slice_industry_state(
    root: Path, industry_topic: str | None, *, cutoff: str | None = None
) -> dict[str, Any] | None:
    if not industry_topic:
        return None
    pub_path = root / "research/publications.json"
    if not pub_path.is_file():
        return None
    data = json.loads(pub_path.read_text(encoding="utf-8"))
    cutoff_date = cutoff[:10] if cutoff else None
    docs = []
    for d in data.get("documents", []):
        if (
            d.get("kind") == "industry"
            and d.get("topic") == industry_topic
            and d.get("status") == "published"
        ):
            pub_date = str(
                d.get("informationCutoff")
                or d.get("publishedOn")
                or d.get("publishedAt")
                or d.get("version")
                or ""
            )
            if cutoff_date and pub_date and pub_date[:10] > cutoff_date:
                continue
            docs.append(d)
    if not docs:
        return None
    docs.sort(
        key=lambda d: str(d.get("publishedOn") or d.get("publishedAt") or d.get("version") or ""),
        reverse=True,
    )
    latest = docs[0]
    return {
        "topic": industry_topic,
        "title": latest.get("title") or latest.get("summary"),
        "version": latest.get("publishedOn") or latest.get("version"),
        "sourcePath": latest.get("sourcePath"),
        "industryState": latest.get("industryState"),
    }


def _extract_factual_equity_bridge(
    root: Path, symbol: str, current_period: str, *, cutoff: str | None = None
) -> dict[str, Any] | None:
    """Extract ONLY factual opening structure from prior H1/FY model input for Q1/Q3 inheritance."""
    if not current_period.endswith(("-Q1", "-Q3")):
        return None
    market, ticker = symbol.split(":", 1)
    models_dir = root / "research/companies" / market / ticker / "models"
    if not models_dir.is_dir():
        return None
    cur_key = _period_key(current_period)
    cutoff_dt = _parse_ts(cutoff, date_only_end_of_day=True) if cutoff else None
    candidates = []
    for p in models_dir.glob("*-input.json"):
        m = re.match(r"^(20\d{2}-(?:FY|H1))-input\.json$", p.name)
        if m and _period_key(m.group(1)) < cur_key:
            candidates.append((_period_key(m.group(1)), p))
    candidates.sort(key=lambda x: x[0], reverse=True)
    for _pk, latest in candidates:
        try:
            payload = json.loads(latest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, Mapping) or "opening" not in payload:
            continue
        ic = payload.get("information_cutoff")
        if cutoff_dt and ic:
            try:
                if _parse_ts(str(ic)) > cutoff_dt:
                    continue
            except ValueError:
                continue
        return {
            "inherited_from": latest.name.removesuffix("-input.json"),
            "note": "仅承接上期完整半年报/年报已核实资产与权益结构事实；严禁沿用旧盈利预测与旧估值区间。",
            "opening": payload["opening"],
        }
    return None


def _build_peer_matrix(
    root: Path,
    industry_topic: str | None,
    *,
    exclude_symbol: str | None = None,
    cutoff: str,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Build anti-anchoring peer comparison table (quality/framework/tags only, NO valuations)."""
    if not industry_topic:
        return []
    cutoff_dt = _parse_ts(cutoff, date_only_end_of_day=True)
    peers: list[dict[str, Any]] = []
    for mkt in ("cn-a", "hk"):
        for row in _read_jsonl(root / f"coverage/{mkt}/research_state.jsonl"):
            if row["symbol"] == exclude_symbol or row.get("status") != "covered":
                continue
            dp = row.get("decision_profile") or {}
            if dp.get("industry_topic") != industry_topic:
                continue
            info_cutoff = row.get("information_cutoff")
            if info_cutoff:
                try:
                    if _parse_ts(str(info_cutoff)) > cutoff_dt:
                        continue
                except ValueError:
                    continue
            peers.append(
                {
                    "symbol": row["symbol"],
                    "name": row.get("name"),
                    "report_period": row.get("report_period"),
                    "track": dp.get("track"),
                    "valuation_framework": dp.get("valuation_framework"),
                    "business_quality": dp.get("business_quality"),
                    "capital_allocation": dp.get("capital_allocation"),
                    "predictability": dp.get("predictability"),
                    "downside_risk": dp.get("downside_risk"),
                    "exposure_tags": dp.get("exposure_tags", []),
                }
            )
    peers.sort(key=lambda x: (x.get("business_quality") or "Z", x["symbol"]))
    return peers[:limit]


def build_sector_pack(
    root: Path,
    industry_topic: str,
    *,
    cutoff: str,
    out_dir: Path,
) -> dict[str, Any]:
    """Generate a shared Sector Fact Pack once per industry for batch researchers."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    industry = _slice_industry_state(root, industry_topic, cutoff=cutoff)
    leaders = _slice_global_leaders(root, industry_topic, limit=5)
    peers = _build_peer_matrix(root, industry_topic, cutoff=cutoff, limit=25)

    payload = {
        "industry_topic": industry_topic,
        "cutoff": cutoff,
        "industry": industry,
        "global_leaders": leaders,
        "peers": peers,
    }
    (out_dir / "sector-pack.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [f"# 行业协作底稿：{industry_topic}", f"信息截止：{cutoff[:10]}", ""]
    if industry and industry.get("industryState"):
        st = industry["industryState"]
        lines.extend(
            [
                "## 行业状态",
                f"- 周期阶段：`{st.get('cycleStage')}` | 利润池：`{st.get('profitPoolTrend')}` | 宏观顺逆风：`{st.get('macroAlignment')}` | 拐点候选：`{st.get('inflectionCandidate')}`",
                f"- 宏观传导：{st.get('macroTransmission', '')}",
                f"- 核心驱动：{', '.join(st.get('keyDrivers') or [])}",
                "",
            ]
        )
    if leaders:
        lines.append("## 全球产业龙头参照")
        for ld in leaders:
            lines.append(
                f"- **{ld.get('name')} ({ld.get('symbol')})**：{ld.get('benchmarkRole', '')}"
            )
        lines.append("")
    if peers:
        lines.extend(
            [
                "## 同赛道已覆盖公司（仅质量与机制坐标，不含估值）",
                "| 代码 | 名称 | 周期 | 轨道 | 框架 | 质量/配置/可预见/下行 |",
                "|---|---|---|---|---|---|",
            ]
        )
        for p in peers:
            lines.append(
                f"| {p['symbol']} | {p.get('name') or ''} | {p.get('report_period')} | {p.get('track')} | {p.get('valuation_framework')} | {p.get('business_quality')}/{p.get('capital_allocation')}/{p.get('predictability')}/{p.get('downside_risk')} |"
            )
        lines.append("")

    md_text = "\n".join(lines).rstrip() + "\n"
    (out_dir / "sector-pack.md").write_text(md_text, encoding="utf-8")
    return {
        "json_path": str(out_dir / "sector-pack.json"),
        "md_path": str(out_dir / "sector-pack.md"),
        "peer_count": len(peers),
    }


def build_facts_dossier(
    root: Path,
    vault: ResearchVault | None,
    symbol: str,
    report_period: str,
    *,
    cutoff: str,
    out_dir: Path,
    liquidity: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build Stage-1 factual dossier (anti-anchoring: ZERO prior valuations or conclusions)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    market, pool_entry = _load_pool_entry(root, symbol)
    state_rows = _read_jsonl(root / f"coverage/{market}/research_state.jsonl")
    state_entry = next((r for r in state_rows if r.get("symbol") == symbol), None)
    name = (pool_entry or {}).get("name") or (state_entry or {}).get("name") or symbol
    topic = _resolve_industry_topic(root, symbol, pool_entry, state_entry)

    ah_bridge = _slice_ah_bridge(root, symbol)
    leaders = _slice_global_leaders(root, topic, limit=3)
    industry = _slice_industry_state(root, topic, cutoff=cutoff)
    peers = _build_peer_matrix(root, topic, exclude_symbol=symbol, cutoff=cutoff, limit=8)
    inherited_bridge = _extract_factual_equity_bridge(root, symbol, report_period, cutoff=cutoff)

    filings = vault.list_filings(symbol, cutoff=cutoff) if vault is not None else []
    periodic_index: list[dict[str, Any]] = []
    post_notices: list[dict[str, Any]] = []
    correction_alerts: list[str] = []
    for f in filings:
        if f["doc_type"].startswith("periodic_") and f["status"] == "indexed":
            sections = vault.get_sections(f["sha256"]) if (vault and f.get("sha256")) else []
            periodic_index.append(
                {
                    "filing_id": f["filing_id"],
                    "doc_type": f["doc_type"],
                    "title": f["title"],
                    "published_at": f["published_at"],
                    "source_url": f["source_url"],
                    "page_count": f["page_count"],
                    "headline": f.get("headline"),
                    "sections": sections,
                }
            )
        else:
            if f["doc_type"] == "correction":
                correction_alerts.append(
                    f"{f['published_at'][:10]} {f['title']} ({f['source_url']})"
                )
            if not f.get("is_noise"):
                post_notices.append(
                    {
                        "doc_type": f["doc_type"],
                        "title": f["title"],
                        "published_at": f["published_at"],
                        "source_url": f["source_url"],
                    }
                )

    reg_urls = {f["source_url"] for f in filings if f.get("source_url")}
    if isinstance(ah_bridge, Mapping):
        for uk in ("identitySourceUrl", "sourceUrl"):
            if ah_bridge.get(uk):
                reg_urls.add(str(ah_bridge[uk]))

    payload = {
        "schema": "trading_os_facts_dossier_v1",
        "symbol": symbol,
        "name": name,
        "market": market,
        "report_period": report_period,
        "cutoff": cutoff,
        "track": pool_entry.get("track", "compounder") if pool_entry else None,
        "tier": (pool_entry or {}).get("tier"),
        "industry_topic": topic,
        "liquidity": dict(liquidity) if liquidity else None,
        "ah_bridge": ah_bridge,
        "industry": industry,
        "global_leaders": leaders,
        "peers": peers,
        "inherited_factual_equity_bridge": inherited_bridge,
        "periodic_index": periodic_index[:6],
        "post_notices": post_notices[:30],
        "correction_alerts": correction_alerts,
        "registered_urls": sorted(reg_urls),
    }

    json_path = out_dir / "dossier-facts.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md_lines = [
        f"# 事实底座：{symbol} {name}（{report_period}）",
        f"- 信息截止：`{cutoff}` | 筛选轨道：`{payload['track'] or '待定'}`"
        f" | 质量层：`{payload['tier'] or '独立研究'}` | 行业主题：`{topic or '待定'}`",
        "- **反锚定声明**：本阶段刻意隐藏上期估值与旧结论；请先用下方原证完成独立商业判断与初步建模，再打开 `prior-review.json` 填写假设复盘表。",
        "",
    ]
    if liquidity:
        md_lines.append(
            f"- 流动性参考：20日均成交 **{liquidity.get('avg_20d_turnover_yi')} 亿元**（`{liquidity.get('liquidity_tier')}` 档，仅用于 `execution_notes`）"
        )
    if ah_bridge:
        md_lines.append(
            f"- A/H 与港股通桥接：A=`{ah_bridge.get('aSymbol')}` / H=`{ah_bridge.get('hSymbol')}` | 结构=`{ah_bridge.get('hShareStructure')}` | 港股通红利税=`{ah_bridge.get('southboundDividendTaxRate')}` | {ah_bridge.get('taxNote', '')}"
        )
    if industry and industry.get("industryState"):
        st = industry["industryState"]
        md_lines.extend(
            [
                "",
                f"## 行业坐标（{topic}）",
                f"- 周期：`{st.get('cycleStage')}` | 利润池：`{st.get('profitPoolTrend')}` | 宏观：`{st.get('macroAlignment')}` | 传导：{st.get('macroTransmission', '')}",
            ]
        )
    if leaders:
        md_lines.append("\n## 全球参照龙头")
        for ld in leaders:
            md_lines.append(
                f"- **{ld.get('name')} ({ld.get('symbol')})**：{ld.get('benchmarkRole', '')}"
            )
    if peers:
        md_lines.extend(
            [
                "",
                "## 同赛道对比（不含估值）",
                "| 代码 | 名称 | 轨道 | 框架 | 质量/配置/可预见/下行 |",
                "|---|---|---|---|---|",
            ]
        )
        for p in peers:
            md_lines.append(
                f"| {p['symbol']} | {p.get('name') or ''} | {p.get('track')} | {p.get('valuation_framework')} | {p.get('business_quality')}/{p.get('capital_allocation')}/{p.get('predictability')}/{p.get('downside_risk')} |"
            )

    if inherited_bridge:
        md_lines.extend(
            [
                "",
                f"## 承接上期纯事实型权益桥（来自 `{inherited_bridge['inherited_from']}`）",
                f"```json\n{json.dumps(inherited_bridge['opening'], ensure_ascii=False, indent=2)}\n```",
            ]
        )

    if correction_alerts:
        md_lines.extend(["", "## 更正/补充公告告警", *[f"- {c}" for c in correction_alerts]])

    if periodic_index:
        md_lines.extend(["", "## Vault 已索引法定报告与章节页码"])
        for doc in periodic_index[:4]:
            md_lines.append(
                f"### [{doc['doc_type']}] {doc['title']}（{doc['published_at'][:10]}，{doc['page_count']}页）"
            )
            md_lines.append(f"- URL: {doc['source_url']}")
            hl = (doc.get("headline") or {}).get("metrics") or {}
            if hl:
                unit = (doc.get("headline") or {}).get("unit") or "未标单位"
                summary_nums = ", ".join(f"{k}={v['value']}(P{v['page']})" for k, v in hl.items())
                md_lines.append(f"- 首页指标初提（{unit}）：{summary_nums}")
            if doc["sections"]:
                sec_str = " | ".join(
                    f"{s['section_key']}:P{s['start_page']}-{s['end_page']}"
                    for s in doc["sections"][:10]
                )
                md_lines.append(f"- 章节索引：{sec_str}")

    if post_notices:
        md_lines.extend(["", "## 期间及期后重点公告清单"])
        for notice in post_notices[:18]:
            md_lines.append(
                f"- [{notice['published_at'][:10]}][{notice['doc_type']}] [{notice['title']}]({notice['source_url']})"
            )

    md_path = out_dir / "dossier-facts.md"
    md_path.write_text("\n".join(md_lines).rstrip() + "\n", encoding="utf-8")
    return {
        "json_path": str(json_path),
        "md_path": str(md_path),
        "md_bytes": md_path.stat().st_size,
        "filings_count": len(filings),
        "indexed_periodic_count": len(periodic_index),
    }


def _extract_prior_assumptions_table(report_md: str) -> list[dict[str, str]]:
    lines = report_md.splitlines()
    headers = ("前次假设", "本期实际", "判断变化", "估值影响")
    for idx, line in enumerate(lines):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if tuple(cells) == headers and idx + 2 < len(lines):
            rows: list[dict[str, str]] = []
            for cursor in range(idx + 2, len(lines)):
                raw = lines[cursor].strip()
                if not raw.startswith("|"):
                    break
                cols = [c.strip() for c in raw.strip("|").split("|")]
                if len(cols) == 4:
                    rows.append(dict(zip(headers, cols, strict=True)))
            return rows
    return []


def build_prior_review_pack(
    root: Path,
    symbol: str,
    out_dir: Path,
    *,
    current_period: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any] | None:
    """Build Stage-2 prior-review.json (unlocked ONLY after analyst forms independent view)."""
    market = "hk" if symbol.startswith("HK:") else "cn-a"
    state_rows = _read_jsonl(root / f"coverage/{market}/research_state.jsonl")
    state = next((r for r in state_rows if r.get("symbol") == symbol), None)
    if not state or not state.get("basis_report_path"):
        return None
    if current_period and state.get("report_period"):
        try:
            if _period_key(str(state["report_period"])) >= _period_key(current_period):
                return None
        except (ValueError, KeyError):
            pass
    if cutoff and state.get("information_cutoff"):
        try:
            if _parse_ts(str(state["information_cutoff"])) > _parse_ts(
                cutoff, date_only_end_of_day=True
            ):
                return None
        except ValueError:
            pass
    report_path = root / state["basis_report_path"]
    report_md = report_path.read_text(encoding="utf-8") if report_path.is_file() else ""
    pack = {
        "schema": "trading_os_prior_review_v1",
        "symbol": symbol,
        "prior_period": state.get("report_period"),
        "prior_information_cutoff": state.get("information_cutoff"),
        "prior_status": state.get("status"),
        "prior_value_range": state.get("value_range"),
        "prior_scenarios": state.get("scenarios"),
        "prior_summary": state.get("summary"),
        "prior_key_logic": state.get("key_logic"),
        "prior_thesis_breakers": (state.get("decision_profile") or {}).get("thesis_breakers"),
        "prior_comparison_rows": _extract_prior_assumptions_table(report_md),
    }
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "prior-review.json"
    path.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return pack
