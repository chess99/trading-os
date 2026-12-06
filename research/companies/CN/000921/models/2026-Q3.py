#!/usr/bin/env python3
"""复算海信家电 2026-Q3 发行人普通股价值。仅使用同目录 JSON。"""

import argparse
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


HORIZON = 5
YI = 100_000_000
PATHS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


def discounted_value(distributions, terminal, rate):
    dividend_pv = sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1))
    return dividend_pv + terminal / (1 + rate) ** len(distributions)


def diluted_shares(shares):
    issued = shares["a_issued"] + shares["h_issued"]
    dividend_entitled = issued - shares["a_treasury"]
    assert 0 <= shares["treasury_release_allowance"] <= shares["a_treasury"]
    result = dividend_entitled + shares["treasury_release_allowance"] + shares["new_issue_dilution"]
    return result / YI


def opening_cash(cash):
    deposits = (
        cash["cash_on_balance_sheet"]
        + cash["trading_financial_assets"] - cash["derivatives_excluded"]
        + cash["maturing_noncurrent_deposits"]
        + cash["estimated_other_current_deposits"]
        + cash["estimated_other_noncurrent_deposits"]
    )
    funding_debt = sum(cash[key] for key in (
        "short_debt", "current_noncurrent_debt_and_lease", "long_debt", "long_lease",
    ))
    group_unrestricted_net = deposits - cash["restricted_cash"] - funding_debt
    reserves = sum(cash[key] for key in (
        "nci_cash_exclusion_proxy", "normal_operating_liquidity",
        "supplier_credit_normalisation_reserve", "capital_allocation_cash_uncredited",
    ))
    common_excess_cash = group_unrestricted_net - reserves
    assert 0 <= common_excess_cash <= group_unrestricted_net < deposits
    return {
        "group_cash_and_investment_deposits": deposits,
        "recorded_debt_and_lease": funding_debt,
        "group_unrestricted_net_liquidity": group_unrestricted_net,
        "common_excess_cash_before_release_constraint": common_excess_cash,
    }


