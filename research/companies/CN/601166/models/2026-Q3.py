#!/usr/bin/env python3
"""兴业银行普通股经济价值。标准库复算，金额单位为人民币百万元，股数为百万股。"""

import argparse
import json
import math
from pathlib import Path
from statistics import mean, median


HERE = Path(__file__).resolve().parent


def close(first, second):
    return math.isclose(first, second, rel_tol=1e-10, abs_tol=1e-6)


def present_value(cash_flows, end_value, rate):
    return math.fsum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1)) + (
        end_value / (1 + rate) ** len(cash_flows)
    )


def remaining_equity(dividend, rate, growth):
    assert rate > growth
    return dividend / (rate - growth)


def justified_book_multiple(roe, rate, growth):
    assert rate > growth and roe >= growth
    return (roe - growth) / (rate - growth)


def opening_balance(data):
    actual, opening = data["actual"], data["opening_estimate"]
    option = actual["q3_convertible_equity_component"]
    at1 = actual["q3_parent_at1"]
    group_equity = actual["q3_group_total_equity"] - actual["q3_minorities"] - at1
    parent_equity = actual["q3_parent_total_equity"] - at1
    group_move = opening["group_common_earnings_since_q3"] + opening["net_oci_since_q3_each"]
    parent_move = opening["parent_common_earnings_since_q3"] + opening["net_oci_since_q3_each"]
    retired_tier2 = actual["q3_tier2_october_november_redemption"]
    issued_senior = actual["dec_senior_issuance"]
    opening_cash_buffer = actual["q3_hqla"] - retired_tier2 + issued_senior
    return {
        "book_g": group_equity - option + group_move,
        "book_p": parent_equity - option + parent_move,
        "cet_g": actual["q3_group_cet1_net"] + group_move,
        "cet_p": actual["q3_parent_cet1_net"] + parent_move,
        "rwa_g": actual["q3_group_rwa"] * (1 + opening["rwa_change_since_q3"]),
        "rwa_p": actual["q3_parent_rwa_estimate_from_minimum"] * (1 + opening["rwa_change_since_q3"]),
        "at1_g": actual["q3_group_at1"],
        "at1_p": at1,
        "tier2_g": actual["q3_group_tier2"] - retired_tier2,
        "tier2_p": actual["q3_parent_tier2"] - retired_tier2,
        "legal_reserve": actual["q3_parent_statutory_reserve"],
        "general_reserve": actual["q3_parent_general_reserve"],
        "parent_retained": actual["q3_parent_retained"] + opening["parent_common_earnings_since_q3"],
        "prior_parent_profit": opening["calendar_2026_parent_ordinary_net_budget"],
        "shares": actual["q3_reported_shares_m"],
        "loans": actual["q3_assets_gross_loans"] * (1 + opening["gross_loans_change_since_q3"]),
        "yield_assets": opening["eligible_yield_assets_at_cutoff"],
        "fees": opening["normalized_fee_run_rate"],
        "other_noninterest": opening["normalized_other_noninterest_run_rate"],
        "liquid_assets": opening_cash_buffer,
        "outflow_30d": actual["q3_30d_net_outflows"],
        "funded_senior": 0.0,
        "funded_tier2": 0.0,
    }


def year_terms(path, index, ending, run_settings):
    operating = (
        "nim", "yield_asset_growth", "loan_growth", "rwa_growth", "fee_growth",
        "other_growth", "loan_credit_cost", "nonloan_ecl_multiplier", "expense_ratio",
        "payout_target", "oci",
    )
    if index < 5:
        return {key: path[key][index] for key in operating}
    phase = min(1, (index - 4) / 5)
    growth = run_settings["terminal_growth"]
    return {
        "nim": path["nim"][-1] * (1 - phase) + ending["nim"] * phase,
        "yield_asset_growth": path["yield_asset_growth"][-1] * (1 - phase) + growth * phase,
        "loan_growth": path["loan_growth"][-1] * (1 - phase) + growth * phase,
        "rwa_growth": ending["transition_rwa_growth"] * (1 - phase) + growth * phase,
        "fee_growth": ending["fee_growth"] * (1 - phase) + growth * phase,
        "other_growth": path["other_growth"][-1] * (1 - phase) + growth * phase,
        "loan_credit_cost": path["loan_credit_cost"][-1] * (1 - phase) + ending["loan_credit_cost"] * phase,
        "nonloan_ecl_multiplier": path["nonloan_ecl_multiplier"][-1],
        "expense_ratio": path["expense_ratio"][-1] * (1 - phase) + ending["expense_ratio"] * phase,
        "payout_target": path["payout_target"][-1] * (1 - phase) + 0.62 * phase,
        "oci": 0,
    }


