#!/usr/bin/env python3
"""威胜信息普通股现金模型，计算金额人民币百万元、股本百万股。"""

import argparse
import json
from dataclasses import asdict, dataclass, replace
from math import isclose
from pathlib import Path


@dataclass(frozen=True)
class Balance:
    working_capital: float
    fixed_capital: float
    parent_cash: float
    subsidiary_cash: float
    parent_earnings: float


@dataclass(frozen=True)
class Budget:
    domestic: float
    foreign: float
    domestic_margin: float
    foreign_margin: float
    rd_ratio: float
    other_operating_cost_ratio: float
    working_capital: float
    fixed_capital: float


def present_value(payments, terminal, rate):
    return sum(payment / (1 + rate) ** t for t, payment in enumerate(payments, 1)) + (
        terminal / (1 + rate) ** len(payments)
    )


def opening_balance(a):
    post_q3_cost = a["november_buyback_august_plan_cost"] - a["q3_buyback_august_plan_cost"]
    post_h1_cost = (
        a["july_completed_program_cost"] - a["july_program_paid_by_h1"]
        + a["november_buyback_august_plan_cost"]
    )
    remaining_cash = (
        a["cash_and_equivalents"] + a["structured_deposits"] + a["short_term_deposits"]
        + a["long_term_deposits_h1_inherited"] - post_q3_cost - a["lease_debt"]
        - a["minority_equity"] - a["preferred_equity"] - a["operating_cash_reserve"]
    )
    parent_cash = a["h1_parent_cash_equivalents"] - post_h1_cost - a["parent_cash_reserve_part_of_group"]
    working_capital = sum(a["nw_capital_assets"].values()) - sum(a["nw_capital_liabilities"].values())
    fixed_capital = sum(a["productive_assets"].values())
    balance = Balance(working_capital, fixed_capital, parent_cash, remaining_cash - parent_cash,
                      a["parent_legal_earnings_budget"])
    assert 0 <= parent_cash <= remaining_cash
    assert a["common_book_equity"] > 0
    assert isclose(a["h1_parent_statutory_reserve"], a["legal_shares"] * 0.5)
    assert a["h1_parent_retained_earnings"] >= a["parent_legal_earnings_budget"]
    treasury = (
        a["q3_treasury_shares"] + a["november_buyback_august_plan_shares"]
        - a["q3_buyback_august_plan_shares"]
    )
    return balance, {
        **asdict(balance),
        "post_h1_buyback_cash": post_h1_cost,
        "post_q3_buyback_cash": post_q3_cost,
        "cash_excluded_from_equivalents": a["cash_reported"] - a["cash_and_equivalents"],
        "cash_and_deposits_after_buyback": remaining_cash + a["operating_cash_reserve"] + a["lease_debt"],
        "group_excess_cash": remaining_cash,
        "treasury_shares_rollforward": treasury,
        "currently_cash_eligible_shares_estimate": a["legal_shares"] - treasury,
        "full_diluted_shares": a["legal_shares"],
    }


def operate(balance, budget, assumptions):
    revenue = budget.domestic + budget.foreign
    gross_profit = budget.domestic * budget.domestic_margin + budget.foreign * budget.foreign_margin
    operating_profit = gross_profit - revenue * (budget.rd_ratio + budget.other_operating_cost_ratio)
    nopat = operating_profit * (1 - assumptions["tax_rate"])
    depreciation = balance.fixed_capital * assumptions["depreciation_pct_of_opening_fixed_capital"]
    capex = depreciation + budget.fixed_capital - balance.fixed_capital
    working_investment = budget.working_capital - balance.working_capital
    free_cash = nopat + depreciation - capex - working_investment
    assert capex >= 0
    assert isclose(balance.fixed_capital + capex - depreciation, budget.fixed_capital)
    return {
        "revenue": revenue, "gross_margin": gross_profit / revenue, "operating_profit": operating_profit,
        "nopat": nopat, "depreciation": depreciation, "capex": capex, "working_investment": working_investment,
        "fcfe": free_cash,
    }