def project_path(inputs, path, share_count, cash_bridge):
    initial_businesses = inputs["opening_estimates"]
    revenues = {name: base["sales"] for name, base in initial_businesses.items()}
    opening_common = cash_bridge["common_excess_cash_before_release_constraint"]
    released_opening_cash = opening_common * path["parent_cash_release_fraction"]
    retained_common_cash = released_opening_cash
    parent = inputs["opening_parent"]
    parent_cash = parent["h1_liquid_assets"] - parent["h1_declared_dividend"] - (
        parent["difference_between_cash_and_equivalents"] + parent["other_parent_liquidity_reserve"]
    )
    parent_legal_profit_budget = parent["h1_retained_earnings_after_declared_dividend"]
    path_dividend_policy = path["dividend_share_of_clean_profit"]
    years = []
    prior_profit = None

    for index in range(HORIZON):
        common_profit_by_business = {}
        for name, base in initial_businesses.items():
            revenues[name] *= 1 + path["sales_growth"][name][index]
            common_profit_by_business[name] = (
                revenues[name] * path["net_margin"][name][index] * base["common_economic_share"]
            )
        clean_profit = sum(common_profit_by_business.values())
        depreciation = path["depreciation"][index]
        maintenance = path["maintenance_capex"][index]
        growth_capex = path["growth_capex"][index]
        working_capital = path["additional_working_capital"][index]
        finance_cash = path["restructuring_financing_cash"][index]
        owner_cash = clean_profit + depreciation - maintenance - growth_capex - working_capital - finance_cash
        central_cash = max(0, common_profit_by_business["central_air"]) * path["central_air_remittance_fraction"]
        appliance_income = common_profit_by_business["domestic_appliances"] + common_profit_by_business["overseas_appliances"]
        appliance_cash = max(0, appliance_income) * path["own_appliances_remittance_fraction"]
        upstream_cash = min(max(0, owner_cash), central_cash + appliance_cash + parent["recurring_parent_own_receipts"])
        parent_cash += upstream_cash
        parent_legal_profit_budget += upstream_cash
        parent_capacity = min(path["parent_payment_capacity"][index], parent_cash, parent_legal_profit_budget)
        if path_dividend_policy is None:
            per_share_distribution = inputs["annual_common_distribution_per_share"][index]
        else:
            distributable_profit = clean_profit if prior_profit is None else prior_profit
            per_share_distribution = round(max(0, min(
                max(0, distributable_profit) * path_dividend_policy,
                parent_capacity,
                retained_common_cash + owner_cash,
            )) / share_count, 4)
        distribution = per_share_distribution * share_count
        retained_common_cash += owner_cash - distribution
        parent_cash -= distribution
        parent_legal_profit_budget -= distribution
        prior_profit = clean_profit
        assert distribution <= parent_capacity + share_count * 0.00005
        assert retained_common_cash >= 0
        years.append({
            "year": 2027 + index,
            "sales_by_business": revenues.copy(),
            "clean_common_profit_by_business": common_profit_by_business,
            "clean_common_profit": clean_profit,
            "growth_reinvestment": growth_capex + working_capital,
            "cash_available_to_common": owner_cash,
            "ordinary_distribution_per_share": per_share_distribution,
            "retained_common_cash": retained_common_cash,
            "parent_upstream_cash_budget": upstream_cash,
            "parent_cash_after_distribution": parent_cash,
            "parent_legal_profit_budget_after_distribution": parent_legal_profit_budget,
        })

    assert isclose(retained_common_cash, released_opening_cash + sum(
        year["cash_available_to_common"] - year["ordinary_distribution_per_share"] * share_count
        for year in years
    ))
    distributions = [year["ordinary_distribution_per_share"] for year in years]
    last_year = years[-1]
    rate = path["discount_rate"]
    growth = path["terminal_growth"]
    assert 0 <= growth < min(rate, path["terminal_return_on_incremental_capital"])
    long_run_financing_drag = path["restructuring_financing_cash"][-1] * (1 + growth)
    year_six_profit = last_year["clean_common_profit"] * (1 + growth)
    year_six_reinvestment = year_six_profit * growth / path["terminal_return_on_incremental_capital"]
    sustainable_cash = year_six_profit - year_six_reinvestment - long_run_financing_drag
    immediate_share = path["long_run_immediate_operating_payment"]
    deferred_share = (1 - immediate_share) / (1 + rate) ** path["long_run_operating_payment_delay"]
    operating_payment_factor = immediate_share + deferred_share
    operating_terminal = sustainable_cash / (rate - growth) * operating_payment_factor
    cash_release_years = path["y5_old_cash_release_periods"]
    old_cash_terminal = discounted_value([retained_common_cash / cash_release_years] * cash_release_years, 0, rate)
    terminal_value_per_share = round((operating_terminal + old_cash_terminal) / share_count, 4)
    base_value_per_share = discounted_value(distributions, terminal_value_per_share, rate)
    auxiliary_operating_equity = path["terminal_multiple_factor"] * sum(
        last_year["clean_common_profit_by_business"][name] * multiple
        for name, multiple in inputs["terminal_multiple_by_business"].items()
    ) - long_run_financing_drag / (rate - growth)
    auxiliary_terminal = (auxiliary_operating_equity * operating_payment_factor + old_cash_terminal) / share_count
    auxiliary_value_per_share = discounted_value(distributions, auxiliary_terminal, rate)
    increase_in_profit = last_year["clean_common_profit"] - years[0]["clean_common_profit"]
    new_growth_capital = sum(year["growth_reinvestment"] for year in years[1:])
    return {
        "discount_rate": rate,
        "terminal_growth": growth,
        "terminal_return_on_incremental_capital": path["terminal_return_on_incremental_capital"],
        "current_value_per_share": round(base_value_per_share, 2),
        "auxiliary_value_per_share": round(auxiliary_value_per_share, 2),
        "terminal_value_per_share": terminal_value_per_share,
        "distributions_per_share": distributions,
        "terminal_share_of_pv": terminal_value_per_share / (1 + rate) ** HORIZON / base_value_per_share,
        "opening_common_cash_used": released_opening_cash,
        "year_5_retained_common_cash": retained_common_cash,
        "year_5_terminal_value_of_retained_cash": old_cash_terminal,
        "year_5_operating_terminal": operating_terminal,
        "year_6_clean_common_profit": year_six_profit,
        "year_6_reinvestment": year_six_reinvestment,
        "year_6_sustainable_cash": sustainable_cash,
        "year_1_to_5_profit_increase": increase_in_profit,
        "year_2_to_5_growth_capital": new_growth_capital,
        "years": years,
    }


