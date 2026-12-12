"""Pure stdlib financial valuation primitives with strict conservation invariants."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping, Sequence

SCENARIO_NAMES = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
DISCOUNT_RATE_SCHEDULE_AS_OF = "2026-12-12"
CURRENCY_RF_ANCHORS: dict[str, float] = {
    "CNY": 0.025,
    "HKD": 0.040,
    "USD": 0.042,
}
_ERP_BANDS: dict[tuple[str, str], tuple[float, float]] = {
    ("A", "low"): (0.045, 0.055),
    ("A", "medium"): (0.055, 0.065),
    ("A", "high"): (0.065, 0.080),
    ("B", "low"): (0.055, 0.065),
    ("B", "medium"): (0.065, 0.075),
    ("B", "high"): (0.075, 0.090),
    ("C", "low"): (0.065, 0.075),
    ("C", "medium"): (0.075, 0.085),
    ("C", "high"): (0.085, 0.100),
}
_LEVERAGED_FINANCIAL_TOPICS = frozenset({"banking", "insurance"})


def reference_discount_rate_band(
    currency: str,
    business_quality: str,
    downside_risk: str,
    industry_topic: str | None = None,
) -> dict[str, Any]:
    """Return a dated medium-term cost-of-equity reference band by currency and quality/risk tier."""
    curr = str(currency or "CNY").upper()
    provisional = curr not in {"CNY", "HKD"}
    rf = CURRENCY_RF_ANCHORS.get(curr, 0.040)
    q = str(business_quality or "B").upper()
    dr = str(downside_risk or "medium").lower()
    if (q, dr) not in _ERP_BANDS:
        raise ValueError(f"unsupported quality/downside tier for discount rate band: {(q, dr)!r}")
    erp_lo, erp_hi = _ERP_BANDS[(q, dr)]
    leverage_adjusted = str(industry_topic or "").strip() in _LEVERAGED_FINANCIAL_TOPICS
    if leverage_adjusted:
        erp_lo = max(erp_lo, 0.060)
        erp_hi = max(erp_hi, 0.075)
    low = round(rf + erp_lo, 4)
    high = round(rf + erp_hi, 4)
    return {
        "currency": curr,
        "rf_anchor": rf,
        "erp_low": erp_lo,
        "erp_high": erp_hi,
        "low": low,
        "high": high,
        "mid": round((low + high) / 2.0, 4),
        "leverage_adjusted": leverage_adjusted,
        "provisional": provisional,
        "as_of": DISCOUNT_RATE_SCHEDULE_AS_OF,
    }


def audit_discount_rate(
    actual_low: float,
    actual_high: float,
    *,
    currency: str,
    business_quality: str | None = None,
    downside_risk: str | None = None,
    industry_topic: str | None = None,
    rate_basis: str = "cost_of_equity",
    discount_rate_note: str | None = None,
    tolerance_bps: float = 150.0,
) -> dict[str, Any]:
    """Compare model discount rates against the dated reference band without silently altering numbers."""
    raw_low = float(actual_low)
    raw_high = float(actual_high)
    if not (math.isfinite(raw_low) and math.isfinite(raw_high)):
        raise ValueError(f"discount rates must be finite, got {(actual_low, actual_high)!r}")
    lo_raw = min(raw_low, raw_high)
    hi_raw = max(raw_low, raw_high)
    lo = round(lo_raw, 4)
    hi = round(hi_raw, 4)
    curr = str(currency or "CNY").upper()
    note = (
        str(discount_rate_note).strip()
        if isinstance(discount_rate_note, str) and discount_rate_note.strip()
        else None
    )
    if not business_quality or not downside_risk:
        return {
            "currency": curr,
            "actual_low": lo,
            "actual_high": hi,
            "rate_basis": rate_basis,
            "reference_band": None,
            "deviation_bps": None,
            "tolerance_bps": float(tolerance_bps),
            "status": "unclassified",
            "note": note,
        }
    band = reference_discount_rate_band(
        curr, business_quality, downside_risk, industry_topic=industry_topic
    )
    dist_lo = max(0.0, band["low"] - lo_raw, lo_raw - band["high"])
    dist_hi = max(0.0, band["low"] - hi_raw, hi_raw - band["high"])
    deviation_bps = round(max(dist_lo, dist_hi) * 10000.0, 2)
    if deviation_bps <= float(tolerance_bps) + 1e-9:
        status = "within_band"
    elif note:
        status = "explained_deviation"
    else:
        status = "outside_band"
    return {
        "currency": curr,
        "actual_low": lo,
        "actual_high": hi,
        "rate_basis": rate_basis,
        "reference_band": band,
        "deviation_bps": deviation_bps,
        "tolerance_bps": float(tolerance_bps),
        "status": status,
        "note": note,
    }


def cents(value: float | int) -> float:
    """Round a monetary number to 2 decimal places using standard half-up rounding."""
    return float(Decimal(str(float(value))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def present_value(
    distributions: Sequence[float],
    terminal_value: float,
    discount_rate: float,
) -> float:
    """Discount annual end-of-period distributions and terminal value back to t=0."""
    if discount_rate <= -1.0:
        raise ValueError(f"discount_rate must exceed -1.0, got {discount_rate}")
    pv_dists = sum(
        float(cash) / ((1.0 + discount_rate) ** year)
        for year, cash in enumerate(distributions, start=1)
    )
    horizon = len(distributions)
    pv_term = (
        float(terminal_value) / ((1.0 + discount_rate) ** horizon)
        if horizon > 0
        else float(terminal_value)
    )
    return pv_dists + pv_term


def gordon_terminal_value(
    nopat_next: float,
    growth: float,
    roic: float,
    discount_rate: float,
    after_tax_interest: float = 0.0,
) -> float:
    """Compute steady-state terminal equity value with explicit reinvestment deduction."""
    if discount_rate <= growth:
        raise ValueError(f"discount_rate ({discount_rate}) must exceed growth ({growth})")
    if growth < 0:
        raise ValueError(f"steady-state growth cannot be negative: {growth}")
    if growth > 0 and roic <= growth:
        raise ValueError(f"terminal roic ({roic}) must exceed growth ({growth})")
    reinvestment = (float(nopat_next) * growth / roic) if growth > 0 else 0.0
    steady_cash = float(nopat_next) - reinvestment - float(after_tax_interest)
    return steady_cash / (discount_rate - growth)


def two_stage_terminal_value(
    base_nopat: float,
    transition_growths: Sequence[float],
    transition_roics: Sequence[float],
    terminal_growth: float,
    terminal_roic: float,
    discount_rate: float,
    after_tax_interest: float = 0.0,
) -> dict[str, Any]:
    """Compute year-N terminal value via explicit transition years (e.g. Y6-Y10) + Gordon tail."""
    if len(transition_growths) != len(transition_roics):
        raise ValueError("transition_growths and transition_roics must have identical length")
    nopat = float(base_nopat)
    transition_cfs: list[float] = []
    for g, roic in zip(transition_growths, transition_roics, strict=True):
        if g != 0 and roic <= 0:
            raise ValueError(f"transition_roic must be positive when growth != 0, got {roic}")
        prev_nopat = nopat
        nopat = prev_nopat * (1.0 + float(g))
        delta_nopat = nopat - prev_nopat
        reinvest = (delta_nopat / float(roic)) if delta_nopat > 0 else 0.0
        transition_cfs.append(nopat - reinvest - float(after_tax_interest))
    tail_nopat = nopat * (1.0 + float(terminal_growth))
    tail_value = gordon_terminal_value(
        tail_nopat,
        float(terminal_growth),
        float(terminal_roic),
        float(discount_rate),
        after_tax_interest=float(after_tax_interest),
    )
    tv_at_horizon = present_value(transition_cfs, tail_value, float(discount_rate))
    return {
        "terminal_value_at_horizon": tv_at_horizon,
        "transition_cash_flows": transition_cfs,
        "tail_value_at_end": tail_value,
        "final_nopat": nopat,
    }


def diluted_shares(
    issued: float,
    treasury: float = 0.0,
    vested_unregistered: float = 0.0,
    option_net_shares: float = 0.0,
    convertible_shares: float = 0.0,
) -> float:
    """Compute common-equity fully diluted share count."""
    total = (
        float(issued)
        - float(treasury)
        + float(vested_unregistered)
        + float(option_net_shares)
        + float(convertible_shares)
    )
    if total <= 0:
        raise ValueError(f"diluted_shares must be positive, got {total}")
    return total


def assert_scenario_monotonicity(scenarios: Mapping[str, Any]) -> None:
    """Validate non-negative monotonic ordering across the 5 scenario anchors."""
    missing = [name for name in SCENARIO_NAMES if name not in scenarios]
    if missing:
        raise ValueError(f"scenarios missing keys: {missing}")
    values = [float(scenarios[name]) for name in SCENARIO_NAMES]
    if any(v < 0 for v in values):
        raise ValueError(f"scenario values must be non-negative: {values}")
    for prev_name, next_name, prev_val, next_val in zip(
        SCENARIO_NAMES, SCENARIO_NAMES[1:], values, values[1:], strict=False
    ):
        if prev_val > next_val + 1e-9:
            raise ValueError(
                f"scenario monotonicity violated: {prev_name} ({prev_val}) > {next_name} ({next_val})"
            )


def build_standard_output(
    *,
    symbol: str,
    report_period: str,
    information_cutoff: str,
    currency: str,
    value_range: Mapping[str, Any] | None,
    valuation_note: str,
    return_model: Mapping[str, Any] | None,
    return_model_note: str,
    scenarios: Mapping[str, Any] | None = None,
    capital_return_profile: Mapping[str, Any] | None = None,
    kernel_id: str | None = None,
    kernel_version: str | None = None,
    diagnostics: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build standard model output JSON compatible with verify-models.py and ResearchFlow."""
    payload: dict[str, Any] = {
        "schema": "trading_os_research_result_v1",
        "symbol": symbol,
        "report_period": report_period,
        "information_cutoff": information_cutoff,
        "value_range": (
            {
                "low": float(value_range["low"]),
                "high": float(value_range["high"]),
                "currency": value_range.get("currency", currency),
            }
            if value_range is not None
            else None
        ),
        "valuation_note": valuation_note,
        "return_model": dict(return_model) if return_model is not None else None,
        "return_model_note": return_model_note,
    }
    if scenarios is not None:
        assert_scenario_monotonicity(scenarios)
        if payload["value_range"] is not None:
            if (
                abs(float(scenarios["base_low"]) - payload["value_range"]["low"]) > 0.015
                or abs(float(scenarios["base_high"]) - payload["value_range"]["high"]) > 0.015
            ):
                raise ValueError("scenarios base_low/base_high must match value_range")
        payload["scenarios"] = dict(scenarios)
    if capital_return_profile is not None:
        payload["capital_return_profile"] = dict(capital_return_profile)
    if kernel_id or kernel_version:
        from . import kernel_manifest_sha256

        payload["kernel_meta"] = {
            "kernel": kernel_id,
            "version": kernel_version,
            "manifest_sha256": kernel_manifest_sha256(),
        }
    if diagnostics is not None:
        payload["diagnostics"] = dict(diagnostics)
    return payload
