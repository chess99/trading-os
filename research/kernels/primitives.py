"""Pure stdlib financial valuation primitives with strict conservation invariants."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Mapping, Sequence

SCENARIO_NAMES = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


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
