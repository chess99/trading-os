"""海大集团普通股估值，python 2026-Q3.py 从同目录 JSON 复算。金额单位为人民币亿元。"""
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def present_value(payments, terminal, rate):
    """价值时点为首笔付款前一年，末年经营价值与当年股利分别计价。"""
    return sum(value / (1 + rate) ** year for year, value in enumerate(payments, 1)) + terminal / (1 + rate) ** len(payments)


def capital_bridge(facts):
    newly_issued = facts["nov_pre_cancel_shares"] - facts["q3_shares"]
    assert facts["nov_pre_cancel_shares"] - facts["nov_cancelled_shares"] == facts["nov_post_cancel_shares"]
    available_options = facts["second_tranche_options"] - facts["exercised_q3"]
    outstanding = available_options - newly_issued
    shares = (facts["nov_post_cancel_shares"] + outstanding) / 1e8
    subscribed = newly_issued * facts["exercise_price"] / 1e8
    expected = outstanding * facts["exercise_price"] / 1e8
    assert outstanding >= 0
    assert isclose(facts["q3_common_book"] + facts["q3_nci_book"], facts["q3_total_book"])
    assert isclose(facts["q3_parent_common_income"] + facts["q3_nci_income"], facts["q3_group_income"])
    return shares, subscribed, expected


def settle(free_cash, own_cash, target, retained, cash, subsidiary, fraction, levy):
    opening = cash + subsidiary
    available = subsidiary + free_cash - own_cash
    assert available >= 0
    transfer = available * fraction
    net_arrival = transfer * (1 - levy)
    cash += own_cash + net_arrival
    retained += own_cash + net_arrival
    payment = min(cash, retained, target)
    subsidiary = available - transfer
    cash -= payment
    retained -= payment
    assert min(cash, retained, subsidiary, payment) >= -1e-9
    assert isclose(opening + free_cash, cash + subsidiary + payment + transfer * levy, abs_tol=1e-8)
    return payment, retained, cash, subsidiary, net_arrival


def after_transition(income, parent_share, parent_cash, sub_cash, growth, roe, fraction, levy, rate):
    """稳态子公司回款的几何等待期。每年可回流比例 q，余款下一年重试。"""
    assert rate > growth >= 0 and roe > growth and 0 < fraction <= 1
    next_income = income * (1 + growth)
    next_free = next_income - (next_income - income) / roe
    next_parent = next_income * parent_share
    arrival_factor = fraction * (1 + rate) / (rate + fraction)
    current_backlog = sub_cash * fraction / (rate + fraction) * (1 - levy)
    new_cash = (next_parent + (next_free - next_parent) * (1 - levy) * arrival_factor) / (rate - growth)
    return new_cash + current_backlog + parent_cash / (1 + rate)


def forecast(data, path, rate):
    f = data["facts"]
    p = path
    shares, subscribed, expected = capital_bridge(f)
    cash = subscribed  # 仅将季后已缴期权对价作为新增可用资金。
    retained = f["parent_retained_june"] - f["interim_paid_100m"]
    subsidiary = 0.0
    previous = [data["start_volume_estimate"][key] for key in ("domestic", "overseas")]
    payments, incomes, capital, arrivals = [], [], [], []
    for i in range(5):
        volume = [p["domestic"][i], p["overseas"][i]]
        increments = [max(0, new - old) for new, old in zip(volume, previous)]
        feed_profit = sum(volume) * p["feed_yuan_per_ton"][i] / 10000
        income = (feed_profit + p["farm_net"][i] + p["other_net_after_eliminations"][i] - p["incremental_finance_cost"]) * (1 - p["minority"])
        growth_capital = sum(v * cost / 10000 for v, cost in zip(increments, p["capital_per_ton"]))
        net_capital = growth_capital + p["maintenance_over_depreciation"]
        free_cash = income - net_capital
        if i == 0:
            cash += expected
        own = p["parent_own_net"]
        paid, retained, cash, subsidiary, arrival = settle(
            free_cash, own, income * p["target_payout"], retained, cash, subsidiary, p["remit_fraction"], p["remit_cost"])
        payments.append(paid / shares)
        incomes.append(income)
        capital.append(net_capital)
        arrivals.append(arrival)
        previous = volume

    parent_share = p["parent_own_net"] / income
    fade_payments = []
    for i, growth in enumerate(p["fade_growth"], 1):
        next_income = income * (1 + growth)
        free_cash = next_income - (next_income - income) / p["incremental_roe"]
        # 逐步发出留存现金，第十年起按能力全额分配。
        release = i / len(p["fade_growth"])
        capacity = cash + free_cash + subsidiary
        target = next_income * p["target_payout"] * (1 - release) + release * capacity
        paid, retained, cash, subsidiary, _ = settle(
            free_cash, next_income * parent_share, target, retained, cash, subsidiary, p["remit_fraction"], p["remit_cost"])
        fade_payments.append(paid / shares)
        income = next_income

    # 年十未分现金必须有母公司法定利润支持，模型内均已付清。
    assert cash < 1e-8
    post = after_transition(income, parent_share, cash, subsidiary, p["perpetual_growth"], p["incremental_roe"], p["remit_fraction"], p["remit_cost"], rate)
    terminal = present_value(fade_payments, post / shares, rate)
    value = present_value(payments, terminal, rate)
    return {
        "value": value, "terminal_5": terminal, "cash_per_share": payments,
        "common_income": incomes, "net_investment": capital, "subsidiary_arrivals": arrivals,
        "incremental_common_return_y1_y5": (incomes[-1] - incomes[0]) / sum(capital[1:]),
        "terminal_5_pv_fraction": terminal / (1 + rate) ** 5 / value
    }


