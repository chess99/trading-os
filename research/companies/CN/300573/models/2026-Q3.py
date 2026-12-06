#!/usr/bin/env python3
"""兴齐眼药普通股现金模型。金额为人民币百万元，股份为百万股。"""
from __future__ import annotations

import argparse
import json
from math import isclose
from pathlib import Path
from typing import Sequence

INPUT = Path(__file__).with_name("2026-Q3-input.json")
SCENARIO_NAMES = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


def year_entry(series: Sequence[float], year: int, default: float = 0.0) -> float:
    return series[year - 1] if year <= len(series) else default


def present_value(payments: Sequence[float], rate: float) -> float:
    return sum(payment / (1 + rate) ** year for year, payment in enumerate(payments, 1))


def distributable_profit(retained: float, reserve: float, profit: float, capital: float):
    after_losses = max(profit - max(-retained, 0), 0)
    appropriation = min(0.10 * after_losses, max(0.5 * capital - reserve, 0))
    return retained + profit - appropriation, reserve + appropriation


def pay_shareholders(available_cash, minimum_cash, available_profit, planned):
    return max(0.0, min(available_cash - minimum_cash, available_profit, planned))


def after_tax(profit, carryforward, rate):
    return profit - max(profit - carryforward, 0) * rate, max(carryforward - profit, 0)


def operating_year(year, parameters, atropine_revenue, other_revenue, previous):
    if year > len(parameters["atropine_units"]):
        return {**previous, "year": year, "new_capex": previous["da"], "nwc_change": 0.0}

    def early(key):
        return year_entry(parameters.get(key, ()), year)

    atropine_units = early("atropine_units") + parameters.get("atropine_unit_delta", 0)
    atropine_units += early("atropine_units_early_delta")
    atropine_price = early("atropine_price") + parameters.get("atropine_price_delta", 0)
    atropine_price += early("atropine_price_early_delta")
    other_units = early("other_units") + parameters.get("other_unit_delta", 0)
    other_units += early("other_units_early_delta")
    atropine = atropine_revenue * (1 + atropine_units) * (1 + atropine_price)
    other = other_revenue * (1 + other_units) * (1 + early("other_price"))
    revenue = atropine + other
    gross = parameters["gross_margin_start"] - parameters["gross_margin_annual_fade"] * (year - 1)
    gross += parameters.get("gross_delta", 0) + early("gross_early_delta")
    selling = parameters["selling_ratio"] + parameters.get("selling_delta", 0)
    selling += early("selling_early_delta")
    rd = max(parameters["rd_floor"], revenue * parameters["rd_ratio"])
    admin = max(parameters["admin_floor"], revenue * parameters["admin_ratio"])
    ebit = revenue * (gross - selling - parameters["other_expense_ratio"]) - rd - admin
    da = year_entry(parameters["parent_da_early"], year, parameters["parent_da_early"][-1])
    growth_capex = max(revenue - previous["revenue"], 0) * parameters["growth_capex_per_revenue"]
    capex = year_entry(parameters["new_parent_capex_early"], year, da + growth_capex)
    capex += early("new_capex_early_delta")
    nwc = revenue * (parameters["net_operating_capital_ratio"] + early("nwc_early_delta"))
    return {
        "year": year, "revenue": revenue, "atropine": atropine, "other": other,
        "gross_margin": gross, "selling_ratio": selling, "rd": rd, "ebit": ebit,
        "da": da, "new_capex": capex, "nwc": nwc, "nwc_change": nwc - previous["nwc"],
        "fixed_capital": previous["fixed_capital"] + capex - da,
    }


