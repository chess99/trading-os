"""Rebuild the ordinary-equity research snapshot from the adjoining assumption file."""
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SCENARIOS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
NOTE = (
    "前五年现金分配统一采用每股0.32、0.34、0.40、0.46、0.54元。基准上下端使用"
    "相同完全稀释股数，分别将各自第五年末普通股价值及上述分配按11.0%、10.0%折现。"
    "终值按经营利润乘数，加上逐年付息、还本、再投资及现金分配后的净金融资产，"
    "母公司可直接动用的现金以外部分按分五年上划折现，"
    "扣除未偿净债；库存股以未来用于激励的上限计入稀释，净注销回购为零。"
)


def present_value(cash_flows, discount_rate):
    return sum(cash / (1 + discount_rate) ** year for year, cash in enumerate(cash_flows, 1))


def roll_financing(cash, debt, operating_cash, net_funding_rate, cash_yield, distribution, repayment):
    interest = debt * net_funding_rate - cash * cash_yield
    repayment = min(debt, repayment)
    before_funding = cash + operating_cash - interest - distribution - repayment
    new_debt = max(0, -before_funding)
    next_cash = before_funding + new_debt
    next_debt = debt - repayment + new_debt
    assert isclose(next_cash - next_debt, cash - debt + operating_cash - interest - distribution,
                   abs_tol=1e-8)
    return next_cash, next_debt, interest, new_debt


def opening_bridge(data):
    facts = data["facts"]
    assumptions = data["starting_assumptions"]
    outstanding = facts["issued_shares"] - facts["treasury_shares"]
    gross_debt = sum(facts[key] for key in (
        "short_bank_debt", "current_noncurrent_liabilities", "long_bank_debt",
        "noncurrent_lease", "long_payables",
    )) + assumptions["unpaid_purchase_guaranteed"]
    cash = facts["cash"] + facts["trading_financial_assets"] - assumptions["excess_cash_exclusion"]
    return {
        "issued_shares": facts["issued_shares"],
        "outstanding_shares": outstanding,
        "treasury_return_reserved_shares": facts["treasury_shares"],
        "fully_diluted_shares": outstanding + facts["treasury_shares"],
        "gross_financial_and_finance_like_obligations": gross_debt,
        "available_cash": cash,
        "net_financial_obligations": gross_debt - cash,
        "minority_equity_excluded_from_valued_operations": facts["minority_book_equity"],
        "excluded_nonoperating_investments_recovery": assumptions["other_equity_investment_recovery"],
    }


