"""立讯精密 2026-Q3。python 2026-Q3.py [必要输入] [简明结果]。"""

from copy import deepcopy
from math import isclose
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parent
SCENARIO_NOTE = (
    "结构不利同时削弱客户份额、利润、周转和融资，可逆偏弱延后修复，"
    "较乐观路径为已量产业务扩大并负担新增资本，核心双端共同采用一条经营与分配路径。"
)
RETURN_NOTE = (
    "2027—2031年A/H共同普通股每股人民币税前现金股利。两端采用同五笔分配，"
    "再加各自第5年末经营权益及净金融头寸，折现率分别为10.7%和9.7%；"
    "扣除库存股后全额计入已授未发期权，不计激励用途回购为净注销。"
)


def present_value(distributions, terminal, rate):
    return (
        sum(cash / (1 + rate) ** year
            for year, cash in enumerate(distributions, 1))
        + terminal / (1 + rate) ** len(distributions)
    )


def equity_bridge(spec):
    shares = spec["shares"]
    common = shares["a_issued"] + shares["h_issued"] - shares["a_treasury"]
    remaining_awards = (
        sum(shares["open_options_at_nov30"]) - shares["dec_options_already_issued"]
    )
    diluted = common + remaining_awards + shares["conversion_shares_pending"]
    assert diluted >= common > 0

    b = spec["opening_bridge"]
    eligible_financial_assets = (
        b["cash_equivalents"] + b["trading_eligible"]
        + b["certificates_current_h1"]
        + b["certificates_noncurrent_h1"] * b["eligible_noncurrent_ratio"]
        + b["deposits_due_q3_total"] * b["eligible_due_ratio"]
    )
    liabilities = sum(b[key] for key in (
        "short_borrowings", "long_borrowings", "noncurrent_bonds",
        "liabilities_due_within_year", "noncurrent_lease", "short_notes",
    ))
    incremental_buyback = b["treasury_cost_nov30"] - b["treasury_cost_q3"]
    available_net_financial = (
        eligible_financial_assets - liabilities - b["minimum_operating_cash"]
        - (b["convertible_cash_paid"] - b["convertible_principal_repaid"])
        - incremental_buyback - b["h1_dividend_paid_post_q3"] - b["q3_dividend_reserve"]
        - b["signed_jingxi_balance_budget"] - b["kfm_bond_paid_post_q3"]
        + b["known_nov_and_early_dec_exercise_cash"]
    )
    reported = spec["reported"]
    assert isclose(reported["consolidated_q3_equity"] - reported["minority_equity"],
                   reported["parent_equity"], abs_tol=1e-8)

    return {
        "common_shares": common,
        "diluted_shares": diluted,
        "unissued_awards_after_december_exercise": remaining_awards,
        "estimated_eligible_financial_assets": eligible_financial_assets,
        "estimated_gross_financial_debt_including_leases": liabilities,
        "net_financial_after_operating_reserve_and_post_q3": available_net_financial,
        "q3_book_common_equity_before_post_quarter_events":
            reported["parent_equity"] - reported["convertible_equity_component_at_q3"],
    }


