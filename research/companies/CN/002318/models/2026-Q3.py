"""久立特材 2026-Q3 普通股估值。运行 python 2026-Q3.py 重建同目录结果。"""

import json
from copy import deepcopy
from math import isclose
from pathlib import Path


STEM = Path(__file__).with_suffix("")
BASE_KEYS = ("base_low", "base_high")
RETURN_MODEL_NOTE = (
    "基准两端均使用未来五年每股现金0.18、0.28、0.40、0.50、0.58元。"
    "分别以11.0%和9.7%折现各自第五年普通股权益与同五笔现金。"
    "以9.7717亿股完全稀释口径计算，员工计划回购及永兴售股不计为股东现金。"
)


def opening_balance(facts, shared):
    incremental_buyback = (
        facts["first_program_repurchase_to_q3"] - facts["h1_first_program_repurchase"]
        + facts["second_program_repurchase_to_q3"]
    )
    other_in = facts["nine_month_other_financing_in"] - facts["h1_other_financing_in"]
    other_out = facts["nine_month_other_financing_out"] - facts["h1_other_financing_out"]
    financing_notes = (
        facts["h1_financing_notes"] + other_in - other_out
        + incremental_buyback + shared["q3_financing_note_adjustment"]
    )
    trade_notes = facts["q3_total_notes_payable"] - financing_notes
    assert 0 <= financing_notes <= facts["q3_total_notes_payable"]
    assert isclose(financing_notes + trade_notes, facts["q3_total_notes_payable"])

    operating_wc = (
        facts["q3_inventory"] + facts["q3_trade_receivables_and_receivable_notes"]
        + facts["q3_supply_prepayment"] - facts["q3_trade_payables"]
        - facts["q3_customer_advances"] - trade_notes
    )
    liquid_assets = (
        facts["q3_cash_equivalents"] + facts["q3_trading_assets"]
        + facts["q3_current_portion_deposits"] - facts["h1_pledged_deposits_proxy"]
    )
    post_q3_buyback = (
        facts["second_program_repurchase_to_november"]
        - facts["second_program_repurchase_to_q3"]
    )
    net_liquid_assets = (
        liquid_assets - facts["q3_current_and_long_debt_and_lease"] - financing_notes
        - post_q3_buyback + shared["opening_nonoperating_equity_credit"]
    )
    return {
        "fully_diluted_shares": facts["issued_shares"],
        "observed_q3_shares_excluding_treasury": facts["issued_shares"] - facts["q3_treasury_shares"],
        "estimated_q3_financing_notes": financing_notes,
        "estimated_q3_trade_notes": trade_notes,
        "opening_operating_working_capital": operating_wc,
        "opening_operating_fixed_assets": facts["q3_fixed_cip_intangibles_and_rou"],
        "opening_unrestricted_financial_assets": liquid_assets,
        "post_q3_buyback_cash_paid": post_q3_buyback,
        "opening_available_cash_before_reserves": net_liquid_assets,
    }


def discount_cash(dividends, terminal, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(dividends, 1)) + (
        terminal / (1 + rate) ** len(dividends)
    )


