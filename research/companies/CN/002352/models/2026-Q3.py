"""顺丰控股普通股模型。Python 3 标准库，金额为人民币百万元，股数为百万股。"""

import argparse
from calendar import monthrange
from copy import deepcopy
from datetime import datetime
import json
from math import isclose
from pathlib import Path
from statistics import mean, median
import sys

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
for directory in (HERE / "2026-Q3", HERE.parents[2] / "research/companies/CN/002352/models/2026-Q3"):
    if (directory / "model.py").is_file():
        sys.path.insert(0, str(directory))
        break

import fixtures
import model


def accrual(inputs, state, budget, fraction):
    """结算一期租后经营现金，计算普通股和母公司当期可宣派利润。"""
    capital = inputs["capital"]
    tax = inputs["fiscal_base"]["tax_rate"]
    debt_interest = state["debt"] * capital["debt_interest_rate"] * (1 - tax) / 12
    cash_rate = capital["excess_cash_yield_before_tax"] * (1 - tax) / 12
    cash_interest = state["cash"] * cash_rate
    parent_profit = state["parent_cash"] * cash_rate - inputs["parent_policy"]["annual_net_expense"] / 12
    state["cash"] += fraction * (budget["common_unlevered_fcff"] - debt_interest + cash_interest)
    state["parent_cash"] += fraction * parent_profit
    return (fraction * (budget["common_nopat"] - debt_interest + cash_interest),
            fraction * parent_profit, fraction * (cash_interest - debt_interest))


def opening_at_cutoff(inputs, base_budget, as_of, exercise):
    """用同一正常化第四季度滚动，隔开三季报实数与未披露的截止日现金。"""
    state, bridge = model.initial_state(inputs, base_budget, exercise_all_options=exercise)
    for month, fraction in ((11, 1.0), (12, as_of.day / monthrange(as_of.year, 12)[1])):
        budget = model.monthly_operating_flow(inputs, base_budget, as_of.year, month)
        accrual(inputs, state, budget, fraction)
    q4 = inputs["post_period"]
    state["cash"] -= q4["bridge_repayment_after_q3_cny_m"]
    state["debt"] -= q4["bridge_repayment_after_q3_cny_m"]
    if state["debt"] <= 0:
        raise ValueError("桥贷款归还金额与披露的负债起点不符")
    model.check_cash_state(state, "2026年12月估值日")
    return state, bridge


def month_pieces(as_of, index):
    """以每月同日为节点，将前后两个自然月按各自天数分配。"""
    ordinal = as_of.year * 12 + as_of.month - 1 + index
    end_year, end_month_zero = divmod(ordinal, 12)
    prev_year, prev_month_zero = divmod(ordinal - 1, 12)
    prev_month, end_month = prev_month_zero + 1, end_month_zero + 1
    return ((prev_year, prev_month, 1 - as_of.day / monthrange(prev_year, prev_month)[1]),
            (end_year, end_month, as_of.day / monthrange(end_year, end_month)[1]))


def target_distribution(inputs, holding_year, projected_profit, previous_interim, normalized_fy26):
    """年度现金含上年末期与本年中期，第一年先扣已付的2026中期。"""
    rule = inputs["dividend_timing"]
    annual_payout = inputs["parent_policy"]["payout_fractions_holding_years"]
    prior_profit = normalized_fy26 if holding_year == 1 else projected_profit[holding_year - 1]
    prior_final = max(prior_profit * annual_payout[holding_year - 1] - previous_interim, 0.0)
    new_interim = max(projected_profit[holding_year], 0.0) * rule["h1_share_of_annual_profit"] * rule["h1_payout"]
    return prior_final + new_interim, new_interim


def cash_present_value(distributions, terminal_value, equity_rate):
    return (sum(amount / (1 + equity_rate) ** year for year, amount in enumerate(distributions, 1))
            + terminal_value / (1 + equity_rate) ** len(distributions))


def stable_cash_flow(inputs, budgets, as_of):
    """统计第十年末之后的连续十二个月，保留维护和增量资本。"""
    growth = inputs["capital"]["terminal_growth"]
    cap_reinvest = growth / inputs["capital"]["incremental_roic"]
    nci_reinvest = growth / inputs["nci"]["incremental_roic"]
    stable = 0.0
    for index in range(121, 133):
        for year, _, part in month_pieces(as_of, index):
            row = budgets[year]
            group = row["nopat"] * (1 - cap_reinvest) + row["replacement_gap"]
            outside = row["nci_nopat"] * (1 - nci_reinvest) + row["nci_replacement_gap"]
            stable += (group - outside) * part / 12
    return stable


