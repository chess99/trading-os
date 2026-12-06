"""嘉友国际普通股现金及有限期特许权估值，金额为人民币亿元。"""

import argparse
import json
import math
from copy import deepcopy
from pathlib import Path

FIVE_YEARS = 5
ROOT = Path(__file__).resolve().parent


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** t for t, cash in enumerate(cash_flows, 1))


def holder_value(dividends, terminal_equity, rate):
    return present_value(dividends, rate) + terminal_equity / (1 + rate) ** len(dividends)


def economics(revenue, margin, segment):
    """从税后营业利润加回折摊、扣现金维护，按项目普通股权益归属。"""
    ebit = revenue * (margin - segment["overhead_pct"])
    taxes = max(0, ebit) * segment["tax_rate"]
    net_profit = (ebit - taxes) * segment["equity"]
    depreciation = revenue * segment["depreciation_pct"] * segment["equity"]
    maintenance = revenue * segment["maintenance_pct"] * segment["equity"]
    return net_profit, depreciation, maintenance


def opening_state(inputs, scenario):
    actual = inputs["published"]
    parent_capacity = max(0, actual["h1_parent_retained_profit"] - actual["paid_october_dividend"])
    group_liquid = (
        actual["q3_cash_equivalents"]
        + actual["q3_market_securities"]
        - actual["paid_october_dividend"]
    )
    foreign = inputs["opening_split"]["foreign_liquid_proxy"]
    parent = inputs["opening_split"]["parent_liquid_proxy"]
    return {
        "parent_cash": parent,
        "domestic_sub_cash": group_liquid - foreign - parent,
        "offshore_cash": foreign - inputs["opening_split"]["foreign_minority_cash"],
        "parent_profit_capacity": parent_capacity,
        "debt": actual["q3_short_debt"] + actual["q3_lease_debt_including_current"],
        "preferred": actual["q3_preferred"],
        "offshore_lock": scenario["offshore_lock"],
    }


