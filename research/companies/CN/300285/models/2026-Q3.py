"""国瓷材料 2026 三季报普通股估值。默认读取同目录输入并在标准输出生成 JSON。"""

import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path


def present_value(distributions, terminal, rate):
    """同一组年末现金、同一个第五年终值和年化折现率。"""
    return sum(cash / (1 + rate) ** year
               for year, cash in enumerate(distributions, start=1)) + terminal / (1 + rate) ** len(distributions)


def project_sales(projects, utilization, year_index):
    return sum(project["capacity_t"] * project["external_unit_value_cny"] * utilization[key][year_index] / 1e8
               for key, project in projects.items())


def cash_bridge(opening_cash, opening_debt, owner_cash, distribution, funding, repayment_share):
    cash_before_refinance = opening_cash + owner_cash - distribution + funding
    borrowing = max(0, -cash_before_refinance)
    repayment = min(opening_debt, max(0, cash_before_refinance) * repayment_share)
    closing_cash = cash_before_refinance + borrowing - repayment
    closing_debt = opening_debt + borrowing - repayment
    assert isclose(closing_cash - closing_debt,
                   opening_cash - opening_debt + owner_cash - distribution + funding, abs_tol=1e-9)
    return closing_cash, closing_debt, borrowing, repayment


def operating_dcf_at_year_five(owner_nopat, growth, cost_of_capital, reinvestment_return):
    """显性 Y6–10，增量利润对应的再投资在前一年经营现金中扣除。"""
    assert cost_of_capital > growth[-1] >= 0
    profits = [owner_nopat]
    for rate in growth:
        profits.append(profits[-1] * (1 + rate))
    y11_profit = profits[-1] * (1 + growth[-1])
    y12_profit = y11_profit * (1 + growth[-1])
    next_profits = profits[2:] + [y11_profit]
    annual_cash = [profit - (next_profit - profit) / reinvestment_return
                   for profit, next_profit in zip(profits[1:], next_profits, strict=True)]
    y11_cash = y11_profit - (y12_profit - y11_profit) / reinvestment_return
    residual = y11_cash / (cost_of_capital - growth[-1])
    return present_value(annual_cash, residual, cost_of_capital)


