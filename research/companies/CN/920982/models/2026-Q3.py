#!/usr/bin/env python3
"""按相邻 JSON 的事实与假设，复算锦波生物的普通股价值。仅依赖 Python 标准库。"""

import argparse
import json
from math import isclose
from pathlib import Path

YUAN_PER_YI = 100_000_000
SCENARIOS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
RETURN_NOTE = (
    "2027—2031年两端采用同一税前现金分配每股0.30、0.40、0.55、0.70、0.85元。"
    "按募资用途分账，扣除项目自有资金缺口、债务偿付、现金储备及投资承诺。"
    "第五年末权益按2032—2036年经营现金流及后续稳态折现，加第五年末保留的超额现金在约束解除后的折现值。"
    "基准低、高端分别按12.5%、11.5%权益折现率复算当前价值，统一使用118,710,003股保守摊薄口径。"
)


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def owner_value(distributions, terminal_value, rate):
    return present_value(distributions, rate) + terminal_value / (1 + rate) ** len(distributions)


def close(a, b):
    return isclose(a, b, rel_tol=1e-10, abs_tol=1e-10)


def opening_bridge(facts):
    issuance_net = facts["issuance_gross"] - facts["issuance_fees"]
    assert close(issuance_net, facts["issuance_net"])
    registered = facts["issued_shares_q3"] + facts["issued_placement"]
    circulating_for_economics = registered - facts["treasury_shares"]
    diluted = circulating_for_economics + facts["remaining_option_reserve"]
    project_remaining = facts["project_budget"] - facts["project_paid_to_oct21"]
    restricted_bank_cash = facts["h1_project_use_restricted_bank_cash"]
    earmarked = issuance_net - facts["project_paid_to_oct21"] + restricted_bank_cash
    unrestricted = facts["cash_q3"] - facts["project_paid_after_q3_proxy"] + facts["project_paid_to_oct21"] - restricted_bank_cash
    debt = (
        facts["short_bank_debt_q3"] + facts["long_bank_debt_q3"]
        + facts["current_noncurrent_liabs_q3"] - facts["current_lease_h1_proxy"]
    )
    assert close(unrestricted + earmarked, facts["cash_q3"] + issuance_net - facts["project_paid_after_q3_proxy"])
    assert close(project_remaining - earmarked, facts["project_budget"] - issuance_net - restricted_bank_cash)
    return {
        "registered_shares": registered,
        "outstanding_excluding_treasury_shares": circulating_for_economics,
        "diluted_shares": diluted,
        "project_funding_cash": earmarked,
        "unrestricted_cash": unrestricted,
        "project_remaining": project_remaining,
        "bank_debt_excluding_leases": debt,
        "starting_cash_above_operating_floor_net_of_bank_debt": (
            unrestricted - facts["cash_current_asset_reserve"] - debt
        ),
    }


