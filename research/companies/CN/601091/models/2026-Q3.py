"""沈鼓集团普通股现金流，人民币亿元、亿股。通过同目录输入 JSON 独立复算。"""

import argparse
import json
import math
from copy import deepcopy
from pathlib import Path


def pv(flows, rate):
    return sum(flow / (1 + rate) ** year for year, flow in enumerate(flows, 1))


def close(actual, expected):
    assert math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-10), (actual, expected)


def opening_cash(data):
    gross = data["consolidated_monetary_cash"]
    restricted = gross - data["cash_equivalents"]
    reservations = (
        "ipo_earmarked", "december_cash_dividend", "debt_like_reserve",
        "core_operating_reserve", "minority_and_upstream_reserve", "state_exclusive_capital")
    reserved = sum(data[key] for key in reservations)
    residual = gross - restricted - reserved
    close(gross, restricted + residual + reserved)
    assert restricted >= 0 and residual >= 0
    return restricted, residual


def merge_case(data, key):
    case = data["scenarios"][key]
    if key not in ("base_low", "base_high"):
        return deepcopy(case)
    shared = data["common_base_years_1_5"]
    merged = {**shared, **case}
    for name in ("revenue", "pre_project_net_margin", "working_capital_use", "project_payment", "cash_payout"):
        merged[name] = shared[name] + case[name]
    return deepcopy(merged)


def forecast(case, data):
    _, cash = opening_cash(data["opening"])
    ipo_cash = data["opening"]["ipo_earmarked"]
    legal_capacity = (data["opening"]["parent_retained_profit"] - data["opening"]["december_cash_dividend"]
                      - data["opening"]["parent_legal_reserve_accrual"])
    debt = 0.0
    highest_revenue = data["opening"]["revenue_scale_reference"]
    rows = []
    for i, revenue in enumerate(case["revenue"]):
        project = case["project_payment"][i]
        expensed_project = project * case["project_expense_fraction"]
        fund_use = min(ipo_cash, project)
        ipo_cash -= fund_use
        annual_interest = debt * case["after_tax_borrowing_cost"]
        earnings_pre_project = revenue * case["pre_project_net_margin"][i]
        ordinary_profit = earnings_pre_project - expensed_project - annual_interest
        depreciation = revenue * case["ordinary_depreciation_rate"]
        maintenance = revenue * case["ordinary_maintenance_rate"]
        extra_liquidity_reserve = (max(0, revenue - highest_revenue)
                                   * case["liquidity_reserve_increment_per_new_revenue"])
        highest_revenue = max(highest_revenue, revenue)
        before_financing = (ordinary_profit + depreciation - maintenance - case["working_capital_use"][i]
                            - extra_liquidity_reserve + expensed_project - project + fund_use)
        opening_headroom, opening_debt = cash, debt
        cash += before_financing
        borrowing = max(0.0, -cash)
        cash += borrowing
        debt += borrowing
        repayment = min(debt, max(0, cash - case["minimum_unrestricted_buffer"]))
        cash -= repayment
        debt -= repayment
        legal_capacity = max(0, legal_capacity + ordinary_profit * case["parent_legal_capacity_accrual"])
        parent_cash_arrival = max(0, ordinary_profit) * case["parent_upstream_cash_fraction"]
        distribution = max(0, min(
            max(0, ordinary_profit) * case["cash_payout"][i],
            max(0, cash - case["minimum_unrestricted_buffer"]), legal_capacity, parent_cash_arrival))
        cash -= distribution
        legal_capacity -= distribution
        close(cash, opening_headroom + before_financing + borrowing - repayment - distribution)
        close(debt, opening_debt + borrowing - repayment)
        assert min(cash, debt, ipo_cash, legal_capacity) >= -1e-9
        rows.append({
            "revenue": revenue, "attributable_profit": ordinary_profit, "operating_profit_before_project_after_tax": earnings_pre_project,
            "regular_depreciation": depreciation, "maintenance_capex": maintenance,
            "working_capital_use": case["working_capital_use"][i], "project_payment": project,
            "additional_liquidity_reserve": extra_liquidity_reserve,
            "ipo_applied": fund_use, "project_expense_in_profit": expensed_project,
            "incremental_interest": annual_interest, "net_incremental_debt": debt,
            "equity_cash_before_distributions": before_financing, "ordinary_dividend": distribution,
            "parent_legal_capacity": legal_capacity, "end_unrestricted_headroom": cash,
            "remaining_ipo_cash": ipo_cash,
        })

    shares = data["ordinary_shares_100m"]
    rate, growth = case["discount_rate"], case["perpetual_growth"]
    assert 0 <= growth < rate and len(rows) == 10
    normalized_revenue = rows[-1]["revenue"] * (1 + growth)
    growth_investment = ((normalized_revenue - rows[-1]["revenue"])
                         * (case["terminal_incremental_capital_per_revenue"]
                            + case["liquidity_reserve_increment_per_new_revenue"]))
    terminal_owner_cash = (normalized_revenue * (case["pre_project_net_margin"][-1]
                           + case["ordinary_depreciation_rate"] - case["ordinary_maintenance_rate"])
                           - growth_investment)
    terminal_cash_distribution = min(
        terminal_owner_cash * case["terminal_cash_conversion"],
        normalized_revenue * case["pre_project_net_margin"][-1]
        * min(case["parent_upstream_cash_fraction"], case["parent_legal_capacity_accrual"]))
    recoverable_cash = min(legal_capacity, max(0, cash - case["minimum_unrestricted_buffer"])
                           * case["mature_excess_cash_release_fraction"])
    transition_terminal = terminal_cash_distribution / (rate - growth) + recoverable_cash - debt
    payments = [row["ordinary_dividend"] / shares for row in rows]
    end_value_per_share = transition_terminal / shares
    year_5 = pv(payments[5:], rate) + end_value_per_share / (1 + rate) ** 5
    present_value = pv(payments[:5], rate) + year_5 / (1 + rate) ** 5
    close(present_value, pv(payments, rate) + end_value_per_share / (1 + rate) ** 10)
    close(data["opening"]["ipo_earmarked"], sum(row["ipo_applied"] for row in rows) + ipo_cash)
    final_value_pv = end_value_per_share / (1 + rate) ** 10
    return {"present_value": present_value, "annual_cash": payments, "year_5_equity": year_5,
            "year_10_equity": end_value_per_share, "year_10_equity_pv_share": final_value_pv / present_value,
            "year_5_equity_pv_share": year_5 / (1 + rate) ** 5 / present_value,
            "year_11_steady_dividend": terminal_cash_distribution, "year_11_growth_capital": growth_investment,
            "year_10_retained_cash_released": recoverable_cash, "peak_incremental_debt": max(
                row["net_incremental_debt"] for row in rows), "rows": rows}