def evaluate(opening, shared, scenario):
    shares = opening["fully_diluted_shares"]
    rate = scenario["discount_rate"]
    growth = scenario["stable_growth"]
    incremental_return = scenario["stable_incremental_return"]
    assert 0 <= growth < min(rate, incremental_return)
    dividends = scenario.get("distributions_per_share", shared["base_distributions_per_share"])
    surplus = opening["opening_available_cash_before_reserves"] - (
        scenario["required_liquidity"] + scenario["remaining_repurchase_reserve"]
        + scenario["additional_claims"]
    )
    wc = opening["opening_operating_working_capital"]
    fixed_assets = opening["opening_operating_fixed_assets"]
    years = []
    for i, cash_per_share in enumerate(dividends):
        revenue = sum(scenario[key][i] for key in (
            "legacy_sales", "recurring_project_sales", "validated_expansion_sales"
        ))
        ebit = revenue * (scenario["ebit_margin_before_rd"][i] - scenario["rd_ratio"])
        nopat = ebit * (1 - scenario["tax_rate"]) * (1 - shared["minority_deduction_rate"])
        payout = cash_per_share * shares
        capex = scenario["capex"][i]
        depreciation = scenario["d_and_a"][i]
        next_wc = scenario["working_capital"][i]
        wc_change = next_wc - wc
        funding_charge = max(0, -surplus) * scenario["shortfall_rate"]
        # 已扣期初融资本金。仅对新增资金缺口计息，避免重复扣现有债务利息。
        cash_earned = nopat + depreciation - capex - wc_change - funding_charge
        payout_capacity = min(max(0, surplus + cash_earned), nopat * scenario["parent_dividend_cap_share_of_nopat"])
        assert 0 <= payout <= payout_capacity + 1e-8, (i + 1, payout, payout_capacity)
        prior_surplus = surplus
        surplus += cash_earned - payout
        fixed_assets += capex - depreciation
        wc = next_wc
        assert isclose(surplus, prior_surplus + cash_earned - payout, abs_tol=1e-9)
        assert fixed_assets >= 0 and wc >= 0
        years.append({
            "year": i + 1, "sales": revenue, "ebit": ebit, "common_nopat": nopat,
            "capex": capex, "depreciation": depreciation, "operating_working_capital": wc,
            "operating_capital": wc + fixed_assets, "change_working_capital": wc_change,
            "common_cash_after_capex_wc_and_funding": cash_earned, "gross_distribution": payout,
            "parent_distribution_capacity": payout_capacity, "surplus_cash_before_access_haircut": surplus,
        })

    # 盈利和增长资本同时进入持续期。现金留存只在终值兑现一次，缺口全额扣除。
    terminal_nopat = years[-1]["common_nopat"] * (1 + growth)
    terminal_reinvestment = terminal_nopat * growth / incremental_return
    operating_value = (terminal_nopat - terminal_reinvestment) / (rate - growth)
    terminal_cash = surplus * scenario["cash_accessibility"] if surplus >= 0 else surplus
    terminal_equity = (operating_value + terminal_cash) / shares
    secondary_terminal = (years[-1]["common_nopat"] * scenario["cross_check_multiple"] + terminal_cash) / shares
    value = discount_cash(dividends, terminal_equity, rate)
    secondary_value = discount_cash(dividends, secondary_terminal, rate)
    capital_increment = years[-1]["operating_capital"] - years[0]["operating_capital"]
    incremental_roic = None
    if capital_increment > 0:
        incremental_roic = (years[-1]["common_nopat"] - years[0]["common_nopat"]) / capital_increment
    return {
        "discount_rate": rate, "distributions_per_share": dividends,
        "value_per_share": value, "cross_check_per_share": secondary_value,
        "year_5_equity_per_share": terminal_equity,
        "terminal_share_of_pv": terminal_equity / (1 + rate)**5 / value,
        "terminal_reinvestment": terminal_reinvestment,
        "terminal_cash_credit": terminal_cash,
        "incremental_common_return_y1_to_y5": incremental_roic,
        "years": years,
    }


def verify_hand_example():
    assert isclose(discount_cash([1, 0, 0, 0, 1], 9, 0.10), 1 / 1.1 + 10 / 1.1**5)
    opening = {
        "fully_diluted_shares": 1, "opening_available_cash_before_reserves": 0,
        "opening_operating_fixed_assets": 1, "opening_operating_working_capital": 0,
    }
    shared = {"base_distributions_per_share": [1] * 5, "minority_deduction_rate": 0}
    scenario = {
        "legacy_sales": [10] * 5, "recurring_project_sales": [0] * 5, "validated_expansion_sales": [0] * 5,
        "ebit_margin_before_rd": [0.1] * 5, "rd_ratio": 0, "tax_rate": 0,
        "d_and_a": [1] * 5, "capex": [1] * 5, "working_capital": [0] * 5,
        "discount_rate": 0.10, "stable_growth": 0, "stable_incremental_return": 0.10,
        "cross_check_multiple": 10, "required_liquidity": 0, "remaining_repurchase_reserve": 0,
        "additional_claims": 0, "shortfall_rate": 0.05, "cash_accessibility": 1,
        "parent_dividend_cap_share_of_nopat": 1,
    }
    outcome = evaluate(opening, shared, scenario)
    assert isclose(outcome["year_5_equity_per_share"], 10)
    assert isclose(outcome["value_per_share"], 10)
    assert isclose(outcome["years"][-1]["surplus_cash_before_access_haircut"], 0)


