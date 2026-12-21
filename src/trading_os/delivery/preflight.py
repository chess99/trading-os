"""Local zero-rework preflight validator, isolated recomputer, and candidate packer."""

from __future__ import annotations

import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from ..research_assets.research_flow import (
    ResearchFlow,
    ResearchResult,
    ReturnModel,
    ValidationError,
    ValueRange,
    _has_refresh_comparison_table,
)
from .compiler import build_ic_packet, compile_report

_PSEUDO_PRECISION_RE = re.compile(r"\d+\.\d{6,}")
_FILE_BUDGET = 1024**2
_PERIOD_BUDGET = 2 * _FILE_BUDGET


def _load_audit_discount_rate(root: Path) -> Any | None:
    for cand in (
        root / "research/kernels/primitives.py",
        Path(__file__).resolve().parents[3] / "research/kernels/primitives.py",
    ):
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("_trading_os_kernel_primitives", cand)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return getattr(mod, "audit_discount_rate", None)
    return None


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def _same(actual: Any, expected: Any) -> bool:
    if type(actual) in (int, float) and type(expected) in (int, float):
        return (
            math.isfinite(actual)
            and math.isfinite(expected)
            and math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-9)
        )
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _same(actual[k], expected[k]) for k in actual
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _same(a, b) for a, b in zip(actual, expected, strict=True)
        )
    return type(actual) is type(expected) and actual == expected


def _build_research_result(payload: Mapping[str, Any]) -> ResearchResult:
    raw_vr = payload.get("value_range")
    vr = (
        ValueRange(low=raw_vr["low"], high=raw_vr["high"], currency=raw_vr.get("currency", "CNY"))
        if isinstance(raw_vr, Mapping)
        else None
    )
    raw_rm = payload.get("return_model")
    rm = None
    if isinstance(raw_rm, Mapping):
        rm = ReturnModel(
            schema_version=raw_rm["schema_version"],
            method=raw_rm["method"],
            currency=raw_rm["currency"],
            model_as_of=raw_rm["model_as_of"],
            base_case_distributions_per_share=raw_rm["base_case_distributions_per_share"],
            base_case_terminal_equity_value_range_per_share=raw_rm[
                "base_case_terminal_equity_value_range_per_share"
            ],
        )
    return ResearchResult(
        symbol=payload["symbol"],
        name=payload.get("name"),
        outcome=payload["outcome"],
        summary=payload["summary"],
        key_logic=payload.get("key_logic") or (),
        risks=payload.get("risks") or (),
        value_range=vr,
        source_urls=payload.get("source_urls") or (),
        information_cutoff=payload["information_cutoff"],
        report_period=payload["report_period"],
        report_markdown=payload.get("report_markdown"),
        financial_basis=payload.get("financial_basis"),
        security_basis=payload.get("security_basis"),
        valuation_note=payload.get("valuation_note"),
        return_model=rm,
        return_model_note=payload.get("return_model_note"),
        decision_profile=payload.get("decision_profile"),
        scenarios=payload.get("scenarios"),
        capital_return_profile=payload.get("capital_return_profile"),
    )


