#!/usr/bin/env python3
"""萤石网络 2026-Q3 普通股价值模型。仅依赖 Python 标准库。"""

import json
from copy import deepcopy
from math import isclose
from pathlib import Path


def pv(cash_flows, rate):
    return sum(cash / (1 + rate) ** year
               for year, cash in enumerate(cash_flows, 1))


def shareholder_value(dividends, year_five_equity, rate):
    assert len(dividends) == 5
    return pv(dividends, rate) + year_five_equity / (1 + rate) ** 5


def post_year_five_value(sales, margin, sales_growth, path, assumptions):
    """显性过渡期的经营现金现值加稳态剩余价值，均以第五年末为基准。"""
    discount_rate = path["discount_rate"]
    stable_growth = path["steady_growth"]
    assert discount_rate > stable_growth
    stable_margin = path["steady_nopat_margin"]
    capital_per_sales = (assumptions["marginal_growth_capital_per_sales"]
                         + path["incremental_working_capital_share"])
    capex_gap_share = (assumptions["maintenance_capex_share_revenue"]
                       - assumptions["dep_share_revenue"])

    def next_year(previous_sales, growth, nopat_margin):
        revenue = previous_sales * (1 + growth)
        capital = capital_per_sales * (revenue - previous_sales)
        return revenue, revenue * (nopat_margin - capex_gap_share) - capital

    cash = []
    for year in range(1, 6):
        transition = year / 5
        growth = sales_growth + (stable_growth - sales_growth) * transition
        current_margin = margin + (stable_margin - margin) * transition
        sales, free_cash = next_year(sales, growth, current_margin)
        cash.append(free_cash)
    _, steady_cash = next_year(sales, stable_growth, stable_margin)
    perpetuity = steady_cash / (discount_rate - stable_growth)
    discounted_perpetuity = perpetuity / (1 + discount_rate) ** 5
    return pv(cash, discount_rate) + discounted_perpetuity, discounted_perpetuity