def model_operating_path(spec, scenario, bridge):
    segments = spec["segments"]
    prior_revenue = {key: row["revenue_2026"] for key, row in segments.items()}
    prior_working_capital = {
        key: prior_revenue[key] * row["working_capital_rate"] * row["owned_cash_factor"]
        for key, row in segments.items()
    }
    net_financial = bridge["net_financial_after_operating_reserve_and_post_q3"]
    opening = spec["opening_bridge"]
    parent_legal_profit = opening["initial_parent_legal_profit"] - opening["q3_dividend_reserve"]
    parent_cash = (opening["initial_parent_cash"] - opening["q3_dividend_reserve"]
                   + opening["known_nov_and_early_dec_exercise_cash"])
    cash_paid = []
    years = []
    for offset in range(5):
        yr = offset + 1
        segment_cash = {}
        for idx, (key, segment) in enumerate(segments.items()):
            revenue = prior_revenue[key] * (1 + scenario["growth"][idx][offset])
            ownership = segment["owned_cash_factor"]
            margin = (scenario["margin_y1"][idx]
                      + (scenario["margin_y5"][idx] - scenario["margin_y1"][idx]) * offset / 4)
            owned_profit = revenue * margin * ownership
            depreciation = revenue * segment["depreciation_rate"] * ownership
            capex = revenue * scenario["capex_rates"][idx][offset] * ownership
            working_capital = (revenue * (segment["working_capital_rate"]
                               + scenario["working_capital_shift"][offset]) * ownership)
            working_change = working_capital - prior_working_capital[key]
            segment_cash[key] = {
                "revenue": revenue, "net_operating_margin_before_minority": margin,
                "owned_operating_profit": owned_profit, "owned_depreciation": depreciation,
                "owned_capex": capex, "owned_working_capital_change": working_change,
                "owned_operating_cash_after_capex": owned_profit + depreciation - capex - working_change,
            }
            prior_working_capital[key] = working_capital
            prior_revenue[key] = revenue

        owners_operating_profit = sum(s["owned_operating_profit"] for s in segment_cash.values())
        owners_operating_cash = sum(s["owned_operating_cash_after_capex"]
                                    for s in segment_cash.values())
        carried_cash = scenario["associate_cash"][offset]
        net_carry_cost = max(0.0, -net_financial) * scenario["interest"]
        ordinary_profit_cash_adjusted = owners_operating_profit + carried_cash - net_carry_cost
        legacy_working_cash = scenario["one_off_y1_working_capital"] if yr == 1 else 0.0
        integration_cash = scenario["consolidation_cash"][offset]
        if yr == 1:
            integration_cash -= opening["kfm_bond_paid_post_q3"]
        owners_cash = (owners_operating_cash + carried_cash - net_carry_cost
                       - integration_cash - legacy_working_cash)
        upstream_cash = min(scenario["upstream_cash_budget"][offset],
                            max(0.0, owners_cash) * scenario["net_retention_cash_remit_fraction"])
        parent_legal_profit += upstream_cash * (1 - opening["parent_new_distribution_reserve_rate"])
        parent_cash += upstream_cash
        dividend = min(
            scenario["company_dividend_budget"][offset],
            max(0.0, parent_cash - opening["parent_liquidity_floor"]),
            max(0.0, parent_legal_profit),
            max(0.0, owners_cash),
        )
        dividend_per_share = round(dividend / bridge["diluted_shares"], 4)
        dividend = dividend_per_share * bridge["diluted_shares"]
        parent_legal_profit -= dividend
        parent_cash -= dividend
        net_financial_beg = net_financial
        net_financial += owners_cash - dividend
        assert isclose(net_financial_beg + owners_cash, net_financial + dividend, abs_tol=1e-9)
        assert parent_cash >= 0 and parent_legal_profit >= 0
        cash_paid.append(dividend_per_share)
        years.append({
            "year": 2026 + yr, "segments": segment_cash,
            "group_revenue": sum(prior_revenue.values()),
            "owned_operating_profit": owners_operating_profit,
            "ordinary_profit_cash_adjusted": ordinary_profit_cash_adjusted,
            "owned_operating_cash_after_capex": owners_operating_cash,
            "associate_cash": carried_cash, "after_tax_finance_cost": net_carry_cost,
            "acquisition_and_integration_cash": integration_cash,
            "legacy_working_capital_cash": legacy_working_cash,
            "owned_cash_after_reinvestment_and_finance": owners_cash,
            "cash_received_by_parent_for_distribution": upstream_cash,
            "parent_legal_profit_remaining": parent_legal_profit,
            "parent_cash_remaining": parent_cash,
            "cash_dividend": dividend, "cash_dividend_per_share": dividend_per_share,
            "closing_net_financial": net_financial,
        })
    return cash_paid, years


def terminal_cross_check(start_earnings, case, discount):
    """Y6–Y10 显性经营现金 + 维持稳态增长后的 Y11 现金永续值。"""
    earnings = start_earnings
    values = []
    for year in range(1, 6):
        growth = (case["transition_start_growth"]
                  + (case["terminal_growth"] - case["transition_start_growth"]) * (year - 1) / 4)
        next_earnings = earnings * (1 + growth)
        reinvestment = (next_earnings - earnings) / case["incremental_roic"]
        values.append(next_earnings - reinvestment)
        earnings = next_earnings
    g = case["terminal_growth"]
    next_earnings = earnings * (1 + g)
    next_cash = next_earnings - (next_earnings - earnings) / case["terminal_roic"]
    assert 0 <= g < discount and next_cash > 0
    return present_value(values, next_cash / (discount - g), discount)


def value_path(path, case, diluted_shares, edge):
    cash_paid, years = path
    last = years[-1]
    earnings = last["owned_operating_profit"] + last["associate_cash"]
    financial = last["closing_net_financial"] - case["outstanding_capital_buffer"]
    discount = case[f"discount_{edge}"]
    main = max(0.0, earnings * case[f"multiple_{edge}"] + financial) / diluted_shares
    cross = max(0.0, terminal_cross_check(earnings, case, discount) + financial) / diluted_shares
    # 与公开接口采用相同精度及输入；现金与各自Y5终值直接复算两端。
    main = round(main, 4)
    cross = round(cross, 4)
    pv = present_value(cash_paid, main, discount)
    return {
        "discount_rate": discount, "terminal_earnings_multiple": case[f"multiple_{edge}"],
        "distributions_per_share": cash_paid, "terminal_main_per_share": main,
        "terminal_cross_check_per_share": cross,
        "present_value_main": round(pv, 2),
        "present_value_cross_check": round(present_value(cash_paid, cross, discount), 2),
        "main_terminal_pv_share": main / (1 + discount) ** 5 / pv if pv else 0.0,
        "y5_owned_earnings_before_financing": earnings,
        "y5_net_financial_after_unreleased_buffer": financial,
    }