def debt_in_year(data, path, year, prior, terms):
    actual, common = data["actual"], data["common"]
    face = actual["q3_convertible_face"]
    coupon = face * actual["convertible_y5_coupon"] if year == 1 else 0
    converted_fraction = path["convertible_conversion_fraction"] if year == 2 else 0
    due = face * actual["convertible_maturity_payment_factor_including_coupon"] if year == 2 else 0
    end_rd_cash = due * (1 - converted_fraction)
    liability_near_maturity = actual["h1_convertible_liability_carrying"] + common["estimated_convertible_liability_accretion_h1_to_maturity"]
    conversion_value = liability_near_maturity * converted_fraction
    added_shares = face * converted_fraction / actual["convertible_strike"]
    senior = min(path["senior_roll_cap"], end_rd_cash)
    funded_senior = prior["funded_senior"] + senior
    call_schedule = common["tier2_face_calls_for_roll_y1_y5"]
    tier2_call = call_schedule[year - 1] if year <= len(call_schedule) else 0
    tier2_roll = tier2_call * path["tier2_roll_fraction"]
    # 过渡年第6年起，新增合格二级工具用于维持资本密度，价格进入资金成本。
    tier2_growth = prior["tier2_p"] * terms["rwa_growth"] if year > 5 else 0
    tier2_net = tier2_roll + tier2_growth - tier2_call
    funded_tier2 = prior["funded_tier2"] + tier2_roll + tier2_growth
    at1_values = [size * (rate if year < reset_year else path["at1_reset_rate"])
                  for (size, rate), reset_year in zip(actual["at1_tranches"], [3, 4, 4, 5])]
    at1_growth = prior["at1_p"] * terms["rwa_growth"] if year > 5 else 0
    at1_legacy = sum(size for size, _ in actual["at1_tranches"])
    at1_cash = sum(at1_values) + (prior["at1_p"] - at1_legacy + 0.5 * at1_growth) * path["at1_reset_rate"]
    # NIM 已含一般付息成本，仅补入工具对常规负债的利差及仍未摊销的转债支付差额。
    funding_cost = (prior["funded_senior"] + senior / 2) * (
        path["senior_rate"] - common["marginal_debt_rate_embedded_in_nim"]
    )
    funding_cost += (prior["funded_tier2"] + (tier2_roll + tier2_growth) / 2) * (
        path["tier2_rate"] - common["marginal_debt_rate_embedded_in_nim"]
    )
    if year == 2:
        funding_cost += max(0, due - liability_near_maturity) * (1 - converted_fraction)
    coupon_saved = (due - liability_near_maturity) * converted_fraction if year == 2 else 0
    assert close(due, end_rd_cash + conversion_value + coupon_saved)
    assert 0 <= senior <= end_rd_cash
    assert close(added_shares, face * converted_fraction / actual["convertible_strike"])
    return {
        "early_coupon_cash": coupon, "redemption_cash": end_rd_cash,
        "conversion_to_equity": conversion_value, "conversion_avoided_cash": conversion_value + coupon_saved,
        "added_shares": added_shares,
        "fresh_senior": senior, "funded_senior": funded_senior,
        "tier2_called": tier2_call, "tier2_rolled": tier2_roll,
        "tier2_net": tier2_net, "funded_tier2": funded_tier2,
        "interest_cost_gap": funding_cost,
        "at1_growth": at1_growth, "at1_cash": at1_cash,
    }