def project(inputs, settings, as_of, exercise=False):
    base_budget = model.annual_budgets(inputs)
    state, bridge = opening_at_cutoff(inputs, base_budget, as_of, exercise)
    opening = deepcopy(state)
    branch = model.changed(inputs, settings["overrides"])
    cap = branch["capital"]
    budgets = model.annual_budgets(branch, settings["regime"], **settings.get("operating_adjustments", {}))
    policy = branch["parent_policy"]
    tax = inputs["fiscal_base"]["tax_rate"]
    opening_interest = (state["cash"] * cap["excess_cash_yield_before_tax"]
                        - state["debt"] * cap["debt_interest_rate"]) * (1 - tax)
    fy26_budget = base_budget[as_of.year]
    fy26 = fy26_budget["nopat"] - fy26_budget["nci_nopat"] + opening_interest
    annual_profit = {year - as_of.year: row["nopat"] - row["nci_nopat"] + opening_interest
                     for year, row in budgets.items() if year > as_of.year}
    prior_interim = inputs["dividend_timing"]["paid_interim_2026_cny_m"]
    accumulated_profit, accumulated_parent_profit = 0.0, 0.0
    annual, flows = [], []
    for index in range(1, 121):
        start_cash = state["cash"]
        monthly_cash, monthly_interest = 0.0, 0.0
        for year, month, fraction in month_pieces(as_of, index):
            budget = model.monthly_operating_flow(branch, budgets, year, month)
            profit, parent_profit, interest = accrual(branch, state, budget, fraction)
            accumulated_profit += profit
            accumulated_parent_profit += parent_profit
            monthly_cash += budget["common_unlevered_fcff"] * fraction
            monthly_interest += interest
        flows.append((index, monthly_cash))
        model.check_cash_state(state, f"第{index}月，分配前")
        paid = 0.0
        if index % 12 == 0:
            holding_year = index // 12
            target, prior_interim = target_distribution(branch, holding_year, annual_profit, prior_interim, fy26)
            fraction = target / accumulated_profit if accumulated_profit > 0 else 0.0
            payment = model.parent_waterfall(state, accumulated_profit, accumulated_parent_profit, policy, fraction)
            paid = payment["actual_distribution"]
            annual.append(payment)
            accumulated_profit, accumulated_parent_profit = 0.0, 0.0
        assert isclose(state["cash"], start_cash + monthly_cash + monthly_interest - paid, abs_tol=1e-7)
        model.check_cash_state(state, f"第{index}月，分配后")

    distributions = [row["distribution_per_share"] for row in annual[:5]]
    at_five = annual[4]["ending_state"]
    investments_at_five = opening["investments"] * (1 + cap["investment_value_growth"]) ** 5
    stable = stable_cash_flow(branch, budgets, as_of)
    assert abs(stable / sum(flow[1] for flow in flows[-12:]) - 1) < 0.12
    return {"opening": opening, "opening_bridge": bridge, "branch": branch, "budgets": budgets,
            "annual": annual, "flows": flows, "stable_cash_flow": stable,
            "distributions": distributions, "at_five": at_five, "investments_at_five": investments_at_five}


def value_projection(projection, equity_rate, operating_rate):
    state, cap = projection["at_five"], projection["branch"]["capital"]
    operating = model.operating_value(projection["flows"], projection["stable_cash_flow"],
                                     operating_rate, cap["terminal_growth"], 60)
    equity = (operating["operating_value"] + state["cash"] + projection["investments_at_five"] - state["debt"])
    terminal = max(equity, 0.0) / state["net_shares"]
    current = cash_present_value(projection["distributions"], terminal, equity_rate)
    return {"current": current, "year5_equity_per_share": terminal,
            "discount_rate_equity": equity_rate, "discount_rate_operating": operating_rate,
            "year5_remaining_operating_value_cny_m": operating["operating_value"],
            "year10_perpetuity_fraction_of_current_value": operating["terminal_pv"] / state["net_shares"] / (1 + equity_rate) ** 5 / current}


def auxiliary_value(projection):
    cap = projection["branch"]["capital"]
    normal = projection["budgets"][2027]
    state = projection["opening"]
    tax = projection["branch"]["fiscal_base"]["tax_rate"]
    economic_profit = (normal["nopat"] - normal["nci_nopat"] + normal["replacement_gap"]
                       - normal["nci_replacement_gap"] - state["debt"] * cap["debt_interest_rate"] * (1 - tax))
    growth = cap["terminal_growth"]
    multiple = (1 - growth / cap["normal_equity_roic_aux"]) / (cap["equity_discount_rate_aux"] - growth)
    value = (economic_profit * multiple + state["cash"] + state["investments"]) / state["net_shares"]
    return {"current_per_share": value, "normalized_common_profit_cny_m": economic_profit, "multiple": multiple}


def summarize_projection(projection, value):
    return {**value, "distributions_per_share": projection["distributions"],
            "dividend_shortfall_first_five_years_cny_m": [row["distribution_shortfall"] for row in projection["annual"][:5]],
            "year5_excess_common_cash_cny_m": projection["at_five"]["cash"],
            "year5_investments_cny_m": projection["investments_at_five"],
            "year5_common_nonlease_debt_cny_m": projection["at_five"]["debt"],
            "year5_normalized_group_revenue_cny_m": projection["budgets"][2031]["revenue"],
            "year5_common_nopat_cny_m": projection["budgets"][2031]["nopat"] - projection["budgets"][2031]["nci_nopat"],
            "year5_physical_maintenance_cny_m": projection["budgets"][2031]["maintenance"],
            "year5_physical_growth_capex_cny_m": projection["budgets"][2031]["physical_growth_capex"],
            "year5_lease_cash_cny_m": projection["budgets"][2031]["capitalized_lease_cash"],
            "year11_common_unlevered_fcf_cny_m": projection["stable_cash_flow"]}


