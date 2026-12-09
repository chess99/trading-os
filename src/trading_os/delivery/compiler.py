"""Deterministic Markdown report compiler and 2 KB IC review packet generator."""

from __future__ import annotations

from typing import Any, Mapping


def _fmt_num(val: float | int) -> str:
    num = float(val)
    return f"{num:.2f}"


def _currency_label(currency: str) -> str:
    return {"CNY": "元", "HKD": "港元", "USD": "美元"}.get(currency, currency)


def _render_header(meta: Mapping[str, Any]) -> str:
    cutoff = str(meta.get("information_cutoff", ""))[:10]
    parts = [f"信息截止：{cutoff}"]
    fb = meta.get("financial_basis")
    if isinstance(fb, Mapping):
        if fb.get("period_end"):
            parts.append(f"财务期末：{fb['period_end']}")
        if fb.get("published_on"):
            parts.append(f"财报披露：{fb['published_on']}")
    return " | ".join(parts)


def _render_value_range_phrase(
    meta: Mapping[str, Any], model_output: Mapping[str, Any] | None
) -> str:
    vr = (model_output or {}).get("value_range") if model_output else None
    if vr is None:
        vr = meta.get("value_range")
    if not vr:
        return "核心合理价值区间：暂不估值（关键路径待验证）"
    unit = _currency_label(str(vr.get("currency", "CNY")))
    return f"核心合理价值区间：{_fmt_num(vr['low'])}—{_fmt_num(vr['high'])} {unit}"


def _render_scenarios_table(meta: Mapping[str, Any], model_output: Mapping[str, Any] | None) -> str:
    sc = (model_output or {}).get("scenarios") if model_output else None
    if sc is None:
        sc = meta.get("scenarios")
    if not sc:
        return ""
    unit = _currency_label(str(sc.get("currency", "CNY")))
    notes = meta.get("scenario_notes") if isinstance(meta.get("scenario_notes"), Mapping) else {}
    rows = [
        ("结构性不利", "structural_bear", f"{_fmt_num(sc['structural_bear'])} {unit}"),
        ("周期性弱", "cyclical_bear", f"{_fmt_num(sc['cyclical_bear'])} {unit}"),
        ("基准路径", "base", f"{_fmt_num(sc['base_low'])}—{_fmt_num(sc['base_high'])} {unit}"),
        ("较乐观", "bull", f"{_fmt_num(sc['bull'])} {unit}"),
    ]
    lines = [
        "| 情景路径 | 关键经营假设与机制 | 每股经济价值 |",
        "|---|---|---:|",
    ]
    for label, key, val_str in rows:
        note = str(notes.get(key) or sc.get("horizon_note") or "见正文经济机制说明")
        lines.append(f"| {label} | {note} | {val_str} |")
    return "\n".join(lines)


def _render_return_model(meta: Mapping[str, Any], model_output: Mapping[str, Any] | None) -> str:
    rm = (model_output or {}).get("return_model") if model_output else None
    if rm is None:
        rm = meta.get("return_model")
    note = (model_output or {}).get("return_model_note") or meta.get("return_model_note") or ""
    if not rm:
        return f"当前暂不构造五年分红持有人模型：{note}".strip()
    unit = _currency_label(str(rm.get("currency", "CNY")))
    dists = ", ".join(f"{float(x):.4g}" for x in rm.get("base_case_distributions_per_share", []))
    y5 = (rm.get("base_case_terminal_equity_value_range_per_share") or {}).get("year_5") or {}
    y5_str = f"{_fmt_num(y5['low'])}—{_fmt_num(y5['high'])} {unit}" if y5 else "未提供"
    return (
        f"未来第 1—5 年基准每股现金分配为 [{dists}] {unit}；"
        f"第 5 年末每股普通股终值区间为 {y5_str}。{note}".strip()
    )


def _render_sources(meta: Mapping[str, Any], dossier: Mapping[str, Any] | None) -> str:
    urls = list(meta.get("source_urls") or [])
    title_by_url: dict[str, str] = {}
    if dossier:
        for item in dossier.get("periodic_index") or []:
            if item.get("source_url"):
                title_by_url[item["source_url"]] = (
                    f"{item.get('title', '定期报告')}（{str(item.get('published_at', ''))[:10]}）"
                )
        for item in dossier.get("post_notices") or []:
            if item.get("source_url"):
                title_by_url[item["source_url"]] = (
                    f"{item.get('title', '公告')}（{str(item.get('published_at', ''))[:10]}）"
                )
        ah = dossier.get("ah_bridge")
        if isinstance(ah, Mapping):
            for k in ("identitySourceUrl", "sourceUrl"):
                if ah.get(k):
                    title_by_url.setdefault(str(ah[k]), "A/H 身份与派息原证")
    lines: list[str] = []
    for idx, url in enumerate(urls, start=1):
        label = title_by_url.get(url) or f"公开来源 {idx}"
        lines.append(f"- [{label}]({url})")
    return "\n".join(lines)


def _render_model_links(period: str) -> str:
    return (
        f"[模型源码](../models/{period}.py) · "
        f"[模型输入](../models/{period}-input.json) · "
        f"[复算结果](../models/{period}-output.json)"
    )


