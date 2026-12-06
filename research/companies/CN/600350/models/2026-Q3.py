#!/usr/bin/env python3
"""山东高速普通股估值。金额用人民币亿元，股份用亿股。运行后向标准输出写入简明 JSON。"""

import json
from copy import deepcopy
from datetime import date, timedelta
from math import isclose
from pathlib import Path


def present_value(amounts, rate):
    """期末现金流折现，第一笔距估值日一年。"""
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(amounts, 1))


def in_service(year, first, last):
    """首末年按实际或假设收费日期占全年天数计入收入。"""
    start, end = date(year, 1, 1), date(year + 1, 1, 1)
    active_days = (min(end, last) - max(start, first)).days
    return max(0, active_days) / (end - start).days


def road_operation(inputs, case, year):
    owner_toll, gross_toll, recovery_cost = 0, 0, 0
    first = date(2027, 1, 1)
    for road in inputs["existing_roads"]:
        revenue = (road["FY25"] - road["YTD25"] + road["YTD26"]) * road.get("share_of_group", 1)
        recovery = case["beijing_taipei_recovery"] * road.get("share_of_group", 0) if road.get("recovery") else 0
        last = date.fromisoformat(road["last_exclusive"])
        multiplier = (1 + case["existing_toll_growth"]) ** (year - 2026)
        if year in (2027, 2028, 2029):
            multiplier *= case["near_term_toll_factors"][year - 2027]
        revenue = (revenue * multiplier + recovery) * in_service(year, first, last)
        gross_toll += revenue
        owner_toll += revenue * road["ownership"]
        if year == (last - timedelta(days=1)).year:
            recovery_cost += case["handover_reserve"] * road["ownership"] * road["FY25"] * road.get("share_of_group", 1)
    for key, road in inputs["new_roads"].items():
        first = date.fromisoformat(case["new_road_first"][key])
        last = first.replace(year=first.year + road["approved_years"])
        years_open = max(0, year - first.year)
        mature_sales = case["new_road_sales"][key] * (1 + case["existing_toll_growth"]) ** max(0, year - 2029)
        gross_sales = mature_sales * road["ramp"][min(years_open, len(road["ramp"]) - 1)] * in_service(year, first, last)
        gross_toll += gross_sales
        owner_toll += gross_sales * road["ownership"]
        if year == (last - timedelta(days=1)).year:
            recovery_cost += case["handover_reserve"] * gross_sales * road["ownership"]
    other_cash = case["other_operating_cash"] * (1 + case["other_cash_growth"]) ** min(year - 2027, 5)
    return gross_toll, owner_toll * case["net_cash_conversion"] + other_cash, recovery_cost


