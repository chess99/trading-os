"""上港集团普通股现金与权益。金额均为亿元人民币，股数以亿股计。"""

import argparse
import json
import math
from copy import deepcopy
from pathlib import Path


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def continuing_value(explicit_cash, next_cash, rate, growth):
    return present_value(explicit_cash, rate) + next_cash / (rate - growth) / (1 + rate) ** len(explicit_cash)


def forecast_operating_cash(data, scenario):
    common = data["assumptions"]
    project = scenario["project_spending"]
    project_capital = common["opening_project_common_capital"]
    revenue = scenario["starting_revenue"]
    previous_revenue = common["prior_core_revenue"]
    previous_project_nopat = 0
    rows = []
    for index in range(11):
        if index > 0:
            revenue *= 1 + scenario["growth"][min(index - 1, 4)]
        year = index + 1
        margin = scenario["core_pre_rent_margin"][min(index, 5)]
        rent = scenario["rent"] * (1 + scenario["terminal_growth"]) ** index
        operating_tax = 1 - common["operating_tax"]
        existing_ebit = (revenue * margin - rent) * common["core_common_share"]
        project_spend = project[index] if index < len(project) else 0
        project_nopat = project_capital * scenario["project_roic"] * scenario["project_utilization"][index]
        if index == 10:
            project_nopat = previous_project_nopat * (1 + scenario["terminal_growth"])
        nopat = existing_ebit * operating_tax + project_nopat
        depreciation = revenue * common["core_nonlease_da_ratio"]
        maintenance = depreciation * scenario["maintenance_factor"]
        nwc = (revenue - previous_revenue) * common["nwc_per_revenue"]
        other_growth_capex = max(0, revenue - previous_revenue) * common["growth_capex_per_revenue"]
        # 建设期完结后，成熟的新码头也要投入资本以支撑永续现金增长。
        project_renewal = max(0, project_nopat - previous_project_nopat) / scenario["project_roic"] if index >= 8 else 0
        core_cash = nopat + depreciation - maintenance - nwc - other_growth_capex - project_renewal
        assert math.isclose(core_cash + maintenance + nwc + other_growth_capex + project_renewal,
                            nopat + depreciation, abs_tol=1e-10)
        project_capital += project_spend
        fund_cash = scenario["fund_releases"][index] if index < 5 else 0
        development_cash = scenario["development_cash"][index] if index < 5 else 0
        associate_cash = sum(scenario["associate_paid_cash"]) * scenario["associate_cycle"][min(index, 4)]
        ship_cash = scenario["ship_paid_cash"][min(index, 4)] * data["facts"]["jinjiang_effective_share"]
        property_rent = scenario["property_net_rent"]
        if index >= 5:
            post_five_growth = (1 + scenario["terminal_growth"]) ** (year - 5)
            associate_cash *= post_five_growth
            ship_cash *= post_five_growth
            property_rent *= post_five_growth
        rows.append({
            "year": year,
            "existing_revenue": revenue, "lease_cash": rent, "common_nopat": nopat,
            "common_project_nopat": project_nopat, "core_cash_before_named_projects": core_cash,
            "depreciation_excluding_lease": depreciation, "maintenance_capex": maintenance,
            "extra_growth_capex": other_growth_capex, "working_capital_change": nwc,
            "mature_project_growth_capex": project_renewal, "named_project_capex": project_spend,
            "associate_dividends": associate_cash, "jinjiang_receipts": ship_cash,
            "property_rent": property_rent, "property_runoff": development_cash, "financial_runoff": fund_cash,
            "total_cash_before_finance": (
                core_cash - project_spend + associate_cash + ship_cash + property_rent
                + development_cash + fund_cash
            ),
        })
        previous_revenue = revenue
        previous_project_nopat = project_nopat
    assert math.isclose(sum(row["named_project_capex"] for row in rows), scenario["project_total_common"])
    return rows