def year_cash(inputs, scenario, state, index):
    segments = inputs["segments"]
    segment_cash = {}
    common_earnings = scenario["affiliate_accounted_profit"][index]
    domestic = scenario["affiliate_cash"][index] - scenario["domestic_wc_add"][index]
    offshore = -scenario["offshore_wc_add"][index]
    for name, segment in segments.items():
        revenue = scenario["sales"][name][index]
        margin = scenario["margins"][name][index]
        net_profit, depreciation, maintenance = economics(revenue, margin, segment)
        investment = scenario["growth_capex"][name][index]
        before_growth = net_profit + depreciation - maintenance
        cash = before_growth - investment
        common_earnings += net_profit
        if segment["offshore"]:
            offshore += cash
        else:
            domestic += cash
        segment_cash[name] = {
            "net_profit": net_profit,
            "maintenance": maintenance,
            "cash_before_growth": before_growth,
            "growth_cash": investment,
        }

    # 参股铁路的实缴、保险式保证及其他开发承诺均按上市公司份额预算。
    offshore -= (
        scenario["rail_cash_investment"][index] + scenario["other_overseas_investment"][index]
    )
    opening_cash = state["parent_cash"] + state["domestic_sub_cash"] + state["offshore_cash"]
    cash_interest = state["debt"] * scenario["debt_rate"]
    preferred_coupon = state["preferred"] * scenario["preferred_rate"]
    debt_principal = min(state["debt"], scenario["debt_principal"][index])
    preferred_principal = state["preferred"] if index == FIVE_YEARS - 1 else 0
    common_earnings -= cash_interest + preferred_coupon
    domestic_support = scenario["contingency_cash"][index]
    # 母公司经营现金是境内营业现金的子集，不能在合并口径再加一遍。
    parent_own_cash = min(scenario["solo_parent_cash"][index], max(0, domestic))
    parent_from_own_profit = scenario["solo_parent_realized_profit"][index]
    state["parent_cash"] += parent_own_cash - cash_interest - debt_principal - domestic_support
    state["domestic_sub_cash"] += domestic - parent_own_cash
    state["offshore_cash"] += offshore - preferred_coupon - preferred_principal
    state["debt"] -= debt_principal
    state["preferred"] -= preferred_principal

    # 先给境外项目保留营运储备并补资金缺口，其余才按已实现利润、可用汇额度预算上划。
    offshore_cap = scenario["offshore_transfer_capacity"][index]
    overseas_funding = max(0, state["offshore_lock"] - state["offshore_cash"])
    state["parent_cash"] -= overseas_funding
    state["offshore_cash"] += overseas_funding
    foreign_upstream = min(offshore_cap, max(0, state["offshore_cash"] - state["offshore_lock"]))
    state["offshore_cash"] -= foreign_upstream
    upstream_cost = foreign_upstream * scenario["offshore_cash_haircut"]
    state["parent_cash"] += foreign_upstream - upstream_cost

    domestic_upstream = min(
        scenario["domestic_transfer_capacity"][index],
        max(0, state["domestic_sub_cash"] - scenario["domestic_lock"]),
    )
    state["domestic_sub_cash"] -= domestic_upstream
    state["parent_cash"] += domestic_upstream
    state["parent_profit_capacity"] += 0.90 * (
        parent_from_own_profit
        + domestic_upstream
        + foreign_upstream
        - upstream_cost
        - cash_interest
        - domestic_support
    )

    shares = inputs["published"]["fully_diluted_shares"] / 100_000_000
    target = scenario["distribution_budget_per_share"][index] * shares
    payout_room = max(0, state["parent_cash"] - scenario["parent_lock"])
    legal_room = max(0, state["parent_profit_capacity"])
    payout_per_share = math.floor(100 * min(target, payout_room, legal_room) / shares + 1e-8) / 100
    dividend = payout_per_share * shares
    state["parent_cash"] -= dividend
    state["parent_profit_capacity"] -= dividend

    total_liquid = state["parent_cash"] + state["domestic_sub_cash"] + state["offshore_cash"]
    accounted_liquid = (
        opening_cash
        + domestic
        + offshore
        - cash_interest
        - preferred_coupon
        - debt_principal
        - preferred_principal
        - domestic_support
        - upstream_cost
        - dividend
    )
    assert math.isclose(total_liquid, accounted_liquid, abs_tol=1e-9)
    assert min(state["parent_cash"], state["domestic_sub_cash"], state["offshore_cash"]) >= -1e-9
    assert (
        state["debt"] >= 0 and state["preferred"] >= 0 and state["parent_profit_capacity"] >= -1e-8
    )
    return {
        "distribution_per_share": payout_per_share,
        "ordinary_profit": common_earnings,
        "parent_cash": state["parent_cash"],
        "domestic_sub_cash": state["domestic_sub_cash"],
        "offshore_cash": state["offshore_cash"],
        "parent_profit_capacity": state["parent_profit_capacity"],
        "domestic_upstream": domestic_upstream,
        "offshore_upstream_net": foreign_upstream - upstream_cost,
        "overseas_funding": overseas_funding,
        "domestic_operating_cash_after_reinvestment": domestic,
        "offshore_operating_cash_after_reinvestment": offshore,
        "debt_paid": debt_principal,
        "preferred_paid": preferred_principal,
        "interest_and_preferred_coupons": cash_interest + preferred_coupon,
        "segments": segment_cash,
    }


def post_year_five(inputs, scenario, valuation, state):
    """Y5之后各业务独立估值，Y5已支付普通股现金不会进入该函数。"""
    cutoff_year = int(inputs["information_cutoff"][:4])
    group_rate = valuation["rate"]
    components = {}
    for name, segment in inputs["segments"].items():
        revenue = scenario["sales"][name][-1]
        margin = scenario["margins"][name][-1] + valuation["margin_shift"].get(name, 0)
        net_profit, depreciation, maintenance = economics(revenue, margin, segment)
        # 沿用已扣维护后的经济盈利，明确配入第六年以后的增量资本。
        cash = net_profit + depreciation - maintenance
        growth = valuation["growth"][name]
        offshore_factor = valuation["offshore_factor"] if segment["offshore"] else 1
        if segment["expiry"]:
            remaining = segment["expiry"] - (cutoff_year + FIVE_YEARS)
            rate = group_rate + valuation["concession_premium"]
            # 有限权利，养护、交通暴露与到期移交预算按项目费率承担。
            cash_flows = [
                cash * (1 + growth) ** year - max(cash, 0) * growth / segment["incremental_roic"]
                for year in range(1, remaining + 1)
            ]
            cash_flows[-1] -= segment["handover_cash"] if revenue else 0
            components[name] = present_value(cash_flows, rate) * offshore_factor
        else:
            reinvestment = max(cash, 0) * growth / segment["incremental_roic"]
            next_cash = cash * (1 + growth) - reinvestment
            rate = group_rate + (
                valuation["foreign_logistics_premium"] if segment["offshore"] else 0
            )
            assert rate > growth
            components[name] = next_cash / (rate - growth) * offshore_factor

    # 联营公司按预计现金分派估计，权益法账值与未收投资收益不另加。
    affiliate_years = 2038 - (cutoff_year + FIVE_YEARS)
    components["affiliate"] = present_value(
        [valuation["affiliate_cash_normalized"]] * affiliate_years, valuation["affiliate_yield"]
    )
    rail_cash = valuation["rail_normalized_annual_equity_cash"]
    rail_rate = group_rate + valuation["concession_premium"]
    components["rail"] = present_value([rail_cash] * 25, rail_rate) * valuation["offshore_factor"]
    components["working_cash_surplus"] = (
        max(0, state["parent_cash"] - scenario["parent_lock"])
        + max(0, state["domestic_sub_cash"] - scenario["domestic_lock"])
        + max(0, state["offshore_cash"] - scenario["offshore_lock"]) * valuation["offshore_factor"]
    )
    components["senior_claims"] = -(state["debt"] + state["preferred"])
    return components