def value_path(inputs, path, note_mode=None):
    facts = inputs["opening"]
    financing = inputs["convertible_sensitivity"]
    shares = facts["fully_diluted_shares_100m"]
    if note_mode == "convert":
        shares += financing["principal"] / financing["illustrative_conversion_price"]
    elif note_mode not in (None, "debt"):
        raise ValueError(note_mode)

    cash = facts["cash_equivalent_q3"] - facts["incremental_post_q3_buyback"] - facts["operating_cash_floor"]
    bank_debt = facts["financial_debt_q3"]
    note = 0
    restricted_proceeds = {}
    prior_sales = sum(inputs["estimated_2026_revenue"].values())
    organic_sales = {**inputs["estimated_2026_revenue"], "sdi": path["year_1_sdi_full_revenue"]}
    distributable_retained_profit = facts["parent_retained_profit_h1"]
    hist = []

    for index in range(5):
        year = index + 1
        for segment in organic_sales:
            if year > 1 or segment != "sdi":
                organic_sales[segment] *= 1 + path["organic_growth"][segment][index]

        incremental_sales = project_sales(inputs["pipeline"], path["project_utilization"], index)
        sales = sum(organic_sales.values()) + incremental_sales
        normalized_ebit = sum(organic_sales[key] * path["base_segment_operating_margin"][key]
                              for key in organic_sales)
        normalized_ebit += sum(organic_sales.values()) * path["mix_margin_uplift"][index]
        normalized_ebit += incremental_sales * path["project_ebit_margin"][index]
        minority_claim = path["minority_nopat"][index]
        owner_nopat = normalized_ebit * (1 - inputs["operating_tax_rate"]) - minority_claim
        maintenance_gap = path["maintenance_above_depreciation"][index]
        project_spend = {
            key: project["budget_excluding_group_working_capital"] * path["project_spend_fraction"][key][index]
            for key, project in inputs["pipeline"].items()
        }
        disclosed_projects = sum(project_spend.values())
        other_growth_capex = path["other_growth_capex"][index]
        stock_cash = path["additional_working_capital"][index]
        working_capital = max(0.0, sales - prior_sales) * path["marginal_working_capital"] + stock_cash
        bank_interest = bank_debt * path["bank_borrowing_cost"]
        note_interest = note * financing["coupon"]
        after_tax_interest = (bank_interest + note_interest) * (1 - inputs["operating_tax_rate"])
        owner_earnings = owner_nopat - after_tax_interest
        owner_cash = owner_earnings - maintenance_gap - disclosed_projects - other_growth_capex - working_capital
        parent_profit = owner_earnings * path["parent_profit_access"]
        distributable_retained_profit += parent_profit
        upstream_cash_capacity = max(0.0, owner_earnings - maintenance_gap - working_capital) * path["parent_cash_access"]
        distribution = shares * path["distribution_per_share"][index]
        assert distribution <= min(upstream_cash_capacity, distributable_retained_profit) + 1e-9
        distributable_retained_profit -= distribution

        funding = 0
        if year == financing["issue_year"] and note_mode:
            note = financing["principal"]
            restricted_proceeds = financing["project_earmarks"].copy()
            funding = note - sum(restricted_proceeds.values()) - financing["issue_fee"]
        for key in restricted_proceeds:
            offset = min(project_spend[key], restricted_proceeds[key])
            restricted_proceeds[key] -= offset
            funding += offset
        if year == financing["conversion_year"] and note_mode == "convert":
            note = 0
        cash, bank_debt, borrowing, repayment = cash_bridge(
            cash, bank_debt, owner_cash, distribution, funding, inputs["repayment_share"])
        assert cash >= -1e-9 and bank_debt >= 0
        assert bank_debt + note <= path["maximum_financial_debt"], path["label"]
        hist.append({
            "year": 2026 + year, "sales": sales, "added_project_sales": incremental_sales,
            "normalized_ebit": normalized_ebit, "minority_nopat": minority_claim, "owner_nopat": owner_nopat,
            "owner_earnings": owner_earnings, "owner_cash_before_distribution": owner_cash,
            "maintenance_above_depreciation": maintenance_gap, "announced_project_capex": disclosed_projects,
            "other_growth_capex": other_growth_capex, "working_capital": working_capital,
            "parent_cash_capacity": upstream_cash_capacity, "distribution": distribution,
            "bank_debt_drawn": borrowing, "bank_debt_repaid": repayment, "bank_debt": bank_debt,
            "convertible_debt": note, "excess_owner_cash": cash,
            "undisbursed_earmarked_funds": sum(restricted_proceeds.values()),
        })
        prior_sales = sales

    distributions = path["distribution_per_share"]
    y5_bridge = cash - bank_debt - note
    terminal_matrix = (owner_nopat * path["terminal_operating_earnings_multiple"] + y5_bridge) / shares
    terminal_dcf = (
        operating_dcf_at_year_five(owner_nopat, path["after_y5_growth"],
                                   path["after_y5_cost_of_capital"], path["after_y5_incremental_return"])
        + y5_bridge
    ) / shares
    rate = path["equity_discount_rate"]
    value = present_value(distributions, terminal_matrix, rate)
    assert terminal_matrix > 0 and terminal_dcf > 0
    assert isclose(value - present_value(distributions, 0, rate), terminal_matrix / (1 + rate) ** 5)

    return {
        "core_value": value, "crosscheck_value": present_value(distributions, terminal_dcf, rate),
        "terminal_matrix_per_share": terminal_matrix, "terminal_dcf_per_share": terminal_dcf,
        "terminal_pv_pct": terminal_matrix / (1 + rate) ** 5 / value,
        "terminal_bridge": y5_bridge, "discount_rate": rate, "shares_100m": shares,
        "years": hist,
    }


