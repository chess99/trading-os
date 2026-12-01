"""运行 python3 2026-Q3.py；--output PATH 可另存简明 JSON；仅依赖标准库。"""
import argparse
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def owner_value(dividends, terminal, rate):
    return sum(cash / (1 + rate) ** t for t, cash in enumerate(dividends, 1)) + terminal / (1 + rate) ** len(dividends)


def opening_bridge(facts, bridge):
    debt = sum(facts[key] for key in ("short_debt", "current_debt_and_leases", "long_debt", "long_leases"))
    locked = debt + bridge["operating_reserve"] + bridge["sep_to_cutoff_burn"]
    group_cash = facts["cash_equiv_sep"] + facts["trading_assets"] - locked
    group_cash -= facts["minority_cash_allowance"] + facts["payable_dividends"]
    parent_cash = facts["parent_cash_equiv_june"] - facts["parent_declared_paid_aug"] - locked
    investments = (facts["associate_book"] + facts["other_equity_book"]) * bridge["investment_recovery"]
    return group_cash, min(group_cash, parent_cash), facts["parent_legal_retained_june"], investments


def projection(case, initial, initial_budget, first_year_internal_collection_limit):
    group, parent, legal, _ = initial
    rows = []
    for i in range(5):
        sales = case["volume"][i] * case["price"][i] / 10 + case["other_sales"][i]
        profit = sales * case["core_margin"][i]  # 已归普通股，剔除融资和投资收益
        capital = case["gross_capex"][i] - case["da"][i] + case["change_wc"][i]
        free = profit - capital
        budget = initial_budget if i == 0 else rows[-1]["core_profit"] * case["payout_on_prior_profit"]
        incoming_parent = free * case["parent_cash_transfer"]
        if i == 0:
            # 仅在首年分配存在缺口时回收既有内部往来，集团层无新增收入/现金。
            need = max(0, budget - parent - incoming_parent)
            sub_cash = max(0, group + free - parent - incoming_parent)
            incoming_parent += min(need, sub_cash, first_year_internal_collection_limit)
        eligible_profit = profit * case["parent_profit_recognition"]
        dividend = max(0, min(budget, group + free, parent + incoming_parent, legal + eligible_profit))
        group += free - dividend
        parent += incoming_parent - dividend
        legal += eligible_profit - dividend
        assert min(legal, parent, group - parent) >= -1e-8
        rows.append(dict(revenue=sales, core_profit=profit, net_investment=capital, free=free, dividend=dividend,
                         group_cash=group, parent_cash=parent, legal=legal))
    assert isclose(initial[0] + sum(x["free"] - x["dividend"] for x in rows), group)
    return rows


def endpoint(rows, rate, growth, return_on_reinvestment, steady_margin, delay, investment, shares):
    assert 0 <= growth < min(rate, return_on_reinvestment)
    last = rows[-1]
    initial_margin = last["core_profit"] / last["revenue"]
    revenue = last["revenue"]
    transition_cash = []
    for t in range(1, 6):
        revenue *= 1 + growth
        margin = initial_margin + (steady_margin - initial_margin) * t / 5
        profit = revenue * margin
        # 产品量/价温和增长仍占资本。利润率收窄不释放存酒或窖池资本。
        transition_cash.append(profit * (1 - growth / return_on_reinvestment))
    perpetual_value = transition_cash[-1] * (1 + growth) / (rate - growth)
    operating_value = owner_value(transition_cash, perpetual_value, rate)
    released_cash = rows[-1]["group_cash"] / (1 + rate) ** delay
    terminal = (operating_value + released_cash + investment) / shares
    dividends = [row["dividend"] / shares for row in rows]
    present = owner_value(dividends, terminal, rate)
    return {"value": present, "terminal": terminal, "terminal_pv_share": terminal / (1 + rate) ** 5 / present}


def calculate(data):
    facts, config = data["facts"], data["bridge"]
    initial = opening_bridge(facts, config)
    shares = facts["shares"] / 1e8
    projections, valuations = {}, {}
    for key, case in data["cases"].items():
        rows = projection(case, initial, facts["fy2026_dividend_floor"], config["first_year_internal_collection_limit"])
        projections[key] = rows
        valuations[key] = [endpoint(rows, *params, case["release_delay"], initial[3], shares)
                           for params in case["endpoints"]]
    base = valuations["base"]
    anchors = [valuations["structural"][0], valuations["cyclical"][0], *base, valuations["bull"][0]]
    prices = [round(row["value"], 2) for row in anchors]
    assert prices == sorted(prices) and prices[0] > 0
    base_rows = projections["base"]
    dividends = [round(row["dividend"] / shares, 4) for row in base_rows]
    terminals = [round(row["terminal"], 4) for row in base]
    for i, params in enumerate(data["cases"]["base"]["endpoints"]):
        assert abs(owner_value(dividends, terminals[i], params[0]) - prices[2+i]) < 0.006
    auxiliary = []
    for volume, price, other, margin, multiple, rate in data["normalized_earnings"]["endpoints"]:
        profit = (volume * price / 10 + other) * margin
        normalized = (profit * multiple + initial[0] / (1 + rate) ** 2 + initial[3] / (1 + rate) ** 5) / shares
        auxiliary.append(round(normalized, 2))
    capital = sum(row["net_investment"] for row in base_rows[1:])
    increment_return = (base_rows[-1]["core_profit"] - base_rows[0]["core_profit"]) / capital
    return {
        "schema": "trading_os_research_result_v1", "information_cutoff": data["as_of"],
        "valuation_note": data["valuation_note"], "return_model_note": data["return_model_note"],
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"currency": "CNY", "low": prices[2], "high": prices[3]},
        "scenarios": dict(currency="CNY", horizon_note=data["horizon_note"], **dict(zip(["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"], prices))),
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["as_of"], "base_case_distributions_per_share": dividends,
            "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": terminals[0], "high": terminals[1]}}},
        "checks": {"opening_common_surplus_cny_100m": round(initial[0], 2),
            "opening_parent_cash_budget_cny_100m": round(initial[1], 2), "investment_recovered_at_year5_cny_100m": round(initial[3], 2),
            "base_core_profit_cny_100m": [round(row["core_profit"], 2) for row in base_rows],
            "base_distributable_new_cash_cny_100m": [round(row["free"], 2) for row in base_rows],
            "base_cash_at_year5_cny_100m": round(base_rows[-1]["group_cash"], 2),
            "base_parent_liquidity_at_year5_cny_100m": round(base_rows[-1]["parent_cash"], 2),
            "base_parent_legal_at_year5_cny_100m": round(base_rows[-1]["legal"], 2),
            "base_incremental_capital_y1_to_y5_cny_100m": round(capital, 2), "base_incremental_return_y1_to_y5": round(increment_return, 4),
            "terminal_pv_share": [round(row["terminal_pv_share"], 4) for row in base], "normalized_earnings_values": auxiliary}}


if __name__ == "__main__":
    # 手算：两期各付11，第二期末另有121，按10%折现=10+1100/121+100。
    assert isclose(owner_value([11, 11], 121, .1), 110 + 11 / 1.21)
    data = json.loads((HERE / "2026-Q3-input.json").read_text())
    result = calculate(data)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="可选，保存简明结果")
    args = parser.parse_args()
    encoded = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(encoded + "\n", encoding="utf-8")
    print(encoded)