def operating_forecast(facts, common, bridge, case):
    cash, earmarked = bridge["unrestricted_cash"], bridge["project_funding_cash"]
    debt = bridge["bank_debt_excluding_leases"]
    working_capital = facts["net_working_capital_q3"]
    legal_reserve_topup = max(0, bridge["registered_shares"] / (2 * YUAN_PER_YI) - facts["h1_parent_statutory_surplus_reserve"])
    parent_distributable = facts["parent_retained_earnings_q3"] - legal_reserve_topup
    principal_payments = common["financing_principal"] + [debt - sum(common["financing_principal"])]
    assert min(principal_payments) >= 0 and close(sum(common["project_spend_weights"]), 1)
    assert close(sum(common["investment_commitments"]), facts["other_investment_commitment_h1"])
    park_completion = common["park_completion_within_ordinary_capex"]
    park_residual_proxy = facts["industrial_park_budget_h1"] * (1 - facts["industrial_park_budget_progress_h1"])
    assert abs(sum(park_completion) - park_residual_proxy) < 0.02
    total_project = bridge["project_remaining"] + case["project_overrun"]
    distributions = case.get("dividends_per_share", common["official_dividends_per_share"])
    annual_rows = []

    for i, distribution in enumerate(distributions):
        turnover = case["core_revenue"][i] + case["other_existing_revenue"][i] + case["new_revenue"][i]
        assert case["cash_adjusted_ebit_margin"][i] < case["gross_margin"][i]
        post_tax_operating_profit = turnover * case["cash_adjusted_ebit_margin"][i] * (1 - case["tax"])
        operating_cash_investments = turnover * case["nwc_fraction"][i]
        working_cash_use = operating_cash_investments - working_capital
        capex = case["base_capex"][i]
        assert capex >= park_completion[i]
        depreciation = case["depreciation"][i]
        project_spend = total_project * common["project_spend_weights"][i]
        earmarked_spent = min(earmarked, project_spend)
        unrestricted_project_spend = project_spend - earmarked_spent
        principal = principal_payments[i]
        post_tax_interest = (debt - principal / 2) * case["cost_of_debt"] * (1 - case["tax"])
        investment_commitment = common["investment_commitments"][i]
        legacy_rent = facts["h1_legacy_rent_payable"] if i == 0 else 0
        owner_earnings = post_tax_operating_profit - post_tax_interest
        dividend_amount = distribution * bridge["diluted_shares"] / YUAN_PER_YI
        net_operating_cash = post_tax_operating_profit + depreciation - capex - working_cash_use
        cash_before_distribution = (
            cash + net_operating_cash - unrestricted_project_spend
            - principal - post_tax_interest - investment_commitment - legacy_rent
        )
        parent_distributable += owner_earnings * case["parent_distributable_conversion"]
        assert dividend_amount <= parent_distributable
        assert cash_before_distribution - dividend_amount >= case["liquidity_floor"]
        cash_new = cash_before_distribution - dividend_amount
        earmarked_new = earmarked - earmarked_spent
        assert close(
            cash_new + earmarked_new,
            cash + earmarked + net_operating_cash - project_spend
            - principal - post_tax_interest - investment_commitment - legacy_rent - dividend_amount,
        )
        parent_distributable -= dividend_amount
        cash, earmarked, working_capital = cash_new, earmarked_new, operating_cash_investments
        debt -= principal

        annual_rows.append({
            "year": 2027 + i,
            "revenue": turnover,
            "gross_margin": case["gross_margin"][i],
            "post_tax_operating_profit": post_tax_operating_profit,
            "common_earnings_before_nonrecurring_items": owner_earnings,
            "working_capital": working_capital,
            "working_capital_change": working_cash_use,
            "ordinary_capex": capex,
            "industrial_park_completion_included_in_ordinary_capex": park_completion[i],
            "nonlease_depreciation": depreciation,
            "total_project_spending": project_spend,
            "project_spending_from_earmark": earmarked_spent,
            "financial_principal": principal,
            "post_tax_interest": post_tax_interest,
            "operating_cash_before_project_and_debt": net_operating_cash,
            "other_investment_commitment": investment_commitment,
            "legacy_rent_settlement_proxy": legacy_rent,
            "dividend_amount": dividend_amount,
            "distribution_per_share": distribution,
            "closing_free_cash": cash,
            "closing_project_cash": earmarked,
            "closing_financial_debt": debt,
            "parent_distributable_reserve_proxy": parent_distributable,
        })

    assert len(annual_rows) == common["discounting_periods"]
    assert close(0, earmarked) and close(0, debt)
    assert close(sum(year["total_project_spending"] for year in annual_rows), total_project)
    return distributions, annual_rows


