"""石头科技普通股模型。运行 python3 2026-Q3.py 生成简明 JSON。"""

import argparse
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def present_value(distributions, terminal, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal / (1 + rate) ** len(distributions)
    )


def project(revenue, target_wc, margin, capex_ratio, depreciation_ratio, prior_wc):
    wc = revenue * target_wc
    net_capex = revenue * (capex_ratio - depreciation_ratio)
    profit = revenue * margin
    change_wc = wc - prior_wc
    owner_cash = profit - net_capex - change_wc
    return {
        "revenue": revenue,
        "operating_profit_after_tax": profit,
        "net_capex": net_capex,
        "ending_nwc": wc,
        "change_nwc": change_wc,
        "owner_cash_before_dividends": owner_cash,
    }


def calculate_scenario(scenario, basis, shares, base_dividends):
    inventory_loss = scenario["opening_inventory_loss_bn"]
    retained = basis["opening_net_nonoperating_assets"] - scenario["opening_unavailable_assets_bn"]
    opening_wc = basis["opening_trade_nwc"] - inventory_loss
    prior_wc = opening_wc
    distributions = scenario.get("dividends_per_share", base_dividends)
    parent_cash = basis["parent_opening_accessible_cash"]
    parent_profit = basis["parent_h1_undistributed_profit"]
    annual = []
    for ix in range(5):
        row = project(
            scenario["sales_bn"][ix],
            scenario["year_end_nwc_ratio"][ix],
            scenario["after_tax_operating_margin"][ix],
            scenario["gross_capex_ratio"][ix],
            scenario["nonlease_depreciation_ratio"][ix],
            prior_wc,
        )
        cash_paid = distributions[ix] * shares
        retained += row["owner_cash_before_dividends"] - cash_paid
        # 此处的母公司流入含集团内部结算，只检验可派能力，不增加集团现金。
        parent_cash += scenario["parent_net_receipts_bn"][ix] - cash_paid
        parent_profit -= cash_paid
        assert retained >= 0, "现金预算不足"
        assert parent_cash >= basis["parent_minimum_cash"], "母公司现金低于保留资金"
        assert parent_profit >= 0, "母公司未分配利润不足"
        row.update({
            "distribution_per_share": distributions[ix],
            "retained_excess_cash": retained,
            "parent_cash_after_dividends": parent_cash,
        })
        annual.append(row)
        prior_wc = row["ending_nwc"]
    starting_excess = basis["opening_net_nonoperating_assets"] - scenario["opening_unavailable_assets_bn"]
    assert isclose(
        starting_excess + sum(row["owner_cash_before_dividends"] for row in annual),
        retained + sum(distributions) * shares,
    )
    assert isclose(sum(row["change_nwc"] for row in annual), annual[-1]["ending_nwc"] - opening_wc)
    discount = scenario["discount_rate"]
    run_rate = scenario["steady_state"]
    assert run_rate["growth"] < discount
    sales = annual[-1]["revenue"]
    bridge_cash = []
    for ix in range(6):
        # 六至十年让扩张增速收敛至长期水平，第十一年用于永续价值。
        weight = min((ix + 1) / 5, 1)
        growth = scenario["year6_growth"] * (1 - weight) + run_rate["growth"] * weight
        sales *= 1 + growth
        row = project(
            sales,
            scenario["year_end_nwc_ratio"][-1],
            scenario["after_tax_operating_margin"][-1] * (1 - weight) + run_rate["margin"] * weight,
            run_rate["gross_capex_ratio"],
            run_rate["nonlease_depreciation_ratio"],
            prior_wc,
        )
        bridge_cash.append(row["owner_cash_before_dividends"] * run_rate["distributable_fraction"])
        prior_wc = row["ending_nwc"]
    perpetual = bridge_cash[-1] / (discount - run_rate["growth"])
    operating_equity_y5 = present_value(bridge_cash[:5], perpetual, discount)
    cash_y5 = retained * run_rate["accessible_cash_fraction"]
    terminal = (operating_equity_y5 + cash_y5) / shares
    value = present_value(distributions, terminal, discount)
    multiple_equity = annual[-1]["operating_profit_after_tax"] * scenario["operating_earnings_multiple"]
    crosscheck = present_value(distributions, (multiple_equity + cash_y5) / shares, discount)
    capital_delta = (annual[-1]["ending_nwc"] - annual[0]["ending_nwc"]) + sum(
        row["net_capex"] for row in annual[1:]
    )
    profit_delta = annual[-1]["operating_profit_after_tax"] - annual[0]["operating_profit_after_tax"]
    assert isclose(value, present_value(distributions, terminal, discount))
    return {
        "year_1_to_5": [{key: round(val, 6) for key, val in row.items()} for row in annual],
        "opening_inventory_loss_bn": inventory_loss,
        "net_nonoperating_assets_after_availability_bn": round(starting_excess, 6),
        "discount_rate": discount,
        "year_6_to_10_accessible_owner_cash_bn": [round(val, 6) for val in bridge_cash[:5]],
        "year_11_accessible_owner_cash_bn": round(bridge_cash[-1], 6),
        "year_5_operating_equity_bn": round(operating_equity_y5, 6),
        "year_5_accessible_retained_cash_bn": round(cash_y5, 6),
        "year_5_terminal_per_share": terminal,
        "terminal_pct_of_pv": round(terminal / (1 + discount) ** 5 / value, 5),
        "current_value_per_share": value,
        "multiple_check_per_share": round(crosscheck, 2),
        "y1_to_y5_incremental_operating_capital_bn": round(capital_delta, 6),
        "y1_to_y5_incremental_after_tax_profit_bn": round(profit_delta, 6),
    }