def secondary_multiple(run, case, multiple, data):
    year_5 = run["rows"][4]
    earnings = year_5["operating_profit_before_project_after_tax"]
    sale_value = (earnings * multiple - year_5["net_incremental_debt"]
                  + min(year_5["parent_legal_capacity"],
                        max(0, year_5["end_unrestricted_headroom"] - case["minimum_unrestricted_buffer"])
                        * case["mature_excess_cash_release_fraction"]))
    return (pv(run["annual_cash"][:5], case["discount_rate"])
            + sale_value / data["ordinary_shares_100m"] / (1 + case["discount_rate"]) ** 5)


def self_test(data):
    example = {"ordinary_shares_100m": 1, "opening": {
        "consolidated_monetary_cash": 3, "cash_equivalents": 3,
        "ipo_earmarked": 0, "december_cash_dividend": 0, "debt_like_reserve": 0,
        "core_operating_reserve": 3, "minority_and_upstream_reserve": 0,
        "parent_retained_profit": 0, "state_exclusive_capital": 0,
        "parent_legal_reserve_accrual": 0, "revenue_scale_reference": 10}}
    steady = dict.fromkeys(merge_case(data, "base_low"), 0.0)
    steady.update(revenue=[10] * 10, pre_project_net_margin=[0.1] * 10,
                  working_capital_use=[0] * 10, project_payment=[0] * 10, cash_payout=[1] * 10,
                  parent_legal_capacity_accrual=1, parent_upstream_cash_fraction=1,
                  terminal_cash_conversion=1, discount_rate=0.1)
    output = forecast(steady, example)
    close(output["present_value"], 10)
    close(output["year_5_equity"], 10)
    assert output["annual_cash"] == [1] * 10


