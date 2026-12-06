"""传音控股普通股权益模型。运行 python 2026-Q3.py 输出 JSON。"""

import json
from math import floor, isclose
from pathlib import Path

RETURN_NOTE = "按A/H合计12.443亿股预算第1—5年普通股现金分配。两端共用同组现金，由各自经营现金、投资及留存资金独立形成期末普通股权益。A股口径为人民币税前，H股港股通股息适用20%个人所得税。"
SCENARIO_NOTE = "全部情景以同一发行人普通股股数计算。结构受损和周期逆风联动地区销量、成本、资金占用与上划能力，基准两端使用同组五笔普通股现金。"


def present_value(cash_flows, year_five_equity, rate):
    return sum(value / (1 + rate) ** year for year, value in enumerate(cash_flows, 1)) + year_five_equity / (1 + rate) ** len(cash_flows)


def round_down_cents(value):
    return floor(100 * value + 1e-9) / 100


def opening_bridge(inputs):
    shares = inputs["share_bridge"]
    gross_shares = shares["a_shares"] + shares["h_initial_shares"] + shares["h_overallotment_shares"]
    diluted_shares = gross_shares - shares["treasury_shares"] + shares["incremental_committed_dilution"]
    q3 = inputs["q3_opening"]
    debt = sum(q3[key] for key in ("short_borrowings", "due_within_one_year", "long_borrowings", "lease_debt"))
    operating_working_capital = sum(q3[key] for key in ("inventory", "receivables", "prepayments")) - sum(
        q3[key] for key in ("trade_payables", "bills_payable", "contract_liabilities")
    )
    h_proceeds = (shares["h_initial_net_proceeds_hkd_100m"] + shares["h_overallotment_net_proceeds_hkd_100m"]) * shares["hkd_to_cny_proceeds_proxy"]
    liquidity_before_reserve = q3["cash_equivalents"] + q3["trading_financial_assets"] + h_proceeds - debt - q3["nci_book_equity"]
    assert 0 < q3["cash_equivalents"] <= q3["cash"]
    parent = inputs["h1_parent"]
    reserve_topup = max(0, gross_shares / 1e8 * 0.5 - parent["statutory_reserve"])
    parent_legal = parent["parent_retained_earnings"] - parent["h1_dividend_paid_post_june"] - reserve_topup
    parent_cash = (
        parent["cash_and_trading_financial_assets"] - parent["h1_dividend_paid_post_june"]
        - parent["near_term_debt_provision"] - parent["minimum_operating_cash"]
    )
    return gross_shares, diluted_shares, debt, operating_working_capital, h_proceeds, liquidity_before_reserve, parent_legal, parent_cash


def operating_path(path, opening_working_capital):
    profit, cash_before_payout = [], []
    begin_working_capital = opening_working_capital
    for year, revenue in enumerate(path["revenue"]):
        net_profit = revenue * path["operating_common_margin"][year] - path["royalty_fx_funding_cost"][year]
        change_in_working_capital = path["end_working_capital"][year] - begin_working_capital
        begin_working_capital = path["end_working_capital"][year]
        extra_reserve = path["cash_reserve"][year + 1] - path["cash_reserve"][year]
        cash = net_profit - change_in_working_capital - path["net_capex"][year] - path["overseas_equity_cash"][year] - extra_reserve
        profit.append(net_profit)
        cash_before_payout.append(cash)
    return profit, cash_before_payout