def capital_cash_headroom(common, prior, rwa, at1, tier2, group):
    targets = common[f"payout_capital_floors_{'group' if group else 'parent'}"]
    headrooms = [prior + inset - target * rwa
                 for inset, target in zip([0, at1, at1 + tier2], targets)]
    return min(headrooms)


def model_year(data, prior, terms, path, year, steady_growth=None):
    common, opening = data["common"], data["opening_estimate"]
    debt = debt_in_year(data, path, year, prior, terms)
    loans = prior["loans"] * (1 + terms["loan_growth"])
    yield_assets = prior["yield_assets"] * (1 + terms["yield_asset_growth"])
    rwa_g = prior["rwa_g"] * (1 + terms["rwa_growth"])
    rwa_p = prior["rwa_p"] * (1 + terms["rwa_growth"])
    fees = prior["fees"] * (1 + terms["fee_growth"])
    other = prior["other_noninterest"] * (1 + terms["other_growth"])
    nii = mean([prior["yield_assets"], yield_assets]) * terms["nim"]
    revenues = nii + fees + other
    admin = revenues * terms["expense_ratio"]
    loan_ecl = mean([prior["loans"], loans]) * terms["loan_credit_cost"]
    nonloan_ecl = opening["nonloan_ecl_run_rate"] * terms["nonloan_ecl_multiplier"] * loans / data["actual"]["q3_assets_gross_loans"]
    pbt = revenues - admin - loan_ecl - nonloan_ecl - revenues * common["other_operating_expense_ratio"] - debt["interest_cost_gap"]
    net = pbt * (1 - common["effective_tax_rate"]) - opening["minority_profit_run_rate"] * loans / data["actual"]["q3_assets_gross_loans"]
    # 普通股法只扣母行永续的全年实际利息预算，子公司少数股及AT1的影响留在少数损益。
    common_net = net - debt["at1_cash"]
    parent_upstream = max(net, 0) * common["parent_upstream_share_of_group_profit"]
    parent_net = net * common["parent_self_earned_share"] + parent_upstream - debt["at1_cash"]
    at1_g = prior["at1_g"] + debt["at1_growth"]
    at1_p = prior["at1_p"] + debt["at1_growth"]
    tier2_g = prior["tier2_g"] + debt["tier2_net"]
    tier2_p = prior["tier2_p"] + debt["tier2_net"]
    oci = terms["oci"]
    conversion = debt["conversion_to_equity"]
    # 近端把本期 OCI 变化计入普通股和监管资本，维持资本并表扣减差额口径。
    cet_pre_g = prior["cet_g"] + common_net + oci + conversion
    cet_pre_p = prior["cet_p"] + parent_net + oci + conversion
    group_room = capital_cash_headroom(common, cet_pre_g, rwa_g, at1_g, tier2_g, True)
    parent_room = capital_cash_headroom(common, cet_pre_p, rwa_p, at1_p, tier2_p, False)
    shares = prior["shares"] + debt["added_shares"]
    reserve_add = prior["general_reserve"] * max(0, terms["rwa_growth"])
    legal_add = min(max(0, shares * 0.5 - prior["legal_reserve"]), max(0, parent_net) * 0.10)
    retained_pre = prior["parent_retained"] + parent_net - reserve_add - legal_add
    legal_room = min(retained_pre, max(0, prior["prior_parent_profit"] - reserve_add - legal_add))
    outflow = prior["outflow_30d"] * (1 + terms["yield_asset_growth"])
    minimum_liquid = opening["cash_operating_buffer"] * outflow
    # 正常资产负债配置支持最低流动资产随规模变化。另列重大到期、融资与留存后的流动余量。
    cash_phase = max(0, min(1, (year - 5) / 5))
    cash_conversion = (common["near_term_cash_replenishment_share"] * (1 - cash_phase)
                       + common["steady_cash_replenishment_share"] * cash_phase)
    core_cash_build = max(0, common_net) * cash_conversion
    liquidity_pre = prior["liquid_assets"] * (1 + terms["yield_asset_growth"]) + core_cash_build
    liquidity_pre += debt["fresh_senior"] + debt["tier2_net"] - debt["redemption_cash"] - debt["early_coupon_cash"]
    liquidity_room = (liquidity_pre - minimum_liquid) * common["parent_accessible_share_of_group_liquidity"]
    policy = max(0, common_net * terms["payout_target"])
    if steady_growth is not None:
        retention = steady_growth * prior["book_g"]
        policy = max(0, common_net - retention)
        assert policy <= core_cash_build
    dividend = max(0, min(policy, group_room, parent_room, legal_room, liquidity_room))
    state = {
        "book_g": prior["book_g"] + common_net + oci + conversion - dividend,
        "book_p": prior["book_p"] + parent_net + oci + conversion - dividend,
        "cet_g": cet_pre_g - dividend, "cet_p": cet_pre_p - dividend,
        "rwa_g": rwa_g, "rwa_p": rwa_p, "at1_g": at1_g, "at1_p": at1_p,
        "tier2_g": tier2_g, "tier2_p": tier2_p, "shares": shares,
        "general_reserve": prior["general_reserve"] + reserve_add,
        "legal_reserve": prior["legal_reserve"] + legal_add,
        "parent_retained": retained_pre - dividend, "prior_parent_profit": parent_net,
        "loans": loans, "yield_assets": yield_assets, "fees": fees, "other_noninterest": other,
        "liquid_assets": liquidity_pre - dividend, "outflow_30d": outflow,
        "funded_senior": debt["funded_senior"],
        "funded_tier2": debt["funded_tier2"],
    }
    reg_targets = common["regulatory_floors_cet1_tier1_total"]
    for label in ("g", "p"):
        rwa = state[f"rwa_{label}"]
        cet = state[f"cet_{label}"]
        at1 = state[f"at1_{label}"]
        tier2 = state[f"tier2_{label}"]
        assert all(c / rwa >= ratio for c, ratio in zip([cet, cet + at1, cet + at1 + tier2], reg_targets))
    assert close(state["book_g"] - prior["book_g"], common_net + oci + conversion - dividend)
    assert close(state["cet_g"] - state["book_g"], prior["cet_g"] - prior["book_g"])
    assert close(state["cet_p"] - state["book_p"], prior["cet_p"] - prior["book_p"])
    assert close(state["parent_retained"] + reserve_add + legal_add + dividend, prior["parent_retained"] + parent_net)
    assert close(state["liquid_assets"] + dividend + debt["redemption_cash"] + debt["early_coupon_cash"],
                 prior["liquid_assets"] * (1 + terms["yield_asset_growth"]) + core_cash_build + debt["fresh_senior"] + debt["tier2_net"])
    assert state["liquid_assets"] >= outflow
    return state, {
        "year": year, "nii": nii, "fees": fees, "other_noninterest": other,
        "loan_ecl": loan_ecl, "total_ecl": loan_ecl + nonloan_ecl, "admin": admin,
        "attributable_net": net, "common_net": common_net, "parent_common_net": parent_net,
        "parent_upstream": parent_upstream, "net_oci": oci,
        "aggregate_dividend": dividend, "dps": dividend / shares,
        "dividend_shares": shares,
        "policy_cap": policy, "group_capital_cap": group_room, "parent_capital_cap": parent_room,
        "legal_cap": legal_room, "cash_cap": liquidity_room, "debt": debt,
        "net_cet1_ratios": [state["cet_g"] / rwa_g, state["cet_p"] / rwa_p],
        "book_value_per_share": state["book_g"] / shares,
    }