def post_year_5_value(last_year, case):
    revenue = last_year["revenue"]
    previous_profit = last_year["post_tax_operating_profit"]
    starting_ebit_margin = case["cash_adjusted_ebit_margin"][-1]
    margin_change = case["terminal_ebit_margin"] - starting_ebit_margin
    marginal_roic = case["marginal_roic"]
    rate = case["discount_rate"]
    tax = case["tax"]
    cash_flows, reinvestment = [], []
    for index, growth in enumerate(case["transition_growth"], 1):
        revenue *= 1 + growth
        margin = starting_ebit_margin + margin_change * index / len(case["transition_growth"])
        profit = revenue * margin * (1 - tax)
        # 边际资本回报配对新增利润和增量固定资本、资本化研发及营运资金。
        required_reinvestment = max(0.0, profit - previous_profit) / marginal_roic
        cash_flows.append(profit - required_reinvestment)
        reinvestment.append(required_reinvestment)
        previous_profit = profit

    terminal_growth = case["terminal_growth"]
    assert 0 <= terminal_growth < min(rate, marginal_roic)
    next_profit = previous_profit * (1 + terminal_growth)
    terminal_net_reinvestment = (next_profit - previous_profit) / marginal_roic
    perpetual_cash = next_profit - terminal_net_reinvestment
    long_tail_at_year_10 = perpetual_cash / (rate - terminal_growth)
    long_tail_at_year_5 = long_tail_at_year_10 / (1 + rate) ** len(cash_flows)
    return present_value(cash_flows, rate) + long_tail_at_year_5, long_tail_at_year_5, reinvestment


def calculate_case(facts, common, bridge, case):
    dividends, rows = operating_forecast(facts, common, bridge, case)
    final_year = rows[-1]
    operating_value, perpetual_value, transition_reinvestment = post_year_5_value(final_year, case)
    surplus_cash = final_year["closing_free_cash"] - case["liquidity_floor"]
    assert surplus_cash >= 0
    conversion = YUAN_PER_YI / bridge["diluted_shares"]
    rate = case["discount_rate"]
    cash_release_weights = case.get("cash_release_year_weights", common["cash_release_year_weights"])
    assert close(sum(cash_release_weights), 1)
    distributable_cash_value = present_value([surplus_cash * weight for weight in cash_release_weights], rate)
    terminal = (operating_value + distributable_cash_value) * conversion
    value = owner_value(dividends, terminal, rate)
    multiple_terminal = (
        final_year["post_tax_operating_profit"] * case["terminal_profit_multiple"] + distributable_cash_value
    ) * conversion
    incremental_capital = (
        final_year["working_capital"] - rows[0]["working_capital"]
        + sum(year["ordinary_capex"] + year["total_project_spending"] - year["nonlease_depreciation"]
              for year in rows[1:])
    )
    return {
        "discount_rate": rate,
        "distribution_per_share": dividends,
        "year_5_equity_per_share": terminal,
        "value_per_share": value,
        "crosscheck_multiple_value_per_share": owner_value(dividends, multiple_terminal, rate),
        "terminal_share_of_current_value": terminal / (1 + rate) ** len(rows) / value,
        "perpetuity_share_of_current_value": perpetual_value * conversion / (1 + rate) ** len(rows) / value,
        "year_5_surplus_cash": surplus_cash,
        "year_5_surplus_cash_present_value": distributable_cash_value,
        "year_5_operating_value": operating_value,
        "year_1_to_5_added_operating_capital": incremental_capital,
        "year_1_to_5_added_operating_profit": (
            final_year["post_tax_operating_profit"] - rows[0]["post_tax_operating_profit"]
        ),
        "transition_net_reinvestment": transition_reinvestment,
        "annual": rows,
    }