def simulate(data, parameters, promised=None, *, keep_rows=False):
    facts = data["facts"]
    budget = data["opening_budget"]
    shares = facts["share_count_at_cutoff"]
    parent_cash = facts["group_cash_q3"] - budget["subsidiary_cash_q3"] + facts["subscription_cash"]
    sub_cash = budget["subsidiary_cash_q3"]
    parent_retained = facts["parent_retained_h1"] + facts["net_income_q3"]
    parent_retained -= facts["interim_dividend_paid_in_q3"]
    parent_reserve = facts["parent_reserve_h1"]
    sub_retained = budget["subsidiary_retained_q3"]
    sub_capital = budget["subsidiary_paid_in_capital"]
    sub_reserve = 0.0
    parent_tax_loss, sub_tax_loss = 0.0, -sub_retained
    debt_opening = facts["bank_debt_q3"] + facts["lease_related_debt_q3"]
    debt = debt_opening
    accrued_engineering = sum(budget["old_engineering_payable_schedule"])
    group_equity = facts["group_equity_q3"] + facts["subscription_cash"]
    initial_revenue = budget["parent_run_rate"]
    operations = {
        "revenue": initial_revenue,
        "atropine": initial_revenue * budget["atropine_revenue_share"],
        "other": initial_revenue * (1 - budget["atropine_revenue_share"]),
        "nwc": budget["parent_net_operating_capital"],
        "fixed_capital": budget["parent_fixed_operating_capital"],
    }
    previous_required_cash = parameters["required_cash_ratio"] * initial_revenue
    rows = []
    for year in range(1, parameters["forecast_years"] + 1):
        operations = operating_year(year, parameters, operations["atropine"], operations["other"], operations)
        start_parent_cash, start_sub_cash = parent_cash, sub_cash
        interest = debt * parameters["debt_rate"]
        parent_operating_cash, parent_tax_loss = after_tax(
            operations["ebit"] - interest, parent_tax_loss, parameters["parent_tax_rate"]
        )
        # 100%持有的医院/研发子公司合并预算，从已知母子财务量级推定。
        sub_revenue = year_entry((70.0, 80.0, 90.0, 100.0, 108.0), year, min(108.0 + 4 * (year - 5), 140.0))
        sub_pretax = sub_revenue * 0.5 - 50 + parameters.get("subsidiary_profit_delta", 0.0)
        sub_pretax += year_entry(parameters.get("subsidiary_profit_early_delta", ()), year)
        sub_net, sub_tax_loss = after_tax(sub_pretax, sub_tax_loss, 0.25)
        sub_post_capex = sub_net - (5.0 if year <= 3 else 0.0)
        support = max(20.0 - sub_cash - sub_post_capex, 0.0)
        sub_capital += support
        sub_cash += sub_post_capex + support
        sub_retained, sub_reserve = distributable_profit(sub_retained, sub_reserve, sub_net, sub_capital)
        upstream_plan = max(sub_net, 0.0) * 0.5
        if year > 5:
            upstream_plan += parameters["excess_cash_release"] * max(sub_cash - 20, 0.0)
        upstream = pay_shareholders(sub_cash, 20.0, sub_retained, upstream_plan)
        sub_cash -= upstream
        sub_retained -= upstream

        paid_old_engineering = year_entry(budget["old_engineering_payable_schedule"], year)
        accrued_engineering -= paid_old_engineering
        debt_paid = min(debt, debt_opening / 3) if year <= 3 else debt
        debt -= debt_paid
        minimum_cash = parameters["required_cash_ratio"] * operations["revenue"]
        treasury_income = max(parent_cash - previous_required_cash, 0.0) * parameters["cash_yield_after_tax"]
        previous_required_cash = minimum_cash
        asset_recovery = facts["nonoperating_investments_q3"] * 0.6 if year == 8 else 0.0
        asset_loss = facts["nonoperating_investments_q3"] * 0.4 if year == 8 else 0.0
        restricted_release = facts["restricted_cash_q3"] if year == 3 else 0.0
        parent_profit = parent_operating_cash + treasury_income + upstream - asset_loss
        parent_retained, parent_reserve = distributable_profit(parent_retained, parent_reserve, parent_profit, shares)
        after_investment = parent_operating_cash + operations["da"] - operations["new_capex"] - operations["nwc_change"]
        parent_cash_before_dividend = (
            parent_cash + after_investment + treasury_income + upstream - support - debt_paid
            - paid_old_engineering + asset_recovery + restricted_release
        )
        planned = max(parent_profit, 0.0) * parameters["early_payout"]
        if year <= 5 and promised is not None:
            planned = promised[year - 1] * shares
        if year > 5:
            planned += parameters["excess_cash_release"] * max(parent_cash_before_dividend - minimum_cash - planned, 0)
        dividend = pay_shareholders(parent_cash_before_dividend, minimum_cash, parent_retained, planned)
        if year <= 5 and promised is not None:
            assert isclose(dividend, planned, abs_tol=1e-8), f"Y{year}共同分配超出法定利润或现金"
        parent_cash = parent_cash_before_dividend - dividend
        parent_retained -= dividend
        group_equity += parent_operating_cash + treasury_income + sub_net - asset_loss - dividend

        assert parent_reserve <= 0.5 * shares + 1e-9
        assert sub_reserve <= 0.5 * sub_capital + 1e-9
        group_cash_change = (
            after_investment + treasury_income + sub_post_capex - debt_paid
            - paid_old_engineering + asset_recovery + restricted_release - dividend
        )
        assert isclose(parent_cash + sub_cash, start_parent_cash + start_sub_cash + group_cash_change, abs_tol=1e-8)
        assert dividend >= 0 and (parent_cash >= minimum_cash - 1e-8 or dividend == 0)
        assert accrued_engineering >= -1e-8 and debt >= -1e-8
        if parent_cash < -1e-8:
            return {"funding_gap_year": year, "funding_gap": -parent_cash, "value": None}
        rows.append({
            **operations, "dividend": dividend, "dps": dividend / shares, "parent_cash": parent_cash,
            "minimum_cash": minimum_cash, "parent_retained": parent_retained, "parent_reserve": parent_reserve,
            "sub_cash": sub_cash, "sub_net": sub_net, "sub_revenue": sub_revenue,
            "upstream": upstream, "parent_support": support, "group_equity": group_equity,
            "parent_profit": parent_profit, "parent_after_tax": parent_operating_cash,
            "group_normalized_net_income": parent_operating_cash + sub_net,
            "parent_cash_before_principal_and_engineering": after_investment, "debt": debt,
            "engineering_payable": accrued_engineering,
        })

    dps = [row["dps"] for row in rows]
    rate = parameters["equity_rate"]
    year_5_terminal = present_value(dps[5:], rate)
    pv_first_5 = present_value(dps[:5], rate)
    pv_terminal = year_5_terminal / (1 + rate) ** 5
    value = present_value(dps, rate)
    assert isclose(pv_first_5 + pv_terminal, value, abs_tol=1e-9)
    assert abs(present_value(dps[:200], rate) - value) < 1e-6
    assert isclose(rows[-1]["new_capex"], rows[-1]["da"], abs_tol=1e-8)
    assert rows[-1]["debt"] == 0 and isclose(rows[-1]["engineering_payable"], 0.0, abs_tol=1e-8)
    numerator = (rows[4]["ebit"] - rows[0]["ebit"]) * (1 - parameters["parent_tax_rate"])
    incremental_capital = (
        rows[4]["fixed_capital"] + rows[4]["nwc"] - rows[0]["fixed_capital"] - rows[0]["nwc"]
    )
    result = {
        "value": value, "discount_rate": rate, "year_5_terminal": year_5_terminal,
        "terminal_pv_fraction": pv_terminal / value, "pv_first_5": pv_first_5,
        "five_year_dps": dps[:5], "group_revenue_proxy_first_5": [r["revenue"] + r["sub_revenue"] for r in rows[:5]],
        "group_normalized_net_income_first_5": [r["group_normalized_net_income"] for r in rows[:5]],
        "parent_first_5_fcfe_before_debt": [r["parent_cash_before_principal_and_engineering"] for r in rows[:5]],
        "parent_5y_cash": rows[4]["parent_cash"], "parent_5y_minimum_cash": rows[4]["minimum_cash"],
        "parent_5y_nwc": rows[4]["nwc"], "parent_5y_retained": rows[4]["parent_retained"],
        "parent_min_cash_during_5y": min(r["parent_cash"] for r in rows[:5]),
        "parent_5y_reserve": rows[4]["parent_reserve"], "sub_5y_cash": rows[4]["sub_cash"],
        "incremental_roic_y1_to_y5": numerator / incremental_capital if incremental_capital > 0 else None,
    }
    if keep_rows:
        result["annual_cash_bridge"] = rows
    return result