def calculate(inputs):
    assert isclose(discounted_value([1, 1.1], 1.1, 0.1), 30 / 11)
    assert isclose(discounted_value([0] * 5, 1.1 ** 5, 0.1), 1.0)
    share_count = diluted_shares(inputs["shares"])
    cash_bridge = opening_cash(inputs["group_cash"])
    results = {name: project_path(inputs, inputs["scenarios"][name], share_count, cash_bridge) for name in PATHS}
    lows = results["base_low"]
    highs = results["base_high"]
    assert lows["distributions_per_share"] == highs["distributions_per_share"]
    ordered = [results[name]["current_value_per_share"] for name in PATHS]
    assert all(value > 0 for value in ordered) and ordered == sorted(ordered)
    assert all(results[name]["terminal_value_per_share"] > 0 for name in PATHS)
    value_range = {"low": ordered[2], "high": ordered[3], "currency": "CNY"}
    terminal_range = {"low": lows["terminal_value_per_share"], "high": highs["terminal_value_per_share"]}
    assert terminal_range["low"] <= terminal_range["high"]
    return_model = {
        "schema_version": 1,
        "method": "annual_common_equity_irr_v1",
        "currency": "CNY",
        "model_as_of": inputs["model_as_of"],
        "base_case_distributions_per_share": lows["distributions_per_share"],
        "base_case_terminal_equity_value_range_per_share": {"year_5": terminal_range},
    }
    def scenario_text(name):
        row = results[name]
        return f"{row['discount_rate']:.1%}/{row['terminal_growth']:.1%}"

    scenarios = {
        "currency": "CNY",
        **dict(zip(PATHS, ordered)),
        "horizon_note": (
            "同一普通股股本和期初权益桥，折现各路径五年普通股派息及第五年末经济权益。"
            "结构性和周期性不利路径分别下调净利率、上划及融资空间，并延后有效再投资回报。"
            "结构、周期、基准两端和乐观的折现率/永续增速分别为"
            + "、".join(scenario_text(name) for name in PATHS) + "。"
        ),
    }
    rate = lows["discount_rate"]
    assert rate == highs["discount_rate"]
    distribution_note = "、".join(f"{value:.2f}" for value in lows["distributions_per_share"])
    return_model_note = (
        f"采用{rate:.1%}人民币普通股权益折现率。2027—2031年末每股预测普通股现金分配"
        f"为{distribution_note}元，主要由上一财年利润支持。"
        f"第五年末每股经济权益{terminal_range['low']:.4f}—{terminal_range['high']:.4f}元，"
        "含持续经营价值与扣除五年派息后分年回收的可归属现金。"
        "已实施的2025年度股息、未来未承诺回购及理财本金对应收益不进入五笔分配。"
    )
    for side, row in [("low", lows), ("high", highs)]:
        assert round(discounted_value(return_model["base_case_distributions_per_share"], terminal_range[side], rate), 2) == value_range[side]

    sensitivities = {}
    for name, change in [("central_net_margin_down_1pp", "central_air"), ("overseas_net_margin_down_1pp", "overseas_appliances")]:
        downside = deepcopy(inputs["scenarios"]["base_low"])
        downside["net_margin"][change] = [margin - 0.01 for margin in downside["net_margin"][change]]
        sensitivities[name] = project_path(inputs, downside, share_count, cash_bridge)["current_value_per_share"]
    downside = deepcopy(inputs["scenarios"]["base_low"])
    downside["parent_cash_release_fraction"] *= 0.75
    sensitivities["withhold_quarter_of_opening_common_cash"] = project_path(inputs, downside, share_count, cash_bridge)["current_value_per_share"]
    downside = deepcopy(inputs["scenarios"]["base_low"])
    downside["y5_old_cash_release_periods"] = 30
    downside["long_run_operating_payment_delay"] = 30
    sensitivities["extend_both_cash_release_delays_to_30_years"] = project_path(inputs, downside, share_count, cash_bridge)["current_value_per_share"]
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": value_range,
        "return_model": return_model,
        "return_model_note": return_model_note,
        "scenarios": scenarios,
        "model_checks": {
            "diluted_share_count": round(share_count * YI),
            "cash_bridge_cny_100m": cash_bridge,
            "base_low_sensitivities_per_share": sensitivities,
        },
        "scenario_calculations": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    script = Path(__file__)
    parser.add_argument("--input", type=Path, default=script.with_name(f"{script.stem}-input.json"))
    parser.add_argument("--output", type=Path, default=script.with_name(f"{script.stem}-output.json"))
    args = parser.parse_args()
    with args.input.open(encoding="utf-8") as handle:
        result = calculate(json.load(handle))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