def model_path(data, label, changes=None, ending_changes=None):
    settings = data[label] | (ending_changes or {})
    if label.startswith("base_"):
        path = data["base"] | (changes or {})
        ending = settings
    elif label == "cyclical_bear":
        path = settings | {"nim": [base + delta for base, delta in zip(data["base"]["nim"], settings["nim_delta"])]}
        ending = data[settings["terminal_source"]]
    else:
        path = settings | (changes or {})
        ending = settings["terminal"]
    rate = settings["discount_rate"]
    growth = settings["terminal_growth"]
    states = [opening_balance(data)]
    rows = []
    for index in range(11):
        terms = year_terms(path, index, ending, settings)
        steady_growth = growth if index == 10 else None
        end, row = model_year(data, states[-1], terms, path, index + 1, steady_growth)
        states.append(end)
        rows.append(row)
    next_year = rows[-1]
    year_10 = states[10]
    book = year_10["book_g"]
    earnings = next_year["common_net"]
    roe = earnings / book
    payout = next_year["aggregate_dividend"] / earnings
    assert close(roe * (1 - payout), growth), (label, roe, payout, growth, next_year)
    assert roe > growth
    assert growth * book >= growth * year_10["rwa_g"] * data["common"]["payout_capital_floors_group"][0]
    terminal = remaining_equity(next_year["dps"], rate, growth)
    dps = [row["dps"] for row in rows[:10]]
    fifth_year = present_value(dps[5:], terminal, rate)
    current = present_value(dps[:5], fifth_year, rate)
    assert close(current, present_value(dps, terminal, rate))
    terminal_pb = justified_book_multiple(roe, rate, growth)
    assert close(terminal, terminal_pb * book / year_10["shares"])
    return {
        "rate": rate, "growth": growth, "current": current, "dps": dps, "year5_value": fifth_year,
        "year5_equity": states[5], "year10_equity": year_10, "ordinary_roe": roe,
        "steady_payout_ratio": payout, "year10_terminal_value": terminal,
        "pv_terminal_share": terminal / (1 + rate) ** 10 / current, "rows": rows,
    }