def feasible_dividends(path, profit, cash_before_payout, cash_open, parent_legal_open, parent_cash_open, shares, common_schedule=None):
    cash = cash_open
    parent_legal = parent_legal_open
    parent_cash = parent_cash_open
    dividends = []
    for year, (net_profit, operating_cash) in enumerate(zip(profit, cash_before_payout)):
        upstream = net_profit * path["parent_upstream_fraction"]
        cash += operating_cash
        parent_legal += upstream
        available_upstream = max(0, min(upstream, cash - parent_cash))
        parent_cash += available_upstream
        cash_per_share = min(net_profit * path["payout_fraction"], available_upstream, parent_legal, parent_cash, cash) / shares
        ceiling = round_down_cents(max(0.0, cash_per_share))
        dividend = ceiling if common_schedule is None else common_schedule[year]
        assert 0 <= dividend <= ceiling + 1e-9
        cash -= dividend * shares
        parent_legal -= dividend * shares
        parent_cash -= dividend * shares
        assert min(cash, parent_cash, parent_legal) >= -1e-9
        dividends.append(dividend)
    assert isclose(cash_open + sum(cash_before_payout), cash + sum(dividends) * shares)
    assert isclose(parent_legal, parent_legal_open + sum(profit) * path["parent_upstream_fraction"] - sum(dividends) * shares)
    return dividends, cash, parent_legal, parent_cash


def scenario(path, opening_working_capital, liquidity_before_reserve, parent_legal, parent_cash, shares, common_schedule=None):
    profit, cash = operating_path(path, opening_working_capital)
    cash_open = liquidity_before_reserve - path["cash_reserve"][0] - path["opening_fx_haircut"]
    dividends, cash_y5, parent_legal_y5, parent_cash_y5 = feasible_dividends(
        path, profit, cash, cash_open, parent_legal, min(parent_cash, cash_open), shares, common_schedule
    )
    growth = path["terminal_growth"]
    discount_rate = path["discount_rate"]
    assert 0 <= growth < discount_rate and cash_open >= 0
    revenue_y6 = path["revenue"][-1] * (1 + growth)
    profit_y6 = profit[-1] * (1 + growth)
    reinvestment_y6 = (
        (path["end_working_capital"][-1] + path["cash_reserve"][-1]) * growth
        + revenue_y6 * (path["terminal_net_capex_ratio"] + path["terminal_overseas_cash_ratio"])
    )
    fcfe_y6 = profit_y6 - reinvestment_y6
    reachable_y5_cash = cash_y5 - max(0, cash_y5 - cash_open) * (1 - path["terminal_retained_cash_recovery"])
    assert 0 <= reachable_y5_cash <= cash_y5
    terminal_per_share = round((fcfe_y6 / (discount_rate - growth) + reachable_y5_cash) / shares, 4)
    multiple_terminal = (profit[-1] * path["terminal_pe"] + reachable_y5_cash) / shares
    terminal_pv = terminal_per_share / (1 + discount_rate) ** 5
    value = present_value(dividends, terminal_per_share, discount_rate)
    assert isclose(value, terminal_pv + present_value(dividends, 0, discount_rate))
    operating_capital_change = (
        path["end_working_capital"][-1] - path["end_working_capital"][0]
        + sum(path["net_capex"][1:])
        + sum(path["overseas_equity_cash"][1:])
    )
    return {
        "annual_common_profit_100m": [round(x, 4) for x in profit],
        "annual_cash_before_dividends_100m": [round(x, 4) for x in cash],
        "distributions_per_share": dividends,
        "opening_excess_cash_100m": round(cash_open, 4),
        "year_5_excess_cash_100m": round(cash_y5, 4),
        "year_5_reachable_excess_cash_100m": round(reachable_y5_cash, 4),
        "year_5_parent_legal_reserve_100m": round(parent_legal_y5, 4),
        "year_5_parent_excess_cash_100m": round(parent_cash_y5, 4),
        "year_1_to_5_incremental_operating_capital_100m": round(operating_capital_change, 4),
        "year_1_to_5_incremental_operating_profit_100m": round(profit[-1] - profit[0], 4),
        "year_6_reinvestment_100m": round(reinvestment_y6, 4),
        "year_6_normalized_fcfe_100m": round(fcfe_y6, 4),
        "discount_rate": discount_rate,
        "terminal_growth": growth,
        "year_5_equity_per_share": terminal_per_share,
        "terminal_pv_share_of_value": round(terminal_pv / value, 4),
        "pv_per_share": round(value, 2),
        "multiple_terminal_pv_per_share": round(present_value(dividends, multiple_terminal, discount_rate), 2),
    }