def run_path(path, assumptions, facts, shares):
    dividends = path.get("cash_distributions", assumptions["common_base_dividends_per_share"])
    rate = path["discount_rate"]
    initial_cash = (
        facts["q3_cash_equivalents"] - facts["q3_short_debt"] - facts["q3_lease_debt"]
        - facts["q3_nonoperating_loan_payable"] - facts["h1_existing_capex_payable"]
        - facts["h1_unrecorded_capex_commitment"] - facts["h1_overseas_cash"]
        - facts["q3_minority_and_preferred"] - assumptions["opening_operating_cash_reserve"]
        - path["opening_friction_reserve"]
    )
    available_cash = initial_cash
    # 母公司单体Q3未披露。将已知集团H1→Q3现金下降压给母公司，保守预留全部
    # 集团经营现金底线及旧工程款。该预算不增加集团现金或母公司可分配利润。
    parent_cash = (facts["h1_parent_cash_equivalents"] + facts["q3_cash_equivalents"]
                   - facts["h1_group_cash_equivalents"] - assumptions["opening_operating_cash_reserve"]
                   - facts["h1_existing_capex_payable"] - facts["h1_unrecorded_capex_commitment"]
                   - facts["q3_short_debt"] - facts["q3_lease_debt"] - facts["q3_nonoperating_loan_payable"])
    parent_retained = facts["h1_parent_retained_earnings"]
    legal_reserve = facts["h1_parent_legal_reserve"]
    assert initial_cash >= 0
    hardware, cloud, other = (assumptions["fy2026_sales"][segment]
                              for segment in ("hardware", "cloud", "other"))
    revenue = hardware + cloud + other
    rows = []
    for i, year in enumerate(assumptions["forecast_years"]):
        hardware *= 1 + path["hardware_growth"][i]
        cloud *= 1 + path["cloud_growth"][i]
        previous_revenue = revenue
        revenue = hardware + cloud + other
        sales_increase = revenue - previous_revenue
        gross_profit = (hardware * path["hardware_gross_margin"][i]
                        + cloud * path["cloud_gross_margin"][i]
                        + other * assumptions["other_gross_margin"])
        nopat = (gross_profit - revenue * path["operating_expense_share"][i]) * (1 - path["effective_tax"])
        depreciation = revenue * assumptions["dep_share_revenue"]
        capex = (revenue * assumptions["maintenance_capex_share_revenue"]
                 + max(0, sales_increase) * assumptions["marginal_growth_capital_per_sales"]
                 + path["additional_capex"][i])
        working_capital = (sales_increase * path["incremental_working_capital_share"]
                           - path["inventory_cash_adjustments"][i])
        operating_cash = nopat + depreciation - capex - working_capital
        cash_dividend = dividends[i] * shares
        assert cash_dividend <= available_cash + operating_cash
        available_cash += operating_cash - cash_dividend

        # 子股息是内部付款。只进入母单体预算，合并现金流与利润均不增加。
        initial_profit = rows[0]["nopat"] if rows else nopat
        upstream_budget = (path["initial_annual_subsidiary_dividends"]
                           + max(0, nopat - initial_profit)
                           * assumptions["additional_upstream_share_of_incremental_profit"])
        upstream = min(upstream_budget, max(0, operating_cash)
                       * (1 - assumptions["parent_operating_cash_share"]))
        parent_income = nopat * assumptions["parent_operating_profit_share"] + upstream
        appropriation = min(max(0, parent_income) * assumptions["pct_annual_legal_reserve"],
                            max(0, facts["parent_share_capital"] / 2 - legal_reserve))
        legal_reserve += appropriation
        parent_retained += parent_income - appropriation - cash_dividend
        parent_cash += operating_cash * assumptions["parent_operating_cash_share"] + upstream - cash_dividend
        assert parent_retained >= 0 and parent_cash >= 0
        rows.append({
            "year": year, "hardware": hardware, "cloud": cloud, "sales": revenue, "nopat": nopat,
            "depreciation": depreciation, "capex": capex, "increase_working_capital": working_capital,
            "cash_before_dividend": operating_cash, "cash_dividend": cash_dividend,
            "closing_excess_cash": available_cash, "parent_closing_cash": parent_cash,
            "subsidiary_dividend_to_parent": upstream, "parent_available_retained_profit": parent_retained,
        })

    year_five = rows[-1]
    operating_value, steady_pv_y5 = post_year_five_value(
        revenue, year_five["nopat"] / revenue, revenue / rows[-2]["sales"] - 1, path, assumptions
    )
    assert isclose(available_cash, initial_cash + sum(
        row["cash_before_dividend"] - row["cash_dividend"] for row in rows), abs_tol=1e-9)
    realizable_cash = available_cash * path["excess_cash_realization_factor"]
    year_five_equity = (operating_value + realizable_cash) / shares
    value = shareholder_value(dividends, year_five_equity, rate)
    matrix_equity = (year_five["nopat"] * path["operating_profit_multiple"] + realizable_cash) / shares
    matrix_value = shareholder_value(dividends, matrix_equity, rate)
    return {
        "rate": rate, "initial_excess_cash": initial_cash, "five_annual_rows": rows,
        "terminal_operating_value": operating_value, "terminal_excess_cash": available_cash,
        "terminal_realizable_cash": realizable_cash,
        "year_five_equity_per_share": year_five_equity,
        "value_per_share": value, "matrix_value_per_share": matrix_value,
        "terminal_equity_pv_pct": year_five_equity / ((1 + rate) ** 5 * value),
        "perpetuity_pv_pct": steady_pv_y5 / (shares * (1 + rate) ** 5 * value),
    }


def rounded_tree(item):
    if isinstance(item, dict):
        return {key: rounded_tree(value) for key, value in item.items()}
    if isinstance(item, list):
        return [rounded_tree(value) for value in item]
    return round(item, 6) if isinstance(item, float) else item