def reserve_plan(inputs, case, requested_distributions=None):
    bridge = inputs["bridge"]
    debt = sum(bridge["consolidated_interest_debt"]) - case["minority_debt"] + bridge["net_debt_change_after_q3_assumption"]
    preferred = bridge["perpetual_notes"]
    opening_debt = debt
    cash = case["retained_opening_cash"] - bridge["executed_buyback"]
    assert cash >= case["min_cash"]
    results = []
    parent_legal_profit = bridge["q3_parent_retained_earnings"]
    for k in range(5):
        year = 2027 + k
        gross_toll, operations, handover = road_operation(inputs, case, year)
        owner_build = sum(
            amounts[k] * inputs["new_roads"].get(project, {"ownership": 1})["ownership"]
            for project, amounts in case["capital_payments_by_project"].items()
        )
        total_build = owner_build + case["other_growth_payment"][k]
        maintenance = case["maintenance_first_five"][k]
        net_draw = case["net_debt_draw"][k]
        interest = (debt + net_draw / 2) * case["debt_interest"]
        senior_coupons = preferred * case["perpetual_coupon_rate"]
        financial_cash = case["investment_cash"][k]
        eligible = cash + operations + financial_cash + net_draw - total_build - maintenance - interest - senior_coupons - handover
        parent_capacity = (
            case["parent_standalone_operating_cash"][k]
            + case["parent_permitted_upstream_cash"][k]
            + case["parent_other_cash_and_financing"][k]
            - case["parent_capital_interest_and_reserves"][k]
        )
        parent_legal_profit += case["parent_post_coupon_profit"][k] * (1 - inputs["parent_reserve_rate"])
        capacity = max(0, min(eligible - case["min_cash"], parent_capacity, parent_legal_profit))
        target = case["dividend_target"][k] if requested_distributions is None else requested_distributions[k]
        distribution = min(target, capacity)
        debt += net_draw
        cash = eligible - distribution
        parent_legal_profit -= distribution
        assert parent_legal_profit >= 0
        assert cash + 1e-10 >= case["min_cash"], (year, cash, case["min_cash"])
        assert distribution <= parent_capacity + 1e-10
        assert isclose(
            cash,
            (results[-1]["cash"] if results else case["retained_opening_cash"] - bridge["executed_buyback"])
            + operations + financial_cash + net_draw - total_build - maintenance - interest - senior_coupons - handover
            - distribution,
            abs_tol=1e-9,
        )
        results.append(dict(year=year, gross_toll=gross_toll, operations=operations, build=total_build,
                            maintenance=maintenance, debt_interest=interest, preferred_coupon=senior_coupons,
                            investment_cash=financial_cash, net_debt_draw=net_draw, debt=debt, cash=cash,
                            parent_capacity=parent_capacity, parent_legal_profit=parent_legal_profit, distribution=distribution))

    assert isclose(debt, opening_debt + sum(case["net_debt_draw"]), abs_tol=1e-8)
    cash_above_reserve = (cash - case["min_cash"]) * case["surplus_cash_recovery"]
    terminal_debt, terminal_preferred = debt, preferred
    cash_flows = []
    debt_weight_total = sum(inputs["late_debt_service_weights"])
    preferred_weight_total = sum(inputs["late_perpetual_service_weights"])
    for k, year in enumerate(range(2032, 2055)):
        toll, operating_cash, handover = road_operation(inputs, case, year)
        principal = terminal_debt * inputs["late_debt_service_weights"][k] / debt_weight_total
        redemption = terminal_preferred * inputs["late_perpetual_service_weights"][k] / preferred_weight_total
        interest = (debt - principal / 2) * case["debt_interest"]
        coupon = (preferred - redemption / 2) * case["perpetual_coupon_rate"]
        debt -= principal
        preferred -= redemption
        maintenance = case["tail_maintenance_toll_ratio"] * toll + case["tail_other_maintenance"]
        cash_flows.append(operating_cash - handover - maintenance - principal - redemption - interest - coupon)
    assert isclose(debt, 0, abs_tol=1e-8) and isclose(preferred, 0, abs_tol=1e-8)
    portfolio = sum(bridge["investment_assets"]) * case["investment_recovery_fraction"]
    assert 0 < case["investment_recovery_fraction"] < 1
    terminal = present_value(cash_flows, case["discount_rate"]) + portfolio + cash_above_reserve
    return results, terminal, portfolio, cash_flows


def earnings_check(inputs, label, shares):
    """独立用普通股正常化盈利和有限收费期资本化，不引用主模型现金流。"""
    case = inputs["earnings_check"][label]
    first = case["common_normalized_net_income"] - case["portfolio_accounting_income"]
    # 第一组权重以经营贡献为口径，收至按在手路段估算的各桶有效期限。
    profits = [
        first
        * (1 + case["earnings_growth"]) ** min(k - 1, 5)
        * sum(weight for years, weight in case["earnings_duration_distribution"] if k <= years)
        for k in range(1, 28)
    ]
    assert isclose(sum(weight for _, weight in case["earnings_duration_distribution"]), 1)
    portfolio = sum(inputs["bridge"]["investment_assets"]) * case["portfolio_recovery"] / (1 + case["rate"]) ** 5
    return (present_value(profits, case["rate"]) + portfolio - case["extra_works_drag_PV"]) / shares