def legacy_comparable_case(facts, common, comparison, end, same_bridge_case):
    """保留旧母业务的可核参数，在统一集团资金桥上重估。"""
    previous = comparison["earlier_" + end]
    ratio = facts["group_revenue_ytd_q3"] / facts["parent_revenue_ytd_q3"]
    annual_growth = previous["annual_growth_through_2036"]
    years = common["discounting_periods"]
    revenue_mix = comparison["parent_product_revenue_mix_levels"]
    parent_gross_margin = sum(
        sales * margin for sales, margin in zip(
            revenue_mix, [previous["core_gross_margin"], *comparison["other_category_gross_margins"]]
        )
    ) / sum(revenue_mix)
    expense_ratio = previous["selling_expense_ratio"] + comparison["tax_surcharge_ratio"] + comparison["credit_loss_ratio"]
    parent_start = previous["parent_revenue_y1"]
    platform_cost = comparison["platform_economic_cost_y1_to_y5"]

    def old_economics(index, platform_expense):
        growth = (1 + annual_growth) ** index
        parent_revenue = parent_start * growth
        parent_operating_profit = (
            parent_revenue * (parent_gross_margin - expense_ratio)
            - comparison["parent_other_opex_base"] * growth
            - comparison["parent_cash_rent"] - platform_expense
        )
        return parent_revenue, parent_operating_profit

    parent_revenues, parent_operating_profits = zip(*(
        old_economics(index, cost) for index, cost in enumerate(platform_cost)
    ))
    comparable_revenues = [revenue * ratio for revenue in parent_revenues]
    comparable_margins = [
        operating_profit / group_revenue
        for operating_profit, group_revenue in zip(parent_operating_profits, comparable_revenues)
    ]
    revenue_increases = [
        0.0, *(nxt - prev for prev, nxt in zip(comparable_revenues, comparable_revenues[1:]))
    ]
    ordinary_capex = [
        depreciation + park + comparison["capital_for_additional_revenue"] * increase
        for depreciation, park, increase in zip(
            same_bridge_case["depreciation"], common["park_completion_within_ordinary_capex"], revenue_increases
        )
    ]
    end_parent_sales, end_profit = old_economics(2 * years - 1, platform_cost[-1])
    last_margin = end_profit / (end_parent_sales * ratio)
    capital_required_for_growth = comparison["capital_for_additional_revenue"] + comparison["working_capital_fraction"]
    legacy_case = {
        **same_bridge_case,
        "core_revenue": [
            revenue * revenue_mix[0] / sum(revenue_mix) for revenue in comparable_revenues
        ],
        "other_existing_revenue": [
            revenue * sum(revenue_mix[1:]) / sum(revenue_mix) for revenue in comparable_revenues
        ],
        "new_revenue": [0.0] * years,
        "gross_margin": [parent_gross_margin] * years,
        "cash_adjusted_ebit_margin": comparable_margins,
        "base_capex": ordinary_capex,
        "nwc_fraction": [comparison["working_capital_fraction"]] * years,
        "transition_growth": [annual_growth] * years,
        "terminal_ebit_margin": last_margin,
        "terminal_growth": comparison["perpetual_growth"],
        "marginal_roic": last_margin * (1 - same_bridge_case["tax"]) / capital_required_for_growth,
    }
    scope_bridge = {
        "parent_revenue_y1": parent_start,
        "comparable_group_revenue_y1": comparable_revenues[0],
        "comparable_group_revenue_y5": comparable_revenues[-1],
        "old_common_group_ebit_margin_y1": comparable_margins[0],
        "old_common_group_ebit_margin_y5": comparable_margins[-1],
    }
    return legacy_case, scope_bridge


def value_attribution(facts, common, bridge, start, target):
    """顺序替换经营参数，同一路径的股数、支出、现金分配和折现率固定。"""
    steps = {
        "years_1_to_5_revenue_path": ("core_revenue", "other_existing_revenue", "new_revenue"),
        "years_1_to_5_margin_and_cash_efficiency": (
            "gross_margin", "cash_adjusted_ebit_margin", "depreciation", "base_capex", "nwc_fraction",
        ),
        "years_6_to_10_revenue_growth": ("transition_growth",),
        "steady_state_revenue_growth": ("terminal_growth",),
        "terminal_margin_and_marginal_capital_return": ("terminal_ebit_margin", "marginal_roic"),
    }
    scenario = dict(start)
    old_value = calculate_case(facts, common, bridge, scenario)["value_per_share"]
    changes = {}
    previous_value = old_value
    for name, fields in steps.items():
        scenario.update((field, target[field]) for field in fields)
        current_value = calculate_case(facts, common, bridge, scenario)["value_per_share"]
        changes[name] = current_value - previous_value
        previous_value = current_value
    target_value = calculate_case(facts, common, bridge, target)["value_per_share"]
    assert close(target_value, old_value + sum(changes.values()))
    assert close(previous_value, target_value)
    return {
        "start": old_value,
        "increment_per_step": changes,
        "end": target_value,
    }