def normalized_earnings_matrix(data, base):
    inputs = data["auxiliary"]
    parameters = data["base"]
    shares = data["facts"]["share_count_at_cutoff"]
    revenue = inputs["parent_normalized_revenue"]
    sales_margin = inputs["parent_normalized_gross_margin"] - inputs["parent_normalized_selling_ratio"]
    ebit = revenue * sales_margin - inputs["parent_normalized_rd"] - inputs["parent_normalized_admin"]
    ebit -= inputs["parent_normalized_other"]
    profit = ebit * (1 - parameters["parent_tax_rate"])
    ordinary_cash = profit - inputs["parent_annual_additional_capex_net_of_da"]
    release = max(base["parent_5y_cash"] - base["parent_5y_minimum_cash"], 0.0)
    release *= inputs["surplus_cash_recovery_ratio"]
    installments = inputs["surplus_cash_recovery_years"]
    additional_nwc = max(revenue * parameters["net_operating_capital_ratio"] - base["parent_5y_nwc"], 0.0)
    rows = []
    for rate in inputs["equity_rates"]:
        earnings_multiple = (ordinary_cash / profit) / (rate - inputs["normalized_growth"])
        terminal = profit * earnings_multiple + present_value([release / installments] * installments, rate)
        terminal -= additional_nwc
        current = present_value(base["five_year_dps"], rate) + terminal / shares / (1 + rate) ** 5
        rows.append({"rate": rate, "normalized_net_income": profit, "earnings_multiple": earnings_multiple,
                     "year_5_terminal": terminal / shares, "current_value": current})
    return rows


