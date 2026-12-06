#!/usr/bin/env python3
"""时代电气普通股价值模型。使用亿元、亿股与人民币元，仅依赖 Python 标准库。"""
import argparse
import copy
import json
from math import isclose
from pathlib import Path


def present_value(cashflows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cashflows, 1))


def opening_bridge(data):
    facts = data["opening"]
    identified_finance = (
        facts["cash_equivalents_q3"]
        + facts["trading_financial_assets_q3"]
        + facts["current_noncurrent_assets_q3"] - facts["nondeposit_current_h1"]
        + facts["other_noncurrent_assets_q3"] - facts["nondeposit_long_h1"]
    )
    parent_cash = identified_finance * facts["parent_location_share"]
    sub_cash = identified_finance - parent_cash
    sub_attributable = sub_cash * facts["sub_surplus_common_share"]
    parent_finance = (
        parent_cash - facts["parent_operating_cash"] - facts["h1_dividend_paid_in_october"]
        - facts["parent_debt_and_leases"] - facts["affiliate_financing_at_face"]
    )
    sub_finance = (
        sub_attributable - facts["sub_operating_cash_attributable"] - facts["sub_debt_and_leases_attributable"]
        - facts["igct_reserve_attributable"]
    )
    working_capital_proxy = sum(facts["working_capital_components"].values())
    assert isclose(sum(row["working_capital_start"] for row in data["operations"]),
                   working_capital_proxy, abs_tol=0.5)
    return {
        "group_financial_principal_before_minimum_cash": identified_finance,
        "parent_surplus": parent_finance,
        "subsidiaries_attributable_surplus": sub_finance,
        "parent_legal_retained_profit": facts["parent_retained_q3"],
        "subsidiaries_model_retained_profit": facts["subs_legal_start"],
        "identified_group_working_capital": working_capital_proxy,
        "group_2026q3_attributable_book_equity": facts["book_equity_common"],
        "group_2026q3_noncontrolling_book_equity": facts["book_equity_minority"],
    }