def distribute(balance, budget, operating, case, yield_rate, transition):
    free_cash = operating["fcfe"]
    subsidiary_flow = free_cash * (1 - case["parent_fcfe_share"])
    parent_flow = free_cash - subsidiary_flow
    parent_interest = balance.parent_cash * yield_rate
    subsidiary_interest = balance.subsidiary_cash * yield_rate
    subsidiary_cash_before_transfer = balance.subsidiary_cash + subsidiary_flow + subsidiary_interest
    upstream = min(max(subsidiary_flow, 0) * case["subsidiary_upstream_rate"],
                   max(subsidiary_cash_before_transfer, 0))
    parent_cash_before_distribution = balance.parent_cash + parent_flow + parent_interest + upstream
    parent_earnings_before_distribution = (
        balance.parent_earnings + operating["nopat"] * case["parent_income_share"]
        + parent_interest + upstream
    )
    target = (
        free_cash * case["transition_payout_of_fcfe"] if transition
        else operating["nopat"] * case["dividend_payout_rate"]
    )
    collection_fraction = case.get("parent_collection_before_payment", 1)
    assert 0 <= collection_fraction <= 1
    payment_date_cash = (parent_cash_before_distribution
                         - (max(parent_flow, 0) + upstream + parent_interest) * (1 - collection_fraction))
    dividend = max(0, min(target, max(free_cash, 0), payment_date_cash, parent_earnings_before_distribution))
    end = Balance(budget.working_capital, budget.fixed_capital,
                  parent_cash_before_distribution - dividend,
                  subsidiary_cash_before_transfer - upstream,
                  parent_earnings_before_distribution - dividend)
    assert min(end.parent_cash, end.subsidiary_cash, end.parent_earnings) >= 0
    assert isclose(end.parent_cash + end.subsidiary_cash,
                   balance.parent_cash + balance.subsidiary_cash + free_cash + parent_interest
                   + subsidiary_interest - dividend)
    return end, {**operating, **asdict(end), "dividends": dividend, "subsidiary_upstream": upstream}


def advance_budget(last, case, rate_domestic, rate_foreign, fraction):
    domestic = last.domestic * (1 + rate_domestic)
    foreign = last.foreign * (1 + rate_foreign)
    revenue = domestic + foreign
    old_revenue = last.domestic + last.foreign
    working_ratio = last.working_capital / old_revenue
    fixed_ratio = last.fixed_capital / old_revenue
    working_ratio += (case["steady_net_working_capital_to_sales"] - working_ratio) * fraction
    fixed_ratio += (case["steady_fixed_capital_to_sales"] - fixed_ratio) * fraction
    adjusted_margins = {}
    for name, steady_value in case["steady_margins"].items():
        last_value = getattr(last, name)
        adjusted_margins[name] = last_value + (steady_value - last_value) * fraction
    return replace(last, domestic=domestic, foreign=foreign,
                   working_capital=revenue * working_ratio, fixed_capital=revenue * fixed_ratio,
                   **adjusted_margins)


def replay(start, case, assumptions):
    periods = []
    balance = start
    budgets = [Budget(**{key: case[key][year] for key in Budget.__annotations__}) for year in range(5)]
    for budget in budgets:
        operating = operate(balance, budget, assumptions)
        balance, row = distribute(balance, budget, operating, case, assumptions["cash_yield_after_tax"], False)
        periods.append(row)

    earlier, last = budgets[-2:]
    initial_domestic_growth = last.domestic / earlier.domestic - 1
    initial_foreign_growth = last.foreign / earlier.foreign - 1
    steady_growth = case.get("steady_growth", assumptions["steady_growth"])
    transition = assumptions["transition_years"]
    for offset in range(1, transition + 1):
        domestic_growth = steady_growth + (initial_domestic_growth - steady_growth) * (1 - offset / transition)
        foreign_growth = steady_growth + (initial_foreign_growth - steady_growth) * (1 - offset / transition)
        last = advance_budget(last, case, domestic_growth, foreign_growth, 1 / (transition - offset + 1))
        operating = operate(balance, last, assumptions)
        balance, row = distribute(balance, last, operating, case, assumptions["cash_yield_after_tax"], True)
        periods.append(row)

    steady = advance_budget(last, case, steady_growth, steady_growth, 1)
    steady_operating = operate(balance, steady, assumptions)
    return periods, steady_operating, steady_growth


