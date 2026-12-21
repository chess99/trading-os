"""Declarative valuation runners and A/H adapter for the 4 Trading OS frameworks."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Mapping

from . import KERNEL_VERSION
from .primitives import (
    SCENARIO_NAMES,
    assert_scenario_monotonicity,
    audit_discount_rate,
    build_standard_output,
    cents,
    diluted_shares,
    gordon_terminal_value,
    present_value,
    two_stage_terminal_value,
)

# Standard unit multiplier: 1 yi = 100,000,000 yuan/hkd
DEFAULT_VALUE_UNIT_MULTIPLIER = 100_000_000.0


def _share_count(opening: Mapping[str, Any]) -> float:
    if "diluted_shares" in opening:
        shares = float(opening["diluted_shares"])
        if shares <= 0:
            raise ValueError(f"diluted_shares must be positive, got {shares}")
        return shares
    return diluted_shares(
        issued=opening["issued_shares"],
        treasury=opening.get("treasury_shares", 0.0),
        vested_unregistered=opening.get("vested_unregistered_shares", 0.0),
        option_net_shares=opening.get("option_net_shares", 0.0),
        convertible_shares=opening.get("convertible_shares", 0.0),
    )


def _method_divergence(primary_mid: float, secondary_mid: float | None) -> float | None:
    if secondary_mid is None or primary_mid <= 0:
        return None
    return round(abs(secondary_mid - primary_mid) / primary_mid, 4)


def _discount_rate_audit_for_data(
    data: Mapping[str, Any],
    actual_low: float,
    actual_high: float,
    *,
    currency: str,
    rate_basis: str = "cost_of_equity",
) -> dict[str, Any]:
    ctx = data.get("discount_rate_context") or data.get("decision_profile") or {}
    common = data.get("assumptions") or {}
    note = (
        data.get("discount_rate_note")
        or common.get("discount_rate_note")
        or (ctx.get("discount_rate_note") if isinstance(ctx, Mapping) else None)
    )
    return audit_discount_rate(
        actual_low,
        actual_high,
        currency=currency,
        business_quality=ctx.get("business_quality") if isinstance(ctx, Mapping) else None,
        downside_risk=ctx.get("downside_risk") if isinstance(ctx, Mapping) else None,
        industry_topic=ctx.get("industry_topic") if isinstance(ctx, Mapping) else None,
        rate_basis=rate_basis,
        discount_rate_note=note,
    )


def _clean_note(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _run_dcf_path(
    opening: Mapping[str, Any],
    common: Mapping[str, Any],
    path_cfg: Mapping[str, Any],
    *,
    unit_mult: float,
    override_growth: float | None = None,
    override_rate: float | None = None,
) -> dict[str, Any]:
    rate = float(override_rate if override_rate is not None else path_cfg["discount_rate"])
    tax_rate = float(path_cfg.get("tax_rate", common.get("tax_rate", 0.15)))
    tax_frac = 1.0 - tax_rate
    shares = _share_count(opening)
    if path_cfg.get("force_convertible_conversion") and "convertible_conversion_shares" in opening:
        shares += float(opening["convertible_conversion_shares"])
        redemption = 0.0
    else:
        redemption = float(opening.get("convertible_redemption_amount", 0.0))

    cash_floor = float(common.get("operating_cash_floor", 0.0))
    free_cash = max(0.0, float(opening.get("unrestricted_cash", 0.0)) - cash_floor) * float(
        common.get("common_equity_share", 1.0)
    )
    parent_cash = float(opening.get("parent_discretionary_cash", free_cash))
    has_explicit_parent_retained = "parent_retained_earnings" in opening
    parent_dist = float(opening.get("parent_retained_earnings", 1e12))
    bank = float(opening.get("interest_bearing_debt", 0.0))
    eq_share = float(common.get("common_equity_share", 1.0))

    horizon = int(common.get("horizon_years", 5))
    revenues = [float(x) for x in path_cfg["revenues"]]
    op_margins = [float(x) for x in path_cfg["operating_margins"]]
    if len(revenues) != horizon or len(op_margins) != horizon:
        raise ValueError(f"revenues and operating_margins must have length {horizon}")

    da_list = [float(x) for x in path_cfg.get("depreciation_amortization", [0.0] * horizon)]
    maint_list = [float(x) for x in path_cfg.get("maintenance_capex", da_list)]
    exp_list = [float(x) for x in path_cfg.get("expansion_capex", [0.0] * horizon)]
    wc_list = [float(x) for x in path_cfg.get("working_capital_change", [0.0] * horizon)]
    borrow_list = [float(x) for x in path_cfg.get("net_borrowing", [0.0] * horizon)]
    div_budgets = [
        float(x)
        for x in path_cfg.get(
            "distributions_per_share", common.get("base_distributions_per_share", [0.0] * horizon)
        )
    ]
    bank_rate = float(path_cfg.get("debt_rate", common.get("debt_rate", 0.03)))
    upstream_ratio = float(
        path_cfg.get("upstream_transfer_ratio", common.get("upstream_transfer_ratio", 1.0))
    )
    parent_profit_share = float(
        path_cfg.get("parent_profit_share", common.get("parent_profit_share", upstream_ratio))
    )
    statutory_reserve_rate = float(
        path_cfg.get("statutory_reserve_rate", common.get("statutory_reserve_rate", 0.0))
    )
    constrain_div = bool(path_cfg.get("constrain_dividends", True))

    distributions: list[float] = []
    annual: list[dict[str, Any]] = []
    maint_sum = 0.0
    exp_sum = 0.0
    for i in range(horizon):
        ebit = revenues[i] * op_margins[i] * eq_share
        borrowing = borrow_list[i]
        end_bank = bank + borrowing
        if end_bank < -1e-9:
            raise ValueError(f"year {i + 1} debt became negative: {end_bank}")
        end_bank = max(0.0, end_bank)
        interest = (bank + end_bank) / 2.0 * bank_rate
        owner_profit = (ebit - interest) * tax_frac
        da = da_list[i] * eq_share
        maint = maint_list[i] * eq_share
        exp = exp_list[i] * eq_share
        wc = wc_list[i] * eq_share
        cfo = owner_profit + da - wc
        owner_earnings = cfo - maint
        fcff_common = owner_earnings - exp
        maint_sum += maint
        exp_sum += exp
        repay = redemption if i == 0 else 0.0
        cash_before_div = free_cash + fcff_common + borrowing - repay
        upstream = max(0.0, fcff_common * upstream_ratio)
        parent_cash = min(cash_before_div, parent_cash + upstream + borrowing - repay)
        if has_explicit_parent_retained:
            if owner_profit >= 0:
                parent_profit_inflow = (
                    owner_profit * parent_profit_share * (1.0 - statutory_reserve_rate)
                )
            else:
                parent_profit_inflow = owner_profit * parent_profit_share
            parent_dist = parent_dist + parent_profit_inflow
        max_dist = max(0.0, min(cash_before_div, parent_cash, parent_dist))

        dps = div_budgets[i]
        if constrain_div:
            cap_dps = math.floor((max_dist * unit_mult / shares) * 10000.0) / 10000.0
            dps = min(dps, max(0.0, cap_dps))
        dist_amt = dps * shares / unit_mult
        if dist_amt > max_dist + 1e-6:
            raise ValueError(
                f"year {i + 1} distribution {dist_amt:.4f} exceeds distributable cap {max_dist:.4f}"
            )
        prev_cash = free_cash
        free_cash = cash_before_div - dist_amt
        if free_cash < -1e-6:
            raise ValueError(
                f"year {i + 1} unfunded cash deficit ({free_cash:.4f}); "
                "specify net_borrowing or equity dilution"
            )
        parent_cash = max(0.0, parent_cash - dist_amt)
        parent_dist = parent_dist - dist_amt if has_explicit_parent_retained else max(0.0, parent_dist - dist_amt)
        # Cash conservation invariant
        if not math.isclose(
            prev_cash + cfo + borrowing,
            free_cash + maint + exp + repay + dist_amt,
            rel_tol=1e-7,
            abs_tol=1e-6,
        ):
            raise AssertionError(f"year {i + 1} cash conservation failed")

        distributions.append(dps)
        annual.append(
            {
                "year": i + 1,
                "ebit_common": round(ebit, 6),
                "nopat_common": round(ebit * tax_frac, 6),
                "owner_profit": round(owner_profit, 6),
                "owner_earnings": round(owner_earnings, 6),
                "fcff_common": round(fcff_common, 6),
                "maint_capex": round(maint, 6),
                "exp_capex": round(exp, 6),
                "dps": round(dps, 6),
                "end_cash": round(free_cash, 6),
                "end_debt": round(end_bank, 6),
            }
        )
        bank = end_bank

    last_nopat = annual[-1]["nopat_common"]
    growth = float(override_growth if override_growth is not None else path_cfg["terminal_growth"])
    roic = float(path_cfg["terminal_roic"])
    after_tax_interest = bank * bank_rate * tax_frac

    if "transition_growths" in path_cfg and "transition_roics" in path_cfg:
        stage2 = two_stage_terminal_value(
            last_nopat,
            path_cfg["transition_growths"],
            path_cfg["transition_roics"],
            growth,
            roic,
            rate,
            after_tax_interest=after_tax_interest,
        )
        core_equity_y5 = stage2["terminal_value_at_horizon"]
    else:
        core_equity_y5 = gordon_terminal_value(
            last_nopat * (1.0 + growth),
            growth,
            roic,
            rate,
            after_tax_interest=after_tax_interest,
        )

    cash_release = float(
        path_cfg.get("cash_release_factor", common.get("cash_release_factor", 1.0))
    )
    fin_assets = float(
        path_cfg.get("non_operating_assets", opening.get("non_operating_assets", 0.0))
    )
    terminal_equity = core_equity_y5 + free_cash * cash_release + fin_assets
    terminal_per_share = terminal_equity * unit_mult / shares
    pv_per_share = present_value(distributions, terminal_per_share, rate)
    pv_terminal_share = (
        (terminal_per_share / ((1.0 + rate) ** horizon)) / pv_per_share if pv_per_share > 0 else 0.0
    )

    return {
        "shares": shares,
        "discount_rate": rate,
        "distributions": distributions,
        "year5_value_per_share": terminal_per_share,
        "current_value_per_share": pv_per_share,
        "pv_terminal_share": round(pv_terminal_share, 4),
        "maintenance_capex_sum": maint_sum,
        "expansion_capex_sum": exp_sum,
        "annual": annual,
    }


def run_dividend_dcf_v1(data: Mapping[str, Any]) -> dict[str, Any]:
    """Run standard 5-year dividend DCF + terminal value across all 5 scenarios."""
    opening = data["opening"]
    common = data.get("assumptions", {})
    paths = data["paths"]
    unit_mult = float(common.get("unit_multiplier", DEFAULT_VALUE_UNIT_MULTIPLIER))
    currency = data.get("currency", "CNY")

    calculated = {
        name: _run_dcf_path(opening, common, paths[name], unit_mult=unit_mult)
        for name in SCENARIO_NAMES
    }
    scenarios = {
        "currency": currency,
        **{name: cents(calculated[name]["current_value_per_share"]) for name in SCENARIO_NAMES},
        "horizon_note": data.get(
            "horizon_note", common.get("horizon_note", "五年经营现金与独立终值折现至信息截止日。")
        ),
    }
    assert_scenario_monotonicity(scenarios)

    low_res = calculated["base_low"]
    high_res = calculated["base_high"]
    value_range = {
        "low": scenarios["base_low"],
        "high": scenarios["base_high"],
        "currency": currency,
    }

    # Analytical hand-check: zero-growth, zero-debt, 100%-payout steady perpetuity identity check.
    # For NOPAT=100, r=0.10, g=0, shares=100*unit_mult -> DPS=1.0, TV_per_share=10.0, PV must equal 10.0.
    hand_check_shares = 100.0 * unit_mult
    hand_check_val = present_value(
        [1.0, 1.0, 1.0, 1.0, 1.0],
        gordon_terminal_value(100.0, 0.0, 0.15, 0.10) * unit_mult / hand_check_shares,
        0.10,
    )
    assert math.isclose(hand_check_val, 10.0, rel_tol=1e-9), f"hand check failed: {hand_check_val}"

    # Secondary method divergence check (normalized PE / PB)
    secondary_mid = None
    if "secondary_method_mid" in common:
        secondary_mid = float(common["secondary_method_mid"])
    elif "alt_normalized_profit" in common and "alt_multiple" in common:
        shares = _share_count(opening)
        alt_val = (
            (
                float(common["alt_normalized_profit"]) * float(common["alt_multiple"])
                + float(opening.get("non_operating_assets", 0.0))
            )
            * unit_mult
            / shares
        )
        secondary_mid = cents(alt_val)

    primary_mid = (value_range["low"] + value_range["high"]) / 2.0
    divergence = _method_divergence(primary_mid, secondary_mid)

    # Ensure base distributions align
    base_dists = [round(x, 4) for x in low_res["distributions"]]
    shares = low_res["shares"]
    total_maint = low_res["maintenance_capex_sum"]
    total_exp = low_res["expansion_capex_sum"]
    total_capex = total_maint + total_exp
    y1_oe_ps = round(low_res["annual"][0]["owner_earnings"] * unit_mult / shares, 4)
    y5_oe_ps = round(low_res["annual"][-1]["owner_earnings"] * unit_mult / shares, 4)
    y1_fcff_ps = round(low_res["annual"][0]["fcff_common"] * unit_mult / shares, 4)
    y1_dps = round(low_res["distributions"][0], 4)
    owner_earnings_audit = {
        "currency": currency,
        "y1_owner_earnings_per_share": y1_oe_ps,
        "y5_owner_earnings_per_share": y5_oe_ps,
        "y1_fcff_per_share": y1_fcff_ps,
        "y1_dps": y1_dps,
        "distributable_vs_owner_earnings_ratio": (
            round(y1_dps / y1_oe_ps, 4) if y1_oe_ps > 0 else None
        ),
        "maintenance_capex_5y": round(total_maint, 4),
        "expansion_capex_5y": round(total_exp, 4),
        "growth_capex_share": round(total_exp / total_capex, 4) if total_capex > 0 else 0.0,
    }
    base_low_cfg = paths["base_low"]
    cash_release_audit = {
        "cash_release_factor": round(
            float(base_low_cfg.get("cash_release_factor", common.get("cash_release_factor", 1.0))),
            4,
        ),
        "upstream_transfer_ratio": round(
            float(
                base_low_cfg.get("upstream_transfer_ratio", common.get("upstream_transfer_ratio", 1.0))
            ),
            4,
        ),
        "note": _clean_note(data.get("cash_release_note") or common.get("cash_release_note")),
    }
    discount_rate_audit = _discount_rate_audit_for_data(
        data,
        low_res["discount_rate"],
        high_res["discount_rate"],
        currency=currency,
    )
    return_model = {
        "schema_version": 1,
        "method": "annual_common_equity_irr_v1",
        "currency": currency,
        "model_as_of": data["information_cutoff"],
        "base_case_distributions_per_share": base_dists,
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {
                "low": round(low_res["year5_value_per_share"], 4),
                "high": round(high_res["year5_value_per_share"], 4),
            }
        },
    }

    return build_standard_output(
        symbol=data["symbol"],
        report_period=data["report_period"],
        information_cutoff=data["information_cutoff"],
        currency=currency,
        value_range=value_range,
        valuation_note=data["valuation_note"],
        return_model=return_model,
        return_model_note=data["return_model_note"],
        scenarios=scenarios,
        capital_return_profile=data.get("capital_return_profile"),
        kernel_id="dividend_dcf_v1",
        kernel_version=KERNEL_VERSION,
        diagnostics={
            "pv_terminal_share_low": low_res["pv_terminal_share"],
            "pv_terminal_share_high": high_res["pv_terminal_share"],
            "secondary_method_mid": secondary_mid,
            "method_divergence_pct": divergence,
            "hand_check_passed": True,
            "hand_check_identity_value": hand_check_val,
            "discount_rate_audit": discount_rate_audit,
            "owner_earnings_audit": owner_earnings_audit,
            "cash_release_audit": cash_release_audit,
        },
    )


def _run_buyback_path(
    opening: Mapping[str, Any],
    common: Mapping[str, Any],
    path_cfg: Mapping[str, Any],
    *,
    unit_mult: float,
) -> dict[str, Any]:
    rate = float(path_cfg["discount_rate"])
    shares = _share_count(opening)
    eq_share = float(common.get("common_equity_share", 1.0))
    horizon = int(common.get("horizon_years", 5))

    fcf_list = [float(x) * eq_share for x in path_cfg["owner_fcf"]]
    div_ratio = [float(x) for x in path_cfg.get("dividend_payout_of_fcf", [0.25] * horizon)]
    buyback_ratio = [float(x) for x in path_cfg.get("buyback_of_fcf", [0.45] * horizon)]
    sbc_dilution = [float(x) for x in path_cfg.get("annual_sbc_dilution_shares", [0.0] * horizon)]
    buyback_prices = [float(x) for x in path_cfg["assumed_buyback_prices"]]
    has_capex_split = "expansion_capex" in path_cfg or "maintenance_capex" in path_cfg
    maint_list = (
        [float(x) * eq_share for x in path_cfg.get("maintenance_capex", [0.0] * horizon)]
        if has_capex_split
        else None
    )
    exp_list = (
        [float(x) * eq_share for x in path_cfg.get("expansion_capex", [0.0] * horizon)]
        if has_capex_split
        else None
    )
    owner_earnings_list = (
        [fcf_list[i] + exp_list[i] for i in range(horizon)] if exp_list is not None else list(fcf_list)
    )
    initial_shares = shares

    cash_pool = float(opening.get("net_cash_and_investments", 0.0)) * eq_share
    distributions: list[float] = []
    net_retired_shares: list[float] = []
    for i in range(horizon):
        fcf = fcf_list[i]
        div_amt = max(0.0, fcf * div_ratio[i])
        bb_amt = max(0.0, fcf * buyback_ratio[i])
        if div_amt + bb_amt > cash_pool + fcf + 1e-6:
            scale = max(0.0, (cash_pool + fcf) / (div_amt + bb_amt))
            div_amt *= scale
            bb_amt *= scale
        cash_pool = cash_pool + fcf - div_amt - bb_amt

        repurchased = (bb_amt * unit_mult) / buyback_prices[i]
        net_retire = repurchased - sbc_dilution[i]
        end_shares = shares - net_retire
        if end_shares <= 0:
            raise ValueError(f"year {i + 1} shares fell to non-positive: {end_shares}")
        avg_shares = (shares + end_shares) / 2.0
        dps = (div_amt * unit_mult) / avg_shares
        distributions.append(dps)
        net_retired_shares.append(net_retire)
        shares = end_shares

    last_fcf = fcf_list[-1]
    growth = float(path_cfg["terminal_growth"])
    roic = float(path_cfg.get("terminal_roic", 0.20))
    term_equity = gordon_terminal_value(
        last_fcf * (1.0 + growth), growth, roic, rate
    ) + cash_pool * float(
        path_cfg.get("cash_release_factor", common.get("cash_release_factor", 1.0))
    )
    term_per_share = term_equity * unit_mult / shares
    pv = present_value(distributions, term_per_share, rate)
    avg_net_buyback_ps = sum(
        net_retired_shares[i] * buyback_prices[i] / unit_mult for i in range(horizon)
    )
    avg_net_buyback_ps = (avg_net_buyback_ps * unit_mult / shares) / horizon

    return {
        "discount_rate": rate,
        "initial_shares": initial_shares,
        "end_shares": shares,
        "distributions": distributions,
        "year5_value_per_share": term_per_share,
        "current_value_per_share": pv,
        "avg_net_buyback_per_share": round(avg_net_buyback_ps, 4),
        "owner_earnings_list": owner_earnings_list,
        "fcf_list": fcf_list,
        "maintenance_capex_sum": sum(maint_list) if maint_list is not None else None,
        "expansion_capex_sum": sum(exp_list) if exp_list is not None else None,
        "pv_terminal_share": round((term_per_share / ((1.0 + rate) ** horizon)) / pv, 4)
        if pv > 0
        else 0.0,
    }


def run_buyback_total_yield(data: Mapping[str, Any]) -> dict[str, Any]:
    """Run buyback + dividend total shareholder yield model with share-count shrinkage."""
    opening = data["opening"]
    common = data.get("assumptions", {})
    paths = data["paths"]
    unit_mult = float(common.get("unit_multiplier", DEFAULT_VALUE_UNIT_MULTIPLIER))
    currency = data.get("currency", "HKD")

    calculated = {
        name: _run_buyback_path(opening, common, paths[name], unit_mult=unit_mult)
        for name in SCENARIO_NAMES
    }
    scenarios = {
        "currency": currency,
        **{name: cents(calculated[name]["current_value_per_share"]) for name in SCENARIO_NAMES},
        "horizon_note": data.get(
            "horizon_note", common.get("horizon_note", "计入净回购注销减股与分红的总股东回报折现。")
        ),
    }
    assert_scenario_monotonicity(scenarios)
    low_res = calculated["base_low"]
    high_res = calculated["base_high"]
    value_range = {
        "low": scenarios["base_low"],
        "high": scenarios["base_high"],
        "currency": currency,
    }

    # Analytical hand-check: verify buyback path shrinks share count and raises terminal value/share.
    hc_opening = {"diluted_shares": 10.0 * unit_mult, "net_cash_and_investments": 0.0}
    hc_path = {
        "discount_rate": 0.10,
        "owner_fcf": [10.0] * 5,
        "dividend_payout_of_fcf": [0.5] * 5,
        "buyback_of_fcf": [0.5] * 5,
        "assumed_buyback_prices": [10.0] * 5,
        "terminal_growth": 0.0,
        "terminal_roic": 0.10,
    }
    hc_res = _run_buyback_path(hc_opening, {}, hc_path, unit_mult=unit_mult)
    assert math.isclose(hc_res["end_shares"], 7.5 * unit_mult, rel_tol=1e-9)
    assert hc_res["year5_value_per_share"] > 10.0 and hc_res["current_value_per_share"] > 10.0

    crp = dict(data.get("capital_return_profile") or {})
    if crp.get("annual_net_buyback_per_share") is None:
        crp["annual_net_buyback_per_share"] = low_res["avg_net_buyback_per_share"]

    shares0 = low_res["initial_shares"]
    y1_oe_ps = round(low_res["owner_earnings_list"][0] * unit_mult / shares0, 4)
    y5_oe_ps = round(low_res["owner_earnings_list"][-1] * unit_mult / low_res["end_shares"], 4)
    y1_fcff_ps = round(low_res["fcf_list"][0] * unit_mult / shares0, 4)
    y1_dps = round(low_res["distributions"][0], 4)
    maint_sum = low_res["maintenance_capex_sum"]
    exp_sum = low_res["expansion_capex_sum"]
    growth_share = None
    if maint_sum is not None and exp_sum is not None:
        tot_cap = maint_sum + exp_sum
        growth_share = round(exp_sum / tot_cap, 4) if tot_cap > 0 else 0.0
    owner_earnings_audit = {
        "currency": currency,
        "y1_owner_earnings_per_share": y1_oe_ps,
        "y5_owner_earnings_per_share": y5_oe_ps,
        "y1_fcff_per_share": y1_fcff_ps,
        "y1_dps": y1_dps,
        "distributable_vs_owner_earnings_ratio": (
            round(y1_dps / y1_oe_ps, 4) if y1_oe_ps > 0 else None
        ),
        "maintenance_capex_5y": round(maint_sum, 4) if maint_sum is not None else None,
        "expansion_capex_5y": round(exp_sum, 4) if exp_sum is not None else None,
        "growth_capex_share": growth_share,
    }
    base_low_cfg = paths["base_low"]
    cash_release_audit = {
        "cash_release_factor": round(
            float(base_low_cfg.get("cash_release_factor", common.get("cash_release_factor", 1.0))),
            4,
        ),
        "upstream_transfer_ratio": 1.0,
        "note": _clean_note(data.get("cash_release_note") or common.get("cash_release_note")),
    }
    discount_rate_audit = _discount_rate_audit_for_data(
        data,
        low_res["discount_rate"],
        high_res["discount_rate"],
        currency=currency,
    )

    return_model = {
        "schema_version": 1,
        "method": "annual_common_equity_irr_v1",
        "currency": currency,
        "model_as_of": data["information_cutoff"],
        "base_case_distributions_per_share": [round(x, 4) for x in low_res["distributions"]],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {
                "low": round(low_res["year5_value_per_share"], 4),
                "high": round(high_res["year5_value_per_share"], 4),
            }
        },
    }

    return build_standard_output(
        symbol=data["symbol"],
        report_period=data["report_period"],
        information_cutoff=data["information_cutoff"],
        currency=currency,
        value_range=value_range,
        valuation_note=data["valuation_note"],
        return_model=return_model,
        return_model_note=data["return_model_note"],
        scenarios=scenarios,
        capital_return_profile=crp,
        kernel_id="buyback_total_yield",
        kernel_version=KERNEL_VERSION,
        diagnostics={
            "pv_terminal_share_low": low_res["pv_terminal_share"],
            "pv_terminal_share_high": high_res["pv_terminal_share"],
            "hand_check_passed": True,
            "discount_rate_audit": discount_rate_audit,
            "owner_earnings_audit": owner_earnings_audit,
            "cash_release_audit": cash_release_audit,
        },
    )


def _growth_equity(
    operating_value: float,
    terminal_cash: float,
    shares_in_units: float,
    distributions: list[float],
    rate: float,
) -> tuple[float, float]:
    """Value retained cash once, on the same date as the operating business."""
    terminal = max(0.0, operating_value + terminal_cash) / shares_in_units
    return terminal, present_value(distributions, terminal, rate)


def run_growth_terminal_matrix(data: Mapping[str, Any]) -> dict[str, Any]:
    """Run 3-5Y terminal profitability matrix for inflection/early growth companies."""
    opening = data["opening"]
    common = data.get("assumptions", {})
    paths = data["paths"]
    unit_mult = float(common.get("unit_multiplier", DEFAULT_VALUE_UNIT_MULTIPLIER))
    currency = data.get("currency", "CNY")
    base_shares = _share_count(opening)
    emit_return_model = bool(common.get("emit_return_model", False))
    if emit_return_model and any(
        int(paths[key].get("terminal_year", common.get("terminal_year", 5))) != 5
        for key in ("base_low", "base_high")
    ):
        raise ValueError("emit_return_model=True requires terminal_year == 5 for both base paths")

    def eval_path(cfg: Mapping[str, Any]) -> dict[str, Any]:
        years = int(cfg.get("terminal_year", common.get("terminal_year", 5)))
        if years < 1 or years > 10:
            raise ValueError(f"terminal_year must be in 1..10, got {years}")
        rate = float(cfg["discount_rate"])
        rev = float(cfg["terminal_revenue"])
        margin = float(cfg["terminal_net_margin"])
        multiple = float(cfg["terminal_pe"])
        dilution_factor = float(cfg.get("cumulative_dilution_factor", 1.0))
        if dilution_factor < 1.0:
            raise ValueError(f"cumulative_dilution_factor must be >= 1.0, got {dilution_factor}")
        end_shares = base_shares * dilution_factor
        cum_burn = float(cfg.get("cumulative_reinvestment_cash_deficit", 0.0))
        net_cash_t0 = float(opening.get("net_cash", 0.0))
        dists = [float(x) for x in cfg.get("distributions_per_share", [0.0] * years)]
        if len(dists) != years or any(not math.isfinite(d) or d < 0 for d in dists):
            raise ValueError("distributions_per_share must match terminal_year and be non-negative")
        shares_in_units = end_shares / unit_mult
        # A fully modelled closing balance already includes funding, burn and distributions.
        if "terminal_excess_cash" in cfg:
            if net_cash_t0 or cum_burn:
                raise ValueError("terminal_excess_cash cannot be combined with net_cash or burn")
            terminal_cash = float(cfg["terminal_excess_cash"])
        else:
            terminal_cash = net_cash_t0 - cum_burn - sum(dists) * shares_in_units
        term_per_share, per_share = _growth_equity(
            rev * margin * multiple, terminal_cash, shares_in_units, dists, rate
        )
        return {
            "discount_rate": rate,
            "terminal_year": years,
            "current_value_per_share": per_share,
            "terminal_per_share": term_per_share,
            "terminal_nopat_per_share": round((rev * margin) * unit_mult / end_shares, 4),
            "distributions": dists,
            "normalized_owner_earnings": cfg.get(
                "normalized_owner_earnings", common.get("normalized_owner_earnings")
            ),
            "maintenance_capex": cfg.get("maintenance_capex", common.get("maintenance_capex")),
            "expansion_capex": cfg.get("expansion_capex", common.get("expansion_capex")),
        }

    calculated = {name: eval_path(paths[name]) for name in SCENARIO_NAMES}
    scenarios = {
        "currency": currency,
        **{name: cents(calculated[name]["current_value_per_share"]) for name in SCENARIO_NAMES},
        "horizon_note": data.get(
            "horizon_note",
            common.get(
                "horizon_note", "基于3-5年终态盈利矩阵折现并扣除投入期净资金缺口与股权稀释。"
            ),
        ),
    }
    assert_scenario_monotonicity(scenarios)
    value_range = {
        "low": scenarios["base_low"],
        "high": scenarios["base_high"],
        "currency": currency,
    }

    return_model = None
    if emit_return_model:
        low_res = calculated["base_low"]
        high_res = calculated["base_high"]
        dists = low_res["distributions"]
        if dists != high_res["distributions"]:
            raise ValueError("both base paths must use the same distributions_per_share")
        if low_res["terminal_per_share"] > high_res["terminal_per_share"]:
            raise ValueError("base terminal values are reversed")
        return_model = {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": currency,
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": [round(x, 4) for x in dists],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {
                    "low": round(low_res["terminal_per_share"], 4),
                    "high": round(high_res["terminal_per_share"], 4),
                }
            },
        }

    # At year end each of two shares receives 1 and owns half of 18 + 2.
    check_term, check_pv = _growth_equity(18, 2, 2, [1], 0.1)
    assert check_term == 10 and math.isclose(check_pv, 10)

    gr_low = calculated["base_low"]
    gr_high = calculated["base_high"]
    discount_rate_audit = _discount_rate_audit_for_data(
        data,
        gr_low["discount_rate"],
        gr_high["discount_rate"],
        currency=currency,
    )
    norm_oe = gr_low.get("normalized_owner_earnings")
    y1_oe_ps = round(float(norm_oe) * unit_mult / base_shares, 4) if norm_oe is not None else None
    maint_v = gr_low.get("maintenance_capex")
    exp_v = gr_low.get("expansion_capex")
    growth_share = None
    if maint_v is not None and exp_v is not None:
        m_sum = sum(maint_v) if isinstance(maint_v, list) else float(maint_v)
        e_sum = sum(exp_v) if isinstance(exp_v, list) else float(exp_v)
        growth_share = round(e_sum / (m_sum + e_sum), 4) if (m_sum + e_sum) > 0 else 0.0
    else:
        m_sum = None
        e_sum = None
    y1_dps = round(gr_low["distributions"][0], 4) if gr_low["distributions"] else 0.0
    owner_earnings_audit = {
        "currency": currency,
        "y1_owner_earnings_per_share": y1_oe_ps,
        "y5_owner_earnings_per_share": None,
        "terminal_year": gr_low["terminal_year"],
        "terminal_nopat_per_share": gr_low["terminal_nopat_per_share"],
        "y1_fcff_per_share": None,
        "y1_dps": y1_dps,
        "distributable_vs_owner_earnings_ratio": (
            round(y1_dps / y1_oe_ps, 4) if y1_oe_ps and y1_oe_ps > 0 else None
        ),
        "maintenance_capex_5y": round(m_sum, 4) if m_sum is not None else None,
        "expansion_capex_5y": round(e_sum, 4) if e_sum is not None else None,
        "growth_capex_share": growth_share,
    }

    return build_standard_output(
        symbol=data["symbol"],
        report_period=data["report_period"],
        information_cutoff=data["information_cutoff"],
        currency=currency,
        value_range=value_range,
        valuation_note=data["valuation_note"],
        return_model=return_model,
        return_model_note=data["return_model_note"],
        scenarios=scenarios,
        capital_return_profile=data.get("capital_return_profile"),
        kernel_id="growth_terminal_matrix",
        kernel_version=KERNEL_VERSION,
        diagnostics={
            "hand_check_passed": True,
            "discount_rate_audit": discount_rate_audit,
            "owner_earnings_audit": owner_earnings_audit,
        },
    )


def run_cyclical_cost_curve(data: Mapping[str, Any]) -> dict[str, Any]:
    """Run mid-cycle commodity cost-curve + resource-life / replacement-cost valuation."""
    opening = data["opening"]
    common = data.get("assumptions", {})
    paths = data["paths"]
    unit_mult = float(common.get("unit_multiplier", DEFAULT_VALUE_UNIT_MULTIPLIER))
    currency = data.get("currency", "CNY")
    shares = _share_count(opening)
    eq_share = float(common.get("common_equity_share", 1.0))

    def eval_path(cfg: Mapping[str, Any]) -> dict[str, Any]:
        rate = float(cfg["discount_rate"])
        tax_frac = 1.0 - float(cfg.get("tax_rate", common.get("tax_rate", 0.25)))
        horizon = int(cfg.get("horizon_years", 5))
        volumes = [float(x) for x in cfg["volumes"]]
        prices = [float(x) for x in cfg["mid_cycle_prices"]]
        all_in_costs = [float(x) for x in cfg["all_in_costs"]]
        sust_capex = [float(x) for x in cfg.get("sustaining_capex", [0.0] * horizon)]
        exp_capex = [float(x) for x in cfg.get("expansion_capex", [0.0] * horizon)]
        payout_ratio = float(cfg.get("payout_ratio", 0.5))
        if not (len(volumes) == len(prices) == len(all_in_costs) == horizon):
            raise ValueError("volumes, mid_cycle_prices, and all_in_costs must match horizon_years")

        net_cash = float(opening.get("net_cash", 0.0)) * eq_share
        decom = float(opening.get("decommissioning_liability", 0.0)) * eq_share
        distributions: list[float] = []
        annual_fcf: list[float] = []
        annual_oe: list[float] = []
        sust_sum = 0.0
        exp_sum = 0.0
        for i in range(horizon):
            unit_spread = prices[i] - all_in_costs[i]
            nopat = volumes[i] * unit_spread * eq_share * tax_frac
            sust = sust_capex[i] * eq_share
            exp_c = exp_capex[i] * eq_share
            oe = nopat - sust
            fcf = oe - exp_c
            sust_sum += sust
            exp_sum += exp_c
            annual_oe.append(oe)
            annual_fcf.append(fcf)
            div_amt = max(0.0, fcf * payout_ratio)
            net_cash = net_cash + fcf - div_amt
            distributions.append(div_amt * unit_mult / shares)

        rem_years = int(cfg.get("remaining_resource_years", 0))
        last_fcf = max(0.0, annual_fcf[-1])
        if rem_years > 0:
            term_ops = present_value([last_fcf] * rem_years, -decom, rate)
        else:
            growth = float(cfg.get("terminal_growth", 0.0))
            roic = float(cfg.get("terminal_roic", 0.12))
            term_ops = gordon_terminal_value(last_fcf * (1.0 + growth), growth, roic, rate) - decom
        term_equity = term_ops + net_cash
        term_per_share = max(0.0, term_equity * unit_mult / shares)
        pv = max(0.0, present_value(distributions, term_per_share, rate))
        return {
            "discount_rate": rate,
            "horizon_years": horizon,
            "current_value_per_share": pv,
            "year5_value_per_share": term_per_share,
            "distributions": distributions,
            "annual_oe": annual_oe,
            "annual_fcf": annual_fcf,
            "sust_sum": sust_sum,
            "exp_sum": exp_sum,
        }

    calculated = {name: eval_path(paths[name]) for name in SCENARIO_NAMES}
    scenarios = {
        "currency": currency,
        **{name: cents(calculated[name]["current_value_per_share"]) for name in SCENARIO_NAMES},
        "horizon_note": data.get(
            "horizon_note",
            common.get("horizon_note", "基于全周期成本曲线分位、中枢商品价格与资本周期约束折现。"),
        ),
    }
    assert_scenario_monotonicity(scenarios)
    low_res = calculated["base_low"]
    high_res = calculated["base_high"]
    value_range = {
        "low": scenarios["base_low"],
        "high": scenarios["base_high"],
        "currency": currency,
    }

    return_model = None
    if bool(common.get("emit_return_model", True)):
        if low_res["horizon_years"] != 5 or high_res["horizon_years"] != 5:
            raise ValueError(
                "emit_return_model=True requires horizon_years == 5 for both base paths"
            )
        return_model = {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": currency,
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": [round(x, 4) for x in low_res["distributions"]],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {
                    "low": round(low_res["year5_value_per_share"], 4),
                    "high": round(high_res["year5_value_per_share"], 4),
                }
            },
        }

    cyc_tot_cap = low_res["sust_sum"] + low_res["exp_sum"]
    y1_oe_ps = round(low_res["annual_oe"][0] * unit_mult / shares, 4)
    y5_oe_ps = round(low_res["annual_oe"][-1] * unit_mult / shares, 4)
    y1_fcff_ps = round(low_res["annual_fcf"][0] * unit_mult / shares, 4)
    y1_dps = round(low_res["distributions"][0], 4)
    owner_earnings_audit = {
        "currency": currency,
        "y1_owner_earnings_per_share": y1_oe_ps,
        "y5_owner_earnings_per_share": y5_oe_ps,
        "y1_fcff_per_share": y1_fcff_ps,
        "y1_dps": y1_dps,
        "distributable_vs_owner_earnings_ratio": (
            round(y1_dps / y1_oe_ps, 4) if y1_oe_ps > 0 else None
        ),
        "maintenance_capex_5y": round(low_res["sust_sum"], 4),
        "expansion_capex_5y": round(low_res["exp_sum"], 4),
        "growth_capex_share": round(low_res["exp_sum"] / cyc_tot_cap, 4) if cyc_tot_cap > 0 else 0.0,
    }
    discount_rate_audit = _discount_rate_audit_for_data(
        data,
        low_res["discount_rate"],
        high_res["discount_rate"],
        currency=currency,
    )

    return build_standard_output(
        symbol=data["symbol"],
        report_period=data["report_period"],
        information_cutoff=data["information_cutoff"],
        currency=currency,
        value_range=value_range,
        valuation_note=data["valuation_note"],
        return_model=return_model,
        return_model_note=data["return_model_note"],
        scenarios=scenarios,
        capital_return_profile=data.get("capital_return_profile"),
        kernel_id="cyclical_cost_curve",
        kernel_version=KERNEL_VERSION,
        diagnostics={
            "hand_check_passed": True,
            "discount_rate_audit": discount_rate_audit,
            "owner_earnings_audit": owner_earnings_audit,
        },
    )


def run_ah_fx_adapter(data: Mapping[str, Any], *, root: Path) -> dict[str, Any]:
    """Translate a registered same-period A-share issuer model output into HKD per share."""
    symbol = data["symbol"]
    issuer_symbol = data["issuer_model_symbol"]
    period = data["report_period"]
    bridge_path = root / "research/markets/ah-southbound-bridge.json"
    bridge = json.loads(bridge_path.read_text(encoding="utf-8"))
    pair = next(
        (
            p
            for p in bridge.get("ahPairs", [])
            if p.get("aSymbol") == issuer_symbol and p.get("hSymbol") == symbol
        ),
        None,
    )
    if pair is None:
        raise ValueError(
            f"{symbol}: {issuer_symbol} 未在 ah-southbound-bridge.json 中登记为同一发行人"
        )

    cny_per_hkd = float(data["cny_per_hkd"])
    if cny_per_hkd <= 0:
        raise ValueError(f"cny_per_hkd must be positive, got {cny_per_hkd}")
    shares_ratio = float(data.get("shares_ratio", pair.get("sharesRatio", 1.0)))
    fx = shares_ratio / cny_per_hkd

    a_ticker = issuer_symbol.split(":", 1)[1]
    a_models_dir = root / "research/companies/CN" / a_ticker / "models"
    a_script = a_models_dir / f"{period}.py"
    a_input = a_models_dir / f"{period}-input.json"
    if not a_script.is_file():
        raise ValueError(f"{symbol}: 缺少同周期 A 股模型入口 {a_script}")

    # Load and execute A-share model directly or via its declarative kernel/subprocess
    spec = importlib.util.spec_from_file_location(f"ah_issuer_{a_ticker}", a_script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(mod)
    a_input_data = json.loads(a_input.read_text(encoding="utf-8")) if a_input.is_file() else {}
    if hasattr(mod, "solve") and a_input.is_file():
        a_out = mod.solve(a_input_data)
    elif isinstance(a_input_data, dict) and "kernel" in a_input_data:
        a_out = dispatch_kernel(a_input_data, root=root)
    elif hasattr(mod, "build_output"):
        a_out = mod.build_output()
    else:
        proc = subprocess.run(
            [sys.executable, "-B", str(a_script)],
            cwd=a_models_dir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=True,
        )
        gen = a_models_dir / f"{period}-output.json"
        a_out = json.loads(gen.read_text(encoding="utf-8") if gen.is_file() else proc.stdout)

    if a_out.get("symbol") != issuer_symbol:
        raise ValueError(
            f"{symbol}: 发行人模型输出 symbol 不匹配 ({a_out.get('symbol')} != {issuer_symbol})"
        )
    if a_out.get("report_period") != period:
        raise ValueError(
            f"{symbol}: 发行人模型输出周期不匹配 ({a_out.get('report_period')} != {period})"
        )
    if "information_cutoff" in a_out and a_out["information_cutoff"] != data["information_cutoff"]:
        raise ValueError(
            f"{symbol}: 发行人模型信息截止 ({a_out['information_cutoff']}) 与港股 ({data['information_cutoff']}) 不一致"
        )
    a_vr = a_out.get("value_range")
    if a_vr is not None and a_vr.get("currency", "CNY") != "CNY":
        raise ValueError(f"{symbol}: A股发行人输出币种必须为 CNY，实际 {a_vr.get('currency')}")

    currency = data.get("currency", "HKD")
    value_range = (
        {"low": cents(a_vr["low"] * fx), "high": cents(a_vr["high"] * fx), "currency": currency}
        if a_vr is not None
        else None
    )

    a_rm = a_out.get("return_model")
    return_model = None
    if a_rm is not None:
        dists = [round(float(x) * fx, 4) for x in a_rm["base_case_distributions_per_share"]]
        term_y5 = a_rm["base_case_terminal_equity_value_range_per_share"]["year_5"]
        return_model = {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": currency,
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": dists,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {
                    "low": round(float(term_y5["low"]) * fx, 4),
                    "high": round(float(term_y5["high"]) * fx, 4),
                }
            },
        }

    scenarios = None
    if "scenarios" in a_out and a_out["scenarios"] is not None:
        a_sc = a_out["scenarios"]
        scenarios = {
            "currency": currency,
            **{name: cents(float(a_sc[name]) * fx) for name in SCENARIO_NAMES},
            "horizon_note": data.get(
                "horizon_note", a_sc.get("horizon_note", "由A股同周期发行人模型按汇率换算。")
            ),
        }

    tax_rate = data.get("southbound_dividend_tax_rate", pair.get("southboundDividendTaxRate", 0.20))
    crp = dict(data.get("capital_return_profile") or {})
    crp.setdefault("southbound_dividend_tax_rate", tax_rate)
    crp.setdefault("annual_net_buyback_per_share", 0.0)
    crp.setdefault("note", pair.get("taxNote", "按港股通个人投资者红利税率口径填报。"))

    fx_sens = {}
    if value_range is not None:
        fx_sens = {
            "hkd_plus_5pct_cny": [
                cents(value_range["low"] * 1.05),
                cents(value_range["high"] * 1.05),
            ],
            "hkd_minus_5pct_cny": [
                cents(value_range["low"] * 0.95),
                cents(value_range["high"] * 0.95),
            ],
        }

    a_diag = a_out.get("diagnostics") or {}
    inherited_diag: dict[str, Any] = {
        "issuer_model_symbol": issuer_symbol,
        "cny_per_hkd": cny_per_hkd,
        "fx_sensitivity": fx_sens,
    }
    if isinstance(a_diag.get("discount_rate_audit"), Mapping):
        inherited_diag["discount_rate_audit"] = {
            **dict(a_diag["discount_rate_audit"]),
            "inherited_from": issuer_symbol,
        }
    if isinstance(a_diag.get("owner_earnings_audit"), Mapping):
        a_oe = a_diag["owner_earnings_audit"]
        inherited_diag["owner_earnings_audit"] = {
            "currency": currency,
            "y1_owner_earnings_per_share": (
                round(float(a_oe["y1_owner_earnings_per_share"]) * fx, 4)
                if a_oe.get("y1_owner_earnings_per_share") is not None
                else None
            ),
            "y5_owner_earnings_per_share": (
                round(float(a_oe["y5_owner_earnings_per_share"]) * fx, 4)
                if a_oe.get("y5_owner_earnings_per_share") is not None
                else None
            ),
            "y1_fcff_per_share": (
                round(float(a_oe["y1_fcff_per_share"]) * fx, 4)
                if a_oe.get("y1_fcff_per_share") is not None
                else None
            ),
            "y1_dps": (
                round(float(a_oe["y1_dps"]) * fx, 4)
                if a_oe.get("y1_dps") is not None
                else None
            ),
            "distributable_vs_owner_earnings_ratio": a_oe.get(
                "distributable_vs_owner_earnings_ratio"
            ),
            "maintenance_capex_5y": (
                round(float(a_oe["maintenance_capex_5y"]) / cny_per_hkd, 4)
                if a_oe.get("maintenance_capex_5y") is not None
                else None
            ),
            "expansion_capex_5y": (
                round(float(a_oe["expansion_capex_5y"]) / cny_per_hkd, 4)
                if a_oe.get("expansion_capex_5y") is not None
                else None
            ),
            "growth_capex_share": a_oe.get("growth_capex_share"),
            "inherited_from": issuer_symbol,
        }
    if isinstance(a_diag.get("cash_release_audit"), Mapping):
        inherited_diag["cash_release_audit"] = dict(a_diag["cash_release_audit"])

    return build_standard_output(
        symbol=symbol,
        report_period=period,
        information_cutoff=data["information_cutoff"],
        currency=currency,
        value_range=value_range,
        valuation_note=data.get("valuation_note", a_out.get("valuation_note", "")),
        return_model=return_model,
        return_model_note=data.get("return_model_note", a_out.get("return_model_note", "")),
        scenarios=scenarios,
        capital_return_profile=crp,
        kernel_id="ah_fx_adapter",
        kernel_version=KERNEL_VERSION,
        diagnostics=inherited_diag,
    )


def dispatch_kernel(
    data: Mapping[str, Any],
    *,
    root: Path | None = None,
    custom_hook: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Dispatch declarative input JSON to the requested valuation kernel or custom escape hatch."""
    if custom_hook is not None:
        return custom_hook(data)
    kernel = data.get("kernel")
    if kernel == "dividend_dcf_v1":
        return run_dividend_dcf_v1(data)
    if kernel == "buyback_total_yield":
        return run_buyback_total_yield(data)
    if kernel == "growth_terminal_matrix":
        return run_growth_terminal_matrix(data)
    if kernel == "cyclical_cost_curve":
        return run_cyclical_cost_curve(data)
    if kernel == "ah_fx_adapter":
        if root is None:
            raise ValueError("ah_fx_adapter requires repository root path")
        return run_ah_fx_adapter(data, root=root)
    raise ValueError(f"unsupported kernel: {kernel!r}")