def owner_earnings_check(inputs, scenario, state, valuation):
    """辅助法按独立运营资本、资本回报和剩余期限资本化。"""
    check = inputs["secondary_valuation"]
    values = {}
    for name, assumption in check["capital_return"].items():
        segment = inputs["segments"][name]
        capital, normalized_roic, required_yield = assumption
        if segment["expiry"]:
            remaining = segment["expiry"] - (int(inputs["information_cutoff"][:4]) + FIVE_YEARS)
            # 统一采用普通股权益口径资本，衰减反映收费权终止而非历史账上摊销率。
            values[name] = (
                capital * normalized_roic * present_value([1.0] * remaining, required_yield)
            )
        else:
            values[name] = capital * normalized_roic / required_yield
        if segment["offshore"]:
            values[name] *= check["offshore_factor"]
    values["affiliates_and_rail"] = check["affiliate_equity"] + check["rail_equity"]
    values["working_cash_surplus"] = post_year_five(inputs, scenario, valuation, state)[
        "working_cash_surplus"
    ]
    values["senior_claims"] = -(state["debt"] + state["preferred"])
    return values


def summarize(inputs, scenario, valuation, state, rows, terminal_components):
    shares = inputs["published"]["fully_diluted_shares"] / 100_000_000
    distributions = [row["distribution_per_share"] for row in rows]
    terminal = sum(terminal_components.values()) / shares
    value = holder_value(distributions, terminal, valuation["rate"])
    end_present = terminal / (1 + valuation["rate"]) ** FIVE_YEARS
    return {
        "current_value_per_share": value,
        "discount_rate": valuation["rate"],
        "distributions_per_share": distributions,
        "terminal_value_per_share": terminal,
        "terminal_present_value_share": end_present / value,
        "terminal_components_hundred_million_cny": terminal_components,
        "y5_state": state.copy(),
        "ordinary_accounting_profit_path_hundred_million_cny": [
            row["ordinary_profit"] for row in rows
        ],
        "growth_and_investment_hundred_million_cny": sum(
            sum(years) for years in scenario["growth_capex"].values()
        )
        + sum(scenario["rail_cash_investment"])
        + sum(scenario["other_overseas_investment"]),
        "offshore_funding_hundred_million_cny": sum(row["overseas_funding"] for row in rows),
        "net_offshore_upstream_hundred_million_cny": sum(
            row["offshore_upstream_net"] for row in rows
        ),
        "ending_solo_distributable_profit_budget_hundred_million_cny": rows[-1][
            "parent_profit_capacity"
        ],
    }


