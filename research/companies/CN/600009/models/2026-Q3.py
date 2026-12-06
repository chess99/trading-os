#!/usr/bin/env python3
"""上海机场普通股现金模型。运行 python 2026-Q3.py 生成同期输出。"""
import argparse
from copy import deepcopy
import json
from math import isclose
from pathlib import Path

PERIOD = "2026-Q3"
SCENARIOS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
YEARLY_FIELDS = (
    "old_revenue", "duty_free", "new_revenue", "old_rent", "new_rent",
    "maintenance", "growth_capex", "depreciation", "associate_dividend",
    "associate_earnings", "minority_cash", "financing",
)


def present_value(cash, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1)) + (
        terminal / (1 + rate) ** len(cash)
    )


def year_cash(items, previous_revenue, params, scenario):
    revenue = items["old_revenue"] + items["duty_free"] + items["new_revenue"]
    earnings_before_rent = (
        items["old_revenue"] * scenario["old_margin"]
        + items["duty_free"] * params["duty_free_cash_margin"]
        + items["new_revenue"] * scenario["new_margin"]
    )
    rent = items["old_rent"] + items["new_rent"]
    earnings_before_tax = earnings_before_rent - rent - items["depreciation"] - items["financing"]
    cash_taxes = max(0, earnings_before_tax) * params["corporate_tax_rate"]
    working_capital = max(0, revenue - previous_revenue) * params["working_capital_ratio_to_positive_revenue_growth"]
    common_operating_cash = (
        earnings_before_rent - rent - cash_taxes - working_capital
        + items["associate_dividend"] - items["minority_cash"] - items["financing"]
    )
    common_earnings = earnings_before_tax - cash_taxes + items["associate_earnings"] - items["minority_cash"]
    common_free_cash = common_operating_cash - items["maintenance"] - items["growth_capex"]
    return {
        "revenue": revenue, "earnings_before_rent": earnings_before_rent, "cash_rent": rent,
        "cash_taxes": cash_taxes, "working_capital": working_capital,
        "common_operating_cash": common_operating_cash, "common_earnings": common_earnings,
        "common_free_cash": common_free_cash,
    }


def next_year(previous, scenario, year, first_transition_year):
    projected = dict(previous)
    projected["old_revenue"] *= 1 + scenario["future_old_growth"]
    projected["new_revenue"] *= 1 + scenario["future_new_growth"]
    projected["duty_free"] *= 1 + scenario["future_old_growth"]
    if year == 2034:
        projected["duty_free"] *= scenario["duty_rebid_factor"]
    for key in ("old_rent", "new_rent", "maintenance", "depreciation", "minority_cash"):
        projected[key] *= 1 + scenario["future_cost_growth"]
    for key in ("associate_dividend", "associate_earnings"):
        projected[key] *= 1 + scenario["future_old_growth"]
    projected["growth_capex"] = scenario["future_growth_capex"] * (
        1 + scenario["future_cost_growth"]
    ) ** (year - first_transition_year)
    return projected


def evaluate(scenario, params, years, transition_years, opening_cash, shares):
    rate, growth = scenario["rate"], scenario["g"]
    assert 0 <= growth < rate
    distributions = scenario.get("distributions", params["common_distributions_base"])
    assert len(distributions) == len(years) == 5
    previous_revenue = params["opening_annualized_revenue"]
    cash = opening_cash
    trace = []
    for index, year in enumerate(years):
        items = {key: scenario[key][index] for key in YEARLY_FIELDS}
        row = year_cash(items, previous_revenue, params, scenario)
        paid = distributions[index] * shares
        cash += row["common_free_cash"] - paid
        assert cash >= 0, f"{year} 年分派侵蚀母公司运行现金储备"
        trace.append({"year": year, **row, **items, "dividend_pool": paid, "undistributed_available_cash": cash})
        previous_revenue = row["revenue"]
    year_five_cash = cash

    future_flow = []
    for year in transition_years:
        items = next_year(items, scenario, year, transition_years[0])
        row = year_cash(items, previous_revenue, params, scenario)
        future_flow.append(row["common_free_cash"])
        previous_revenue = row["revenue"]
    steady_value = future_flow[-1] * (1 + growth) / (rate - growth)
    terminal_operating_value = present_value(future_flow, steady_value, rate)
    assert terminal_operating_value > 0
    terminal = (terminal_operating_value + year_five_cash) / shares
    value = present_value(distributions, terminal, rate)
    earnings_terminal = (trace[-1]["common_earnings"] * scenario["multiple"] + year_five_cash) / shares
    earnings_value = present_value(distributions, earnings_terminal, rate)
    assert isclose(
        year_five_cash, opening_cash + sum(row["common_free_cash"] - row["dividend_pool"] for row in trace)
    )
    assert isclose(terminal * shares, terminal_operating_value + year_five_cash)
    assert isclose(value, present_value(distributions, terminal, rate))
    return {
        "present_value_per_share": value,
        "earnings_cross_check_per_share": earnings_value,
        "terminal_per_share": terminal,
        "terminal_present_value_weight": terminal / (1 + rate) ** 5 / value,
        "discount_rate": rate,
        "steady_nominal_cash_growth": growth,
        "steady_cash_flow": future_flow[-1],
        "terminal_operating_value": terminal_operating_value,
        "year_5_excess_cash": year_five_cash,
        "earnings_multiple": scenario["multiple"],
        "distributions": distributions,
        "years_6_to_10_common_free_cash": future_flow,
        "annual": trace,
    }