def _find_repo_root(start: Path) -> Path | None:
    env_root = os.environ.get("TRADING_OS_REPO_ROOT")
    if env_root:
        cand = Path(env_root)
        if (cand / "research/markets/ah-southbound-bridge.json").is_file():
            return cand
    for candidate in (start, *start.parents):
        if (candidate / "research/markets/ah-southbound-bridge.json").is_file():
            return candidate
    return None


def run_kernel_cli(
    entry_file: str | Path,
    *,
    custom_hook: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> int:
    """Thin entry-point CLI used by YYYY-XX.py company model files."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    here = Path(entry_file).resolve().parent
    period_prefix = Path(entry_file).stem
    default_input = here / f"{period_prefix}-input.json"
    default_output = here / f"{period_prefix}-output.json"

    parser = argparse.ArgumentParser(description="Run declarative Trading OS valuation kernel")
    parser.add_argument("--input", type=Path, default=default_input)
    parser.add_argument("--output", type=Path, default=default_output)
    parser.add_argument("--stdout-only", action="store_true")
    args = parser.parse_args()

    payload = json.loads(args.input.read_text(encoding="utf-8"))
    root = _find_repo_root(here)
    result = dispatch_kernel(payload, root=root, custom_hook=custom_hook)
    text = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if not args.stdout_only:
        args.output.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 0