def project(data, scenario, bridge):
    facts = data["facts"]
    base = data["starting_assumptions"]
    growth = scenario["growth"]
    distributions = scenario.get("cash_per_share", base["base_distributions_per_share"])
    lens_shipments_timing = scenario.get("iol_volume_timing", [1] * 5)
    segment_base = [base["myopia_revenue"], base["soft_lens_revenue"], base["sports_revenue"],
                    base["other_revenue"]]
    attributable_share = [1, 1, base["soft_lens_profit_attribution_estimate"], facts["demai_owned"], 1]
    cash = bridge["available_cash"]
    debt = bridge["gross_financial_and_finance_like_obligations"]
    working_capital = base["parent_attributable_opening_working_capital"]
    operating_capital = base["parent_attributable_opening_operating_capital"]
    shares = bridge["fully_diluted_shares"]
    scheduled_repayments = scenario.get("repayment_schedule", base["repayment_schedule"])
    parent_capex_and_support = scenario.get("parent_capex_and_net_support", base["parent_capex_and_net_support"])
    parent_cash = facts["parent_h1_cash_and_trading_assets"]
    parent_legal_profit = facts["parent_h1_undistributed_profit"]
    parent_cash_floor = base["parent_minimum_cash"]
    incremental_roic_cap = scenario.get("operating_incremental_roic_cap")
    rows = []
    for year in range(1, 6):
        index = year - 1
        volumes = base["iol_million_units"] * (1 + growth[0]) ** year * lens_shipments_timing[index]
        invoice_per_lens = base["iol_invoice_per_unit"] * (1 + growth[1]) ** year
        segment_revenues = [volumes * invoice_per_lens] + [
            sales * (1 + rate) ** year for sales, rate in zip(segment_base, growth[2:], strict=True)
        ]
        revenue = sum(segment_revenues)
        margins = [
            now + (year5 - now) * year / 5
            for now, year5 in zip(base["segment_after_tax_operating_margins"],
                                  scenario["year5_margins"], strict=True)
        ]
        parent_nopat = sum(
            sales * margin * share for sales, margin, share in
            zip(segment_revenues, margins, attributable_share, strict=True)
        ) - revenue * scenario["central_cost_rate"]
        year_end_working_capital = revenue * scenario["working_capital_ratio"][index]
        net_investment = scenario["net_capex"][index] + year_end_working_capital - working_capital
        if rows and incremental_roic_cap is not None:
            capital_to_support_profit = (parent_nopat - rows[-1]["parent_nopat"]) / incremental_roic_cap
            net_investment = max(net_investment, capital_to_support_profit)
        fcff = parent_nopat - net_investment
        operating_capital += net_investment
        working_capital = year_end_working_capital
        deposit_cash = base["deposit_cash_at_year1"] if year == 1 else 0
        repayment = min(debt, scheduled_repayments[index])
        cash_paid = shares * distributions[index]
        cash, debt, interest, new_debt = roll_financing(
            cash, debt, fcff + deposit_cash, scenario["net_funding_rate"],
            base["available_cash_after_tax_yield"], cash_paid, repayment,
        )
        parent_income = parent_nopat * scenario["parent_operating_cash_share"] - interest
        parent_legal_profit += parent_income - cash_paid
        parent_cash += (parent_income + deposit_cash - cash_paid
                        - parent_capex_and_support[index]
                        - repayment * base["share_of_debt_repayments_funded_by_parent"])
        assert parent_legal_profit >= 0 and parent_cash >= parent_cash_floor
        rows.append({
            "revenue": revenue, "iol_million_units": volumes,
            "iol_invoice_per_unit": invoice_per_lens, "segment_revenue": segment_revenues,
            "parent_nopat": parent_nopat, "parent_after_funding_profit": parent_nopat - interest,
            "operating_capital": operating_capital, "net_investment": net_investment,
            "working_capital": working_capital, "fcff": fcff,
            "net_after_tax_funding_cost": interest, "new_debt_for_cash_floor": new_debt,
            "debt": debt, "excess_cash": cash, "parent_cash": parent_cash,
        })
    rate = scenario["holder_discount_rate"]
    parent_releasable_cash = min(cash, parent_cash - parent_cash_floor)
    lag_years = base["year5_lagged_cash_release_years"]
    lagged_cash_value = present_value([(cash - parent_releasable_cash) / lag_years] * lag_years, rate)
    terminal = (
        rows[-1]["parent_nopat"] * scenario["year5_multiple"]
        + parent_releasable_cash + lagged_cash_value - debt
        + bridge["excluded_nonoperating_investments_recovery"]
    ) / shares
    terminal = max(0, terminal)
    value = present_value(distributions, rate) + terminal / (1 + rate) ** 5
    return {
        "cash_per_share": distributions,
        "year5_equity_per_share": terminal,
        "present_equity_per_share": value,
        "terminal_pv_weight": terminal / (1 + rate) ** 5 / value,
        "year5_parent_releasable_cash": parent_releasable_cash,
        "year5_delayed_cash_economic_value": lagged_cash_value,
        "attributable_incremental_roic_y1_to_y5": (
            (rows[-1]["parent_nopat"] - rows[0]["parent_nopat"])
            / (rows[-1]["operating_capital"] - rows[0]["operating_capital"])
        ),
        "years": rows,
    }


def operating_dcf(projection, scenario, bridge, deposit_cash):
    discount_rate = scenario["dcf_discount_rate"]
    stable_growth = scenario["dcf_long_growth_rate"]
    roic = scenario["dcf_incremental_roic"]
    fcff = [year["fcff"] for year in projection["years"]]
    profit = projection["years"][-1]["parent_nopat"]
    for step in range(5):
        transition_start = scenario["dcf_y6_growth_rate"]
        transition_end = scenario.get("dcf_y10_growth_rate", stable_growth)
        growth = transition_start + (transition_end - transition_start) * step / 4
        next_profit = profit * (1 + growth)
        fcff.append(next_profit - (next_profit - profit) / roic)
        profit = next_profit
    steady_cash = profit * (1 + stable_growth) - profit * stable_growth / roic
    assert 0 <= stable_growth < discount_rate and steady_cash > 0
    terminal_operating_value = steady_cash / (discount_rate - stable_growth)
    enterprise_value = present_value(fcff, discount_rate) + terminal_operating_value / (1 + discount_rate) ** 10
    equity_value = (
        enterprise_value - bridge["net_financial_obligations"] + deposit_cash / (1 + discount_rate)
        + bridge["excluded_nonoperating_investments_recovery"]
    ) / bridge["fully_diluted_shares"]
    return equity_value


def prior_basis_check(data, bridge, current_projection):
    """Separate the prior earnings pace from updated earnings and valuation assumptions."""
    prior = data["prior_basis_counterfactual"]
    near_term_growth = prior["year1_to_year5_growth"]
    incremental_roic = prior["incremental_roic"]
    former_year1 = prior["old_group_year1_nopat"] - prior["old_year1_estimated_minority_nopat"]
    current_year1 = current_projection["years"][0]["parent_nopat"]
    first_year_investment = current_projection["years"][0]["net_investment"]
    deposit = data["starting_assumptions"]["deposit_cash_at_year1"]
    prior_rates = {
        "dcf_discount_rate": prior["operating_discount_rate"],
        "dcf_y6_growth_rate": prior["year6_to_10_growth"],
        "dcf_y10_growth_rate": prior["year6_to_10_growth"],
        "dcf_long_growth_rate": prior["long_growth"],
        "dcf_incremental_roic": incremental_roic,
    }
    comparison = {}
    for label, year1_profit in (("former_earnings_start", former_year1),
                                ("updated_earnings_start", current_year1)):
        cash_flows = [{"parent_nopat": year1_profit, "fcff": year1_profit - first_year_investment}]
        for year in range(2, 6):
            last_profit = cash_flows[-1]["parent_nopat"]
            profit = year1_profit * (1 + near_term_growth) ** (year - 1)
            cash_flows.append({
                "parent_nopat": profit, "fcff": profit - (profit - last_profit) / incremental_roic,
            })
        comparison[label] = round(operating_dcf({"years": cash_flows}, prior_rates, bridge, deposit), 2)
    comparison["full_current_operating_path_under_prior_dcf_tail"] = round(
        operating_dcf(current_projection, prior_rates, bridge, deposit), 2)
    return comparison