def run(facts):
    data = facts["financial_basis_bn"]
    shares = (
        facts["ownership"]["registered_issued_shares"] + facts["ownership"]["unregistered_new_issuance_budget"]
    ) / 1e9
    assert facts["ownership"]["registered_issued_shares"] == (
        facts["ownership"]["q3_issued_shares"] + facts["ownership"]["october_new_issued_shares"]
    )
    # 回购专户股份按重新流通后的经济股本处理。租金在经营现金口径内。
    opening_assets = (
        data["q3_cash_equivalents"] + data["q3_trading_financial_assets"] + data["q3_current_maturity_deposits"]
        + facts["equity_bridge_bn"]["recognized_long_deposits"]
        - data["q3_short_debt"] - data["q3_net_derivative_liability"] - data["q3_noncontrolling_interests"]
        - facts["equity_bridge_bn"]["operating_cash_floor"]
    )
    working_capital = sum(data[key] for key in ["q3_trade_receivables", "q3_prepayments", "q3_inventory"]) - (
        data["q3_trade_payables"] + data["q3_contract_liabilities"]
    )
    basis = {
        "opening_net_nonoperating_assets": opening_assets,
        "opening_trade_nwc": working_capital,
        **facts["parent_distribution_budget_bn"],
    }
    assert isclose(project(100, 0.1, 0.1, 0.03, 0.01, 8)["owner_cash_before_dividends"], 6)
    assert isclose(present_value([1], 10, 0.1), 10)
    dividends = facts["base_dividends_per_share"]
    scenario_results = {
        key: calculate_scenario(scenario, basis, shares, dividends)
        for key, scenario in facts["scenarios"].items()
    }
    low = scenario_results["base_low"]
    high = scenario_results["base_high"]
    low_terminal = round(low["year_5_terminal_per_share"], 2)
    high_terminal = round(high["year_5_terminal_per_share"], 2)
    low_value = round(present_value(dividends, low_terminal, low["discount_rate"]), 2)
    high_value = round(present_value(dividends, high_terminal, high["discount_rate"]), 2)
    assert abs(low_value - low["current_value_per_share"]) <= 0.01
    assert abs(high_value - high["current_value_per_share"]) <= 0.01
    scenarios = {
        "currency": "CNY",
        "structural_bear": round(scenario_results["structural_bear"]["current_value_per_share"], 2),
        "cyclical_bear": round(scenario_results["cyclical_bear"]["current_value_per_share"], 2),
        "base_low": low_value,
        "base_high": high_value,
        "bull": round(scenario_results["bull"]["current_value_per_share"], 2),
        "horizon_note": facts["scenario_note"],
    }
    points = [scenarios[k] for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert points[0] >= 0 and points == sorted(points)
    sensitivity = {}
    for key, margin_delta, wc_delta in [("margin_minus_1pp", -0.01, 0), ("nwc_plus_3pp", 0, 0.03)]:
        original = facts["scenarios"]["base_low"]
        stressed = {
            **original,
            "after_tax_operating_margin": [value + margin_delta for value in original["after_tax_operating_margin"]],
            "year_end_nwc_ratio": [value + wc_delta for value in original["year_end_nwc_ratio"]],
            "steady_state": {**original["steady_state"], "margin": original["steady_state"]["margin"] + margin_delta},
        }
        stress_value = calculate_scenario(stressed, basis, shares, dividends)["current_value_per_share"]
        sensitivity[key] = round(stress_value - low["current_value_per_share"], 2)
    original = facts["scenarios"]["base_low"]
    stressed = {
        **original,
        "sales_bn": [value * 0.95 for value in original["sales_bn"]],
        "after_tax_operating_margin": [value - 0.005 for value in original["after_tax_operating_margin"]],
        "opening_inventory_loss_bn": original["opening_inventory_loss_bn"] + 0.2,
        "steady_state": {**original["steady_state"], "margin": original["steady_state"]["margin"] - 0.005},
    }
    stress_value = calculate_scenario(stressed, basis, shares, dividends)["current_value_per_share"]
    sensitivity["overseas_access_stress"] = round(stress_value - low["current_value_per_share"], 2)
    max_issue = facts["ownership"]["h_share_filing_limit"] / 1e9
    return {
        "symbol": facts["symbol"],
        "report_period": facts["report_period"],
        "value_range": {"low": low_value, "high": high_value, "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": facts["cutoff"],
            "base_case_distributions_per_share": dividends,
            "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": low_terminal, "high": high_terminal}},
        },
        "scenarios": scenarios,
        "return_model_note": facts["return_model_note"],
        "basis": {**{key: round(val, 6) for key, val in basis.items()}, "fully_diluted_shares": round(shares * 1e9)},
        "scenarios_audit": scenario_results,
        "sensitivity_base_low_change_per_share": sensitivity,
        "h_share_mechanical_no_proceeds_fractional_dilution": round(max_issue / (shares + max_issue), 5),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "2026-Q3-input.json")
    options = parser.parse_args()
    print(json.dumps(run(json.loads(options.input.read_text())), ensure_ascii=False, indent=2))