def check_calculation():
    assert isclose(present_value([1, 1], 12.1, 0.10), 10 + 1 / 1.1 + 1 / 1.21)
    items = {
        "old_revenue": 100, "duty_free": 0, "new_revenue": 0, "old_rent": 10, "new_rent": 0,
        "maintenance": 8, "growth_capex": 2, "depreciation": 10, "associate_dividend": 2,
        "associate_earnings": 4, "minority_cash": 1, "financing": 0,
    }
    result = year_cash(items, 100, {
        "duty_free_cash_margin": 1, "corporate_tax_rate": .25,
        "working_capital_ratio_to_positive_revenue_growth": 0,
    }, {"old_margin": .50, "new_margin": .50})
    # 租前50，租金10，折旧10，税金7.5，收联营2，减少数1和资本支出10。
    assert result["common_free_cash"] == 23.5


def run(inputs):
    check_calculation()
    params = inputs["model_assumptions"]
    facts = inputs["facts"]
    shares = facts["shares_issued"] / 100_000_000
    opening_cash = (
        facts["parent_cash_equivalents_q3"] + facts["parent_trading_assets_q3"]
        - facts["group_financial_debt_q3"] - params["minimum_mother_operating_cash"]
        - params["parent_rent_related_notes_payable_q3"] - params["old_construction_payables_budget"]
        - params["committed_aerospace_fund_reserve"] - params["additional_parent_liquidity_haircut"]
        + params["q4_net_cash_adjustment_unobserved"]
    )
    years = params["year_labels"]
    future_years = inputs["transition_assumptions"]["years"]
    evaluated = {
        key: evaluate(inputs["scenarios"][key], params, years, future_years, opening_cash, shares)
        for key in SCENARIOS
    }
    points = [round(evaluated[key]["present_value_per_share"], 2) for key in SCENARIOS]
    assert 0 <= points[0] and points == sorted(points)
    low, high = evaluated["base_low"], evaluated["base_high"]
    assert low["distributions"] == high["distributions"] == params["common_distributions_base"]
    terminal = {"low": round(low["terminal_per_share"], 6), "high": round(high["terminal_per_share"], 6)}
    for i, res in enumerate((low, high), 2):
        endpoint = terminal["low" if i == 2 else "high"]
        assert round(present_value(res["distributions"], endpoint, res["discount_rate"]), 2) == points[i]

    base = inputs["scenarios"]["base_low"]
    sensitivities = {}
    for label, field, adjustment, start in (
        ("t3_extra_rent", "new_rent", 3, 2),
        ("maintenance", "maintenance", 3, 0),
        ("duty_free", "duty_free", 2, 0),
        ("associate_cash", "associate_dividend", -3, 2),
    ):
        perturbed = deepcopy(base)
        perturbed[field] = [value + (adjustment if i >= start else 0) for i, value in enumerate(base[field])]
        res = evaluate(perturbed, params, years, future_years, opening_cash, shares)
        sensitivities[label] = round(res["present_value_per_share"] - low["present_value_per_share"], 2)

    return {
        "symbol": inputs["symbol"], "report_period": inputs["report_period"],
        "information_cutoff": inputs["information_cutoff"],
        "value_range": {"low": points[2], "high": points[3], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": params["common_distributions_base"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
        },
        "return_model_note": "以24.8831亿股全稀释口径，基准两端采用同一五笔税前每股现金分配，分别折现8.75%和8.25%。第5年末权益由第6—10年普通股经营净现金、之后稳态现金及第5年末未分配可用现金组成。集团租赁通过实际租金、联营通过现金股利、少数权益通过归属扣减计量。",
        "decision_profile": {
            "track": "compounder", "valuation_framework": "dividend_dcf_v1",
            "industry_topic": "transport-logistics", "business_quality": "B",
            "capital_allocation": "medium", "predictability": "medium", "downside_risk": "medium",
            "exposure_tags": ["国际航空客流", "口岸免税", "机场扩建", "关联租赁", "国际航空货运"],
            "thesis_breakers": [
                "浦东国际及港澳台客流连续两个季度同比下降超过5%，且年度免税经营权收入低于9亿元",
                "T3主体启用延后至2030年末以后，或主要资产合同的年度新增固定现金租金达到11亿元且未带来同量级新增经营贡献",
                "年度经营现金扣付现租赁及维护资本后连续两年低于12亿元，并出现母公司现金分配依赖新增净借款"
            ],
            "variant_view": "截至12月4日可查的八家机构预计2027年归母净利润均值29.21亿元，基准正常化为25—27亿元，差异主要来自航油利润正常化及剔除存款利息。免税回升与新航站楼投用后，仍须扣新增租金和维护支出。",
            "execution_notes": {
                "liquidity_tier": "medium",
                "unlock_or_overhang_note": "截至12月4日20个交易日日均成交额2.51亿元。机场集团持股58.39%，2026年10月26日已流通激励股314.44万股，后续6—12个月关注激励考核解禁、关联租金及政策事件对应的流动性变化。",
                "southbound_inclusion_risk": "unavailable",
            },
        },
        "scenarios": {
            "currency": "CNY", **dict(zip(SCENARIOS, points)),
            "horizon_note": "结构情景施加持续租金与低变现压力，周期情景保留长期双场网络并推迟修复。基准两端同五笔股东实际分配，调整T3收入、存量现金效率和贴现率，乐观情景包含配对扩建投入。",
        },
        "capital_return_profile": {
            "annual_net_buyback_per_share": 0.0,
            "southbound_dividend_tax_rate": None,
            "note": "内地A股税前普通股分红。限制性股票的定向回购注销不作为常规资本回报，已授予激励股含于总股本。",
        },
        "opening_excess_cash": round(opening_cash, 4),
        "diluted_shares": facts["shares_issued"],
        "scenario_detail": evaluated,
        "base_low_sensitivity_per_share": sensitivities,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name(f"{PERIOD}-input.json"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name(f"{PERIOD}-output.json"))
    args = parser.parse_args()
    result = run(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
