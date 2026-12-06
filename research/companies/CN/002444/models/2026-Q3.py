#!/usr/bin/env python3
"""巨星科技 2026-Q3。金额为人民币亿元，股数为亿股。"""
import argparse
import json
import math
from copy import deepcopy
from pathlib import Path

STEM = Path(__file__).with_suffix("")


def current_value(cash_flows, terminal_equity, rate):
    return sum(amount / (1 + rate) ** year
               for year, amount in enumerate(cash_flows, 1)) + (
                   terminal_equity / (1 + rate) ** len(cash_flows))


def operating_year(revenue, margin, working_capital, capex, prior_revenue, prior_wc,
                   fixed_capital, facts):
    depreciation = revenue * facts["depreciation_ratio"]
    common_operating_profit = revenue * margin * (1 - facts["operating_tax_rate"])
    common_operating_profit -= revenue * facts["minority_profit_ratio"]
    wc_change = revenue * working_capital - prior_revenue * prior_wc
    net_fixed_investment = capex - depreciation
    fixed_capital += net_fixed_investment
    liquidity_change = (revenue - prior_revenue) * facts["operating_liquidity_intensity"]
    owner_cash = common_operating_profit - wc_change - net_fixed_investment - liquidity_change
    assert math.isclose(owner_cash + wc_change + net_fixed_investment + liquidity_change,
                        common_operating_profit)
    return dict(revenue=revenue, margin=margin, working_capital=revenue * working_capital,
                fixed_capital=fixed_capital, capex=capex, depreciation=depreciation,
                working_capital_change=wc_change, net_fixed_investment=net_fixed_investment,
                operating_liquidity_change=liquidity_change,
                common_operating_profit=common_operating_profit, owner_cash=owner_cash)


def opening_bridge(facts):
    deposits = sum(facts["term_deposits_eligible"].values())
    cash = facts["cash_equivalents_q3"] + facts["trading_financial_assets_q3"] + deposits
    spend = facts["paid_oct_dividend"] + facts["cleaning_purchase_cny"] + facts["bank_payment_reserve"]
    return {"eligible_cash": cash, "working_liquidity": facts["operating_cash_reserve"],
            "post_quarter_commitments": spend,
            "opening_excess_cash": cash - spend - facts["operating_cash_reserve"] - facts["minority_financial_reserve"],
            "minority_financial_reserve": facts["minority_financial_reserve"],
            "opening_bank_debt": facts["short_bank_debt_q3"]}