def calculate(inputs):
    results = {}
    key_mapping = {
        "structural_bear": "structural_bear",
        "cyclical_bear": "cyclical_bear",
        "base_low": "base",
        "base_high": "base",
        "bull": "bull",
    }
    base_scenario = None
    base_state = None
    base_rows = None
    for key, scenario_key in key_mapping.items():
        scenario = inputs["paths"][scenario_key]
        valuation = inputs["valuations"][key]
        state = opening_state(inputs, scenario)
        rows = [year_cash(inputs, scenario, state, year) for year in range(FIVE_YEARS)]
        end = post_year_five(inputs, scenario, valuation, state)
        results[key] = summarize(inputs, scenario, valuation, state, rows, end)
        if scenario_key == "base":
            base_scenario, base_state, base_rows = scenario, state, rows

    scenario_values = [case["current_value_per_share"] for case in results.values()]
    assert min(scenario_values) >= 0 and scenario_values == sorted(scenario_values)
    low, high = results["base_low"], results["base_high"]
    assert low["distributions_per_share"] == high["distributions_per_share"]
    assert low["y5_state"] == high["y5_state"]
    value_range = {
        "currency": "CNY",
        "low": round(low["current_value_per_share"], 2),
        "high": round(high["current_value_per_share"], 2),
    }
    public_scenarios = {"currency": "CNY"}
    public_scenarios.update(
        {key: round(value["current_value_per_share"], 2) for key, value in results.items()}
    )
    public_scenarios["horizon_note"] = inputs["horizon_note"]
    return_model = {
        "schema_version": 1,
        "method": "annual_common_equity_irr_v1",
        "currency": "CNY",
        "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": low["distributions_per_share"],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {
                "low": round(low["terminal_value_per_share"], 4),
                "high": round(high["terminal_value_per_share"], 4),
            }
        },
    }
    replay_terminal = return_model["base_case_terminal_equity_value_range_per_share"]["year_5"]
    for label, result in [("low", low), ("high", high)]:
        replay = holder_value(
            low["distributions_per_share"], replay_terminal[label], result["discount_rate"]
        )
        assert round(replay, 2) == value_range[label]
    secondary_valuation = {"rate": inputs["secondary_valuation"]["holdco_rate"]}
    alternate = owner_earnings_check(
        inputs, base_scenario, base_state, inputs["valuations"]["base_high"]
    )
    alternate_result = summarize(
        inputs, base_scenario, secondary_valuation, base_state, base_rows, alternate
    )

    sensitivities = {}
    for name, changes in inputs["sensitivity_changes"].items():
        original = deepcopy(inputs["valuations"]["base_low"])
        for key, new in changes.items():
            original[key] = new
        changed_end = post_year_five(inputs, base_scenario, original, base_state)
        value = summarize(inputs, base_scenario, original, base_state, base_rows, changed_end)
        sensitivities[name] = value["current_value_per_share"] - low["current_value_per_share"]
    delayed_dilolo = deepcopy(base_scenario)
    earlier_payments = inputs["operating_sensitivity"]["dilolo_initial_cash_without_sales"]
    assert len(earlier_payments) == FIVE_YEARS
    delayed_dilolo["growth_capex"]["dilolo"] = [
        base + earlier_payments[index]
        for index, base in enumerate(base_scenario["growth_capex"]["dilolo"])
    ]
    stress_state = opening_state(inputs, delayed_dilolo)
    stress_rows = [
        year_cash(inputs, delayed_dilolo, stress_state, year) for year in range(FIVE_YEARS)
    ]
    stress_valuation = inputs["valuations"]["base_low"]
    stress_end = post_year_five(inputs, delayed_dilolo, stress_valuation, stress_state)
    stress = summarize(
        inputs, delayed_dilolo, stress_valuation, stress_state, stress_rows, stress_end
    )
    sensitivities["dilolo_initial_cash_without_sales"] = (
        stress["current_value_per_share"] - low["current_value_per_share"]
    )
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "information_cutoff": inputs["information_cutoff"],
        "value_range": value_range,
        "return_model": return_model,
        "scenarios": public_scenarios,
        "return_model_note": inputs["return_model_note"],
        "paths": results,
        "base_years": base_rows,
        "secondary_method": alternate_result,
        "sensitivity_delta_per_share_vs_base_low": sensitivities,
        "amount_unit": "CNY 亿元（100,000,000元），每股另注明",
    }


def round_result(value):
    """消除 Python 版本求和的末位差异，公开现金仍使用原合同精度。"""
    if isinstance(value, dict):
        return {key: round_result(entry) for key, entry in value.items()}
    if isinstance(value, list):
        return [round_result(entry) for entry in value]
    if isinstance(value, float):
        return round(value, 8)
    return value


def self_check():
    # 同一折现函数的手算特例，3年每年1.1元、第3年末另有13.31元。
    assert math.isclose(holder_value([1.1, 1.1, 1.1], 13.31, 0.10), 10 + 1 + 10 / 11 + 100 / 121)
    profit, depreciation, maintenance = economics(
        10,
        0.50,
        {
            "overhead_pct": 0.10,
            "tax_rate": 0.25,
            "equity": 0.50,
            "depreciation_pct": 0.10,
            "maintenance_pct": 0.08,
        },
    )
    assert math.isclose(profit + depreciation - maintenance, 1.6)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=ROOT / "2026-Q3-output.json")
    args = parser.parse_args()
    self_check()
    result = round_result(calculate(json.loads(args.input.read_text(encoding="utf-8"))))
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