def finance_and_distribute(data, scenario, operations):
    common = data["assumptions"]
    parent_cash = common["opening_parent_cash"]
    net_debt = common["opening_debt_after_leases"] - common["opening_excess_common_cash"]
    legal_retained = data["facts"]["q3_parent_retained"]
    excess_cash = common["opening_excess_common_cash"]
    rows = []
    for row, desired, parent_earnings in zip(operations, scenario["dividend_budget"], scenario["parent_earnings"]):
        gross_debt = max(0, net_debt + excess_cash)
        treasury_cash = common["minimum_group_cash"] + max(excess_cash, -net_debt)
        interest = gross_debt * scenario["borrowing_rate"] - treasury_cash * common["cash_yield"]
        interest *= 1 - common["operating_tax"]
        group_cash_flow = row["total_cash_before_finance"] - interest

        core_cash = row["core_cash_before_named_projects"]
        direct_core = core_cash * common["parent_direct_share"]
        controlled_sub_cash = core_cash - direct_core
        parent_project = row["named_project_capex"] * common["parent_project_funding_share"]
        remainder_project = row["named_project_capex"] - parent_project
        upstream = max(0, controlled_sub_cash - remainder_project) * scenario["upstream_rate"]
        receipts = (
            direct_core + upstream + row["associate_dividends"] * common["parent_associate_routing"]
            + row["jinjiang_receipts"] * common["parent_jinjiang_routing"]
            + (row["property_rent"] + row["property_runoff"]) * common["parent_property_routing"]
            + row["financial_runoff"] * common["parent_fund_routing"]
        )
        parent_cash_change = receipts - parent_project - interest * common["parent_interest_share"]
        parent_cash_change -= scenario["parent_net_debt_service"]
        equity_cash_capacity = max(0, scenario["net_debt_limit"] - net_debt + group_cash_flow)
        parent_cash_capacity = max(0, parent_cash + parent_cash_change - scenario["parent_cash_floor"])
        legal_retained += parent_earnings
        dividend = min(desired, parent_cash_capacity, max(0, legal_retained), equity_cash_capacity)
        ending_net_debt = net_debt - group_cash_flow + dividend
        parent_cash_after = parent_cash + parent_cash_change - dividend
        # 母子内部调拨用于弥补营运缓冲，不增加集团现金；缺口留作约束而未发股息。
        parent_refunding = max(0, scenario["parent_cash_floor"] - parent_cash_after)
        if parent_refunding:
            assert dividend == 0
        legal_retained -= dividend
        assert math.isclose(ending_net_debt - net_debt, dividend - group_cash_flow, abs_tol=1e-9)
        assert legal_retained >= 0 and ending_net_debt <= scenario["net_debt_limit"] + 1e-8
        rows.append({
            **row,
            "group_net_interest_after_tax": interest, "group_equity_cash_before_distribution": group_cash_flow,
            "ending_economic_net_debt": ending_net_debt, "parent_own_cash_plus_receipts": receipts,
            "subsidiary_upstream_ex_jinjiang": upstream, "parent_project_funding": parent_project,
            "parent_retained_profit_after_dividend": legal_retained, "parent_capacity": parent_cash_capacity,
            "parent_cash_after": parent_cash_after, "parent_operating_buffer_gap": parent_refunding,
            "common_dividend": dividend,
        })
        net_debt = ending_net_debt
        excess_cash = max(common["target_excess_cash"], excess_cash - common["annual_cash_release"])
        parent_cash = parent_cash_after
    return rows


def value_scenario(data, scenario):
    operations = forecast_operating_cash(data, scenario)
    rows = finance_and_distribute(data, scenario, operations[:5])
    stage, last = operations[5:10], operations[10]
    growth = scenario["terminal_growth"]
    core_rate = scenario["core_rate"]
    investment_rate = scenario["investment_rate"]
    core_exit = continuing_value([r["core_cash_before_named_projects"] - r["named_project_capex"] for r in stage],
                                last["core_cash_before_named_projects"], core_rate, growth)
    associated_exit = continuing_value([r["associate_dividends"] for r in stage],
                                      last["associate_dividends"], investment_rate, growth)
    jinjiang_exit = continuing_value([r["jinjiang_receipts"] for r in stage], last["jinjiang_receipts"],
                                    scenario["shipping_rate"], growth)
    rent_exit = continuing_value([r["property_rent"] for r in stage], last["property_rent"],
                                scenario["property_rate"], growth)
    net_debt = rows[-1]["ending_economic_net_debt"]
    equity_exit = max(0, core_exit + associated_exit + jinjiang_exit + rent_exit - net_debt)
    rate = scenario["discount_rate"]
    shares = (data["facts"]["issued_shares_0930"] - data["facts"]["cancelled_1028"]) / 1e8
    distributions = [r["common_dividend"] / shares for r in rows]
    pv_cash = present_value(distributions, rate)

    # 第二法采用稳定的经营资本收益与重估股权，不沿用长期现金流的终值。
    terminal_core_multiple = (
        (1 - growth / scenario["method_2_core_roic"]) / (scenario["method_2_core_cost"] - growth)
    )
    multiple_core_exit = stage[0]["common_nopat"] * terminal_core_multiple
    remaining_projects = present_value([r["named_project_capex"] for r in stage], core_rate)
    asset_exit = sum(scenario["method_2_associate_anchors"]) + scenario["method_2_jinjiang_anchor"]
    asset_exit += scenario["method_2_rental_anchor"] + multiple_core_exit - remaining_projects - net_debt
    present_exit = equity_exit / shares / (1 + rate) ** 5
    value = pv_cash + present_exit
    assert math.isclose(value, present_value(distributions[:-1] + [distributions[-1] + equity_exit / shares], rate))
    return {
        "value": value, "discount_rate": rate, "terminal_value_per_share": equity_exit / shares,
        "distributions_per_share": distributions, "terminal_pv_fraction": present_exit / value,
        "method_2_value": pv_cash + max(0, asset_exit) / shares / (1 + rate) ** 5,
        "y5_components": {
            "core": core_exit, "associates": associated_exit, "jinjiang": jinjiang_exit,
            "rental_property": rent_exit, "net_debt": net_debt, "common_equity": equity_exit,
            "method_2_core_nopat_multiple": terminal_core_multiple, "method_2_equity": asset_exit,
            "method_2_remaining_project_pv": remaining_projects,
        },
        "y1_y5": rows, "y6_project_capex": stage[0]["named_project_capex"],
        "y10_core_cash": operations[9]["core_cash_before_named_projects"],
        "y11_core_cash": last["core_cash_before_named_projects"],
    }