def _isolated_recompute(
    root: Path, work_dir: Path, symbol: str, period: str, saved_output: Mapping[str, Any]
) -> None:
    market, ticker = symbol.split(":", 1)
    script_file = work_dir / f"{period}.py"
    if not script_file.is_file():
        raise ValueError(f"非空估值缺少计算入口 {script_file.name}")

    with tempfile.TemporaryDirectory(prefix=f"preflight-{ticker}-") as tmp:
        isolated = Path(tmp)
        target = isolated / "research/companies" / market / ticker / "models"
        target.mkdir(parents=True)

        shared_io = root / "research/model_io.py"
        if shared_io.is_file():
            shutil.copyfile(shared_io, isolated / "research/model_io.py")

        kernels_src = root / "research/kernels"
        if kernels_src.is_dir():
            kernels_dest = isolated / "research/kernels"
            kernels_dest.mkdir(parents=True, exist_ok=True)
            for kfile in kernels_src.rglob("*.py"):
                if "__pycache__" in kfile.parts:
                    continue
                dest = kernels_dest / kfile.relative_to(kernels_src)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(kfile, dest)

        for src in work_dir.iterdir():
            if src.is_symlink():
                raise ValueError(f"交付文件不能是符号链接: {src.name}")
            if (
                src.is_file()
                and src.name.startswith(period)
                and src.suffix in {".py", ".json", ".md", ".csv"}
            ):
                if src.name.endswith(
                    (
                        "-output.json",
                        "-verification.json",
                        "-independent-check.json",
                        "-diagnostics.json",
                    )
                ):
                    continue
                shutil.copyfile(src, target / src.name)
        if (work_dir / period).is_dir():
            sub_root = work_dir / period
            for sub in sub_root.rglob("*"):
                if "__pycache__" in sub.parts:
                    continue
                if sub.is_symlink() or not sub.resolve().is_relative_to(sub_root.resolve()):
                    raise ValueError(f"周期子目录包含不安全符号链接: {sub.name}")
                if sub.is_file() and sub.suffix in {".py", ".json", ".md", ".csv"}:
                    if sub.name.endswith(
                        (
                            "-output.json",
                            "-verification.json",
                            "-independent-check.json",
                            "-diagnostics.json",
                        )
                    ):
                        continue
                    dest = target / period / sub.relative_to(sub_root)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(sub, dest)

        if market == "HK":
            cfg_path = target / f"{period}-input.json"
            if cfg_path.is_file():
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                issuer = cfg.get("issuer_model_symbol")
                legacy_engine = cfg.get("issuer_engine")
                names = (f"{period}.py", f"{period}-input.json")
                if legacy_engine is not None:
                    expected = (
                        rf"research/companies/CN/([0-9]{{6}})/models/{re.escape(period)}-engine\.py"
                    )
                    match = (
                        re.fullmatch(expected, legacy_engine)
                        if isinstance(legacy_engine, str)
                        else None
                    )
                    if issuer is not None or not match:
                        raise ValueError(f"{symbol}: 旧式发行人引擎必须指向同一期 A 股模型")
                    issuer = f"CN:{match[1]}"
                    names = (f"{period}-engine.py",)
                if issuer is not None:
                    if not isinstance(issuer, str) or not re.fullmatch(r"CN:[0-9]{6}", issuer):
                        raise ValueError(f"{symbol}: 无效的共享模型发行人 {issuer!r}")
                    bridge_rel = Path("research/markets/ah-southbound-bridge.json")
                    bridge_src = root / bridge_rel
                    bridge = json.loads(bridge_src.read_text(encoding="utf-8"))
                    if not any(
                        p.get("aSymbol") == issuer and p.get("hSymbol") == symbol
                        for p in bridge.get("ahPairs", [])
                    ):
                        raise ValueError(f"{symbol}: 共享模型未在 A/H 同一发行人表登记")
                    (isolated / bridge_rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(bridge_src, isolated / bridge_rel)
                    a_dir = root / "research/companies/CN" / issuer.split(":", 1)[1] / "models"
                    dest_a = isolated / "research/companies/CN" / issuer.split(":", 1)[1] / "models"
                    dest_a.mkdir(parents=True, exist_ok=True)
                    for fname in names:
                        src_a = a_dir / fname
                        if src_a.is_symlink() or not src_a.is_file():
                            raise ValueError(f"{symbol}: 缺少同一期可直接读取的发行人模型 {fname}")
                        shutil.copyfile(src_a, dest_a / fname)

        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "WINDIR"}
        }
        env.update(
            {
                "PYTHONHASHSEED": "0",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUTF8": "1",
                "PYTHONPATH": str(isolated),
            }
        )
        proc = subprocess.run(
            [sys.executable, "-B", str(target / script_file.name)],
            cwd=target,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            env=env,
            check=False,
        )
        if proc.returncode:
            raise ValueError(f"模型隔离执行失败（{proc.returncode}）：{proc.stderr[-1500:]}")
        out_path = target / f"{period}-output.json"
        actual = json.loads(
            out_path.read_text(encoding="utf-8") if out_path.is_file() else proc.stdout
        )
        for key in ("symbol", "report_period", "value_range", "return_model"):
            if (
                key not in saved_output
                or key not in actual
                or not _same(actual[key], saved_output[key])
            ):
                raise ValueError(f"隔离复算 {key} 与 {period}-output.json 不一致")
        for opt in ("scenarios", "capital_return_profile", "information_cutoff"):
            if opt in saved_output or opt in actual:
                if (
                    opt not in saved_output
                    or opt not in actual
                    or not _same(actual[opt], saved_output[opt])
                ):
                    raise ValueError(f"隔离复算 {opt} 与 {period}-output.json 不一致")
        s_diag = saved_output.get("diagnostics")
        a_diag = actual.get("diagnostics")
        if isinstance(s_diag, Mapping) and isinstance(a_diag, Mapping):
            for diag_key in ("discount_rate_audit", "owner_earnings_audit", "cash_release_audit"):
                if diag_key in s_diag:
                    if diag_key not in a_diag or not _same(a_diag[diag_key], s_diag[diag_key]):
                        raise ValueError(
                            f"隔离复算 diagnostics.{diag_key} 与 {period}-output.json 不一致"
                        )