def sensitivities(inputs, base_keys):
    results = {}
    for key in base_keys:
        path = inputs["paths"][key]
        margin = {segment: value - .01 for segment, value in path["base_segment_operating_margin"].items()}
        lower_margin = value_path(inputs, {
            **path, "base_segment_operating_margin": margin,
            "project_ebit_margin": [max(0.0, value - .01) for value in path["project_ebit_margin"]],
        })
        overrun = deepcopy(inputs)
        for project in overrun["pipeline"].values():
            project["budget_excluding_group_working_capital"] *= 1.2
        higher_capex = value_path(overrun, path)
        slow_growth = value_path(inputs, {
            **path, "after_y5_growth": [.04, .035, .03, .025, .02],
            "after_y5_cost_of_capital": path["equity_discount_rate"], "after_y5_incremental_return": .115,
        })
        results[key] = {
            "operating_margin_minus_one_point": lower_margin["core_value"],
            "announced_project_cost_plus_20_pct": higher_capex["core_value"],
            "cash_dcf_slower_convergence": slow_growth["crosscheck_value"],
        }
    return results


def rounded(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, float):
        return round(value, 8)
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [rounded(item) for item in value]
    return value


def calculate(inputs):
    facts = inputs["opening"]
    assert isclose(sum(facts["financial_debt_q3_components"].values()), facts["financial_debt_q3"], abs_tol=1e-8)
    expected_shares = (facts["shares_issued"] - facts["q3_treasury_shares"]
                       - facts["additional_treasury_shares"] + facts["treasury_potentially_reissued"]) / 1e8
    assert isclose(expected_shares, facts["fully_diluted_shares_100m"])
    for key in inputs["pipeline"]:
        for path in inputs["paths"].values():
            assert 0 <= sum(path["project_spend_fraction"][key]) <= 1.03
            assert all(0 <= used <= 1 for used in path["project_utilization"][key])
    lows, highs = ("base_low", "base_high")
    assert inputs["paths"][lows]["distribution_per_share"] == inputs["paths"][highs]["distribution_per_share"]
    paths = {name: value_path(inputs, path) for name, path in inputs["paths"].items()}
    keys = ("structural_bear", "cyclical_bear", lows, highs, "bull")
    anchors = {name: round(paths[name]["core_value"], 2) for name in keys}
    assert 0 <= anchors[keys[0]] and list(anchors.values()) == sorted(anchors.values())
    terminals = {side: round(paths[name]["terminal_matrix_per_share"], 8)
                 for side, name in (("low", lows), ("high", highs))}
    return_contract = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": inputs["paths"][lows]["distribution_per_share"],
        "base_case_terminal_equity_value_range_per_share": {"year_5": terminals},
    }
    for side, name in (("low", lows), ("high", highs)):
        return_check = present_value(return_contract["base_case_distributions_per_share"], terminals[side],
                                     paths[name]["discount_rate"])
        assert round(return_check, 2) == anchors[name]
    alternatives = {}
    for mode in ("debt", "convert"):
        alternatives[mode] = {name: value_path(inputs, inputs["paths"][name], mode)
                              for name in (lows, highs)}
    return rounded({
        "symbol": inputs["symbol"], "report_period": inputs["report_period"],
        "value_range": {"low": anchors[lows], "high": anchors[highs], "currency": "CNY"},
        "return_model": return_contract,
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": inputs["scenario_note"]},
        "return_model_note": inputs["return_model_note"], "cases": paths,
        "sensitivities": sensitivities(inputs, (lows, highs)),
        "convertible_sensitivity": {mode: {name: {key: result[key] for key in
                                    ("core_value", "terminal_matrix_per_share", "terminal_bridge", "shares_100m")}
                                    for name, result in by_case.items()} for mode, by_case in alternatives.items()},
    })


def self_check():
    assert isclose(present_value([1.0] * 5, 10.0, 0.1), 10.0)
    assert cash_bridge(1.0, 5.0, -2.0, 0.0, 0.0, 0.5) == (0.0, 6.0, 1.0, 0.0)
    assert cash_bridge(1.0, 5.0, 2.0, 1.0, 0.0, 0.5) == (1.0, 4.0, 0.0, 1.0)
    assert isclose(operating_dcf_at_year_five(1.0, [0.0] * 5, 0.1, 0.12), 10.0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, nargs="?", default=Path(__file__).with_name("2026-Q3-input.json"))
    args = parser.parse_args()
    self_check()
    print(json.dumps(calculate(json.loads(args.input.read_text())), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