def calculate(inputs):
    as_of = datetime.fromisoformat(inputs["information_cutoff"])
    assert as_of.month == 12
    checks = fixtures.run_closed_form_fixtures(model)
    assert isclose(cash_present_value([10.0] * 5, 100.0, 0.10), 100.0, abs_tol=1e-12)
    settings = inputs["scenarios"]
    projection = {name: project(inputs, path, as_of) for name, path in settings.items()}
    base = projection["base"]
    values = {name: value_projection(case, *settings[name]["rates"]) for name, case in projection.items()}
    for name, rates in inputs["base_endpoint_rates"].items():
        values[name] = value_projection(base, *rates)
    case_names = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = {name: round(values[name]["current"], 2) for name in case_names}
    assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0
    assert all(case["opening"]["net_shares"] == base["opening"]["net_shares"] for case in projection.values())
    note = inputs["publication_notes"]
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": base["distributions"],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {end: values[f"base_{end}"]["year5_equity_per_share"] for end in ("low", "high")}}
    }
    all_exercised = project(inputs, settings["base"], as_of, exercise=True)
    exercise_value = value_projection(all_exercised, *settings["base"]["rates"])["current"]
    assert abs(exercise_value - values["base"]["current"]) < 0.1
    sensitivities = {}
    for name, overrides in inputs["sensitivities"].items():
        sensitivity_case = {**settings["base"], "overrides": {**settings["base"]["overrides"], **overrides}}
        sensitivity = project(inputs, sensitivity_case, as_of)
        sensitivities[name] = value_projection(sensitivity, *settings["base"]["rates"])["current"]
    no_debt_movement = model.changed(inputs, {"post_period.bridge_repayment_after_q3_cny_m": 0.0})
    sensitivities["bridge_repaid_by_september"] = value_projection(
        project(no_debt_movement, settings["base"], as_of), *settings["base"]["rates"])["current"]
    turnover = inputs["a_share_turnover"]["daily_turnover_100m_cny"]
    assert len(turnover) == 20 and min(turnover.values()) > 0
    group_rows = base["budgets"]
    gross_growth_capital = sum(row["physical_growth_capex"] + row["delta_total_wc"]
                               for year, row in group_rows.items() if 2027 <= year <= 2031)
    nopat_increase = group_rows[2031]["nopat"] - group_rows[2026]["nopat"]

    return {"symbol": inputs["symbol"], "report_period": "2026-Q3",
            "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
            "scenarios": {"currency": "CNY", **anchors, "horizon_note": note["horizon_note"]},
            "valuation_note": note["valuation_note"], "return_model_note": note["return_model_note"],
            "return_model": return_model, "opening_balance_cny_m_or_m_shares": base["opening"],
            "opening_nci_and_liquidity_bridge": {key: base["opening_bridge"][key] for key in (
                "group_liquid_financial_cash_q3", "required_group_operating_cash", "nci_excess_cash", "group_nonlease_debt",
                "nci_nonlease_debt", "common_excess_cash_q3")},
            "normal_group_revenue_2027_cny_m": base["budgets"][2027]["revenue"],
            "first_holding_year_normal_common_profit_cny_m": base["annual"][0]["normal_common_profit"],
            "incremental_capital_2026_to_2031": {
                "physical_growth_capex_and_delta_operating_capital_cny_m": gross_growth_capital,
                "group_nopat_increase_cny_m": nopat_increase,
                "implied_incremental_return": nopat_increase / gross_growth_capital},
            "a_share_observed_turnover_100m_cny": {"first_date": min(turnover), "last_date": max(turnover),
                                                  "mean": mean(turnover.values()), "median": median(turnover.values()),
                                                  "minimum": min(turnover.values()), "maximum": max(turnover.values())},
            "scenario_estimates": {name: summarize_projection(case, values[name]) for name, case in projection.items()},
            "base_endpoint_values": {name: values[name] for name in ("base_low", "base_high")},
            "auxiliary_normal_earnings": auxiliary_value(base),
            "full_option_exercise_current_per_share": exercise_value,
            "sensitivities_current_per_share": sensitivities,
            "conditional_hk_reit": model.conditional_property_cases(inputs, base["opening"]["net_shares"]),
            "checks": {"cash_waterfall": "pass", "closed_form_fixture_count": len(checks["checks"]) + 1,
                       "scenario_order": "pass", "common_share_count": "pass", "year10_to_stable_cash": "pass"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "2026-Q3-input.json")
    args = parser.parse_args()
    inputs = json.loads(args.input.read_text(encoding="utf-8"))
    print(json.dumps(calculate(inputs), ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