def apply_public_repricing(parameters, terms):
    hospital_delta = terms["new_hospital_price"] / terms["old_hospital_price"] - 1
    first_year_delta = (
        hospital_delta * terms["estimated_low_dose_share_of_atropine_revenue"]
        * terms["estimated_pass_through_to_manufacturer"]
        * terms["exposure_remaining_after_baseline_period"]
    )
    first_year_delta += terms["other_price_change_first_year"]
    return {**parameters, "atropine_price": [first_year_delta, *parameters["atropine_price"][1:]]}


def run_checks():
    # 先弥补亏损，股本100的法定公积由49补到50。
    assert distributable_profit(-40, 49, 30, 100) == (-10, 49)
    assert distributable_profit(-10, 49, 30, 100) == (19, 50)
    assert isclose(present_value([110.0, 121.0], 0.10), 200.0, abs_tol=1e-12)
    assert pay_shareholders(73, 50, 40, 30) == 23
    assert pay_shareholders(73, 50, 14, 30) == 14


def calculate(data, *, full=False):
    run_checks()
    facts = data["facts"]
    assert isclose(facts["share_count_q3"] + facts["vested_shares"], facts["share_count_at_cutoff"])
    assert isclose(facts["vested_shares"] * facts["subscription_price"], facts["subscription_cash"])
    base_parameters = apply_public_repricing(data["base"], data["atropine_repricing"])
    base = simulate(data, base_parameters, keep_rows=full)
    paths = {}
    for name, changes in data["scenarios"].items():
        shared = base["five_year_dps"] if name in ("base_low", "base_high") else None
        paths[name] = simulate(data, {**base_parameters, **changes}, promised=shared, keep_rows=full)
        assert paths[name]["value"] is not None, name
        if shared is not None:
            assert paths[name]["five_year_dps"] == shared
    values = [paths[key]["value"] for key in SCENARIO_NAMES]
    assert values == sorted(values) and values[0] > 0
    sensitivities = {}
    for name, changes in {
        "price_minus_1_point": {"atropine_price_delta": -0.01},
        "starting_atropine_mix_35pct": {},
        "starting_atropine_mix_55pct": {},
        "working_capital_plus_4_points": {"net_operating_capital_ratio": 0.13},
        "first_three_years_capex_plus_100m_each": {"new_capex_early_delta": [100.0] * 3},
        "excess_cash_release_10pct": {"excess_cash_release": 0.1},
        "excess_cash_release_50pct": {"excess_cash_release": 0.5},
    }.items():
        scenario_data = data
        if name.startswith("starting_atropine_mix"):
            mix = 0.35 if "35pct" in name else 0.55
            opening = {**data["opening_budget"], "atropine_revenue_share": mix}
            scenario_data = {**data, "opening_budget": opening}
        sensitivities[name] = simulate(scenario_data, {**base_parameters, **changes})["value"]
    for rate in (0.55, 1.0):
        terms = {**data["atropine_repricing"], "estimated_pass_through_to_manufacturer": rate}
        repriced = apply_public_repricing(data["base"], terms)
        sensitivities[f"first_year_hospital_repricing_pass_through_{rate:.0%}"] = simulate(data, repriced)["value"]
    failed = simulate(data, {**base_parameters, "new_capex_early_delta": [1200]})
    assert failed["funding_gap_year"] == 1 and failed["value"] is None
    cutoff = data["information_cutoff"]
    anchors = {name: round(value, 2) for name, value in zip(SCENARIO_NAMES, values)}
    return {
        "schema": "trading_os_research_result_v1",
        "symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": cutoff,
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "valuation_note": data["valuation_note"],
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": cutoff,
            "base_case_distributions_per_share": base["five_year_dps"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": {
                "low": paths["base_low"]["year_5_terminal"], "high": paths["base_high"]["year_5_terminal"],
            }},
        },
        "return_model_note": data["return_model_note"],
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": data["horizon_note"]},
        "fully_diluted_shares": round(facts["share_count_at_cutoff"] * 1_000_000),
        "atropine_first_year_blended_net_price_delta": base_parameters["atropine_price"][0],
        "base": base, "path_details": paths, "auxiliary": normalized_earnings_matrix(data, base),
        "per_share_sensitivities": sensitivities, "funding_shortfall_check": failed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--full-output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    result = calculate(data)
    def encode(value):
        return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"

    if args.output:
        args.output.write_text(encode(result), encoding="utf-8")
    else:
        print(encode(result), end="")
    if args.full_output:
        args.full_output.write_text(encode(calculate(data, full=True)), encoding="utf-8")


if __name__ == "__main__":
    main()