def run_case(case, facts, payout_policy):
    bridge = opening_bridge(facts)
    revenue = facts["run_rate_revenue"]
    prior_wc = facts["opening_working_capital"] / revenue
    fixed_capital = facts["opening_operating_fixed_capital"]
    excess_cash, debt = bridge["opening_excess_cash"], bridge["opening_bank_debt"]
    initial_balanced_cash = excess_cash
    shareholder_cash, operating, capital = [], [], []
    parent_legal_profit = facts["parent_h1_legal_profit"] - facts["paid_oct_dividend"]
    parent_available = 0.0
    for year, growth in enumerate(case["growth"]):
        new_revenue = revenue * (1 + growth)
        wc = case["working_capital"][year]
        result = operating_year(new_revenue, case["margin"][year], wc, case["cash_capex"][year],
                                revenue, prior_wc, fixed_capital, facts)
        operating.append(result)
        debt_payment = min(debt, case["bank_debt_repayment"][year])
        interest = (debt - debt_payment / 2) * case["debt_rate"] * (1 - facts["operating_tax_rate"])
        debt -= debt_payment
        affiliate_cash = case["affiliate_cash"][year]
        capital_leak = case["integration_and_noncore_spend"][year]
        pre_payment_cash = excess_cash + result["owner_cash"] + affiliate_cash - debt_payment - interest - capital_leak
        parent_operating_cash = min(case["parent_own_cash"][year], max(0.0, result["owner_cash"]))
        subsidiary_cash = min(case["parent_subsidiary_transfer"][year],
                              max(0.0, result["owner_cash"] - parent_operating_cash))
        parent_available += parent_operating_cash + subsidiary_cash
        distribution = min(payout_policy[year], max(0.0, pre_payment_cash),
                           parent_available, parent_legal_profit)
        parent_available -= distribution
        parent_legal_profit -= distribution
        excess_cash = pre_payment_cash - distribution
        assert excess_cash >= -1e-10 and fixed_capital > 0
        assert math.isclose(debt_payment + interest + capital_leak + distribution + excess_cash,
                            initial_balanced_cash + result["owner_cash"] + affiliate_cash)
        shareholder_cash.append(distribution / facts["shares"])
        capital.append(dict(debt_payment=debt_payment, after_tax_interest=interest, debt_end=debt,
                            affiliate_cash=affiliate_cash, other_spend=capital_leak,
                            shareholder_distribution=distribution, excess_cash_end=excess_cash,
                            parent_own_cash=parent_operating_cash, parent_subsidiary_transfer=subsidiary_cash,
                            parent_cash_headroom=parent_available, parent_legal_profit=parent_legal_profit))
        initial_balanced_cash = excess_cash
        revenue, prior_wc, fixed_capital = new_revenue, wc, result["fixed_capital"]

    rate, g = case["equity_discount"], case["terminal_growth"]
    margin = case["margin"][-1]
    # 持有人五年接口之后，用 Y6—Y10 逐年把收入和利润率拉向稳态。
    # 维持资本开支含租赁现金和更新价差。增量固定资本与新增收入配比。
    # 维护溢价是更换成本高于会计折旧的差额，不作为新增生产能力。
    maintenance_premium = facts["maintenance_premium_ratio"]
    transition, smooth_growth = [], case["growth"][-1]
    for step in range(1, 6):
        converted_growth = smooth_growth + (g - smooth_growth) * step / 5
        converted_margin = margin + (case["terminal_margin"] - margin) * step / 5
        new_revenue = revenue * (1 + converted_growth)
        capex = new_revenue * facts["depreciation_ratio"] + (new_revenue - revenue) * case["incremental_fixed_intensity"]
        result = operating_year(new_revenue, converted_margin, prior_wc, capex, revenue, prior_wc, fixed_capital, facts)
        transition.append(result["owner_cash"] - new_revenue * maintenance_premium)
        revenue, fixed_capital = new_revenue, result["fixed_capital"]

    assert rate > g >= 0
    new_revenue = revenue * (1 + g)
    sustaining_capex = new_revenue * facts["depreciation_ratio"] + (new_revenue - revenue) * case["incremental_fixed_intensity"]
    steady = operating_year(new_revenue, case["terminal_margin"], prior_wc, sustaining_capex,
                            revenue, prior_wc, fixed_capital, facts)
    steady_cash = steady["owner_cash"] - new_revenue * maintenance_premium
    future_operating_value = current_value(transition, steady_cash / (rate - g), rate)
    affiliate_value = case["sustainable_affiliate_cash"] / case["affiliate_yield"]
    assert debt == 0, "剩余银行债务须单独计入Y5权益"
    financial_bridge = excess_cash + affiliate_value
    terminal_per_share = (future_operating_value + financial_bridge) / facts["shares"]
    current_value_per_share = current_value(shareholder_cash, terminal_per_share, rate)
    y5 = operating[-1]
    multiple_value = (y5["common_operating_profit"] * case["crosscheck_multiple"] + financial_bridge) / facts["shares"]
    independent_value = current_value(shareholder_cash, multiple_value, rate)
    incremental_capital = (y5["fixed_capital"] + y5["working_capital"]
                           - operating[0]["fixed_capital"] - operating[0]["working_capital"])
    incremental_capital += (y5["revenue"] - operating[0]["revenue"]) * facts["operating_liquidity_intensity"]
    incremental_profit = y5["common_operating_profit"] - operating[0]["common_operating_profit"]
    return dict(value=current_value_per_share, distributions=shareholder_cash,
                terminal_equity_per_share=terminal_per_share,
                terminal_pv_share=terminal_per_share / (1 + rate) ** 5 / current_value_per_share,
                discount_rate=rate, equity_crosscheck=independent_value,
                terminal_operating_equity=future_operating_value, terminal_affiliate_equity=affiliate_value,
                y5_excess_cash=excess_cash, operating=operating, capital=capital, y6_y10_cash=transition,
                terminal_steady_cash=steady_cash, incremental_capital=incremental_capital,
                incremental_profit=incremental_profit)