def verify_hand_calculation():
    assert math.isclose(present_value([11, 12.1], 0.10), 20)
    assert math.isclose(continuing_value([10], 10, 0.10, 0), 100)


def solve(data):
    verify_hand_calculation()
    facts = data["facts"]
    net_finance_and_cash = (
        facts["q3_group_operating_cash"] + facts["q3_group_investing_net_cash"]
        + facts["q3_group_financing_net_cash"] + facts["q3_group_fx_cash"]
    )
    assert math.isclose(net_finance_and_cash, facts["q3_group_cce_increase"], abs_tol=1e-7)
    assert math.isclose(facts["q3_parent_retained"], facts["fy25_parent_retained"] + facts["q3_parent_profit"]
                        - facts["h1_dividend_total"] - facts["fy25_final_dividend_total"], abs_tol=1e-7)
    detailed = {key: value_scenario(data, row) for key, row in data["scenarios"].items()}
    codes = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    values = [detailed[key]["value"] for key in codes]
    assert all(left <= right for left, right in zip([0] + values, values))
    low, high = (detailed[key] for key in ("base_low", "base_high"))
    plan = data["dividend_plan"]
    for i, (a, b) in enumerate(zip(low["distributions_per_share"], high["distributions_per_share"])):
        if i < len(plan["calendar_year_group_profit"]):
            cash_paid_in_rolling_year = low["y1_y5"][i]["common_dividend"]
            calendar_year_cash = cash_paid_in_rolling_year + plan["regular_interim_cash"][i]
            calendar_year_cash -= plan["regular_interim_cash"][i + 1]
            assert calendar_year_cash >= plan["minimum_payout"] * plan["calendar_year_group_profit"][i]
        assert math.isclose(a, b, abs_tol=1e-12)
    scenarios = {key: round(detailed[key]["value"], 2) for key in codes}
    low_input = deepcopy(data["scenarios"]["base_low"])
    starting_case = low["value"]
    sensitivity = {}
    stressed = deepcopy(low_input)
    stressed["rent"] += 1.8
    sensitivity["annual_rent_plus_1_8"] = value_scenario(data, stressed)["value"] - starting_case
    stressed = deepcopy(low_input)
    stressed["associate_paid_cash"] = [cash * 0.8 for cash in low_input["associate_paid_cash"]]
    sensitivity["associate_dividends_minus_20pct"] = value_scenario(data, stressed)["value"] - starting_case
    stressed = deepcopy(low_input)
    stressed["project_spending"] = [cash * 1.15 for cash in low_input["project_spending"]]
    stressed["project_total_common"] = sum(stressed["project_spending"])
    stressed["project_roic"] /= 1.15  # 超支保持相同码头收入及作业效率。
    sensitivity["project_cost_plus_15pct_same_profit"] = value_scenario(data, stressed)["value"] - starting_case
    stressed = deepcopy(low_input)
    stressed["parent_net_debt_service"] += 5
    sensitivity["parent_extra_net_debt_service_5_per_year"] = value_scenario(data, stressed)["value"] - starting_case
    for key, row in detailed.items():
        row["y1_y5"] = [row["y1_y5"][0], row["y1_y5"][-1]] if key not in ("base_low", "base_high") else row["y1_y5"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": scenarios["base_low"], "high": scenarios["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": low["distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["terminal_value_per_share"], "high": high["terminal_value_per_share"]}
            },
        },
        "scenarios": {"currency": "CNY", **scenarios, "horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"],
        "calculation": detailed, "sensitivity_change_per_share": sensitivity,
    }


def main():
    home = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=home / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=home / "2026-Q3-output.json")
    args = parser.parse_args()
    result = solve(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