def compute(data):
    facts, assumptions = data["facts"], data["assumptions"]
    shares = facts["shares_100m"] - facts["treasury_shares_100m"] + facts["incremental_dilution_100m"]
    paths = data["paths"]
    results = {name: run_path(path, assumptions, facts, shares) for name, path in paths.items()}
    scenario_names = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    scenario_values = {name: round(results[name]["value_per_share"], 2) for name in scenario_names}
    assert list(scenario_values.values()) == sorted(scenario_values.values())
    assert min(scenario_values.values()) >= 0
    base_low, base_high = results["base_low"], results["base_high"]
    dividends = assumptions["common_base_dividends_per_share"]
    formal_terminal = {key: round(row["year_five_equity_per_share"], 2)
                       for key, row in (("low", base_low), ("high", base_high))}
    for end, name in (("low", "base_low"), ("high", "base_high")):
        assert abs(shareholder_value(dividends, formal_terminal[end], results[name]["rate"])
                   - scenario_values[name]) <= 0.01

    sensitivity = {}
    for parameter, change in (("cloud_margin_down_5pp", -0.05), ("hardware_margin_down_3pp", -0.03),
                              ("extra_working_capital_300m_cny", -3), ("discount_rate_up_1pp", 0.01),
                              ("cash_realization_down_20pp", -0.20)):
        modified = deepcopy(paths["base_low"])
        if parameter == "cloud_margin_down_5pp":
            modified["cloud_gross_margin"] = [m + change for m in modified["cloud_gross_margin"]]
            modified["steady_nopat_margin"] += change * 0.29 * (1 - modified["effective_tax"])
        elif parameter == "hardware_margin_down_3pp":
            modified["hardware_gross_margin"] = [m + change for m in modified["hardware_gross_margin"]]
            modified["steady_nopat_margin"] += change * 0.71 * (1 - modified["effective_tax"])
        elif parameter == "extra_working_capital_300m_cny":
            modified["inventory_cash_adjustments"][0] += change
        elif parameter == "cash_realization_down_20pp":
            modified["excess_cash_realization_factor"] += change
        else:
            modified["discount_rate"] += change
        sensitivity[parameter] = run_path(modified, assumptions, facts, shares)["value_per_share"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "information_cutoff": data["information_cutoff"],
        "value_range": {"low": scenario_values["base_low"], "high": scenario_values["base_high"],
                        "currency": "CNY"},
        "scenarios": {"currency": "CNY", **scenario_values, "horizon_note": assumptions["scenario_note"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": dividends,
            "base_case_terminal_equity_value_range_per_share": {"year_5": formal_terminal},
        },
        "return_model_note": assumptions["formal_note"],
        "fully_diluted_shares_100m": shares,
        "accounting_profit_reference": {
            "2026": assumptions["reference_2026_reported_profit"],
            **{str(row["year"]): {
                "low": row["nopat"] + assumptions["reference_interest_profit"],
                "high": base_high["five_annual_rows"][i]["nopat"] + assumptions["reference_interest_profit"],
            } for i, row in enumerate(base_low["five_annual_rows"][:2])},
        },
        "sensitivity_base_low": sensitivity,
        "path_results": results,
    }


def self_test():
    # 同一正式函数：仅第一年收1.1、第5年收1.61051，按10%折现各为1元。
    assert isclose(shareholder_value([1.1, 0, 0, 0, 0], 1.61051, 0.10), 2)
    # 同一终值函数：100元收入、10%净经营利润率，零增长和增量投入时为100。
    path = {"discount_rate": 0.10, "steady_growth": 0, "steady_nopat_margin": 0.10,
            "incremental_working_capital_share": 0}
    assumptions = {"marginal_growth_capital_per_sales": 0, "maintenance_capex_share_revenue": 0.03,
                   "dep_share_revenue": 0.03}
    value, _ = post_year_five_value(100, 0.10, 0, path, assumptions)
    assert isclose(value, 100)


if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    self_test()
    inputs = json.loads((base / "2026-Q3-input.json").read_text(encoding="utf-8"))
    output = rounded_tree(compute(inputs))
    (base / "2026-Q3-output.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
