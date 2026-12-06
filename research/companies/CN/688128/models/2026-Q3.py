"""中国电研普通股现金流与分部盈利交叉估值，金额为亿元，股数为亿股。"""
from decimal import Decimal, ROUND_HALF_UP
from itertools import pairwise
import json
from math import isclose
from pathlib import Path


def present_value(distributions, terminal_value, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal_value / (1 + rate) ** len(distributions)
    )


def rounded(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def opening_balance(data, scenario):
    facts = data["q3_balance"]
    budget = data["opening_estimates"]
    liquid = facts["cash_equivalents"] + facts["trading_assets"] + budget["group_term_deposits"]
    gross_surplus = liquid - scenario["operating_cash_reserve"] - facts["short_borrowing"]
    parent_liquid = facts["parent_cash_equivalents"] + budget["parent_term_deposits"]
    parent_surplus = parent_liquid - scenario["parent_cash_reserve"]
    group_surplus = gross_surplus - parent_surplus
    assert 0 <= parent_surplus <= gross_surplus and group_surplus >= 0
    outside_assets = (
        facts["fvoci_equity"] * scenario["fvoci_realization"]
        + facts["equity_method_holdings"] * scenario["affiliate_realization"]
        - facts["minority_equity"]
    )
    return parent_surplus, group_surplus, outside_assets


def operating_projection(data, scenario):
    segments = data["segments"]
    revenue = [segment["normalized_2026_revenue"] for segment in segments]
    records = []
    for year, year_rates in enumerate(zip(*scenario["growth"], strict=True)):
        previous = revenue
        revenue = [sales * (1 + growth) for sales, growth in zip(previous, year_rates, strict=True)]
        step = year / 4
        margins = [
            start + (end - start) * step
            for start, end in zip(scenario["starting_margins"], scenario["final_margins"], strict=True)
        ]
        taxes = 1 - scenario["effective_tax"]
        after_tax_contributions = [sales * margin * taxes for sales, margin in zip(revenue, margins, strict=True)]
        common_profit = sum(after_tax_contributions) - scenario["corporate_cost"] * taxes - scenario["minority_profit"]
        depreciation = sum(revenue) * data["cash_conversion"]["depreciation_on_revenue"]
        increases = [new - old for new, old in zip(revenue, previous, strict=True)]
        growth_capex = sum(
            max(increase, 0) * segment["growth_fixed_capital"]
            for increase, segment in zip(increases, segments, strict=True)
        )
        capex = depreciation + max(growth_capex, scenario["project_capex"][year]) + scenario["excess_capex"][year]
        nwc = sum(
            increase * segment["growth_working_capital"]
            for increase, segment in zip(increases, segments, strict=True)
        ) + scenario["execution_working_capital"][year]
        invested = capex - depreciation + nwc
        records.append({
            "revenue_by_segment": revenue,
            "after_tax_by_segment": after_tax_contributions,
            "economic_common_profit": common_profit,
            "depreciation": depreciation,
            "cash_capex": capex,
            "working_capital_change": nwc,
            "net_reinvestment": invested,
            "economic_common_cash": common_profit - invested,
        })
    return records


def fund_distributions(data, scenario, records, opening):
    parent, subsidiaries, _ = opening
    legal = data["q3_balance"]["parent_retained_profit"]
    shares = data["shares_hundred_million"]
    statutory_reserve = data["q3_balance"]["parent_statutory_reserve"]
    for index, record in enumerate(records):
        cash = record["economic_common_cash"]
        parent_drain = scenario["parent_cash_drain"][index]
        sub_operating_cash = cash + parent_drain
        available = subsidiaries + sub_operating_cash
        transfer_budget = sub_operating_cash * scenario["upstream_share"] + scenario["supplemental_upstream"][index]
        transfer = max(0, min(available, transfer_budget))
        assert available >= 0
        funding = scenario["parent_capital_contributions"][index]
        parent_available = parent + transfer - parent_drain - funding
        parent_net_profit = transfer - scenario["parent_own_net_loss"][index]
        allocation = min(max(parent_net_profit, 0) * .10, max(shares * .50 - statutory_reserve, 0))
        statutory_reserve += allocation
        legal_available = legal + parent_net_profit - allocation
        payout_requested = scenario["distribution_budgets"][index] * shares
        payout = max(0, min(payout_requested, parent_available, legal_available))
        assert parent_available >= -scenario["parent_cash_reserve"]
        # 发行人支付能力与集团所有者资金守恒均按现金核验，集团内部上划不产生新增现金。
        new_parent = parent_available - payout
        new_subsidiaries = available - transfer + funding
        assert isclose(new_parent + new_subsidiaries, parent + subsidiaries + cash - payout, abs_tol=1e-10)
        legal = legal_available - payout
        parent, subsidiaries = new_parent, new_subsidiaries
        record.update({
            "cash_upstream": transfer,
            "common_distribution_per_share": payout / shares,
            "retained_parent_cash": parent,
            "retained_subsidiary_cash": subsidiaries,
            "parent_retained_profit": legal,
            "parent_statutory_reserve": statutory_reserve,
        })
    eligible_ending_cash = parent + subsidiaries * scenario["subsidiary_residual_realization"]
    return eligible_ending_cash


def operating_equity_at_year5(profit, rate, near_growth, stable_growth, near_roic, stable_roic, conversion):
    assert rate > stable_growth and min(near_roic, stable_roic) > max(near_growth, stable_growth)
    future_distributions = []
    for future_year in range(1, 6):
        phase = (future_year - 1) / 4
        growth = near_growth + phase * (stable_growth - near_growth)
        roic = near_roic + phase * (stable_roic - near_roic)
        next_profit = profit * (1 + growth)
        future_distributions.append((next_profit - (next_profit - profit) / roic) * conversion)
        profit = next_profit
    stable_next_profit = profit * (1 + stable_growth)
    cash_in_year11 = (stable_next_profit - (stable_next_profit - profit) / stable_roic) * conversion
    return present_value(future_distributions, cash_in_year11 / (rate - stable_growth), rate)


def scenario_valuation(data, scenario):
    shares = data["shares_hundred_million"]
    opening = opening_balance(data, scenario)
    records = operating_projection(data, scenario)
    accessible_cash = fund_distributions(data, scenario, records, opening)
    cash_bridge = accessible_cash + opening[2]
    year5 = records[-1]
    tax_factor = 1 - scenario["effective_tax"]
    terminal_operating_value = operating_equity_at_year5(
        year5["economic_common_profit"], scenario["discount"], scenario["transition_growth"],
        scenario["stable_growth"], scenario["transition_roic"], scenario["stable_roic"],
        scenario["post_year5_cash_access"],
    )
    sum_of_parts = sum(
        profit * multiple for profit, multiple in zip(
            year5["after_tax_by_segment"], scenario["segment_multiples"], strict=True
        )
    ) - (scenario["corporate_cost"] * tax_factor + scenario["minority_profit"]) * scenario["parent_cost_multiple"]
    dividends = [record["common_distribution_per_share"] for record in records]
    end = (terminal_operating_value + cash_bridge) / shares
    alternate_end = (sum_of_parts + cash_bridge) / shares
    rate = scenario["discount"]
    current = present_value(dividends, end, rate)
    capacity_added = sum(record["net_reinvestment"] for record in records[1:])
    profit_added = year5["economic_common_profit"] - records[0]["economic_common_profit"]
    return {
        "current_value": current,
        "sum_of_parts_current_value": present_value(dividends, alternate_end, rate),
        "annual_common_distributions": dividends,
        "year5_equity_per_share": end,
        "year5_operating_equity_per_share": terminal_operating_value / shares,
        "year5_accessible_net_assets_per_share": cash_bridge / shares,
        "year5_share_of_current": end / (1 + rate) ** 5 / current,
        "discount": rate,
        "opening_amounts": {
            "parent_surplus": opening[0],
            "subsidiary_surplus": opening[1],
            "nonoperating_holdings_net_of_minority_equity": opening[2],
        },
        "annual_common_profit": [record["economic_common_profit"] for record in records],
        "annual_common_operating_cash": [record["economic_common_cash"] for record in records],
        "annual_cash_upstream": [record["cash_upstream"] for record in records],
        "year5_revenue": sum(year5["revenue_by_segment"]),
        "year5_parent_cash": year5["retained_parent_cash"],
        "year5_parent_legal_profit": year5["parent_retained_profit"],
        "year5_parent_statutory_reserve": year5["parent_statutory_reserve"],
        "year5_subsidiary_cash": year5["retained_subsidiary_cash"],
        "year1_5_annual_capex": [record["cash_capex"] for record in records],
        "year1_5_capex": sum(record["cash_capex"] for record in records),
        "year1_5_nwc_use": sum(record["working_capital_change"] for record in records),
        "year1_to_5_profit_added": profit_added,
        "year1_to_5_capital_added": capacity_added,
        "year1_to_5_incremental_return": profit_added / capacity_added if capacity_added > 0 else None,
    }


def run_model(data):
    settings = data["scenarios"]
    results = {key: scenario_valuation(data, s) for key, s in settings.items()}
    scenario_names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    values = [rounded(results[name]["current_value"]) for name in scenario_names]
    assert all(0 <= lower <= upper for lower, upper in pairwise(values))
    lower, upper = (results[key] for key in ("base_low", "base_high"))
    distributions = data["common_base_distributions"]
    assert all(
        isclose(payment, requested, abs_tol=1e-10)
        for endpoint in (lower, upper)
        for payment, requested in zip(endpoint["annual_common_distributions"], distributions, strict=True)
    )
    terminals = {key: result["year5_equity_per_share"] for key, result in zip(("low", "high"), (lower, upper))}
    value_range = {"low": values[2], "high": values[3], "currency": "CNY"}
    for side, model in (("low", lower), ("high", upper)):
        assert rounded(present_value(distributions, terminals[side], model["discount"])) == value_range[side]
    assert isclose(present_value([0, 10], 100, 0.1), 110 / 1.21)
    assert isclose(operating_equity_at_year5(10, 0.1, 0, 0, 0.2, 0.2, 1), 100)

    mid_case = settings["base_high"]
    sensitivities = {}
    variations = {
        "quality_margin_minus_3pp": {"final_margins": [mid_case["final_margins"][0] - .03] + mid_case["final_margins"][1:]},
        "terminal_cash_access_minus_10pp": {"post_year5_cash_access": mid_case["post_year5_cash_access"] - .10},
        "upstream_share_minus_12pp": {"upstream_share": mid_case["upstream_share"] - .12},
        "one_extra_hundred_million_capex_annual": {"excess_capex": [capex + 1 for capex in mid_case["excess_capex"]]},
        "overseas_collections_tie_up_1bn": {
            "execution_working_capital": [
                use + delayed for use, delayed in zip(mid_case["execution_working_capital"], [4, 3, 3, 0, 0])
            ]
        },
    }
    for key, change in variations.items():
        alternative = scenario_valuation(data, mid_case | change)
        sensitivities[key] = alternative["current_value"] - upper["current_value"]
    for key, case in results.items():
        case["current_value"] = rounded(case["current_value"])
        case["sum_of_parts_current_value"] = rounded(case["sum_of_parts_current_value"])
    profit_comparison = data["reported_net_profit_comparison"]
    noncore_profit = profit_comparison["normalized_2027_2028_financial_and_noncore_income_budget"]
    comparable_profit = {
        str(year): [
            rounded(case["annual_common_profit"][offset] + noncore_profit[offset])
            for case in (lower, upper)
        ]
        for offset, year in enumerate((2027, 2028))
    }
    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": value_range,
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminals},
        },
        "scenarios": {"currency": "CNY"} | dict(zip(scenario_names, values)) | {"horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"],
        "valuation_detail": results,
        "reported_profit_comparison": {
            "broker_2026_2028": data["published_forecast"]["reported_common_net_profit_2026_2028"],
            "research_by_year": {"2026": profit_comparison["estimate_2026"]} | comparable_profit,
        },
        "sensitivities_yuan_per_share": sensitivities,
    }


if __name__ == "__main__":
    data_path = Path(__file__).with_name("2026-Q3-input.json")
    inputs = json.loads(data_path.read_text(encoding="utf-8"))
    print(json.dumps(run_model(inputs), ensure_ascii=False, indent=2))
