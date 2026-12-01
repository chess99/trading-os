"""在本目录运行 python 2026-Q3.py，使用同目录输入生成简明结果。"""
import json
from math import isclose
from pathlib import Path


DIRECTORY = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def present_value(distributions, exit_value, discount):
    return sum(cash / (1 + discount) ** t for t, cash in enumerate(distributions, 1)) + exit_value / (1 + discount) ** len(distributions)


def project(facts, mech, case):
    debt = facts["debt_at_fy25"]
    legal_pool = facts["parent_retained_fy25"]
    preceding_cash_dividend = facts["cash_dps_2025"] * facts["shares"]
    preceding_declaration = facts["prior_final_dividend"]
    lock_budget = facts["lock_feasibility_budget"] * case["lock_cost_multiplier"] - facts["lock_invested_fy25"]
    assert isclose(sum(mech["lock_payment_fractions"]), 1)
    legacy = [facts["legacy_engineering_payable_fy25"] * fraction for fraction in mech["legacy_settlement_fractions"]]
    assert isclose(sum(legacy), facts["legacy_engineering_payable_fy25"])
    productive_spend = [spend - old for spend, old in zip(case["growth_capex"], legacy, strict=True)]
    assert min(productive_spend) >= 0
    rows = []
    for idx, generation in enumerate(case["generation"]):
        hydro_revenue = facts["hydro_revenue_2025"] * generation / facts["hydro_generation_2025"] * case["tariff"][idx] / facts["tariff_2025"]
        interest = case["interest_y1"] if idx == 0 else debt * case["financing_rate"][idx]
        new_project_profit = sum(productive_spend[:max(0, idx - 2)]) * mech["ordinary_project_share"] * case["incremental_project_return"]
        delta_ebt = (hydro_revenue - facts["hydro_revenue_2025"]) * mech["hydro_incremental_pretax_margin"] + facts["interest_2025"] - interest
        common_profit = (facts["recurring_common_profit_2025"] + delta_ebt * (1 - mech["marginal_tax"])
                         + new_project_profit - case["other_annual_cost_at_maturity"] * min(idx / 4, 1)
                         - (case["tax_charge_from_2031"] if idx >= 5 else 0))
        lock = lock_budget * mech["lock_payment_fractions"][idx]
        capex = case["maintenance"] + case["growth_capex"][idx] + lock
        # 从扣息、扣少数后的普通股盈利出发。联营未派利润、周转占用与非普通股折旧合并留一个预算。
        group_cash = common_profit + mech["dep_amort"] - capex - mech["equity_income_cash_gap_and_wc"]
        parent_receipts = case["parent_receipts_y1"] if idx == 0 else common_profit * case["parent_receipts_share_later"]
        parent_cash = (mech["parent_own_cfo"] * hydro_revenue / facts["hydro_revenue_2025"]
                       + parent_receipts - mech["parent_local_capex_ex_lock"] - lock
                       - interest * mech["parent_share_of_interest"] - mech["parent_liquidity_reserve"])
        legal_pool += common_profit * case["parent_profit_conversion"] - preceding_declaration
        payout = mech["base_payout_schedule"][idx]
        if idx >= 5:
            payout += case["payout_change_after_2030"]
        intended_dividend = common_profit * payout
        dividend = max(0, min(intended_dividend, group_cash, parent_cash, legal_pool))
        # 按所属利润年度计算股息，下一年支付。2026年实际支付2025年两期股息。
        debt_next = debt - (group_cash - preceding_cash_dividend)
        assert isclose(debt_next + group_cash, debt + preceding_cash_dividend)
        assert debt_next > 0 and legal_pool >= dividend and group_cash >= dividend and parent_cash >= dividend
        rows.append({"profit": common_profit, "dividend": dividend, "dps": dividend / facts["shares"],
                     "interest": interest, "capex": capex, "lock": lock, "group_cash": group_cash,
                     "parent_cash": parent_cash, "parent_receipts": parent_receipts, "legal_pool": legal_pool,
                     "net_debt_repaid": debt - debt_next, "ending_debt": debt_next,
                     "incremental_project_profit": new_project_profit})
        preceding_cash_dividend = dividend
        preceding_declaration = dividend
        debt = debt_next
    assert isclose(sum(row["lock"] for row in rows) + facts["lock_invested_fy25"], facts["lock_feasibility_budget"] * case["lock_cost_multiplier"])
    return rows


def valuation(rows, shares, equity_rate, growth, reinvestment_return):
    assert 0 <= growth < equity_rate and growth < reinvestment_return
    steady_payout = 1 - growth / reinvestment_return
    last = rows[-1]
    steady_cash = min(last["profit"] * steady_payout, last["parent_cash"], last["group_cash"])
    terminal10 = steady_cash * (1 + growth) / shares / (equity_rate - growth)
    dividends = [row["dps"] for row in rows]
    terminal5 = present_value(dividends[5:], terminal10, equity_rate)
    value = present_value(dividends[:5], terminal5, equity_rate)
    assert isclose(value, present_value(dividends, terminal10, equity_rate))
    return {"value": value, "terminal5": terminal5, "terminal5_pv_weight": terminal5 / (1 + equity_rate) ** 5 / value,
            "terminal10_pv_weight": terminal10 / (1 + equity_rate) ** 10 / value}