def _ensure_thin_entry_if_declarative(
    work_dir: Path, period: str, root: Path, *, refresh_model: bool = False
) -> bool:
    """If YYYY-XX-input.json uses a declarative kernel and YYYY-XX.py is absent, generate thin entry & run."""
    input_path = work_dir / f"{period}-input.json"
    script_path = work_dir / f"{period}.py"
    output_path = work_dir / f"{period}-output.json"
    if not input_path.is_file():
        return script_path.is_file()
    input_data = _read_json(input_path)
    if isinstance(input_data, Mapping) and "kernel" in input_data and not script_path.is_file():
        script_path.write_text(
            '"""Declarative Trading OS valuation entry."""\n'
            "from pathlib import Path\n"
            "from research.kernels import run_kernel_cli\n\n"
            'if __name__ == "__main__":\n'
            "    raise SystemExit(run_kernel_cli(Path(__file__)))\n",
            encoding="utf-8",
        )
    if script_path.is_file() and (refresh_model or not output_path.is_file()):
        env = {
            **os.environ,
            "PYTHONPATH": str(root),
            "TRADING_OS_REPO_ROOT": str(root),
        }
        proc = subprocess.run(
            [sys.executable, "-B", str(script_path)],
            cwd=work_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            env=env,
            check=False,
        )
        if proc.returncode:
            raise ValueError(f"生成 {output_path.name} 失败：{proc.stderr[-1000:]}")
        if not output_path.is_file() and proc.stdout.strip():
            output_path.write_text(proc.stdout, encoding="utf-8")
    return script_path.is_file()


