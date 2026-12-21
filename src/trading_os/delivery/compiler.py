"""Deterministic Markdown report compiler and 2 KB IC review packet generator."""

from __future__ import annotations

import math
from typing import Any, Mapping


def _as_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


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


def _render_owner_earnings_table(
    meta: Mapping[str, Any], model_output: Mapping[str, Any] | None
) -> str:
    diag = (model_output or {}).get("diagnostics") if isinstance(model_output, Mapping) else None
    oe = diag.get("owner_earnings_audit") if isinstance(diag, Mapping) else None
    if not isinstance(oe, Mapping):
        return ""
    unit = _currency_label(str(oe.get("currency") or (meta.get("value_range") or {}).get("currency") or "CNY"))
    y1_oe = _as_float(oe.get("y1_owner_earnings_per_share"))
    y5_oe = _as_float(oe.get("y5_owner_earnings_per_share"))
    term_year = oe.get("terminal_year")
    term_nopat = _as_float(oe.get("terminal_nopat_per_share"))
    y1_fcfe = _as_float(oe.get("y1_fcff_per_share"))
    y1_dps = _as_float(oe.get("y1_dps"))
    g_share = _as_float(oe.get("growth_capex_share"))
    ratio = _as_float(oe.get("distributable_vs_owner_earnings_ratio"))
    end_ref = (
        f"第 5 年所有者盈余参考：{y5_oe:.2f} {unit}"
        if y5_oe is not None
        else (
            f"第 {term_year} 年终态税后净利参考：{term_nopat:.2f} {unit}"
            if term_nopat is not None and term_year is not None
            else "—"
        )
    )
    lines = [
        "| 口径对照（普通股每股） | 数值 | 口径说明 |",
        "|---|---:|---|",
        f"| 第 1 年正常化所有者盈余 | {f'{y1_oe:.2f} {unit}' if y1_oe is not None else '—'} | 经营现金流扣维持性 Capex（不扣可核实进攻性扩产） |",
        f"| 第 1 年扣扩产后普通股自由现金流 | {f'{y1_fcfe:.2f} {unit}' if y1_fcfe is not None else '—'} | 所有者盈余再扣扩张性 Capex（已扣税后利息） |",
        f"| 第 1 年实际现金分配（DPS） | {f'{y1_dps:.2f} {unit}' if y1_dps is not None else '—'} | 受母公司资金与法定利润约束的实际预算派息 |",
        f"| 5 年扩张性 Capex 占比 | {f'{g_share * 100:.1f}%' if g_share is not None else '—'} | 扩张性投入 / (维持性 + 扩张性总资本支出) |",
        f"| 实发分配 / 所有者盈余 | {f'{ratio * 100:.1f}%' if ratio is not None else '—'} | {end_ref} |",
    ]
    return "\n".join(lines)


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
        "{{table:owner_earnings}}": (
            _render_owner_earnings_table(meta, model_output)
            if "{{table:owner_earnings}}" in narrative_md
            else ""
        ),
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
    discount_rate_audit: Mapping[str, Any] | None = None,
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
    elif prior_state and prior_state.get("report_period"):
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
    diag = (model_output or {}).get("diagnostics") if isinstance(model_output, Mapping) else None
    dra = discount_rate_audit or (diag.get("discount_rate_audit") if isinstance(diag, Mapping) else None)
    if isinstance(dra, Mapping):
        act_lo = _as_float(dra.get("actual_low"))
        act_hi = _as_float(dra.get("actual_high"))
        if act_lo is not None and act_hi is not None:
            band = dra.get("reference_band") if isinstance(dra.get("reference_band"), Mapping) else None
            b_lo = _as_float(band.get("low")) if band else None
            b_hi = _as_float(band.get("high")) if band else None
            band_str = (
                f" | 参考带 {b_lo * 100:.1f}%–{b_hi * 100:.1f}%"
                if b_lo is not None and b_hi is not None
                else ""
            )
            dev_val = _as_float(dra.get("deviation_bps"))
            dev_str = (
                f" ({dev_val:+.0f} bps)"
                if dev_val is not None and dra.get("status") != "within_band"
                else ""
            )
            lines.append(
                f"- **折现率审计**: `{act_lo * 100:.2f}%–{act_hi * 100:.2f}%`"
                f"{band_str} | `{dra.get('status')}`{dev_str}"
            )
    oe = diag.get("owner_earnings_audit") if isinstance(diag, Mapping) else None
    if isinstance(oe, Mapping):
        unit = _currency_label(str(oe.get("currency") or "CNY"))
        y1_oe = _as_float(oe.get("y1_owner_earnings_per_share"))
        y1_dps = _as_float(oe.get("y1_dps"))
        g_share = _as_float(oe.get("growth_capex_share"))
        lines.append(
            f"- **所有者盈余**: Y1 `{f'{y1_oe:.2f}' if y1_oe is not None else '—'}` vs 实发分配 "
            f"`{f'{y1_dps:.2f}' if y1_dps is not None else '—'}` {unit}"
            + (f" | 扩张Capex占比 `{g_share * 100:.1f}%`" if g_share is not None else "")
        )
    cra = diag.get("cash_release_audit") if isinstance(diag, Mapping) else None
    if isinstance(cra, Mapping):
        crf = _as_float(cra.get("cash_release_factor"))
        utr = _as_float(cra.get("upstream_transfer_ratio"))
        if (crf is not None and crf < 0.99) or (utr is not None and utr < 0.99):
            lines.append(
                f"- **现金回收折价**: release=`{crf if crf is not None else '—'}` | upstream=`{utr if utr is not None else '—'}`"
                + (f" | {cra['note']}" if cra.get("note") else "")
            )
    lines.append(f"- **一句话总结**: {meta.get('summary', '')}")
    if meta.get("key_logic"):
        lines.append("- **核心逻辑**: " + "；".join(str(x) for x in meta["key_logic"]))
    if dp.get("thesis_breakers"):
        lines.append("- **改判红线**: " + " | ".join(str(x) for x in dp["thesis_breakers"]))
    if exec_notes:
        details = [
            f"{label}=`{exec_notes[key]}`"
            for label, key in (
                ("流动性", "liquidity_tier"),
                ("南向风险", "southbound_inclusion_risk"),
            )
            if exec_notes.get(key)
        ]
        if exec_notes.get("unlock_or_overhang_note"):
            details.append(exec_notes["unlock_or_overhang_note"])
        if details:
            lines.append("- **交易摩擦**: " + " | ".join(details))
    if preflight_report:
        lines.append(
            f"- **Preflight**: ok=`{preflight_report.get('ok')}` | errors={len(preflight_report.get('errors') or [])} | warnings={len(preflight_report.get('warnings') or [])}"
        )
    return "\n".join(lines).rstrip() + "\n"
