#!/usr/bin/env python3
"""春风动力 2026-Q3 普通股估值。默认读取同目录输入并写出同周期结果。"""

import argparse
from copy import deepcopy
import json
import math
from pathlib import Path


def pv(amounts, rate):
    return math.fsum(payment / (1 + rate) ** year for year, payment in enumerate(amounts, 1))


def holding_value(distributions, terminal, rate):
    assert len(distributions) == 5 and terminal >= 0
    flows = [*distributions[:-1], distributions[-1] + terminal]
    return pv(flows, rate)


def equity_bridge(equity, convert=True, include_option_proceeds=False):
    legacy = (
        equity["legacy_grant_2024"] + equity["legacy_reserved_grant_2025"]
        - equity["legacy_cancellation"] - equity["legacy_exercised"]
    )
    conversion_shares = equity["bond_face"] / equity["bond_conversion_price"] if convert else 0.0
    shares = (
        equity["issued_shares"] - equity["treasury_shares"] + legacy
        + equity["registered_options_2026"] + equity["ungranted_reserve_2026"] + conversion_shares
    )
    option_proceeds = legacy * equity["legacy_strike"] + equity["registered_options_2026"] * equity["option_strike_2026"]
    opening_cash = equity["q3_cash_and_equivalents"] + equity["restricted_stock_receipt"]
    for reserve in (
        "working_liquidity", "supplier_timing_reserve", "overseas_repatriation_reserve",
        "noncontrolling_cash_reserve", "restricted_stock_refund_reserve",
    ):
        opening_cash -= equity[reserve]
    opening_cash += option_proceeds if include_option_proceeds else 0
    opening_cash -= equity["bond_face"] * equity["bond_maturity_repayment_multiple"] if not convert else 0
    return {
        "fully_diluted_shares_100m": shares,
        "conversion_shares_100m": conversion_shares,
        "legacy_options_100m": legacy,
        "opening_allocatable_cash": opening_cash,
        "balance_sheet_common_equity_excluding_bond_option": (
            equity["q3_reported_parent_equity"] - equity["q3_equity_component_of_bond"]
        ),
        "theoretical_registered_option_proceeds_excluded": option_proceeds,
        "financing_headroom_after_prepayment_replacement_before_further_use": (
            equity["fund_raise_net"] - equity["fund_replacement"]
        ),
    }


def forecast_operating(anchor, case, common, bond_face_if_unconverted):
    """每年由分部净价和台量推收入，由毛利现金费用和资本桥推普通股现金。"""
    segment_sales = dict(anchor["revenue"])
    previous_revenue = math.fsum(segment_sales.values())
    rows = []
    for index in range(5):
        for segment in segment_sales:
            segment_sales[segment] *= (
                1 + case["volume_growth"][segment][index]
            ) * (1 + case["net_price_growth"][segment][index])
        revenue = math.fsum(segment_sales.values())
        gross = math.fsum(sales * case["gross_margin"][segment][index] for segment, sales in segment_sales.items())
        operating_profit = gross - revenue * (
            case["cash_overhead_rate"][index] + case["landed_cost_friction"][index]
        )
        net_earnings = operating_profit * (1 - common["income_tax"]) * (1 - common["minority_profit_rate"])
        bond_coupons = bond_face_if_unconverted * common["legacy_unconverted_coupons"][index]
        working_capital = (
            (revenue - previous_revenue) * case["working_capital_on_incremental_sales"]
            + case["working_capital_reset"][index]
        )
        expansion = case["net_expansion_capex"][index]
        cash_before_remittance = net_earnings - expansion - working_capital - bond_coupons
        remittance_cost = max(cash_before_remittance, 0) * case["cash_remittance_haircut"]
        rows.append({
            "year": anchor["year"] + index + 1,
            "sales_breakdown": dict(segment_sales),
            "revenue": revenue,
            "gross_margin": gross / revenue,
            "ordinary_operating_profit_after_tax": net_earnings,
            "net_expansion_capex": expansion,
            "gross_capex": expansion + common["maintenance_capex"][index],
            "working_capital_investment": working_capital,
            "remittance_cost": remittance_cost,
            "cash_after_reinvestment": cash_before_remittance - remittance_cost,
        })
        previous_revenue = revenue
    return rows


def operating_terminal(year5, case):
    """独立 Y5 经营权益是 Y6—Y10 普通股现金与 Y10 稳态残值的现值。"""
    rate = case["discount_rate"]
    terminal_growth = case["terminal_growth"]
    assert rate > terminal_growth >= 0
    revenue = year5["revenue"]
    y5_margin = year5["ordinary_operating_profit_after_tax"] / revenue
    transition = []
    for index, growth in enumerate([*case["transition_revenue_growth"], terminal_growth], 1):
        next_revenue = revenue * (1 + growth)
        margin = y5_margin + case["steady_margin_delta"] * min(index / 5, 1)
        earnings = next_revenue * margin
        reinvestment = (next_revenue - revenue) * case["transition_capital_per_sales"]
        owner_cash = (earnings - reinvestment) * (1 - case["cash_remittance_haircut"])
        transition.append(owner_cash)
        revenue = next_revenue
    steady_equity_at_y10 = transition[-1] / (rate - terminal_growth)
    steady_y5_pv = steady_equity_at_y10 / (1 + rate) ** 5
    return pv(transition[:5], rate) + steady_y5_pv, steady_y5_pv, transition[-1]