def surplus_cash(row, case):
    return row["parent_cash"] + row["subsidiary_cash"] * case["cash_recovery"]


def estimate(start, case, assumptions, shares):
    rows, steady_operating, steady_growth = replay(start, case, assumptions)
    distributions = [row["dividends"] / shares for row in rows[:5]]
    later_distributions = [row["dividends"] / shares for row in rows[5:]]
    terminal_fcfe = steady_operating["fcfe"] * case["persistent_access_rate"]
    terminal_window = []
    for rate in case["discount_rates"]:
        assert rate > steady_growth
        perpetuity = terminal_fcfe / (rate - steady_growth) / shares
        last_year_equity = perpetuity + surplus_cash(rows[-1], case) / shares
        year_five = present_value(later_distributions, last_year_equity, rate)
        current = present_value(distributions, year_five, rate)
        assert isclose(current, present_value(distributions + later_distributions, last_year_equity, rate))
        terminal_window.append({
            "discount_rate": rate, "year_5_equity_per_share": year_five, "current_per_share": current,
            "year_5_equity_pv_weight": year_five / (1 + rate) ** 5 / current,
            "steady_operating_value_pv_weight": perpetuity / (1 + rate) ** len(rows) / current,
        })
    return {
        "five_year_rows": [{**row, "domestic_revenue": case["domestic"][i], "foreign_revenue": case["foreign"][i]}
                           for i, row in enumerate(rows[:5])],
        "five_distributions_per_share": distributions,
        "endpoints": terminal_window,
        "terminal_bridge": {
            "year_10_revenue": rows[-1]["revenue"],
            "year_10_recoverable_retained_cash": surplus_cash(rows[-1], case),
            "year_11_nopat": steady_operating["nopat"],
            "year_11_capex": steady_operating["capex"],
            "year_11_working_investment": steady_operating["working_investment"],
            "year_11_fcfe_unadjusted": steady_operating["fcfe"],
            "year_11_owner_fcfe": terminal_fcfe,
            "steady_growth": steady_growth,
        },
    }


def hand_test():
    opening = Balance(90, 100, 12, 45, 70)
    budget = Budget(200, 0, 0.30, 0, 0.05, 0.05, 95, 105)
    assumptions = {"tax_rate": 0.25, "depreciation_pct_of_opening_fixed_capital": 0.10}
    case = {"parent_fcfe_share": 0.5, "parent_income_share": 0.5,
            "subsidiary_upstream_rate": 0.4, "dividend_payout_rate": 0.5}
    operations = operate(opening, budget, assumptions)
    end, row = distribute(opening, budget, operations, case, 0, False)
    assert operations["nopat"] == 30
    assert operations["fcfe"] == 20  # 30 + 10折旧 − 15购建 − 5营运资本
    assert row["dividends"] == 15 and row["subsidiary_upstream"] == 4
    assert end == Balance(95, 105, 11, 51, 74)
    assert isclose(present_value([1, 1], 11, 0.1), 10.826446280991735)