def run_preflight(
    root: Path,
    work_dir: Path,
    *,
    market: str = "cn-a",
    task_id: str | None = None,
    lease_id: str | None = None,
    at: str | None = None,
    pack: bool = False,
    strict_urls: bool = False,
    recompute: bool = True,
    refresh_model: bool = False,
) -> dict[str, Any]:
    """Run all deterministic quality, schema, math, URL, and size gates in one pass."""
    t0 = time.perf_counter()
    root = Path(root).resolve()
    work_dir = Path(work_dir).resolve()
    errors: list[str] = []
    warnings: list[str] = []
    timings_ms: dict[str, float] = {}

    dossier = (
        _read_json(work_dir / "dossier-facts.json")
        if (work_dir / "dossier-facts.json").is_file()
        else None
    )
    task_spec_revision: str | None = None
    if (work_dir / "task.json").is_file():
        task_info = _read_json(work_dir / "task.json")
        task_id = task_id or task_info.get("task_id")
        lease_id = lease_id or task_info.get("lease_id")
        task_spec_revision = task_info.get("expected_spec_revision")

    # Load hybrid (meta.json + narrative.md) or legacy candidate.json
    meta: dict[str, Any]
    narrative_md: str
    if (work_dir / "meta.json").is_file():
        meta = _read_json(work_dir / "meta.json")
        if (work_dir / "narrative.md").is_file():
            narrative_md = (work_dir / "narrative.md").read_text(encoding="utf-8")
        elif (work_dir / "report.md").is_file():
            narrative_md = (work_dir / "report.md").read_text(encoding="utf-8")
        else:
            errors.append("缺少 narrative.md 或 report.md")
            narrative_md = ""
    elif (work_dir / "candidate.json").is_file():
        cand = _read_json(work_dir / "candidate.json")
        res = cand.get("result", cand)
        meta = dict(res)
        narrative_md = str(res.get("report_markdown") or "")
        task_id = task_id or cand.get("task_id")
        lease_id = lease_id or cand.get("lease_id")
        at = at or cand.get("at")
    else:
        raise FileNotFoundError(f"{work_dir} 缺少 meta.json 或 candidate.json")

    symbol = str(meta.get("symbol", ""))
    period = str(meta.get("report_period", ""))
    if not symbol or not period:
        errors.append("meta.json 缺少 symbol 或 report_period")

    # 1. Model execution & isolated recomputation
    t1 = time.perf_counter()
    model_output: dict[str, Any] | None = None
    has_model_files = False
    if period:
        try:
            has_model_files = _ensure_thin_entry_if_declarative(
                work_dir, period, root, refresh_model=refresh_model
            )
        except ValueError as exc:
            errors.append(str(exc))
        out_file = work_dir / f"{period}-output.json"
        if out_file.is_file():
            model_output = _read_json(out_file)
            has_model_files = has_model_files or (work_dir / f"{period}.py").is_file()
            needs_recompute = recompute and (
                model_output.get("value_range") is not None
                or model_output.get("return_model") is not None
                or model_output.get("scenarios") is not None
            )
            if needs_recompute:
                try:
                    _isolated_recompute(root, work_dir, symbol, period, model_output)
                except ValueError as exc:
                    errors.append(str(exc))
        elif (
            meta.get("value_range") is not None
            or meta.get("return_model") is not None
            or (work_dir / f"{period}.py").is_file()
        ):
            errors.append(f"存在非空估值/模型入口但缺少 {period}-output.json")
    timings_ms["recompute_ms"] = round((time.perf_counter() - t1) * 1000.0, 2)

    # Merge model numeric fields into candidate payload (single computation truth)
    merged = dict(meta)
    if model_output is not None:
        # The archived output must satisfy verify-models.py on its own, before merging meta.
        for key, expected in (("symbol", symbol), ("report_period", period)):
            if model_output.get(key) != expected:
                errors.append(f"模型输出 {key} 与 meta 不一致，应为 {expected}")
        for key in ("value_range", "return_model"):
            if key not in model_output:
                errors.append(f"模型输出缺少 {key}，无数值时须显式填 null")
        if not model_output.get("return_model_note"):
            errors.append("模型输出缺少 return_model_note，须说明持有人回报口径")
        if model_output.get("value_range") is None and not model_output.get("valuation_note"):
            errors.append("模型输出为空估值，须在 valuation_note 说明原因")
        if model_output.get("information_cutoff") and model_output[
            "information_cutoff"
        ] != merged.get("information_cutoff"):
            errors.append(
                f"模型输出 information_cutoff ({model_output['information_cutoff']}) 与 meta ({merged.get('information_cutoff')}) 不一致"
            )
        for key in ("value_range", "return_model", "scenarios", "capital_return_profile"):
            if key in model_output and model_output[key] is not None:
                merged[key] = model_output[key]
        if model_output.get("value_range") is None and "value_range" in model_output:
            merged["value_range"] = None
        if model_output.get("return_model") is None and "return_model" in model_output:
            merged["return_model"] = None
        for note_key in ("valuation_note", "return_model_note"):
            if not merged.get(note_key) and model_output.get(note_key):
                merged[note_key] = model_output[note_key]

    # 2. Compile report markdown deterministically
    t2 = time.perf_counter()
    compiled_md = compile_report(
        narrative_md,
        merged,
        model_output,
        dossier=dossier,
        has_model_files=has_model_files,
    )
    merged["report_markdown"] = compiled_md
    timings_ms["compile_ms"] = round((time.perf_counter() - t2) * 1000.0, 2)

    # 3. Validate via ResearchFlow._normalized_result (Single Source of Truth)
    t3 = time.perf_counter()
    try:
        res_obj = _build_research_result(merged)
        normalized = ResearchFlow._normalized_result(res_obj)
    except (ValidationError, ValueError, KeyError, TypeError) as exc:
        errors.append(f"研究契约校验失败：{exc}")
        normalized = None
    timings_ms["contract_ms"] = round((time.perf_counter() - t3) * 1000.0, 2)

    # 4. Prior state & refresh comparison table check + A/H issuer consistency
    mkt_dir = "hk" if symbol.startswith("HK:") else "cn-a"
    states = {
        r["symbol"]: r for r in _read_jsonl(root / f"coverage/{mkt_dir}/research_state.jsonl")
    }
    prior_state = states.get(symbol)
    if prior_state and isinstance(prior_state.get("basis_report_path"), str):
        if not _has_refresh_comparison_table(compiled_md):
            errors.append(
                "非首次研究必须包含已填写的 `前次假设 | 本期实际 | 判断变化 | 估值影响` 复盘表"
            )

    # Check A/H counterparty consistency if same period is covered
    bridge_path = root / "research/markets/ah-southbound-bridge.json"
    if bridge_path.is_file() and normalized and normalized.get("decision_profile"):
        bridge = _read_json(bridge_path)
        for pair in bridge.get("ahPairs", []):
            if pair.get("aSymbol") == symbol or pair.get("hSymbol") == symbol:
                peer_sym = pair["hSymbol"] if pair["aSymbol"] == symbol else pair["aSymbol"]
                peer_mkt = "hk" if peer_sym.startswith("HK:") else "cn-a"
                peer_states = {
                    r["symbol"]: r
                    for r in _read_jsonl(root / f"coverage/{peer_mkt}/research_state.jsonl")
                }
                peer_st = peer_states.get(peer_sym)
                if (
                    peer_st
                    and peer_st.get("report_period") == period
                    and peer_st.get("decision_profile")
                ):
                    dp1 = normalized["decision_profile"]
                    dp2 = peer_st["decision_profile"]
                    for field in (
                        "business_quality",
                        "capital_allocation",
                        "predictability",
                        "downside_risk",
                        "industry_topic",
                    ):
                        if dp1.get(field) != dp2.get(field):
                            warnings.append(
                                f"A/H 同发行人 {peer_sym} 同周期 {field} 不一致 ({dp1.get(field)} vs {dp2.get(field)})"
                            )

    # 5. Pseudo-precision check outside forensic appendix
    main_prose = compiled_md.split("## 财务法医与模型审计附录", 1)[0]
    pseudo_matches = _PSEUDO_PRECISION_RE.findall(main_prose)
    if pseudo_matches:
        warnings.append(f"正文主干出现超过5位小数的伪精确数字：{pseudo_matches[:5]}")

    # 5b. Owner-value 1.2 valuation governance warnings (non-blocking)
    diag = (model_output or {}).get("diagnostics") if isinstance(model_output, Mapping) else None
    dp_dict = (normalized or {}).get("decision_profile") or merged.get("decision_profile") or {}
    resolved_dra: dict[str, Any] | None = None
    if isinstance(diag, Mapping) and isinstance(diag.get("discount_rate_audit"), Mapping):
        raw_dra = dict(diag["discount_rate_audit"])
        if (
            raw_dra.get("status") == "unclassified"
            and isinstance(dp_dict, Mapping)
            and dp_dict.get("business_quality")
            and dp_dict.get("downside_risk")
            and raw_dra.get("actual_low") is not None
            and raw_dra.get("actual_high") is not None
        ):
            auditor = _load_audit_discount_rate(root)
            if auditor is not None:
                ref_band = raw_dra.get("reference_band")
                dra_curr = (
                    raw_dra.get("currency")
                    or (ref_band.get("currency") if isinstance(ref_band, Mapping) else None)
                    or ("CNY" if str(raw_dra.get("inherited_from", "")).startswith("CN:") else None)
                    or (merged.get("value_range") or {}).get("currency")
                    or (merged.get("scenarios") or {}).get("currency")
                    or ("HKD" if symbol.startswith("HK:") else "CNY")
                )
                raw_dra = auditor(
                    raw_dra["actual_low"],
                    raw_dra["actual_high"],
                    currency=dra_curr,
                    business_quality=dp_dict.get("business_quality"),
                    downside_risk=dp_dict.get("downside_risk"),
                    industry_topic=dp_dict.get("industry_topic"),
                    rate_basis=raw_dra.get("rate_basis", "cost_of_equity"),
                    discount_rate_note=raw_dra.get("note") or meta.get("discount_rate_note"),
                )
        resolved_dra = raw_dra
        if resolved_dra.get("status") == "outside_band":
            warnings.append(
                f"折现率偏离参考带 {resolved_dra.get('deviation_bps')} bps 且未提供 discount_rate_note 解释理由"
            )

    if isinstance(dp_dict, Mapping) and dp_dict.get("valuation_framework") == "dividend_dcf_v1":
        oe_audit = diag.get("owner_earnings_audit") if isinstance(diag, Mapping) else None
        crp_dict = merged.get("capital_return_profile") or {}
        rm_dict = merged.get("return_model") or {}
        dists = rm_dict.get("base_case_distributions_per_share") or []
        y1_dps = float(dists[0]) if dists else 0.0
        net_bb = float(crp_dict.get("annual_net_buyback_per_share") or 0.0)
        if (
            isinstance(oe_audit, Mapping)
            and oe_audit.get("growth_capex_share") is not None
            and float(oe_audit["growth_capex_share"]) >= 0.40
        ):
            warnings.append(
                "扩张性Capex占总资本支出比例达40%以上，建议核对是否应改用 growth_terminal_matrix 或在正文并列正常化所有者盈余对照"
            )
        if net_bb > 0 and (y1_dps <= 0 or net_bb > 0.25 * y1_dps):
            warnings.append(
                "扣除股权激励后的年度净注销回购占首年分红25%以上，建议核对是否应改用 buyback_total_yield 框架"
            )
        if len(dists) >= 3 and sum(float(x) for x in dists[:3]) <= 1e-9:
            warnings.append(
                "前3年现金分配为零却采用 dividend_dcf_v1，建议核对是否应改用 growth_terminal_matrix"
            )

    if isinstance(diag, Mapping) and isinstance(diag.get("cash_release_audit"), Mapping):
        cra = diag["cash_release_audit"]
        raw_crf = cra.get("cash_release_factor")
        raw_utr = cra.get("upstream_transfer_ratio")
        crf = float(raw_crf) if isinstance(raw_crf, (int, float)) and not isinstance(raw_crf, bool) and math.isfinite(raw_crf) else 1.0
        utr = float(raw_utr) if isinstance(raw_utr, (int, float)) and not isinstance(raw_utr, bool) and math.isfinite(raw_utr) else 1.0
        has_note = bool(cra.get("note"))
        cap_alloc = dp_dict.get("capital_allocation") if isinstance(dp_dict, Mapping) else None
        if (crf < 0.85 or utr < 0.70) and cap_alloc == "high" and not has_note:
            warnings.append(
                "capital_allocation=high 但施加了明显现金折价或上划受限，须补充 cash_release_note 治理/受限原证"
            )
        elif crf >= 0.98 and utr >= 0.98 and cap_alloc == "low" and not has_note:
            warnings.append(
                "capital_allocation=low 且未设现金回收折价或上划折减，建议核验留存资金实际可回收性"
            )

    # 6. Source URL verification against dossier registered URLs
    if dossier and dossier.get("registered_urls"):
        reg = set(dossier["registered_urls"])
        unregistered = [u for u in merged.get("source_urls") or [] if u not in reg]
        if unregistered:
            msg = f"存在未在 Vault 登记的外部 source_url（请确认非编造）: {unregistered}"
            if strict_urls:
                errors.append(msg)
            else:
                warnings.append(msg)
    elif strict_urls:
        errors.append("strict_urls 开启但缺少 dossier-facts.json registered_urls 清单")

    # 7. Size budget check (recursive across YYYY-XX/ module tree)
    if len(compiled_md.encode("utf-8")) > _FILE_BUDGET:
        errors.append("编译后 report.md 超过 1 MiB 单文件预算")
    period_bytes = 0
    if period:
        for f in work_dir.rglob("*"):
            if "__pycache__" in f.parts or not f.is_file():
                continue
            rel = f.relative_to(work_dir)
            if not rel.parts[0].startswith(period) or f.suffix not in {
                ".py",
                ".json",
                ".md",
                ".csv",
            }:
                continue
            sz = f.stat().st_size
            if sz > _FILE_BUDGET:
                errors.append(f"{rel.as_posix()} 超过 1 MiB 单文件预算")
            period_bytes += sz
    if period_bytes > _PERIOD_BUDGET:
        errors.append(f"周期模型附件合计 {period_bytes} 字节超过 2 MiB 预算")

    timings_ms["total_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
    report = {
        "ok": len(errors) == 0,
        "symbol": symbol,
        "report_period": period,
        "errors": errors,
        "warnings": warnings,
        "timings_ms": timings_ms,
        "compiled_report_bytes": len(compiled_md.encode("utf-8")),
    }

    (work_dir / "preflight-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    ic_md = build_ic_packet(
        merged,
        model_output,
        prior_state=prior_state,
        preflight_report=report,
        discount_rate_audit=resolved_dra,
    )
    (work_dir / "ic-packet.md").write_text(ic_md, encoding="utf-8")

    if pack and not errors:
        expected_spec_revision = task_spec_revision
        reg_path = root / "research/standards/registry.json"
        if not expected_spec_revision and reg_path.is_file():
            reg_data = _read_json(reg_path)
            active_id = reg_data.get("active_standard")
            active_std = next(
                (s for s in reg_data.get("standards", []) if s.get("id") == active_id), None
            )
            if active_std:
                expected_spec_revision = active_std.get("spec_revision")
        (work_dir / "report.md").write_text(compiled_md, encoding="utf-8")
        packed = {
            "task_id": task_id or meta.get("task_id") or "",
            **({"lease_id": lease_id} if lease_id else {}),
            **(
                {"expected_spec_revision": expected_spec_revision} if expected_spec_revision else {}
            ),
            "at": at or meta.get("at") or datetime.now(timezone.utc).isoformat(),
            "result": {
                k: merged.get(k)
                for k in (
                    "symbol",
                    "name",
                    "outcome",
                    "report_period",
                    "information_cutoff",
                    "summary",
                    "key_logic",
                    "risks",
                    "value_range",
                    "valuation_note",
                    "return_model",
                    "return_model_note",
                    "decision_profile",
                    "scenarios",
                    "capital_return_profile",
                    "source_urls",
                    "report_markdown",
                    "financial_basis",
                    "security_basis",
                )
                if merged.get(k) is not None or k in {"value_range", "return_model"}
            },
        }
        (work_dir / "candidate.json").write_text(
            json.dumps(packed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        report["packed_candidate"] = str(work_dir / "candidate.json")
    elif pack and errors:
        (work_dir / "candidate.json").unlink(missing_ok=True)

    return report