def build_result(inputs):
    facts = inputs["facts"]
    shared = inputs["shared"]
    verify_hand_example()
    opening = opening_balance(facts, shared)
    plan_minimum = facts["second_program_cap_low"] - facts["second_program_repurchase_to_november"]
    plan_maximum = facts["second_program_cap_high"] - facts["second_program_repurchase_to_november"]
    for case in inputs["scenarios"].values():
        assert plan_minimum <= case["remaining_repurchase_reserve"] <= plan_maximum
    assert sum(shared["base_distributions_per_share"]) * opening["fully_diluted_shares"] < facts[
        "h1_parent_undistributed_profit"
    ]
    modeled = {key: evaluate(opening, shared, case) for key, case in inputs["scenarios"].items()}
    assert [case["value_per_share"] for case in modeled.values()] == sorted(
        case["value_per_share"] for case in modeled.values()
    )
    assert modeled["structural_bear"]["value_per_share"] >= 0

    base = [modeled[key] for key in BASE_KEYS]
    value_range = dict(zip(("low", "high"), (round(case["value_per_share"], 2) for case in base)))
    terminal_range = dict(zip(("low", "high"), (round(case["year_5_equity_per_share"], 2) for case in base)))
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": shared["base_distributions_per_share"],
        "base_case_terminal_equity_value_range_per_share": {"year_5": terminal_range},
    }
    for side, case in zip(("low", "high"), base):
        rebuilt = discount_cash(shared["base_distributions_per_share"], terminal_range[side], case["discount_rate"])
        assert abs(rebuilt - value_range[side]) <= 0.01
    scenario_fields = {
        "currency": "CNY", **{key: round(case["value_per_share"], 2) for key, case in modeled.items()},
        "horizon_note": "五年现金分配与第五年权益折现。永久竞争降级与延后验收在销量、利润率、投资、周转及融资约束上分别处理。",
    }
    base_inputs = inputs["scenarios"]["base_low"]
    sensitivity_inputs = [deepcopy(base_inputs) for _ in range(3)]
    sensitivity_inputs[0]["ebit_margin_before_rd"][-1] -= 0.01
    sensitivity_inputs[1]["discount_rate"] += 0.01
    sensitivity_inputs[2]["working_capital"] = [
        value + (0 if i <= 1 else 3) for i, value in enumerate(base_inputs["working_capital"])
    ]
    sensitivities = {
        name: round(evaluate(opening, shared, scenario)["value_per_share"], 2)
        for name, scenario in zip(("y5_ebit_margin_minus_1pp", "discount_rate_plus_1pp", "persistent_wc_plus_3_cny_100m_from_y3"), sensitivity_inputs)
    }
    return {
        "symbol": inputs["symbol"], "report_period": inputs["report_period"],
        "value_range": {**value_range, "currency": "CNY"}, "return_model": return_model,
        "scenarios": scenario_fields, "return_model_note": RETURN_MODEL_NOTE,
        "opening_equity_bridge": opening, "scenario_reconciliation": modeled,
        "base_low_sensitivities_per_share": sensitivities,
    }


if __name__ == "__main__":
    source = STEM.with_name(STEM.name + "-input.json")
    destination = STEM.with_name(STEM.name + "-output.json")
    result = build_result(json.loads(source.read_text(encoding="utf-8")))
    destination.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
