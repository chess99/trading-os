"""High-concurrency batch orchestrator for Sector-First data prep and risk-tiered IC verification."""

from __future__ import annotations

import concurrent.futures
import json
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Sequence

from .data.dossier import (
    _load_pool_entry,
    _read_jsonl,
    _resolve_industry_topic,
    build_facts_dossier,
    build_prior_review_pack,
    build_sector_pack,
)
from .data.fetchers import LiquidityFetcher, sync_symbol_to_vault
from .data.vault import ResearchVault
from .delivery.preflight import run_preflight


def prepare_batch(
    root: Path,
    *,
    market: str = "cn-a",
    period: str,
    cutoff: str,
    work_root: Path,
    vault_dir: Path,
    symbols: Sequence[str] | None = None,
    from_queue: bool = False,
    fetch_online: bool = False,
    fetch_liquidity: bool = False,
    local_source_root: Path | None = None,
    workers: int = 8,
) -> dict[str, Any]:
    """Prepare Sector Packs and Stage-1/Stage-2 dossiers concurrently in 0 LLM tokens."""
    t0 = time.perf_counter()
    root = Path(root).resolve()
    work_root = Path(work_root).resolve()
    work_root.mkdir(parents=True, exist_ok=True)
    vault = ResearchVault(vault_dir)

    target_symbols: list[str]
    task_map: dict[str, dict[str, Any]] = {}
    if symbols:
        target_symbols = list(dict.fromkeys(symbols))
    elif from_queue:
        q_rows = _read_jsonl(root / f"coverage/{market}/research_queue.jsonl")
        target_symbols = [r["symbol"] for r in q_rows]
        task_map = {r["symbol"]: r for r in q_rows}
    else:
        raise ValueError("prepare_batch requires symbols or from_queue=True")

    states = {r["symbol"]: r for r in _read_jsonl(root / f"coverage/{market}/research_state.jsonl")}
    active_spec_revision: str | None = None
    reg_path = root / "research/standards/registry.json"
    if reg_path.is_file():
        reg_data = json.loads(reg_path.read_text(encoding="utf-8"))
        active_id = reg_data.get("active_standard")
        active_std = next(
            (s for s in reg_data.get("standards", []) if s.get("id") == active_id), None
        )
        if active_std:
            active_spec_revision = active_std.get("spec_revision")

    # Group companies by industry_topic (Sector-First Batching)
    sector_groups: dict[str, list[str]] = defaultdict(list)
    company_topics: dict[str, str | None] = {}
    for sym in target_symbols:
        _mkt, pool_entry = _load_pool_entry(root, sym)
        topic = _resolve_industry_topic(root, sym, pool_entry, states.get(sym))
        company_topics[sym] = topic
        sector_groups[topic or "_unclassified"].append(sym)

    t_sec = time.perf_counter()
    sector_packs: dict[str, dict[str, Any]] = {}
    sectors_dir = work_root / "_sectors"
    for topic in sorted(sector_groups):
        if topic == "_unclassified":
            continue
        sector_packs[topic] = build_sector_pack(
            root, topic, cutoff=cutoff, out_dir=sectors_dir / topic
        )
    sector_ms = round((time.perf_counter() - t_sec) * 1000.0, 2)

    liquidity_map: dict[str, dict[str, Any]] = {}
    if fetch_liquidity and market == "cn-a":
        codes = [s.split(":", 1)[1] for s in target_symbols if s.startswith("CN:")]
        try:
            liquidity_map = LiquidityFetcher().fetch_20d_turnover(codes, end_date=cutoff[:10])
        except Exception:
            liquidity_map = {}

    start_date = (datetime.fromisoformat(cutoff) - timedelta(days=400)).strftime("%Y-%m-%d")

    def _prep_one(sym: str) -> dict[str, Any]:
        c_t0 = time.perf_counter()
        ticker = sym.split(":", 1)[1]
        folder_name = ticker if sym.startswith("CN:") else sym.replace(":", "")
        out_dir = work_root / folder_name
        out_dir.mkdir(parents=True, exist_ok=True)
        local_stats: list[dict[str, Any]] = []
        sync_stats: dict[str, Any] | None = None

        if local_source_root is not None:
            cand_dir = Path(local_source_root) / folder_name
            if not cand_dir.is_dir():
                cand_dir = Path(local_source_root) / ticker
            if cand_dir.is_dir():
                local_stats = vault.ingest_local_directory(
                    sym, cand_dir, default_published_at=cutoff, market=market
                )
        if fetch_online:
            sync_stats = sync_symbol_to_vault(vault, sym, start_date=start_date, cutoff=cutoff)

        dossier_res = build_facts_dossier(
            root,
            vault,
            sym,
            period,
            cutoff=cutoff,
            out_dir=out_dir,
            liquidity=liquidity_map.get(sym),
        )
        prior_res = build_prior_review_pack(
            root, sym, out_dir, current_period=period, cutoff=cutoff
        )
        task_info = task_map.get(sym)
        if task_info:
            payload = dict(task_info)
            if active_spec_revision and not payload.get("expected_spec_revision"):
                payload["expected_spec_revision"] = active_spec_revision
            (out_dir / "task.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        return {
            "symbol": sym,
            "industry_topic": company_topics[sym],
            "work_dir": str(out_dir),
            "dossier_bytes": dossier_res["md_bytes"],
            "indexed_periodic_count": dossier_res["indexed_periodic_count"],
            "has_prior_review": prior_res is not None,
            "local_ingested": len(local_stats),
            "sync_stats": sync_stats,
            "elapsed_ms": round((time.perf_counter() - c_t0) * 1000.0, 2),
        }

    t_prep = time.perf_counter()
    worker_count = max(1, min(int(workers), max(1, len(target_symbols))))
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
        companies = list(pool.map(_prep_one, target_symbols))
    prep_ms = round((time.perf_counter() - t_prep) * 1000.0, 2)

    manifest = {
        "market": market,
        "period": period,
        "cutoff": cutoff,
        "work_root": str(work_root),
        "vault_dir": str(vault.vault_dir),
        "company_count": len(companies),
        "sector_groups": {k: v for k, v in sorted(sector_groups.items())},
        "sector_packs": sector_packs,
        "companies": companies,
        "timings_ms": {
            "sector_packs_ms": sector_ms,
            "company_prep_ms": prep_ms,
            "total_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        },
    }
    (work_root / "batch-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def verify_batch(
    root: Path,
    *,
    work_root: Path,
    market: str = "cn-a",
    workers: int = 8,
    pack: bool = True,
    strict_urls: bool = False,
) -> dict[str, Any]:
    """Run concurrent preflight verification across all company work_dirs and emit IC summary."""
    t0 = time.perf_counter()
    root = Path(root).resolve()
    work_root = Path(work_root).resolve()

    candidates: list[Path] = []
    seen_dirs: set[Path] = set()
    manifest_file = work_root / "batch-manifest.json"
    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        for comp in manifest.get("companies", []):
            wdir = Path(comp["work_dir"]).resolve()
            if wdir not in seen_dirs:
                seen_dirs.add(wdir)
                candidates.append(wdir)
    for child in sorted(work_root.iterdir()):
        if not child.is_dir() or child.name.startswith("_"):
            continue
        rchild = child.resolve()
        if rchild not in seen_dirs and (
            (child / "meta.json").is_file() or (child / "candidate.json").is_file()
        ):
            seen_dirs.add(rchild)
            candidates.append(rchild)

    def _check_one(cdir: Path) -> dict[str, Any]:
        try:
            task_id = None
            lease_id = None
            if (cdir / "task.json").is_file():
                tinfo = json.loads((cdir / "task.json").read_text(encoding="utf-8"))
                task_id = tinfo.get("task_id")
                lease_id = tinfo.get("lease_id")
            if not ((cdir / "meta.json").is_file() or (cdir / "candidate.json").is_file()):
                raise FileNotFoundError(f"{cdir.name} 缺少交付文件 meta.json 或 candidate.json")
            rep = run_preflight(
                root,
                cdir,
                market=market,
                task_id=task_id,
                lease_id=lease_id,
                pack=pack,
                strict_urls=strict_urls,
            )
            ic_text = (
                (cdir / "ic-packet.md").read_text(encoding="utf-8")
                if (cdir / "ic-packet.md").is_file()
                else ""
            )
            tier = "HIGH"
            if "`BLOCKED`" in ic_text:
                tier = "BLOCKED"
            elif "`STANDARD`" in ic_text:
                tier = "STANDARD"
            return {"work_dir": str(cdir), "risk_tier": tier, "ic_packet": ic_text, **rep}
        except Exception as exc:
            return {
                "work_dir": str(cdir),
                "risk_tier": "BLOCKED",
                "ok": False,
                "symbol": cdir.name,
                "errors": [str(exc)],
                "warnings": [],
                "ic_packet": "",
            }

    worker_count = max(1, min(int(workers), max(1, len(candidates))))
    if candidates:
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            reports = list(pool.map(_check_one, candidates))
    else:
        reports = []

    tier_rank = {"BLOCKED": 0, "HIGH": 1, "STANDARD": 2}
    reports.sort(key=lambda r: (tier_rank.get(r["risk_tier"], 9), str(r.get("symbol", ""))))

    passed = sum(1 for r in reports if r["ok"])
    failed = len(reports) - passed
    summary_lines = [
        f"# 批次 IC 审阅汇总（{work_root.name}）",
        f"- 总数：**{len(reports)}** | 通过：**{passed}** | 拦截：**{failed}** | 耗时：**{round((time.perf_counter() - t0) * 1000.0, 1)} ms**",
        "",
    ]
    for r in reports:
        summary_lines.append(
            f"## [{r['risk_tier']}] {r.get('symbol')} — {'PASS' if r['ok'] else 'FAIL'}"
        )
        if r.get("errors"):
            summary_lines.append("- **Errors**: " + "；".join(r["errors"]))
        if r.get("warnings"):
            summary_lines.append("- **Warnings**: " + "；".join(r["warnings"]))
        if r.get("ic_packet"):
            summary_lines.append(r["ic_packet"].strip())
        summary_lines.append("")

    (work_root / "batch-ic-summary.md").write_text(
        "\n".join(summary_lines).rstrip() + "\n", encoding="utf-8"
    )
    out = {
        "ok": len(reports) > 0 and failed == 0,
        "total": len(reports),
        "passed": passed,
        "failed": failed,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "summary_path": str(work_root / "batch-ic-summary.md"),
        "reports": [{k: v for k, v in r.items() if k != "ic_packet"} for r in reports],
    }
    (work_root / "batch-verify-report.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return out