def sensitivity(data, bridge):
    base = data["scenarios"]["base_low"]
    baseline = project(data, base, bridge)["present_equity_per_share"]
    shocks = {}
    for label, variable, adjustment in (
        ("iol_annual_invoice_growth_minus_2pp", ("growth", 1), -0.02),
        ("lens_y5_margin_minus_3pp", ("year5_margins", 2), -0.03),
        ("working_capital_rates_plus_5pp", ("working_capital_ratio", None), 0.05),
        ("y1_and_y2_net_capex_plus_100m_in_total", ("net_capex", None), [50, 50, 0, 0, 0]),
        ("exit_multiple_minus_2x", ("year5_multiple", None), -2),
    ):
        scenario = deepcopy(base)
        key, index = variable
        if index is not None:
            scenario[key][index] += adjustment
        elif isinstance(adjustment, list):
            scenario[key] = [a + b for a, b in zip(scenario[key], adjustment, strict=True)]
        elif isinstance(scenario[key], list):
            scenario[key] = [value + adjustment for value in scenario[key]]
        else:
            scenario[key] += adjustment
        shocks[label] = round(project(data, scenario, bridge)["present_equity_per_share"] - baseline, 2)
    return shocks


def run_model(data):
    bridge = opening_bridge(data)
    investment_budget = data["starting_assumptions"]["lens_project_capex_in_gross_investment"]
    assert isclose(sum(investment_budget), data["facts"]["lens_project_unspent_budget_end_july"])
    projections = {name: project(data, data["scenarios"][name], bridge) for name in SCENARIOS}
    anchor = {name: round(item["present_equity_per_share"], 2) for name, item in projections.items()}
    assert list(anchor.values()) == sorted(anchor.values()) and min(anchor.values()) >= 0
    low, high = projections["base_low"], projections["base_high"]
    assert low["cash_per_share"] == high["cash_per_share"]
    year5 = {side: round(item["year5_equity_per_share"], 4) for side, item in (("low", low), ("high", high))}
    for side, item in (("low", low), ("high", high)):
        flows = item["cash_per_share"].copy()
        flows[-1] += year5[side]
        assert round(present_value(flows, data["scenarios"][f"base_{side}"]["holder_discount_rate"]), 2) == anchor[f"base_{side}"]
    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {"low": anchor["base_low"], "high": anchor["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["model_as_of"],
            "base_case_distributions_per_share": low["cash_per_share"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": year5},
        },
        "scenarios": {
            "currency": "CNY", **anchor,
            "horizon_note": "主方法将第五年正常化归属经营利润及净金融资产与实际现金分配折现。情景同时改变晶体量价、业务利润、占款、扩产、筹资成本及分配能力。",
        },
        "return_model_note": NOTE,
        "lens_project_capex_included_in_gross_investment": investment_budget,
        "cross_check_operating_dcf": {
            name: round(operating_dcf(projections[name], data["scenarios"][name], bridge,
                                      data["starting_assumptions"]["deposit_cash_at_year1"]), 2)
            for name in ("base_low", "base_high")
        },
        "prior_basis_on_current_bridge_price_per_share": prior_basis_check(data, bridge, low),
        "opening_common_equity_bridge": {key: round(value, 6) for key, value in bridge.items()},
        "scenario_details": {
            name: {key: value for key, value in item.items() if key != "years"} | {
                "years": [{key: [round(v, 2) for v in value] if isinstance(value, list)
                           else round(value, 2) for key, value in year.items()} for year in item["years"]]}
            for name, item in projections.items()
        },
        "base_low_sensitivity_cny_per_share": sensitivity(data, bridge),
    }


def verify():
    assert present_value([11, 12.1], 0.1) == 20.0
    assert roll_financing(20, 100, 30, 0.10, 0.025, 6, 25) == (9.5, 75, 9.5, 0)
    assert roll_financing(5, 100, 0, 0.0, 0.0, 0, 10) == (0, 95, 0.0, 5.0)


if __name__ == "__main__":
    verify()
    inputs = json.loads((ROOT / "2026-Q3-input.json").read_text())
    result = run_model(inputs)
    print(json.dumps(result, ensure_ascii=False, indent=2))