def compile_report(
    narrative_md: str,
    meta: Mapping[str, Any],
    model_output: Mapping[str, Any] | None,
    *,
    dossier: Mapping[str, Any] | None = None,
    has_model_files: bool = True,
) -> str:
    """Render deterministic tables/headers/sources into narrative Markdown."""
    period = str(meta.get("report_period", ""))
    replacements = {
        "{{meta:header}}": _render_header(meta),
        "{{value_range_phrase}}": _render_value_range_phrase(meta, model_output),
        "{{table:scenarios}}": _render_scenarios_table(meta, model_output),
        "{{table:return_model}}": _render_return_model(meta, model_output),
        "{{table:sources}}": _render_sources(meta, dossier),
        "{{links:models}}": _render_model_links(period) if has_model_files and period else "",
    }
    text = narrative_md
    for token, value in replacements.items():
        if token in text:
            text = text.replace(token, value)

    if has_model_files and period and f"](../models/{period}.py)" not in text:
        text = text.rstrip() + "\n\n" + _render_model_links(period) + "\n"
    return text.rstrip() + "\n"


def build_ic_packet(
    meta: Mapping[str, Any],
    model_output: Mapping[str, Any] | None,
    *,
    prior_state: Mapping[str, Any] | None = None,
    preflight_report: Mapping[str, Any] | None = None,
) -> str:
    """Build a compact ~2 KB IC review packet for risk-tiered coordinator review."""
    vr = (model_output or {}).get("value_range") if model_output else meta.get("value_range")
    sc = (model_output or {}).get("scenarios") if model_output else meta.get("scenarios")
    dp = meta.get("decision_profile") or {}
    exec_notes = dp.get("execution_notes") or {}

    vr_str = (
        f"{vr['low']:.2f}—{vr['high']:.2f} {vr.get('currency', 'CNY')}"
        if vr
        else "null（无法约束）"
    )
    shift_str = "首次覆盖"
    shift_pct: float | None = None
    if prior_state and prior_state.get("value_range") and vr:
        pvr = prior_state["value_range"]
        p_mid = (float(pvr["low"]) + float(pvr["high"])) / 2.0
        c_mid = (float(vr["low"]) + float(vr["high"])) / 2.0
        if p_mid > 0:
            shift_pct = (c_mid - p_mid) / p_mid * 100.0
            shift_str = f"{p_mid:.2f} -> {c_mid:.2f} ({shift_pct:+.1f}%)"
    elif prior_state:
        shift_str = f"上期 {prior_state.get('report_period')} ({prior_state.get('status')})"

    risk_tier = "STANDARD"
    if preflight_report and preflight_report.get("errors"):
        risk_tier = "BLOCKED"
    elif (
        meta.get("outcome") == "ignore"
        or dp.get("downside_risk") == "high"
        or dp.get("track") == "inflection_growth"
        or dp.get("business_quality") == "A"
        or (shift_pct is not None and abs(shift_pct) >= 15.0)
        or (preflight_report and len(preflight_report.get("warnings") or []) > 0)
    ):
        risk_tier = "HIGH"

    lines = [
        f"# IC Review Packet: {meta.get('symbol')} {meta.get('name', '')} ({meta.get('report_period')})",
        f"- **结论**: `{meta.get('outcome')}` | **审阅优先级**: `{risk_tier}` | **信息截止**: `{str(meta.get('information_cutoff', ''))[:10]}`",
        f"- **坐标**: 轨道=`{dp.get('track')}` | 框架=`{dp.get('valuation_framework')}` | 行业=`{dp.get('industry_topic')}` | 质量/配置/可预见/下行=`{dp.get('business_quality')}/{dp.get('capital_allocation')}/{dp.get('predictability')}/{dp.get('downside_risk')}`",
        f"- **核心价值区间**: {vr_str} | **较上期中枢**: {shift_str}",
    ]
    if sc:
        lines.append(
            f"- **四情景**: 受损 `{sc['structural_bear']}` / 偏弱 `{sc['cyclical_bear']}` / 基准 `{sc['base_low']}—{sc['base_high']}` / 乐观 `{sc['bull']}`"
        )
    if dp.get("variant_view"):
        lines.append(f"- **预期差**: {dp['variant_view']}")
    lines.append(f"- **一句话总结**: {meta.get('summary', '')}")
    if meta.get("key_logic"):
        lines.append("- **核心逻辑**: " + "；".join(str(x) for x in meta["key_logic"]))
    if dp.get("thesis_breakers"):
        lines.append("- **改判红线**: " + " | ".join(str(x) for x in dp["thesis_breakers"]))
    if exec_notes:
        lines.append(
            f"- **交易摩擦**: 流动性=`{exec_notes.get('liquidity_tier')}` | 南向风险=`{exec_notes.get('southbound_inclusion_risk')}` | {exec_notes.get('unlock_or_overhang_note', '')}"
        )
    if preflight_report:
        lines.append(
            f"- **Preflight**: ok=`{preflight_report.get('ok')}` | errors={len(preflight_report.get('errors') or [])} | warnings={len(preflight_report.get('warnings') or [])}"
        )
    return "\n".join(lines).rstrip() + "\n"
