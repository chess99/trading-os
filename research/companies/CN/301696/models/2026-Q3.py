#!/usr/bin/env python3
"""三瑞智能 2026-Q3。金额用人民币百万元，股本用百万股。"""

import argparse
import json
from math import isclose
from pathlib import Path


def present_value(distributions, terminal, discount_rate):
    """每年年末分配，第五年末交割扣除该年股利后的权益。"""
    return sum(
        distribution / (1 + discount_rate) ** year
        for year, distribution in enumerate(distributions, 1)
    ) + terminal / (1 + discount_rate) ** len(distributions)


def award_ratio(growth, minimum, target):
    if growth < minimum:
        return 0.0
    return min(1.0, 0.6 + 0.4 * (growth - minimum) / (target - minimum))


def growth_cash(profit, revenue_growth, reinvestment_return):
    return profit * (1 - revenue_growth / reinvestment_return)


def transitional_value(path, revenue, operating_income, terminal_cash, shares):
    """预测第六至十年。利润率收敛，并支付增长所需再投资。"""
    start_margin = operating_income / revenue
    discount_rate = path["discount_rate"]
    reinvestment_return = path["steady_return_on_new_capital"]
    final_margin = path["steady_owner_margin"]
    annuity = 0.0
    for year, growth in enumerate(path["after_y5_revenue_growth"], 1):
        revenue *= 1 + growth
        margin = start_margin + (final_margin - start_margin) * year / 5
        income = revenue * margin
        owner_cash = growth_cash(income, growth, reinvestment_return)
        owner_cash -= revenue * path["maintenance_net_rate"]
        annuity += owner_cash / (1 + discount_rate) ** year

    steady_growth = path["steady_growth"]
    mature_revenue = revenue * (1 + steady_growth)
    mature_income = mature_revenue * final_margin
    steady_cash = (
        growth_cash(mature_income, steady_growth, reinvestment_return)
        - mature_revenue * path["maintenance_net_rate"]
    )
    perpetuity = steady_cash / (discount_rate - steady_growth)
    return (annuity + perpetuity / (1 + discount_rate) ** 5 + terminal_cash) / shares