def verify_formula():
    assert isclose(present_value([1, 1, 1, 1, 1], 10, 0.10), 10)
    schedule, cash, reserve, parent_cash = feasible_dividends(
        {"parent_upstream_fraction": 0.5, "payout_fraction": 0.7},
        [3], [2], 4, 4, 2, 2,
    )
    assert schedule == [0.75] and isclose(cash, 4.5) and isclose(reserve, 4) and isclose(parent_cash, 2)


def calculate(inputs):
    verify_formula()
    gross_shares, diluted_shares, debt, opening_nwc, h_proceeds, net_liquidity, parent_legal, parent_cash = opening_bridge(inputs)
    shares = diluted_shares / 1e8
    paths = inputs["paths"]
    endpoints = ("base_low", "base_high")
    for name in endpoints:
        mix = inputs["revenue_mix_constraints"][name]
        assert sum(mix["year_1"]) == paths[name]["revenue"][0]
        assert sum(mix["year_5"]) == paths[name]["revenue"][-1]
    assert min(path["cash_reserve"][0] for path in paths.values()) >= inputs["opening_legacy_warranty_patent_cash_reserve_100m"]
    opening = (opening_nwc, net_liquidity, parent_legal, parent_cash, shares)
    preliminary = {name: scenario(path, *opening) for name, path in paths.items()}
    shared_dividends = [min(pair) for pair in zip(*(preliminary[name]["distributions_per_share"] for name in endpoints))]
    results = {
        name: scenario(path, *opening, shared_dividends if name in endpoints else None)
        for name, path in paths.items()
    }
    anchors = {name: row["pv_per_share"] for name, row in results.items()}
    ordered = ("structural_bear", "cyclical_bear", *endpoints, "bull")
    assert [anchors[key] for key in ordered] == sorted(anchors.values()) and min(anchors.values()) >= 0
    for name in endpoints:
        row = results[name]
        assert row["distributions_per_share"] == shared_dividends
        assert round(present_value(shared_dividends, row["year_5_equity_per_share"], row["discount_rate"]), 2) == anchors[name]

    sensitivities = {}
    for case, updates in {
        "additional_one_point_persistent_margin_pressure": {
            "operating_common_margin": [margin - 0.01 for margin in paths["base_low"]["operating_common_margin"]]
        },
        "persistent_working_capital_15_above_base": {
            "end_working_capital": [balance + 15.0 for balance in paths["base_low"]["end_working_capital"]]
        },
        "incremental_royalty_fx_cost_3_annual": {
            "royalty_fx_funding_cost": [cost + 3.0 for cost in paths["base_low"]["royalty_fx_funding_cost"]]
        },
    }.items():
        stressed = paths["base_low"] | updates
        sensitivities[case] = scenario(stressed, *opening)["pv_per_share"]
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": inputs["as_of"],
            "base_case_distributions_per_share": shared_dividends,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": dict(zip(("low", "high"), (results[name]["year_5_equity_per_share"] for name in endpoints)))
            },
        },
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": SCENARIO_NOTE},
        "return_model_note": RETURN_NOTE,
        "opening_bridge": {
            "issued_ordinary_shares": gross_shares,
            "diluted_ordinary_shares": diluted_shares,
            "financial_debt_100m": round(debt, 4),
            "h_net_proceeds_100m": round(h_proceeds, 4),
            "working_capital_100m": round(opening_nwc, 4),
            "common_liquidity_before_reserves_100m": round(net_liquidity, 4),
            "parent_legal_unallocated_profit_anchor_100m": round(parent_legal, 4),
            "parent_excess_cash_anchor_100m": round(parent_cash, 4),
        },
        "scenario_details": results,
        "base_low_sensitivity_per_share": sensitivities,
    }


if __name__ == "__main__":
    input_path = Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(calculate(json.loads(input_path.read_text())), ensure_ascii=False, indent=2))