def build(data):
    paths = data["paths"]
    base = paths["base"]
    low, high = [forecast(data, base, r) for r in base["discount"]]
    anchors = {k: round(forecast(data, paths[k], paths[k]["discount"][0])["value"], 2)
               for k in ("structural_bear", "cyclical_bear", "bull")}
    scenarios = {"currency": "CNY", "structural_bear": anchors["structural_bear"], "cyclical_bear": anchors["cyclical_bear"],
                 "base_low": round(low["value"], 2), "base_high": round(high["value"], 2), "bull": anchors["bull"],
                 "horizon_note": "人民币每股，四条十年经营路径均折回资料日。外销吨数、单位贡献、养殖盈亏、资本占用、少数权益和可汇回现金共同变化。第五年末终值包含后五年过渡及成熟期现金。"}
    numbers = [scenarios[k] for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert numbers == sorted(numbers) and numbers[0] >= 0
    shares, subscribed, expected = capital_bridge(data["facts"])
    cross = data["book_crosscheck"]
    book = (data["facts"]["q3_common_book"] + subscribed + expected) / shares
    growth = cross["growth"]
    secondary = [round(book * (roe - growth) / (rate - growth), 2) for roe, rate in
                 zip([cross["sustainable_roe_low"], cross["sustainable_roe_high"]], base["discount"])]
    def shorten(items):
        return [round(x, 5) for x in items]

    stressed = dict(base, feed_yuan_per_ton=[v * 0.9 for v in base["feed_yuan_per_ton"]])
    less_mobile = dict(base, remit_fraction=0.35)
    scenarios_checked = {}
    for key, p in paths.items():
        calculation = forecast(data, p, p["discount"][0])
        scenarios_checked[key] = {"year_1_and_5_income": shorten([calculation["common_income"][0], calculation["common_income"][-1]]),
                                  "five_year_net_investment": round(sum(calculation["net_investment"]), 3),
                                  "year_1_and_5_dps": shorten([calculation["cash_per_share"][0], calculation["cash_per_share"][-1]])}
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": numbers[2], "high": numbers[3], "currency": "CNY"},
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY", "model_as_of": data["as_of"],
                         "base_case_distributions_per_share": shorten(low["cash_per_share"]),
                         "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": round(low["terminal_5"], 5), "high": round(high["terminal_5"], 5)}}},
        "scenarios": scenarios,
        "valuation_note": "主法将归属于普通股的饲料、养殖及其他盈利扣除增量固定与周转资本，经母公司支付约束折现。基准两端股权成本为10.5%和9.5%，净资产与正常ROE法作交叉检验。",
        "return_model_note": "五年股利受经营余钱、子公司上划及母公司法定可分配利润共同约束。第五年终值另计第六至十年的股利及其后成熟期价值。采用11月注销后股本并计入剩余期权，历史分红和回购不重复进入预测。",
        "capital_bridge": {"diluted_shares_100m": shares, "post_september_exercise_cash_100m": round(subscribed, 6), "prospective_exercise_cash_100m": round(expected, 6)},
        "base_financials": {"common_income_100m": shorten(low["common_income"]), "net_investment_100m": shorten(low["net_investment"]),
                            "remitted_after_cost_100m": shorten(low["subsidiary_arrivals"]),
                            "matched_incremental_common_return": round(low["incremental_common_return_y1_y5"], 5),
                            "terminal_5_pv_share": shorten([low["terminal_5_pv_fraction"], high["terminal_5_pv_fraction"]])},
        "book_roe_check": secondary, "scenario_financials": scenarios_checked,
        "sensitivity": {name: [round(forecast(data, case, r)["value"], 2) for r in base["discount"]]
                        for name, case in [("feed_profit_per_ton_minus_10pct", stressed), ("remit_fraction_35pct", less_mobile)]}
    }


if __name__ == "__main__":
    # 一股每年分1，永续折现10%，第五年底价值10，当前仍为10。
    assert isclose(present_value([1] * 5, 10, 0.10), 10)
    assert isclose(after_transition(1, 0, 0, 0, 0, 0.1, 1, 0, 0.1), 10)
    assert settle(10, 2, 10, 2, 0, 0, 0.5, 0) == (6, 2, 0, 4, 4)
    data = json.loads((HERE / f"{PERIOD}-input.json").read_text())
    result = build(data)
    (HERE / f"{PERIOD}-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