def calculate(spec):
    bridge = equity_bridge(spec)
    paths = {}
    timeline = {}
    for key, case in spec["scenarios"].items():
        path = model_operating_path(spec, case, bridge)
        timeline[key] = path[1]
        for edge in ("low", "high") if key == "base" else ("low",):
            label = f"base_{edge}" if key == "base" else key
            paths[label] = value_path(path, case, bridge["diluted_shares"], edge)
    values = {key: row["present_value_main"] for key, row in paths.items()}
    lower, upper = values["base_low"], values["base_high"]
    assert 0 <= values["structural_bear"] <= values["cyclical_bear"] <= lower <= upper <= values["bull"]
    base_rows = timeline["base"]
    delta_capital = sum(
        segment["owned_capex"] - segment["owned_depreciation"] + segment["owned_working_capital_change"]
        for row in base_rows[1:] for segment in row["segments"].values()
    )
    delta_operating_profit = base_rows[-1]["owned_operating_profit"] - base_rows[0]["owned_operating_profit"]
    detailed = {
        "base_annual": base_rows,
        "base_y1_to_y5_incremental_organic_capital": delta_capital,
        "base_y1_to_y5_incremental_operating_profit": delta_operating_profit,
        "base_y1_to_y5_incremental_organic_roic": delta_operating_profit / delta_capital,
        "sensitivities": calculate_sensitivities(spec, bridge),
        "other_scenario_cash_and_y5": {
            key: {"owner_cash_by_year": [
                round(row["owned_cash_after_reinvestment_and_finance"], 4) for row in rows],
                "year_5": rows[-1]}
            for key, rows in timeline.items() if key != "base"
        },
    }
    return {
        "symbol": spec["symbol"], "report_period": spec["report_period"],
        "value_range": {"low": lower, "high": upper, "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": spec["model_as_of"],
            "base_case_distributions_per_share": paths["base_low"]["distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": paths["base_low"]["terminal_main_per_share"],
                           "high": paths["base_high"]["terminal_main_per_share"]}},
        },
        "scenarios": {"currency": "CNY", **values, "horizon_note": SCENARIO_NOTE},
        "return_model_note": RETURN_NOTE,
        "bridge": bridge, "paths": paths, **detailed,
    }



def calculate_sensitivities(spec, bridge):
    """单因素压力保持相同经营预测入口，便于核对现金和终值的联动。"""
    cases = {}
    for test in ("consumer_margin_minus_1pct", "all_working_capital_plus_5_days",
                 "eligible_financial_assets_minus_100", "base_multiple_minus_two"):
        base = deepcopy(spec["scenarios"]["base"])
        new_bridge = dict(bridge)
        if test == "consumer_margin_minus_1pct":
            for point in ("margin_y1", "margin_y5"):
                base[point][0] -= 0.01
        if test == "all_working_capital_plus_5_days":
            base["working_capital_shift"] = [x + 5 / 365 for x in base["working_capital_shift"]]
        if test == "eligible_financial_assets_minus_100":
            new_bridge["net_financial_after_operating_reserve_and_post_q3"] -= 100.0
        if test == "base_multiple_minus_two":
            base["multiple_low"] -= 2
            base["multiple_high"] -= 2
        path = model_operating_path(spec, base, new_bridge)
        cases[test] = {edge: value_path(path, base, bridge["diluted_shares"], edge)["present_value_main"]
                       for edge in ("low", "high")}
    return cases


def verify_hand_case(spec):
    assert isclose(present_value([2.0], 108.0, 0.1), 100.0)
    test = deepcopy(spec["scenarios"]["base"])
    test.update(terminal_growth=0, transition_start_growth=0)
    # 同一方法的固定年金：首五年与永续均为10，折现10%，Y5经营权益为100。
    assert isclose(terminal_cross_check(10.0, test, 0.1), 100.0)
    model = calculate(spec)
    cash = model["return_model"]["base_case_distributions_per_share"]
    for edge in ("low", "high"):
        row = model["paths"][f"base_{edge}"]
        terminal = model["return_model"]["base_case_terminal_equity_value_range_per_share"]["year_5"][edge]
        assert cash == row["distributions_per_share"]
        assert round(present_value(cash, terminal, row["discount_rate"]), 2) == model["value_range"][edge]


def main():
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "2026-Q3-input.json"
    target = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "2026-Q3-output.json"
    spec = json.loads(source.read_text())
    verify_hand_case(spec)
    result = calculate(spec)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