def model(inputs):
    assert math.isclose(current_value([10, 10], 110, .10), 108.26446280991735)
    sample = operating_year(110, .1, .2, 4, 100, .2, 30,
                            {"depreciation_ratio": 2 / 110, "operating_tax_rate": 0,
                             "minority_profit_ratio": 0, "operating_liquidity_intensity": 0})
    assert math.isclose(sample["owner_cash"], 7) and math.isclose(sample["fixed_capital"], 32)
    facts = inputs["company_facts"]
    cases = {key: run_case(case, facts, inputs["dividend_budgets"][case["dividend_budget"]])
             for key, case in inputs["cases"].items()}
    low, high = cases["base_low"], cases["base_high"]
    assert low["distributions"] == high["distributions"]
    values = {key: round(case["value"], 2) for key, case in cases.items()}
    ordered = [values[name] for name in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert ordered == sorted(ordered) and ordered[0] >= 0
    value_range = {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"}
    payout = [round(x, 6) for x in low["distributions"]]
    terminal = {key: round(case["terminal_equity_per_share"], 6) for key, case in
                (("low", low), ("high", high))}
    for key, case in (("low", low), ("high", high)):
        assert round(current_value(payout, terminal[key], case["discount_rate"]), 2) == value_range[key]
    sensitivities = {}
    refinancing_stress_cash = {}
    for name in ("base_low", "base_high"):
        source = inputs["cases"][name]
        budget = inputs["dividend_budgets"][source["dividend_budget"]]
        lower_margin = deepcopy(source)
        lower_margin["margin"] = [margin - 0.01 for margin in source["margin"]]
        lower_margin["terminal_margin"] -= 0.01
        delayed_cash = deepcopy(source)
        delayed_cash["working_capital"] = [wc + 0.04 for wc in source["working_capital"]]
        higher_capex = deepcopy(source)
        higher_capex["cash_capex"][0] += 2
        liquid_yield = dict(facts, term_deposits_eligible={"stress_no_credit": 0})
        settled_cash = dict(facts, cleaning_purchase_cny=0, bank_payment_reserve=0)
        noncore_spend = deepcopy(source)
        noncore_spend["integration_and_noncore_spend"] = [x + 3 for x in source["integration_and_noncore_spend"]]
        reduced_transfer = deepcopy(source)
        reduced_transfer["parent_subsidiary_transfer"] = [x * 0.5 for x in source["parent_subsidiary_transfer"]]
        no_renewal = dict(source, bank_debt_repayment=[facts["short_bank_debt_q3"], 0, 0, 0, 0])
        experiments = {
            "operating_margin_minus_one_point": (lower_margin, facts),
            "working_capital_plus_four_points": (delayed_cash, facts),
            "year_one_capex_plus_two_yi": (higher_capex, facts),
            "discount_plus_one_point": (dict(source, equity_discount=source["equity_discount"] + .01), facts),
            "deposits_withheld": (source, liquid_yield),
            "both_purchase_payments_already_in_q3_cash": (source, settled_cash),
            "low_return_cash_spend_three_yi_each_year": (noncore_spend, facts),
            "parent_subsidiary_transfer_halved": (reduced_transfer, facts),
            "no_bank_debt_renewal": (no_renewal, facts),
        }
        alternatives = {label: run_case(changed, f, budget) for label, (changed, f) in experiments.items()}
        sensitivities[name] = {label: round(result["value"] - cases[name]["value"], 2)
                               for label, result in alternatives.items()}
        refinancing_stress_cash[name] = alternatives["no_bank_debt_renewal"]["capital"][0]["excess_cash_end"]
    # 留存逐年现金、再投资和收敛核验，便于直接复算权益桥。
    return dict(symbol=inputs["symbol"], report_period=inputs["report_period"],
                value_range=value_range, return_model=dict(
                    schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                    model_as_of=inputs["information_cutoff"],
                    base_case_distributions_per_share=payout,
                    base_case_terminal_equity_value_range_per_share={"year_5": terminal}),
                scenarios=dict(currency="CNY", **values, horizon_note=inputs["horizon_note"]),
                return_model_note=inputs["return_model_note"], opening_bridge=opening_bridge(facts),
                cases=cases, sensitivity_delta_per_share=sensitivities,
                case_refinancing_stress_cash_end_y1=refinancing_stress_cash)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=STEM.with_name(STEM.name + "-input.json"))
    parser.add_argument("--output", type=Path, default=STEM.with_name(STEM.name + "-output.json"))
    args = parser.parse_args()
    result = model(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