def self_test():
    # 100 元每股账面、8 元盈利、永久增长 2%，6 元可付，自 10% 折现得 75 元。
    value = remaining_equity(6, 0.10, 0.02)
    assert close(value, 75)
    assert close(justified_book_multiple(0.08, 0.10, 0.02) * 100, value)
    assert close(present_value([6], value * 1.02, 0.10), value)
    assert close(capital_cash_headroom(
        {"payout_capital_floors_group": [0.09, 0.10, 0.12]}, 100, 1000, 8, 27, True
    ), 8)


def build_output(data, include_trace=False):
    self_test()
    labels = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    paths = {label: model_path(data, label) for label in labels}
    low, high = paths["base_low"], paths["base_high"]
    assert low["dps"][:5] == high["dps"][:5]
    assert low["year5_equity"] == high["year5_equity"]
    values = [round(paths[label]["current"], 2) for label in labels]
    assert values == sorted(values) and values[0] >= 0
    scenario_values = dict(zip(labels, values))
    initial_equity = opening_balance(data)
    actual = data["actual"]
    turnover = data["public_market_observations"]["turnover_cny_100m"]
    turnover_dates, amounts = zip(*turnover)
    assert len(amounts) == 20 and len(set(turnover_dates)) == 20
    previous_q4 = actual["fy25_attributable_net"] - actual["q3_ytd_2025_attributable_net"]
    broker_q4 = data["public_market_observations"]["guolian_2026_attributable_net"] - actual["q3_ytd_attributable_net"]
    comparison = {}
    for label, normalized_roe in (("base_low", 0.073), ("base_high", 0.082)):
        path = paths[label]
        book = path["year5_equity"]["book_g"] / path["year5_equity"]["shares"]
        terminal_from_pb = book * justified_book_multiple(normalized_roe, path["rate"], path["growth"])
        comparison[label] = {
            "normalized_roe": normalized_roe,
            "year_5_pb": terminal_from_pb / book,
            "value_per_share": present_value(path["dps"][:5], terminal_from_pb, path["rate"]),
        }
    result = {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": scenario_values["base_low"], "high": scenario_values["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": [round(cash, 9) for cash in low["dps"][:5]],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": round(low["year5_value"], 9), "high": round(high["year5_value"], 9)}
            },
        },
        "return_model_note": "按资料截止日滚动的五个12个月普通股现金分配在每个窗口末折现，按人民币每股税前计，两个基准端点共用五笔分配和第五年末资本及资产负债状态。第六年后以各自净息差、信用成本和资本增量推算第五年末价值，折现率为10.1%及9.2%。基准以211.63亿股计，未转股余额按2027年到期现金兑付并按模型限额续作普通债务。较乐观情景按65%余额转股，同时更新资金、资本及转股后的股数。已派2025年度现金不再计入预测。",
        "scenarios": scenario_values | {
            "currency": "CNY",
            "horizon_note": "信息截止日人民币普通股每股经济价值。结构情景的存款与信用逆风延续至稳态，周期情景前3年承受损失及占用，随后恢复至基准偏低经营参数。基准两端共享前五年付款与同一第五年末权益，后续经营与折现率取端点。较乐观情景同步提高盈利、风险加权资产增量并计入转股稀释。",
        },
        "opening_equity": initial_equity,
        "auxiliary_pb": comparison,
        "market_observations": {
            "turnover_cny_100m": {
                "first_date": min(turnover_dates), "last_date": max(turnover_dates), "sessions": len(amounts),
                "mean": mean(amounts), "median": median(amounts), "low": min(amounts), "high": max(amounts),
            },
            "dec_4_10y_cgb_yield": actual["risk_free"],
            "2026_full_year_attributable_net_preview":
                actual["q3_ytd_attributable_net"] + data["opening_estimate"]["calendar_2026_q4_attributable_net_budget"],
            "broker_2026_q4_attributable_net_required": broker_q4,
            "broker_2026_q4_profit_growth_required": broker_q4 / previous_q4 - 1,
        },
        "convertible_diagnostics": {
            "maximum_additional_shares_m_at_current_strike": actual["q3_convertible_face"] / actual["convertible_strike"],
            "fully_converted_shares_m_at_current_strike": actual["q3_reported_shares_m"] + actual["q3_convertible_face"] / actual["convertible_strike"],
            "cash_redemption_if_no_conversion": actual["q3_convertible_face"] * actual["convertible_maturity_payment_factor_including_coupon"],
            "y1_coupon": actual["q3_convertible_face"] * actual["convertible_y5_coupon"],
        },
        "scenario_details": {},
    }
    for label, path in paths.items():
        result["scenario_details"][label] = {key: path[key] for key in (
            "rate", "growth", "current", "dps", "year5_value", "ordinary_roe", "steady_payout_ratio", "pv_terminal_share"
        )} | {"year5_book": path["year5_equity"]["book_g"], "year5_shares_m": path["year5_equity"]["shares"]}
    result["base_years"] = [{key: row[key] for key in (
        "year", "nii", "fees", "other_noninterest", "total_ecl", "attributable_net",
        "common_net", "parent_common_net", "aggregate_dividend", "dps",
        "group_capital_cap", "parent_capital_cap", "legal_cap", "cash_cap",
        "net_cet1_ratios", "book_value_per_share",
    )} for row in low["rows"][:5]]
    result["base_year5_equity"] = low["year5_equity"]
    credit_cost = data["base"]["loan_credit_cost"]
    three_year_extra_ecl = [cost + (0.0025 if year < 3 else 0) for year, cost in enumerate(credit_cost)]
    lower_nim = [nim - 0.001 for nim in data["base"]["nim"]]
    result["sensitivity_at_base_low"] = {
        "rate_up_100bp": model_path(data, "base_low", ending_changes={"discount_rate": low["rate"] + 0.01})["current"],
        "three_year_credit_cost_up_25bp": model_path(data, "base_low", {"loan_credit_cost": three_year_extra_ecl})["current"],
        "permanent_nim_down_10bp": model_path(data, "base_low", {"nim": lower_nim}, {"nim": data["base_low"]["nim"] - 0.001})["current"],
        "full_conversion": model_path(data, "base_low", {"convertible_conversion_fraction": 1.0})["current"],
        "senior_roll_capacity_halved": model_path(data, "base_low", {"senior_roll_cap": data["base"]["senior_roll_cap"] / 2})["current"],
    }
    if include_trace:
        result["paths"] = paths
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--trace", action="store_true", help="输出逐年路径")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    rendered = json.dumps(build_output(data, args.trace), ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        print(rendered, end="")
    else:
        args.output.write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    main()