def historical_comparison(facts, common, bridge, comparison, current_scenarios):
    group_to_parent_ratio = facts["group_revenue_ytd_q3"] / facts["parent_revenue_ytd_q3"]
    result = {
        "old_published_value": comparison["prior_published_value"],
        "previous_release_value": comparison["prior_released_value"],
        "group_to_parent_revenue_ratio": {
            "2026_first_nine_months_used_for_comparison": group_to_parent_ratio,
            "2025_first_nine_months": facts["group_revenue_ytd_q3_prior"] / facts["parent_revenue_ytd_q3_prior"],
            "2025_full_year": facts["group_revenue_fy25"] / facts["parent_revenue_fy25"],
        },
    }
    for end in ("low", "high"):
        current = current_scenarios["base_" + end]
        previous_release = comparison["prior_released_paths"][end]
        # 两个目标使用同一套息率、分配、现金保留与项目支付条件。
        comparable, scope_bridge = legacy_comparable_case(facts, common, comparison, end, current)
        to_previous = value_attribution(facts, common, bridge, comparable, previous_release)
        to_current = value_attribution(facts, common, bridge, comparable, current)
        previous_slower_tail = {
            **previous_release,
            "transition_growth": [comparison["comparator_frozen_growth"]] * common["discounting_periods"],
            "terminal_growth": comparison["perpetual_growth"],
        }
        previous_only_steady_growth_lower = {**previous_release, "terminal_growth": comparison["perpetual_growth"]}
        same_bridge_using_legacy_rate = {
            **comparable, "discount_rate": comparison["earlier_" + end]["historic_discount_rate"],
        }
        assert round(to_previous["end"], 2) == comparison["prior_released_value"][end]
        result[end] = {
            **scope_bridge,
            "old_operating_path_with_same_bridge": to_previous["start"],
            "old_operating_path_with_same_bridge_and_old_discount_rate": calculate_case(
                facts, common, bridge, same_bridge_using_legacy_rate
            )["value_per_share"],
            "previous_release_with_steady_growth_reset_to_1pct": calculate_case(
                facts, common, bridge, previous_only_steady_growth_lower
            )["value_per_share"],
            "previous_release_with_years_6_to_10_growth_3_5pct_and_steady_growth_1pct": calculate_case(
                facts, common, bridge, previous_slower_tail
            )["value_per_share"],
            "previous_release_vs_same_bridge_old_path": to_previous,
            "current_core_vs_same_bridge_old_path": to_current,
        }
    return result