def evaluate(inputs):
    bridge = inputs["bridge"]
    shares = (bridge["q3_shares"] - bridge["cancelled_shares"] + bridge["other_diluted_shares"]) / 1e8
    case_names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    cases = inputs["cases"]
    draft = [reserve_plan(inputs, cases[label])[0] for label in ("base_low", "base_high")]
    base_cash = [round(min(a["distribution"], b["distribution"]) / shares, 6) for a, b in zip(*draft)]
    assert all(value > 0 for value in base_cash) and len(base_cash) == 5
    common_cash_amounts = [value * shares for value in base_cash]
    models = {}
    for label in case_names:
        case = cases[label]
        base = label in ("base_low", "base_high")
        requested = common_cash_amounts if base else None
        projection, terminal, portfolio, tail = reserve_plan(inputs, case, requested)
        annual_cash = [row["distribution"] / shares for row in projection]
        if base:
            assert all(isclose(a, b, abs_tol=1e-6) for a, b in zip(annual_cash, base_cash))
        end = round(max(0, terminal / shares), 6)
        rate = case["discount_rate"]
        discounted_end = present_value([0, 0, 0, 0, end], rate)
        raw = present_value((base_cash if base else annual_cash), rate) + discounted_end
        models[label] = {
            "value_per_share": round(max(0, raw), 2),
            "raw_value_per_share": round(raw, 6),
            "discount_rate": rate,
            "distributions_per_share": base_cash if base else [round(a, 6) for a in annual_cash],
            "terminal_value_per_share": end,
            "terminal_pv_share": round(discounted_end / raw, 5) if raw > 0 else None,
            "Y1_Y5_gross_toll": [round(row["gross_toll"], 2) for row in projection],
            "Y1_Y5_common_operating_cash": [round(row["operations"], 2) for row in projection],
            "Y1_Y5_growth_payments": [round(row["build"], 2) for row in projection],
            "Y1_Y5_maintenance": [round(row["maintenance"], 2) for row in projection],
            "Y1_Y5_debt_interest": [round(row["debt_interest"], 2) for row in projection],
            "Y1_Y5_preferred_coupons": [round(row["preferred_coupon"], 2) for row in projection],
            "Y1_Y5_parent_distributable_cash_cap": [round(row["parent_capacity"], 2) for row in projection],
            "Y1_Y5_owner_debt": [round(row["debt"], 2) for row in projection],
            "Y5_parent_remaining_legal_profit": round(projection[-1]["parent_legal_profit"], 2),
            "Y5_surplus_cash": round((projection[-1]["cash"] - case["min_cash"]) * case["surplus_cash_recovery"], 2),
            "Y5_portfolio": round(portfolio, 2),
            "Y5_after_senior_tail_PV": round(present_value(tail, rate), 2),
        }
    anchors = {label: models[label]["value_per_share"] for label in case_names}
    assert sorted(anchors.values()) == list(anchors.values())
    assert anchors["base_low"] < anchors["base_high"]
    assert all(isclose(base_cash[k], models["base_high"]["distributions_per_share"][k]) for k in range(5))
    cash_total = sum(base_cash)
    assert cash_total > 0
    # 同一求现值函数的手算例：110/1.10 + 121/1.10² = 200。
    assert isclose(present_value([110, 121], 0.1), 200, abs_tol=1e-10)
    assert isclose(in_service(2032, date(2027, 1, 1), date(2032, 7, 2)), 0.5, abs_tol=1e-10)
    base = cases["base_low"]
    stress_cases = {
        "京台复苏落空": {"beijing_taipei_recovery": 0},
        "融资利率上升50bp": {"debt_interest": base["debt_interest"] + .005},
        "组合回收折价再增10个百分点": {"investment_recovery_fraction": base["investment_recovery_fraction"] - .10},
    }
    sensitivity = {}
    for label, changes in stress_cases.items():
        stress = deepcopy(base)
        stress.update(changes)
        projection, ending, _, _ = reserve_plan(inputs, stress)
        annual = [row["distribution"] / shares for row in projection]
        sensitivity[label] = round(present_value(annual, base["discount_rate"])
                                   + max(0, ending) / shares / (1 + base["discount_rate"]) ** 5, 2)
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": inputs["information_cutoff"], "base_case_distributions_per_share": base_cash,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": models["base_low"]["terminal_value_per_share"],
                           "high": models["base_high"]["terminal_value_per_share"]},
            },
        },
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": inputs["horizon_note"]},
        "return_model_note": inputs["return_model_note"],
        "fully_diluted_shares": round(shares * 1e8),
        "q3_common_book_equity_100m": round(bridge["consolidated_total_equity"] - bridge["minority_equity"] - bridge["perpetual_notes"], 2),
        "finite_earnings_capitalization_per_share": {
            label: round(earnings_check(inputs, label, shares), 2) for label in ("base_low", "base_high")
        },
        "scenario_calculations": models,
        "base_low_sensitivity_per_share": sensitivity,
    }


if __name__ == "__main__":
    path = Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(evaluate(json.loads(path.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2))