def cash_capitalization(facts, case):
    cash = (facts["operating_cash_2025"] + case["normalized_cfo_adjustment"] + facts["investment_cash_received_2025"]
            - case["interest"] - case["annual_total_capex"] - case["minority_payout"] - case["debt_repayment"])
    return {"cash": round(cash, 2), "per_share": round(cash / facts["shares"] / case["net_yield"], 2)}


def build(inputs):
    # 同一估值函数手算特例：每股年付1元、无增长、权益成本10%，第5年末和今天均为10元。
    flat = [{"profit": 1, "dps": 1, "parent_cash": 1, "group_cash": 1}] * 10
    fixture = valuation(flat, 1, 0.1, 0, 0.1)
    assert isclose(fixture["value"], 10) and isclose(fixture["terminal5"], 10)
    facts = inputs["facts"]
    mech = inputs["mechanics"]
    histories = {key: project(facts, mech, case) for key, case in inputs["cases"].items()}
    prices = {}
    for key, (case, rate, growth) in inputs["pricing"].items():
        prices[key] = valuation(histories[case], facts["shares"], rate, growth, inputs["cases"][case]["terminal_roe"])
    values = {key: round(result["value"], 2) for key, result in prices.items()}
    assert list(values.values()) == sorted(values.values())
    base = histories["base"]
    dps = [round(row["dps"], 4) for row in base[:5]]
    end5 = {end: round(prices["base_" + end]["terminal5"], 2) for end in ("low", "high")}
    rates = {"base_low": 0.0, "base_high": 0.0}
    for key in rates:
        _, discount, growth = inputs["pricing"][key]
        rates[key] = round(prices[key]["terminal5_pv_weight"] * 100, 1)
        assert abs(present_value(dps, end5[key.split("_")[1]], discount) - values[key]) < 0.01
    base_case = inputs["cases"]["base"]
    def centered(assumed_case):
        projected = project(facts, mech, assumed_case)
        return valuation(projected, facts["shares"], 0.0625, 0.009, assumed_case["terminal_roe"])["value"]

    central = centered(base_case)
    stress = {}
    for label, key, shock in (("发电量长期少5%", "generation", 0.95), ("含税电价长期少10元每兆瓦时", "tariff", -10)):
        changed = dict(base_case)
        changed[key] = list(base_case[key])
        changed[key][1:] = [n * shock if key == "generation" else n + shock for n in changed[key][1:]]
        stress[label] = round(centered(changed) - central, 2)
    stress["2031年后西部优惠延续"] = round(centered(dict(base_case, tax_charge_from_2031=0)) - central, 2)
    stress["成熟维护每年多15亿元"] = round(centered(dict(base_case, maintenance=base_case["maintenance"] + 15)) - central, 2)
    # 第50年压测：只领到第50年股息，撤销其后分配，偿还持平的第10年末债务，不计残值。
    terminal = valuation(base, facts["shares"], 0.0625, 0.009, base_case["terminal_roe"])
    terminal10_pv = central * terminal["terminal10_pv_weight"]
    unpaid_dividends = terminal10_pv * ((1 + 0.009) / (1 + 0.0625)) ** 40
    final_principal = base[-1]["ending_debt"] / facts["shares"] / (1 + 0.0625) ** 50
    stress["50年后无经营残值并清偿剩余债务"] = round(-unpaid_dividends - final_principal, 2)
    valuations = {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"}
    horizon = "各端点均为截止日每股人民币现值。结构压力长期压低送电价格和分红上划并提高融资与工程成本；周期偏弱前三年承受枯水、再融资和工期压力后恢复；较乐观路径提高利用小时、投资回报和子公司分配。"
    valuation_note = "以普通股实际现金分配折现为主。前五年按已批准的分红规划并核对母公司资金能力，第六至十年继续扣除工程款和偿债需求，核心上下限的权益成本为6.6%与5.9%。正常化经营现金收益资本化作交叉检验。"
    return_note = "2026—2030年利润对应的2027—2031年税前现金分配按年度收取。统一使用244.68亿股，扣除少数股东、建设付款并检验母公司可分配利润与上划现金。第五年末价值来自之后五年分配与稳态现金，股东可交换债按存量股份换手处理。"
    return {"symbol": inputs["symbol"], "report_period": PERIOD, "value_range": valuations, "valuation_note": valuation_note,
            "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY", "model_as_of": inputs["as_of"],
                             "base_case_distributions_per_share": dps, "base_case_terminal_equity_value_range_per_share": {"year_5": end5}},
            "return_model_note": return_note, "scenarios": {"currency": "CNY", **values, "horizon_note": horizon},
            "normalized_cash_check": {k: cash_capitalization(facts, v) for k, v in inputs["cash_crosscheck"].items()},
            "year5_terminal_pv_percent": rates, "central_value": round(central, 2), "one_factor_delta": stress,
            "base_years_1_5": [{k: round(v, 2) for k, v in row.items()} for row in base[:5]],
            "sensitivity_and_terminal": {k: {m: round(n, 4) for m, n in v.items()} for k, v in prices.items()},
            "year5_paths": {key: {k: round(v, 2) for k, v in rows[4].items()} for key, rows in histories.items()}}


if __name__ == "__main__":
    data = json.loads((DIRECTORY / f"{PERIOD}-input.json").read_text())
    calculated = build(data)
    (DIRECTORY / f"{PERIOD}-output.json").write_text(json.dumps(calculated, ensure_ascii=False, indent=2) + "\n")