def sensitivities(facts, common, bridge, case, base):
    stressed = {}
    levers = {
        "permanent_ebit_margin_minus_2pp": {
            "cash_adjusted_ebit_margin": [m - 0.02 for m in case["cash_adjusted_ebit_margin"]],
            "terminal_ebit_margin": case["terminal_ebit_margin"] - 0.02,
        },
        "equity_discount_rate_plus_1pp": {"discount_rate": case["discount_rate"] + 0.01},
        "project_overrun_10pct_of_budget": {"project_overrun": 0.1 * facts["project_budget"]},
        "working_capital_plus_5pp": {"nwc_fraction": [f + 0.05 for f in case["nwc_fraction"]]},
        "retain_surplus_cash_an_additional_five_years": {"cash_release_year_weights": [0] * 5 + common["cash_release_year_weights"]},
    }
    for name, changes in levers.items():
        adjusted = {**case, **changes}
        stressed[name] = round(calculate_case(facts, common, bridge, adjusted)["value_per_share"], 4)
    for name, share_delta in {
        "all_treasury_shares_reissued_no_proceeds": facts["treasury_shares"],
        "remaining_options_expire_unexercised": -facts["remaining_option_reserve"],
    }.items():
        stressed_bridge = {**bridge, "diluted_shares": bridge["diluted_shares"] + share_delta}
        stressed[name] = round(calculate_case(facts, common, stressed_bridge, case)["value_per_share"], 4)
    stressed["overlap_of_prepaid_project_with_q3_cash_anchor_max"] = round(
        calculate_case(facts, common, {
            **bridge, "unrestricted_cash": bridge["unrestricted_cash"] + facts["project_paid_after_q3_proxy"],
        }, case)["value_per_share"], 4
    )
    stressed["ordinary_q4_cash_movement_minus_100m_yuan"] = round(calculate_case(
        facts, common, {**bridge, "unrestricted_cash": bridge["unrestricted_cash"] - 1}, case,
    )["value_per_share"], 4)
    stressed["base"] = round(base, 4)
    return stressed


def calculate(data):
    facts, common = data["facts"], data["common"]
    bridge = opening_bridge(facts)
    cases = {name: calculate_case(facts, common, bridge, data["scenarios"][name]) for name in SCENARIOS}
    values = {name: round(case["value_per_share"], 2) for name, case in cases.items()}
    assert list(values.values()) == sorted(values.values()) and min(values.values()) > 0
    terminal = {end: round(cases["base_" + end]["year_5_equity_per_share"], 4) for end in ("low", "high")}
    for end in ("low", "high"):
        base = cases["base_" + end]
        assert base["distribution_per_share"] == common["official_dividends_per_share"]
        assert round(owner_value(common["official_dividends_per_share"], terminal[end], base["discount_rate"]), 2) == values["base_" + end]
    value_range = {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"}
    result = {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": value_range,
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["as_of"],
            "base_case_distributions_per_share": common["official_dividends_per_share"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
        },
        "scenarios": {
            "currency": "CNY",
            **values,
            "horizon_note": "结构受损路径反映份额与议价永久下滑，周期弱路径保留注册和渠道价值。各路径统一股本与项目初始资金桥。较快的量价和回款修复留在乐观情景，基准稳态名义增长率1.0%—1.5%。",
        },
        "return_model_note": RETURN_NOTE,
        "opening_bridge_100m_CNY_unless_shares": bridge,
        "scenario_forecasts_100m_CNY_unless_per_share": cases,
        "historical_comparison_100m_CNY_unless_per_share": historical_comparison(
            facts, common, bridge, data["earlier_q3_comparison"], data["scenarios"]
        ),
        "base_low_sensitivity_current_CNY_per_share": sensitivities(
            facts, common, bridge, data["scenarios"]["base_low"], cases["base_low"]["value_per_share"]
        ),
    }
    return result


def verify_hand_calculation():
    # 两年现金分别为11和22元，第二年终值99元，10%折现后为10+100。
    assert close(owner_value([11, 22], 99, 0.10), 110.0)
    # 零增长、10%折现，年净经营利润10，无净再投资，五年过渡和永续合计100。
    test_case = {
        "cash_adjusted_ebit_margin": [0.2],
        "terminal_ebit_margin": 0.2,
        "marginal_roic": 0.2,
        "discount_rate": 0.1,
        "tax": 0,
        "transition_growth": [0.0] * 5,
        "terminal_growth": 0,
    }
    terminal, _, reinvestment = post_year_5_value({"revenue": 50, "post_tax_operating_profit": 10}, test_case)
    assert close(terminal, 100) and sum(reinvestment) == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    path = Path(__file__)
    parser.add_argument("--input", type=Path, default=path.with_name(path.stem + "-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    verify_hand_calculation()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    result = calculate(data)
    output = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