def evaluate(data, path):
    q3 = data["reported_q3"]
    project = data["approved_project"]
    anchor = data["operating_anchor"]
    tax = anchor["normal_tax_rate"]
    shares = q3["opening_owned_shares"]
    funded_cash = q3["project_account_and_cash_management"]
    total_cash = (
        q3["cash"] + q3["trading_financial_assets"] + q3["estimated_large_deposits"]
        - q3["debt_and_leases"] - q3["minority_cash_exclusion_proxy"]
        - q3["other_restricted_cash_proxy"] - q3["operating_cash_reserve"]
    )
    opening_total_cash = total_cash
    parent_cash = (
        q3["parent_financial_assets_proxy"] - q3["parent_debt_proxy"]
        - q3["other_restricted_cash_proxy"] - q3["operating_cash_reserve"]
    )
    opening_parent_cash = parent_cash
    parent_retained = q3["parent_distributable_profit_proxy"]
    statutory_reserve = q3["parent_statutory_reserve"]
    new_capacity_anchor = (
        anchor["fy2026_revenue_estimate"] + anchor["new_capacity_revenue_reference"]
    )
    working_capital = q3["operating_working_capital"]
    ringfenced_working_capital = working_capital
    prior_revenue = anchor["fy2026_revenue_estimate"]
    scheduled_issue = 0.0
    rows = []

    assert isclose(
        project["budget"] - project["used_at_september"],
        project["remaining_physical_budget"] + project["remaining_incremental_research"]
        + project["remaining_working_capital_budget"],
    )
    for schedule in ("physical_schedule", "research_schedule", "working_capital_schedule"):
        assert isclose(sum(path[schedule]), 1)
    for index, year in enumerate(data["years"]):
        shares += scheduled_issue
        award_proceeds = scheduled_issue * anchor["adjusted_award_price"]
        revenue = path["revenue"][index]
        income = (
            revenue * (path["gross_margin"][index] - path["recurring_cost_ratio"][index])
            * (1 - tax) - path["minority_income"][index]
        )
        research = project["remaining_incremental_research"] * path["research_schedule"][index]
        reportable_operating_income = income - research * (1 - tax)
        physical = (
            project["remaining_physical_budget"] + path["program_overrun"]
        ) * path["physical_schedule"][index]
        working_budget = (
            project["remaining_working_capital_budget"] * path["working_capital_schedule"][index]
        )
        ringfenced_working_capital += working_budget
        new_working_capital = max(
            ringfenced_working_capital, revenue * path["working_capital_ratio"][index]
        )
        working_capital_added = new_working_capital - working_capital
        separate_capex = (
            max(0.0, revenue - prior_revenue) * path["other_growth_capex_rate"]
            + max(0.0, revenue - max(new_capacity_anchor, prior_revenue))
            * path["above_capacity_capex_rate"]
        )
        upkeep_over_depreciation = revenue * path["maintenance_net_rate"]
        operating_cash = (
            reportable_operating_income - working_capital_added - physical
            - separate_capex - upkeep_over_depreciation
        )
        # 专项周转金投入计入同一周转差额。项目实际总支出从现金扣除一次。
        funded_cash = max(0.0, funded_cash - physical - research - working_budget)
        # 母公司支付项目，亦可能通过专项借款拨给两个全资项目公司。
        parent_factor = path["parent_profit_factor"]
        parent_operating_cash = (
            parent_factor * (income - working_capital_added - separate_capex
                             - upkeep_over_depreciation)
            - research * (1 - tax) - physical
        )
        available_before_dividends = (
            min(total_cash + operating_cash, parent_cash + parent_operating_cash)
            + award_proceeds - funded_cash
        )

        # 以公告摊销上限预留会计费用。该费用只约束法定分红，现金与权益以归属实际稀释结算。
        parent_profit = (
            income * parent_factor - research * (1 - tax)
            - anchor["annual_award_expenses_ceiling"][index]
        )
        reserve_added = min(max(0.0, parent_profit * 0.1), max(0.0, 0.5 * shares - statutory_reserve))
        statutory_reserve += reserve_added
        parent_retained += parent_profit - reserve_added
        distributions = min(
            path["per_share_distribution_plan"][index] * shares,
            parent_retained,
            max(0.0, parent_profit) * path["payout_cap_ratio"],
            max(0.0, available_before_dividends),
        )
        total_cash += operating_cash + award_proceeds - distributions
        parent_cash += parent_operating_cash + award_proceeds - distributions
        parent_retained -= distributions
        assert parent_retained >= 0
        assert total_cash >= parent_cash >= funded_cash

        scheduled_issue = 0.0
        if index < len(anchor["award_weights"]):
            minimum, target = anchor["award_bands"][index]
            sales_growth = revenue / anchor["fy2026_revenue_estimate"] - 1
            income_growth = reportable_operating_income / anchor["fy2026_qualifying_income_estimate"] - 1
            vested = max(
                award_ratio(sales_growth, minimum, target),
                award_ratio(income_growth, minimum, target),
            )
            scheduled_issue = anchor["first_award_shares"] * anchor["award_weights"][index] * vested

        rows.append({
            "year": year,
            "revenue": revenue,
            "owner_normalized_net_profit_before_program_research": income,
            "owner_net_profit_after_program_research": reportable_operating_income,
            "project_physical_outlay": physical,
            "project_research_outlay_before_tax": research,
            "working_capital_added": working_capital_added,
            "other_growth_capex_and_net_maintenance": separate_capex + upkeep_over_depreciation,
            "operating_cash_after_investment": operating_cash,
            "funded_cash_end": funded_cash,
            "award_proceeds": award_proceeds,
            "shares": shares,
            "dividends_total": distributions,
            "dividends_per_share": round(distributions / shares, 6),
            "parent_retained_end": parent_retained,
            "parent_operating_cash": parent_operating_cash,
            "parent_cash_end": parent_cash,
            "statutory_reserve_end": statutory_reserve,
            "total_cash_end": total_cash,
        })
        working_capital = new_working_capital
        prior_revenue = revenue

    cash_reconstructed = opening_total_cash + sum(
        row["operating_cash_after_investment"] + row["award_proceeds"] - row["dividends_total"]
        for row in rows
    )
    assert isclose(total_cash, cash_reconstructed)
    assert isclose(parent_cash, opening_parent_cash + sum(
        row["parent_operating_cash"] + row["award_proceeds"] - row["dividends_total"]
        for row in rows
    ))
    assert funded_cash == 0.0
    assert shares <= q3["opening_owned_shares"] + anchor["first_award_shares"]
    distributions_per_share = [row["dividends_per_share"] for row in rows]
    distributable_cash = (
        parent_cash - funded_cash + (total_cash - parent_cash) * path["subsidiary_cash_realization"]
    )
    terminal = transitional_value(path, revenue, income, distributable_cash, shares)
    terminal_alternative = (income * path["exit_multiple"] + distributable_cash) / shares
    terminal = round(terminal, 6)
    terminal_alternative = round(terminal_alternative, 6)
    discount_rate = path["discount_rate"]
    value = present_value(distributions_per_share, terminal, discount_rate)
    alternative_value = present_value(distributions_per_share, terminal_alternative, discount_rate)
    return {
        "discount_rate": discount_rate,
        "exit_multiple": path["exit_multiple"],
        "distributions_per_share": distributions_per_share,
        "terminal_per_share": terminal,
        "present_value_per_share": round(value, 2),
        "terminal_pv_share": terminal / (1 + discount_rate) ** len(rows) / value,
        "alternative_terminal_per_share": terminal_alternative,
        "alternative_present_value_per_share": round(alternative_value, 2),
        "opening_cash_after_reserves": opening_total_cash,
        "opening_parent_cash_after_reserves": opening_parent_cash,
        "terminal_cash_after_upstream_friction": distributable_cash,
        "annual": [
            {key: round(value, 6) for key, value in row.items()} for row in rows
        ],
    }