def model_case(data, name, case, convert=True, include_option_proceeds=False):
    equity = data["equity"]
    bridge = equity_bridge(equity, convert, include_option_proceeds)
    shares = bridge["fully_diluted_shares_100m"]
    planned_distributions = case.get("distributions_per_share", data["common_distributions_per_share"])
    operating = forecast_operating(
        data["operating_anchor"], case, data["common_inputs"], equity["bond_face"] if not convert else 0.0
    )
    retained_cash = bridge["opening_allocatable_cash"]
    parent_profit = equity["h1_parent_retained_earnings"]
    parent_cash = equity["h1_parent_cash_equivalents"] - equity["parent_minimum_cash_and_project_reserve"]
    common = data["common_inputs"]
    legal_reserve_gap = max(0.0, shares / 2 - equity["h1_parent_statutory_reserve"])
    distributions = []
    assert len(operating) == len(planned_distributions) == 5
    for row, planned in zip(operating, planned_distributions):
        retained_cash += row["cash_after_reinvestment"]
        parent_profit += row["ordinary_operating_profit_after_tax"] * common["parent_legal_profit_share"]
        parent_profit -= legal_reserve_gap
        legal_reserve_gap = 0.0
        parent_cash += row["cash_after_reinvestment"] * common["parent_cash_generation_share"]
        available = max(0.0, min(retained_cash, parent_cash, parent_profit))
        distribution = min(planned, math.floor(available / shares * 100) / 100)
        payout = distribution * shares
        distributions.append(distribution)
        retained_cash -= payout
        parent_cash -= payout
        parent_profit -= payout
        assert min(parent_profit, parent_cash) >= -1e-9, (name, row, parent_profit, parent_cash)
        row["parent_cash_ending"] = parent_cash
        row["parent_retained_earnings_ending"] = parent_profit
        row["distribution"] = payout
        row["retained_cash_ending"] = retained_cash
        assert retained_cash >= 0, (name, row)
    assert math.isclose(
        retained_cash,
        bridge["opening_allocatable_cash"] + sum(row["cash_after_reinvestment"] for row in operating)
        - shares * sum(distributions),
        abs_tol=1e-9,
    )
    y5 = operating[-1]
    operating_value, perpetuity, steady_cash = operating_terminal(y5, case)
    rate = case["discount_rate"]
    value_of_retained_cash = retained_cash / (1 + rate) ** case["cash_delay_y5"]
    terminal_per_share = round((operating_value + value_of_retained_cash) / shares, 2)
    matrix_terminal = (y5["ordinary_operating_profit_after_tax"] * case["exit_pe"] + value_of_retained_cash) / shares
    value = holding_value(distributions, terminal_per_share, rate)
    final_discount_factor = (1 + rate) ** 5
    distribution_pv = pv(distributions, rate)
    assert math.isclose(value, distribution_pv + terminal_per_share / final_discount_factor, abs_tol=1e-9)
    incremental_profit = y5["ordinary_operating_profit_after_tax"] - operating[0]["ordinary_operating_profit_after_tax"]
    incremental_capital = sum(row["net_expansion_capex"] + row["working_capital_investment"] for row in operating[1:])
    return {
        "value_per_share": round(value, 2), "matrix_value_per_share": round(holding_value(distributions, matrix_terminal, rate), 2),
        "discount_rate": rate, "terminal_growth": case["terminal_growth"],
        "distributions_per_share": distributions, "distribution_pv_per_share": round(distribution_pv, 4),
        "terminal_y5_per_share": terminal_per_share, "terminal_y5_share_of_pv": round(terminal_per_share / final_discount_factor / value, 4),
        "perpetuity_share_of_current_value": round(perpetuity / shares / final_discount_factor / value, 4),
        "terminal_y5_operating_equity": round(operating_value, 4),
        "terminal_y5_retained_cash": round(retained_cash, 4),
        "terminal_y5_retained_cash_present_value": round(value_of_retained_cash, 4),
        "terminal_y5_cash_delay_years": case["cash_delay_y5"],
        "five_year_gross_capex": round(sum(row["gross_capex"] for row in operating), 4),
        "five_year_working_capital": round(sum(row["working_capital_investment"] for row in operating), 4),
        "minimum_parent_cash_after_reserve": round(min(row["parent_cash_ending"] for row in operating), 4),
        "minimum_parent_retained_earnings": round(min(row["parent_retained_earnings_ending"] for row in operating), 4),
        "stable_y11_owner_cash": round(steady_cash, 4), "exit_pe": case["exit_pe"],
        "first_year_revenue": round(operating[0]["revenue"], 4),
        "first_year_ordinary_operating_profit": round(operating[0]["ordinary_operating_profit_after_tax"], 4),
        "second_year_ordinary_operating_profit": round(operating[1]["ordinary_operating_profit_after_tax"], 4),
        "y5_revenue": round(y5["revenue"], 4),
        "y5_ordinary_operating_profit": round(y5["ordinary_operating_profit_after_tax"], 4),
        "y5_common_margin": round(y5["ordinary_operating_profit_after_tax"] / y5["revenue"], 4),
        "y5_sales_breakdown": {segment: round(sales, 4) for segment, sales in y5["sales_breakdown"].items()},
        "y1_to_y5_incremental_profit": round(incremental_profit, 4),
        "y1_to_y5_incremental_capital": round(incremental_capital, 4),
        "minimum_year_end_retained_cash": round(min(row["retained_cash_ending"] for row in operating), 4),
        "y1_to_y5_cash_after_reinvestment": [round(row["cash_after_reinvestment"], 4) for row in operating],
    }