def calculate(data):
    hand_test()
    start, bridge = opening_balance(data["opening"])
    shares = bridge["full_diluted_shares"]
    a = data["forecast"]
    cases = {name: estimate(start, a[name], a, shares) for name in (
        "structural_bear", "cyclical_bear", "base", "bull"
    )}
    base = cases["base"]
    low, high = base["endpoints"]
    value = {"currency": "CNY", "low": low["current_per_share"], "high": high["current_per_share"]}
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": data["as_of"],
        "base_case_distributions_per_share": base["five_distributions_per_share"],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {"low": low["year_5_equity_per_share"], "high": high["year_5_equity_per_share"]}
        },
    }
    scenarios = {
        "currency": "CNY",
        "structural_bear": cases["structural_bear"]["endpoints"][0]["current_per_share"],
        "cyclical_bear": cases["cyclical_bear"]["endpoints"][0]["current_per_share"],
        "base_low": value["low"], "base_high": value["high"],
        "bull": cases["bull"]["endpoints"][0]["current_per_share"],
        "horizon_note": "各档使用相同起点、完全稀释股数和权益桥；订单验收、利润率、营运资本、资本开支和上划同步变化。结构性不利按集采份额与定价长期受损建模，周期性弱保留国内准入并允许交付恢复。",
    }
    anchors = [scenarios[field] for field in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert anchors == sorted(anchors) and anchors[0] >= 0

    end = base["five_year_rows"][-1]
    second = []
    assert len(base["endpoints"]) == len(a["base"]["method_two_multiples"])
    for entry, multiple in zip(base["endpoints"], a["base"]["method_two_multiples"]):
        year_five = (end["nopat"] * multiple + surplus_cash(end, a["base"])) / shares
        second.append({
            "multiple": multiple, "year_5_equity_per_share": year_five,
            "current_per_share": present_value(base["five_distributions_per_share"], year_five, entry["discount_rate"]),
        })
    tests = {
        "较基准多占用期末100百万元营运资本": {**a["base"], "working_capital": [
            amount + 100 for amount in a["base"]["working_capital"]
        ], "steady_net_working_capital_to_sales": a["base"]["steady_net_working_capital_to_sales"] + 0.025},
        "基准国内毛利率各年及稳态下降2个百分点": {
            **a["base"], "domestic_margin": [margin - 0.02 for margin in a["base"]["domestic_margin"]],
            "steady_margins": {
                **a["base"]["steady_margins"],
                "domestic_margin": a["base"]["steady_margins"]["domestic_margin"] - 0.02,
            },
        },
    }
    sensitivity = {name: estimate(start, case, a, shares)["endpoints"][0]["current_per_share"]
                   for name, case in tests.items()}
    no_upstream = estimate(start, {**a["base"], "subsidiary_upstream_rate": 0}, a, shares)
    sensitivity["显性期无子公司上划"] = {
        "first_five_distributions": no_upstream["five_distributions_per_share"],
        "current_low_per_share": no_upstream["endpoints"][0]["current_per_share"],
    }
    early_payment = estimate(start, {
        **a["base"], "subsidiary_upstream_rate": 0, "parent_collection_before_payment": 0.35
    }, a, shares)
    sensitivity["分配日前母公司只收到35%全年自由现金且子公司不上划"] = {
        "first_five_distributions": early_payment["five_distributions_per_share"],
        "current_low_per_share": early_payment["endpoints"][0]["current_per_share"],
    }
    sensitivity["存单完全排除"] = estimate(
        replace(start, subsidiary_cash=start.subsidiary_cash - data["opening"]["long_term_deposits_h1_inherited"]),
        a["base"], a, shares
    )["endpoints"][0]["current_per_share"]
    note = (
        "按4.917亿完全稀释股计算，两端使用同一五笔普通股分红和各自第五年末权益，"
        "以10.75%/9.50%复算，五年后含渐进收敛及留存现金。母公司现金按半年报、已完成回购"
        "和运营留存估算，法定利润与母公司经营现金必须同时覆盖分红，预测未将激励回购当作净注销。"
    )
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "value_range": value,
        "return_model": return_model, "scenarios": scenarios, "return_model_note": note,
        "opening_common_equity_bridge": bridge, "paths": cases, "method_two": second, "sensitivity": sensitivity,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text(encoding="utf-8")))
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