def project(data, case, rate):
    start = opening_bridge(data)
    terms = data["common"]
    groups = data["operations"]
    sales = [group["estimated_2026_revenue"] for group in groups]
    working_capital = [group["working_capital_start"] for group in groups]
    ownership = [group["common_share"] for group in groups]
    parent_fraction = [group["parent_operating_share"] for group in groups]
    parent_cash = start["parent_surplus"]
    sub_cash = start["subsidiaries_attributable_surplus"]
    parent_retained = start["parent_legal_retained_profit"]
    sub_retained = start["subsidiaries_model_retained_profit"]
    shares = data["shares_yi"]
    records = []
    operating_cash_floor = (
        data["opening"]["parent_operating_cash"]
        + data["opening"]["sub_operating_cash_attributable"] / data["opening"]["sub_surplus_common_share"]
    )
    opening_sales = sum(sales)
    fixed_operating_capital = data["opening"]["book_operating_fixed_capital"]

    for year in range(1, 11):
        # 前三年可受短期发货、去库存和付款扰动，第四至五年转向正常应用增速。
        growth = case["growth_1_3" if year <= 3 else "growth_4_5" if year <= 5 else "growth_6_10"]
        if year >= 6:
            tail_weight = (year - 6) / 4
            growth = [segment_growth * (1 - tail_weight) + case["tail_growth"] * tail_weight
                      for segment_growth in growth]
        margins = case["ebit_1_3" if year <= 3 else "ebit_4_5" if year <= 5 else "ebit_6_10"]
        ratios = case["wc_1_3" if year <= 3 else "wc_4_10"]
        prior_sales = sales
        sales = [prior * (1 + change) for prior, change in zip(prior_sales, growth)]
        updated_wc = [revenue * ratio for revenue, ratio in zip(sales, ratios)]
        change_wc = [closing - opening for closing, opening in zip(updated_wc, working_capital)]
        working_capital = updated_wc
        minimum_cash_change = [operating_cash_floor * (current - previous) / opening_sales
                               for current, previous in zip(sales, prior_sales)]
        depreciation = [revenue * group["da_rate"] for revenue, group in zip(sales, groups)]
        capex = []
        for index, (group, depreciation_amount) in enumerate(zip(groups, depreciation)):
            capacity_investment = group["growth_capex_per_incremental_sales"] * max(
                0, sales[index] - prior_sales[index]
            ) * case["expansion_multiplier"]
            # 已签资本承诺属于项目投入的一部分。按对应项目逐年检查最低付款额。
            committed = group["capex_commitment_floor"][year - 1] if year <= 3 else 0
            capex.append(depreciation_amount * case["maintenance_to_da"] + max(capacity_investment, committed))
        fixed_operating_capital += sum(capex) - sum(depreciation)
        ebit = [revenue * margin for revenue, margin in zip(sales, margins)]
        segment_profit = [profit * (1 - terms["operating_tax"]) for profit in ebit]
        owner_profit = [profit * fraction for profit, fraction in zip(segment_profit, ownership)]
        owner_cash = [
            profit + (da - investment - working - reserve_change) * fraction
            for profit, da, investment, working, reserve_change, fraction in zip(
                owner_profit, depreciation, capex, change_wc, minimum_cash_change, ownership
            )
        ]
        parent_operating_profit = sum(profit * fraction for profit, fraction in zip(owner_profit, parent_fraction))
        parent_operating_cash = sum(cash * fraction for cash, fraction in zip(owner_cash, parent_fraction))
        subsidiary_operating_profit = sum(owner_profit) - parent_operating_profit
        subsidiary_operating_cash = sum(owner_cash) - parent_operating_cash
        # 支付起点已入固定资产的设备应付款，避免又记一份固定资本。
        existing_obligations = 0.0
        if year <= len(terms["opening_payable_cash_schedule"]):
            timing = terms["opening_payable_cash_schedule"][year - 1]
            equipment = data["opening"]["spending_payable_proxy"] * timing
            equity_investment = data["opening"]["other_investment_payable_proxy"] * timing
            parent_operating_cash -= equipment * 0.30 + equity_investment
            subsidiary_operating_cash -= equipment * 0.70 * 0.80
            existing_obligations = equipment * (0.30 + 0.70 * 0.80) + equity_investment
        ordinary_owner_cash = sum(owner_cash) - existing_obligations
        parent_interest = parent_cash * terms["net_cash_yield"]
        sub_interest = sub_cash * terms["net_cash_yield"]
        sub_cash_before_upstream = sub_cash + subsidiary_operating_cash + sub_interest
        sub_retained_before_upstream = (
            sub_retained + subsidiary_operating_profit * (1 - terms["reserve_withholding"]) + sub_interest
        )
        if sub_cash_before_upstream < 0:
            # 经营现金透支由母公司剩余流动性补足，扩产压力会降低普通股可付现金。
            funding = -sub_cash_before_upstream
            sub_cash_before_upstream += funding
        else:
            funding = 0.0
        upstream = max(0, min(
            sub_cash_before_upstream, sub_retained_before_upstream,
            case["sub_affiliate_payout"] * max(0, subsidiary_operating_profit),
        ))
        sub_cash_closing = sub_cash_before_upstream - upstream
        sub_retained = sub_retained_before_upstream - upstream
        parent_cash_before_payment = parent_cash + parent_operating_cash + parent_interest + upstream - funding
        parent_retained_before_payment = (
            parent_retained + (parent_operating_profit + upstream) * (1 - terms["reserve_withholding"])
            + parent_interest
        )
        confirmed_dividend = shares * data["declared_unpaid_dividend_per_share"] if year == 1 else 0
        normalized_net_profit = sum(owner_profit) + parent_interest + sub_interest
        desired_distribution = max(0, normalized_net_profit * case["recurring_payout"]) + confirmed_dividend
        dividend = max(0, min(desired_distribution, parent_cash_before_payment, parent_retained_before_payment))
        assert dividend + 1e-9 >= confirmed_dividend
        assert parent_cash_before_payment >= 0, "母公司经营付款超过可用预算"
        parent_cash_closing = parent_cash_before_payment - dividend
        parent_retained = parent_retained_before_payment - dividend
        assert isclose(
            parent_cash_closing + sub_cash_closing,
            parent_cash + sub_cash + ordinary_owner_cash + parent_interest + sub_interest - dividend,
            abs_tol=1e-8,
        )
        assert isclose(sum(segment_profit), sum(owner_profit) + sum(
            profit * (1 - fraction) for profit, fraction in zip(segment_profit, ownership)
        ), abs_tol=1e-8)
        records.append({
            "year": year, "sales": sum(sales), "segment_sales": sales, "group_working_capital": sum(working_capital),
            "capex": sum(capex), "depreciation": sum(depreciation), "working_cash_use": sum(change_wc),
            "current_cash_reserves_added": sum(minimum_cash_change),
            "existing_obligations_attributable_paid": existing_obligations,
            "operating_capital": fixed_operating_capital + sum(working_capital) + operating_cash_floor * sum(sales) / opening_sales,
            "group_operating_profit": sum(segment_profit),
            "attributable_operating_cash": ordinary_owner_cash, "attributable_operating_profit": sum(owner_profit),
            "net_profit_with_financial_interest": normalized_net_profit,
            "parent_distributable_cash": parent_cash_closing, "subsidiaries_distributable_cash": sub_cash_closing,
            "group_distributions": dividend, "distribution_per_share": dividend / shares,
            "parent_legal_retained_profit": parent_retained, "sub_upstream": upstream,
            "sub_cash_support": funding, "parent_operating_profit": parent_operating_profit,
            "sub_operating_profit": subsidiary_operating_profit,
        })
        parent_cash, sub_cash = parent_cash_closing, sub_cash_closing

    tail_growth = case["tail_growth"]
    reinvestment_rate = tail_growth / case["tail_roic"]
    assert 0 <= tail_growth < rate and 0 <= reinvestment_rate < 1
    # 上划等待折算到 Y10。随后本金年度分布按同一税后现金收益率增长。
    delay = case["sub_release_delay"]
    cash_delay_factor = ((1 + terms["net_cash_yield"]) / (1 + rate)) ** delay
    operating_delay_factor = (1 + rate) ** -delay
    tail_year_cash = (1 - reinvestment_rate) * (1 + tail_growth) * (
        records[-1]["parent_operating_profit"] + records[-1]["sub_operating_profit"] * operating_delay_factor
    )
    end_y10_operating = tail_year_cash / (rate - tail_growth)
    end_y10_finance = parent_cash + sub_cash * cash_delay_factor
    y6_to_y10 = [row["distribution_per_share"] for row in records[5:]]
    terminal_y5 = present_value(y6_to_y10, rate) + (
        (end_y10_operating + end_y10_finance) / shares / (1 + rate) ** 5
    )
    first_five = [row["distribution_per_share"] for row in records[:5]]
    value = present_value(first_five[:-1] + [first_five[-1] + terminal_y5], rate)
    return {
        "value": value, "return_distributions": first_five, "terminal_y5": terminal_y5,
        "operating_value_y10": end_y10_operating, "financial_assets_y10": end_y10_finance,
        "dividend_pv_y5_from_years_6_to_10": present_value(y6_to_y10, rate),
        "residual_pv_y5_from_year_10": (end_y10_operating + end_y10_finance) / shares / (1 + rate) ** 5,
        "tail_operating_pv_fraction": end_y10_operating / shares / (1 + rate) ** 10 / value,
        "terminal_y5_pv_fraction": terminal_y5 / (1 + rate) ** 5 / value,
        "rate": rate, "years": records,
    }