def hand_check(data):
    assert math.isclose(holding_value([1, 1, 1, 1, 1], 5, 0), 10, abs_tol=1e-12)
    assert math.isclose(holding_value([0, 0, 0, 0, 0], 32, 1), 1, abs_tol=1e-12)
    year5 = {"revenue": 100, "ordinary_operating_profit_after_tax": 10}
    case = dict(data["cases"]["base_low"])
    case.update(
        discount_rate=0.1, transition_revenue_growth=[0] * 5, terminal_growth=0,
        steady_margin_delta=0, cash_remittance_haircut=0,
    )
    # 10 元每年，永续、零增长，Y5 经营权益必为 10/10% = 100。
    assert math.isclose(operating_terminal(year5, case)[0], 100, abs_tol=1e-10)


def sensitivities(data):
    name = "base_low"
    formal = data["cases"][name]
    common = data["common_inputs"]
    atv = deepcopy(formal)
    atv["gross_margin"]["all_terrain"] = [
        margin + common["sensitivity_atv_gross_margin_delta"] for margin in atv["gross_margin"]["all_terrain"]
    ]
    inventory = dict(formal, working_capital_on_incremental_sales=(
        formal["working_capital_on_incremental_sales"] + common["sensitivity_wc_delta"]
    ))
    higher_cost_of_equity = dict(formal, discount_rate=formal["discount_rate"] + common["sensitivity_discount_delta"])
    capex = dict(formal, net_expansion_capex=[amount + common["sensitivity_capex_delta"] for amount in formal["net_expansion_capex"]])
    later_cash = dict(formal, cash_delay_y5=formal["cash_delay_y5"] + 2)
    return {
        "two_more_years_for_cash_remittance": model_case(data, name, later_cash)["value_per_share"],
        "all_terrain_gross_margin_lower": model_case(data, name, atv)["value_per_share"],
        "higher_working_capital": model_case(data, name, inventory)["value_per_share"],
        "higher_discount_rate": model_case(data, name, higher_cost_of_equity)["value_per_share"],
        "higher_annual_net_capex": model_case(data, name, capex)["value_per_share"],
        "unconverted_bond_debt_alternative": model_case(data, name, formal, convert=False)["value_per_share"],
        "including_remaining_registered_option_cash": model_case(
            data, name, formal, include_option_proceeds=True
        )["value_per_share"],
    }


def compute(data):
    hand_check(data)
    details = {name: model_case(data, name, inputs) for name, inputs in data["cases"].items()}
    values = {name: detail["value_per_share"] for name, detail in details.items()}
    assert list(values.values()) == sorted(values.values()) and min(values.values()) >= 0
    lower = details["base_low"]
    upper = details["base_high"]
    assert lower["distributions_per_share"] == upper["distributions_per_share"] == data["common_distributions_per_share"]
    assert lower["terminal_y5_per_share"] < upper["terminal_y5_per_share"]
    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "information_cutoff": data["model_as_of"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["model_as_of"],
            "base_case_distributions_per_share": data["common_distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": lower["terminal_y5_per_share"], "high": upper["terminal_y5_per_share"]},
            },
        },
        "scenarios": {
            "currency": "CNY", **values,
            "horizon_note": "五年普通股现金分配与第五年权益折现。结构受损、周期弱及乐观路径联动净售价、毛利、再投资、营运资本和资金回流，基准两端使用同一分配序列。",
        },
        "return_model_note": (
            "两端共享未来五年逐年普通股现金分配，分别以"
            f"{lower['discount_rate']:.1%}和{upper['discount_rate']:.1%}折现。"
            "第五年权益由第六至十年普通股现金流、稳态延续价值及第五年末扣除历年分配、按预计回流时间折现的可归属现金构成。"
            "使用统一备考转股及激励稀释股数，现金只计算一次，未把未来期权行权款或净注销计入主估值。"
        ),
        "equity_bridge": equity_bridge(data["equity"]),
        "cases": details,
        "base_low_sensitivities": sensitivities(data),
        "structural_bear_unconverted_bond": model_case(
            data, "structural_bear", data["cases"]["structural_bear"], convert=False
        )["value_per_share"],
    }


def main():
    filename = Path(__file__).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=filename.with_name(f"{filename.stem}-input.json"))
    parser.add_argument("--output", type=Path, default=filename.with_name(f"{filename.stem}-output.json"))
    args = parser.parse_args()
    result = compute(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