def calculate(data):
    assert isclose(present_value([110, 121, 0, 0, 0], 161.051, 0.1), 300)
    assert isclose(growth_cash(100, 0.04, 0.16), 75)
    assert isclose(award_ratio(0.35, 0.2, 0.5), 0.8)

    paths = {name: evaluate(data, path) for name, path in data["paths"].items()}
    values = {name: row["present_value_per_share"] for name, row in paths.items()}
    scenario_order = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    scenario_values = [values[name] for name in scenario_order]
    assert scenario_values == sorted(scenario_values)
    assert scenario_values[0] >= 0
    low, high = paths["base_low"], paths["base_high"]
    assert low["distributions_per_share"] == high["distributions_per_share"]
    assert high["terminal_per_share"] > low["terminal_per_share"]

    central_path = data["paths"]["base_low"]
    margin_stress = {
        **central_path,
        "gross_margin": [margin - 0.03 for margin in central_path["gross_margin"]],
        "steady_owner_margin": central_path["steady_owner_margin"]
        - 0.03 * (1 - data["operating_anchor"]["normal_tax_rate"]),
    }
    cost_stress = {**central_path, "program_overrun": central_path["program_overrun"] + 100}
    q3 = data["reported_q3"]
    deposits_stress = {**data, "reported_q3": {**q3, "estimated_large_deposits": 0}}
    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["model_as_of"],
            "base_case_distributions_per_share": low["distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["terminal_per_share"], "high": high["terminal_per_share"]}
            },
        },
        "scenarios": {
            "currency": "CNY",
            **values,
            "horizon_note": "2027—2031年五笔分配及第五年末普通股权益折现。结构情景反映贸易商订单和报价长期转弱，周期情景延迟投产与需求修复，较乐观情景要求直销复购和新增项目回报同步提高。",
        },
        "return_model_note": "2027—2031年每股分配采用同一基准路径，受母公司留存、当期利润及可动用现金约束。第五年权益为第六至十年及稳态经营现金折现，加上扣除项目投入和已派股利、按主体约束调整后的剩余资金。股权激励按业绩归属并计入缴款。2026年已派股利和现金管理收益均未当作未来经营分配。",
        "paths": paths,
        "base_low_sensitivities_per_share": {
            "gross_margin_down_3_points": evaluate(data, margin_stress)["present_value_per_share"],
            "physical_spend_up_100_cny_million": evaluate(data, cost_stress)["present_value_per_share"],
            "exclude_large_deposits": evaluate(deposits_stress, central_path)["present_value_per_share"],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("2026-Q3-output.json"))
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    result = calculate(data)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