def solve(data):
    self_test(data)
    case_keys = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    cases = {key: merge_case(data, key) for key in case_keys}
    runs = {key: forecast(case, data) for key, case in cases.items()}
    shares = data["ordinary_shares_100m"]
    opening = data["opening"]
    close(opening["group_book_equity"], opening["minority_book_equity"] + opening["reported_attributable_equity"])
    close(sum(cases["base_low"]["project_payment"]), data["announced_project_total"])
    close(shares * data["december_dividend_per_share"], opening["december_cash_dividend"])
    anchors = {key: round(runs[key]["present_value"], 2) for key in case_keys}
    assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0
    low_run, high_run = runs["base_low"], runs["base_high"]
    assert low_run["annual_cash"][:5] == high_run["annual_cash"][:5]
    value_range = {"currency": "CNY", "low": anchors["base_low"], "high": anchors["base_high"]}
    common_distributions = low_run["annual_cash"][:5]
    terminal = {"low": low_run["year_5_equity"], "high": high_run["year_5_equity"]}
    for label, case_key in (("low", "base_low"), ("high", "base_high")):
        rate = cases[case_key]["discount_rate"]
        close(pv(common_distributions, rate) + terminal[label] / (1 + rate) ** 5,
              runs[case_key]["present_value"])
    sensitivity = {}
    for name, value in data["sensitivity"].items():
        test = deepcopy(cases["base_low"])
        if name == "net_margin_delta":
            test["pre_project_net_margin"] = [m + value for m in test["pre_project_net_margin"]]
        elif name == "year_1_working_capital_add":
            test["working_capital_use"][0] += value
        elif name == "discount_rate_add":
            test["discount_rate"] += value
        elif name == "mature_legal_capacity_and_upstream":
            test["parent_legal_capacity_accrual"] = value
            test["parent_upstream_cash_fraction"] = value
            test["mature_excess_cash_release_fraction"] = value / 2
        sensitivity[name] = {"change": value, "value_per_share": forecast(test, data)["present_value"]}
    base_row1 = low_run["rows"][0]
    base_row5 = low_run["rows"][4]
    incremental_profit = base_row5["operating_profit_before_project_after_tax"] - base_row1["operating_profit_before_project_after_tax"]
    years_2_5 = low_run["rows"][1:5]
    incremental_capital = sum(row["maintenance_capex"] - row["regular_depreciation"]
                              + row["project_payment"] + row["working_capital_use"]
                              + row["additional_liquidity_reserve"] for row in years_2_5)
    restricted, residual = opening_cash(data["opening"])
    ordinary_book = (opening["reported_attributable_equity"] - opening["state_exclusive_capital"]
                     - opening["december_cash_dividend"])
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "value_range": value_range,
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": data["information_cutoff"],
                         "base_case_distributions_per_share": common_distributions,
                         "base_case_terminal_equity_value_range_per_share": {"year_5": terminal}},
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": data["scenario_note"]},
        "return_model_note": data["return_model_note"],
        "discount_rates": {key: cases[key]["discount_rate"] for key in case_keys},
        "valuation_details": {key: {metric: value for metric, value in runs[key].items()
                                       if metric not in ("rows", "annual_cash")} for key in case_keys},
        "base_years_1_5": low_run["rows"][:5],
        "secondary_multiple": {key: {"multiple": multiple, "value_per_share": secondary_multiple(
            runs[key], cases[key], multiple, data)} for key, multiple in data["secondary_multiples"].items()},
        "opening_cash_bridge": {**data["opening"], "cash_to_equivalents_difference": restricted,
                                "unrestricted_ordinary_headroom": residual, "shares_100m": shares,
                                "adjusted_ordinary_book_equity": ordinary_book,
                                "adjusted_ordinary_book_equity_per_share": ordinary_book / shares},
        "incremental_capital_year_1_to_5": {"incremental_net_operating_investment": incremental_capital,
                                             "incremental_normalized_attributable_profit": incremental_profit,
                                             "implied_incremental_profit_on_capital": incremental_profit / incremental_capital},
        "sensitivity_from_base_low": sensitivity,
    }


def main():
    path = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=path.with_name(path.stem + "-input.json"))
    parser.add_argument("--output", type=Path, default=path.with_name(path.stem + "-output.json"))
    args = parser.parse_args()
    result = solve(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