def earnings_comparison(data, base, rate, multipliers):
    shares = data["shares_yi"]
    row = base["years"][4]
    five = base["return_distributions"]
    delay_factor = ((1 + data["common"]["net_cash_yield"]) / (1 + rate)) ** data["cases"]["base"]["sub_release_delay"]
    existing_finance = row["parent_distributable_cash"] + row["subsidiaries_distributable_cash"] * delay_factor
    return [
        present_value(five, rate) + (
            row["attributable_operating_profit"] * multiple + existing_finance
        ) / shares / (1 + rate) ** 5
        for multiple in multipliers
    ]


def calculate(data):
    assert data["shares_yi"] == (
        data["opening"]["a_shares"] + data["opening"]["h_shares"]
    ) / 1e8
    case_defs = data["cases"]
    rates = data["discount_rates"]
    cases = {
        "structural_bear": project(data, case_defs["structural_bear"], rates["structural_bear"]),
        "cyclical_bear": project(data, case_defs["cyclical_bear"], rates["cyclical_bear"]),
        "base_low": project(data, case_defs["base"], rates["base_low"]),
        "base_high": project(data, case_defs["base"], rates["base_high"]),
        "bull": project(data, case_defs["bull"], rates["bull"]),
    }
    prices = {name: round(path["value"], 2) for name, path in cases.items()}
    assert list(prices.values()) == sorted(prices.values()) and prices["structural_bear"] >= 0
    low = cases["base_low"]
    high = cases["base_high"]
    assert low["return_distributions"] == high["return_distributions"]
    assert low["years"] == high["years"]
    assert low["terminal_y5"] < high["terminal_y5"]
    for path in cases.values():
        payments = path["return_distributions"].copy()
        payments[-1] += path["terminal_y5"]
        assert isclose(present_value(payments, path["rate"]), path["value"], abs_tol=1e-10)
    assert isclose(present_value([0, 121], 0.10), 100.0, abs_tol=1e-9)
    base_mid = project(data, case_defs["base"], rates["base_reference"])
    sensitivity = {}
    for label, changes in data["sensitivity"].items():
        revised_data = copy.deepcopy(data)
        revised_data["opening"].update(changes.get("opening", {}))
        revised_case = dict(case_defs["base"])
        revised_case.update(changes.get("case", {}))
        sensitivity[label] = round(project(revised_data, revised_case, rates["base_reference"])["value"], 4)
    research_fields = data["research_fields"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"currency": "CNY", "low": prices["base_low"], "high": prices["base_high"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": low["return_distributions"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["terminal_y5"], "high": high["terminal_y5"]}
            },
        },
        "scenarios": {"currency": "CNY", **prices, "horizon_note": research_fields["horizon_note"]},
        "return_model_note": research_fields["return_model_note"],
        "starting_bridge_yi_yuan": opening_bridge(data),
        "scenario_audit": {
            label: {key: path[key] for key in (
                "value", "rate", "return_distributions", "terminal_y5", "tail_operating_pv_fraction",
                "terminal_y5_pv_fraction", "operating_value_y10", "financial_assets_y10",
                "dividend_pv_y5_from_years_6_to_10", "residual_pv_y5_from_year_10"
            )}
            for label, path in cases.items()
        },
        "base_reference_per_share": base_mid["value"],
        "base_cash_flow_yi_yuan": base_mid["years"][:5] + base_mid["years"][-1:],
        "base_incremental_roic_y1_y5": (
            (base_mid["years"][4]["group_operating_profit"] - base_mid["years"][0]["group_operating_profit"])
            / (base_mid["years"][4]["operating_capital"] - base_mid["years"][0]["operating_capital"])
        ),
        "comparison_earnings_per_share": earnings_comparison(
            data, base_mid, rates["base_reference"], data["auxiliary_y5_earnings_multipliers"]
        ),
        "sensitivity_per_share": sensitivity,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    model_input = json.loads(args.input.read_text())
    output = json.dumps(calculate(model_input), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(output)
    else:
        print(output, end="")
