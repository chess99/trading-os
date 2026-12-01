"""用 python 2026-Q3.py 重算同目录的输出。金额人民币亿元，股数亿股。"""
import json
import math
from pathlib import Path


def realized_revenue(open_pending, shipments, close_pending):
    revenue = open_pending + shipments - close_pending
    assert min(open_pending, shipments, close_pending, revenue) >= 0
    assert math.isclose(revenue + close_pending, open_pending + shipments)
    return revenue


def equity_per_share(operating_value, financial_bridge, shares):
    return (operating_value + financial_bridge) / shares


def between(first, last, fraction):
    return first + (last - first) * fraction


def operating_value(flows, steady_cash, growth, rate):
    assert rate > growth
    present_flows = sum(cash / (1 + rate) ** t for t, cash in enumerate(flows, 1))
    discounted_tail = steady_cash / (rate - growth) / (1 + rate) ** len(flows)
    return present_flows + discounted_tail, discounted_tail


def opening(f, common, recovery, rate, sale_schedule):
    trailing = f["fy25_revenue"] + f["nine_month_revenue"] - f["prior_nine_month_revenue"]
    debt = f["debt_short"] + f["debt_long"] + f["debt_due"] + f["lease_long"]
    remaining_buyback = common["future_buyback_budget"] - f["cash_used_for_treasury"]
    assert f["board_buyback_min"] <= common["future_buyback_budget"] <= f["board_buyback_max"]
    cash_after = f["cash"] + f["short_investments"] - f["cash_used_for_treasury"] - remaining_buyback
    assets = recovery * (f["financial_investments"] + f["associates"])
    assert 0 <= sum(sale_schedule) <= 1
    # 计划出售的组合按相应到账时点折现；余下持股按当期可回收价值持有。
    timing_cost = sum(assets * fraction * (1 - (1+rate)**(-year))
                      for year, fraction in enumerate(sale_schedule, 1))
    bridge = cash_after - debt + assets - timing_cost - common["start_cash_reserve"] - f["minorities"]
    shares = f["shares"] * (1 + common["existing_rights_dilution"])
    trade = f["ar"] + f["bills_receivable"] + f["inventory"] - f["ap"] - f["advances"]
    sent_cost = f["h1_sent_at_cost"] / f["h1_inventory"] * f["inventory"]
    cost_ratio = f["nine_month_cogs"] / f["nine_month_revenue"]
    return {
        "trailing": trailing, "debt": debt, "shares": shares, "portfolio": assets,
        "bridge": bridge, "trade": trade, "gross": 1-cost_ratio, "pending": sent_cost / cost_ratio,
        "payment_headroom": f["cash_equivalents"] - common["future_buyback_budget"]
                            - debt - common["start_cash_reserve"]
    }


def conditional_path(f, c, p):
    start = opening(f, c, p["portfolio_recovery"], p["rate"], p["financial_sale_schedule"])
    rate, steady = p["rate"], p["steady_growth"]
    pending = start["pending"]
    shipments = start["trailing"]  # 标准化的首年发货起点，无公司披露的逐批发货价格
    working = start["trade"] + c["start_cash_reserve"]
    physical = f["pp_and_e"] + f["construction"]
    gross0 = start["gross"]
    rd0 = f["nine_month_rd"] / f["nine_month_revenue"]
    flows, records = [], []
    headroom, min_headroom = start["payment_headroom"], start["payment_headroom"]
    cash_after_sales = min_after_sales = start["payment_headroom"]
    sale_schedule = p["financial_sale_schedule"]
    for year in range(1, 12):
        progress = min((year-1) / 4, 1)
        growth = (p["shipment_growth"][year-1] if year <= 5 else
                  between(p["shipment_growth"][-1], steady, min((year-5)/5, 1)))
        shipments *= 1 + growth
        pending_fraction = between(p["pending_first"], p["pending_mature"], progress)
        new_pending = shipments * pending_fraction
        sales = realized_revenue(pending, shipments, new_pending)
        gross = between(gross0, p["gross_mature"], progress)
        rd = between(rd0, p["rd_mature"], progress)
        ar_ratio = between(p["ar_first"], p["ar_mature"], progress)
        other_trade = between(p["other_trade_first"], p["other_trade_mature"], progress)
        # 其他贸易资本为非发出商品的库存减应付与预收。发出商品按成本占款，只计一次。
        trade = sales * (ar_ratio + other_trade) + new_pending * (1 - gross)
        new_working = trade + sales * c["normal_cash_to_sales"]
        new_physical = max(physical, sales * p["physical_ratio"])
        profit = sales * (gross - c["sga"] - rd)
        after_tax = profit - c["tax"] * max(profit, 0)
        investment = new_working - working + new_physical - physical
        cash = after_tax - investment
        assert math.isclose(after_tax - cash, investment, abs_tol=1e-8)
        if year <= 10:
            flows.append(cash)
            headroom += cash
            sale_proceeds = start["portfolio"] * sale_schedule[year-1] if year <= len(sale_schedule) else 0
            cash_after_sales += cash + sale_proceeds
            min_after_sales = min(cash_after_sales, min_after_sales)
            min_headroom = min(headroom, min_headroom)
            records.append((sales, after_tax, new_working + new_physical, cash))
        pending, working, physical = new_pending, new_working, new_physical
    # Y11仍可能在消化上一期递延发货。首个完整稳态年度从Y12起。
    flows.append(cash)
    steady_shipments = shipments * (1 + steady)
    steady_pending = steady_shipments * p["pending_mature"]
    steady_sales = realized_revenue(pending, steady_shipments, steady_pending)
    steady_profit = steady_sales * (p["gross_mature"] - c["sga"] - p["rd_mature"])
    steady_after_tax = steady_profit - c["tax"] * max(steady_profit, 0)
    steady_working = (steady_sales * (p["ar_mature"] + p["other_trade_mature"]
                       + c["normal_cash_to_sales"]) + steady_pending * (1 - p["gross_mature"]))
    steady_investment = steady_working - working + max(0, steady_sales * p["physical_ratio"] - physical)
    enterprise, tail = operating_value(flows, steady_after_tax - steady_investment, steady, rate)
    terminal5 = sum(cf / (1+rate)**t for t, cf in enumerate(flows[5:],1)) + tail * (1+rate)**5
    assert math.isclose(enterprise, sum(cf/(1+rate)**t for t,cf in enumerate(flows[:5],1))
                        + terminal5/(1+rate)**5, abs_tol=1e-7)
    delta_capital = records[4][2] - records[0][2]
    return {
        "currency": "CNY", "discount_rate": rate, "year5_sales": round(records[4][0], 2),
        "year1_5_fcff": [round(v, 2) for v in flows[:5]],
        "year5_operating_continuation": round(terminal5, 2),
        "year5_continuation_pv_fraction_of_operating_value": round(terminal5/(1+rate)**5/enterprise,3) if enterprise > 0 else None,
        "incremental_nopat_y1_to_y5": round(records[4][1] - records[0][1], 2),
        "incremental_capital_y1_to_y5": round(delta_capital, 2),
        "incremental_return_y1_to_y5": round((records[4][1]-records[0][1])/delta_capital, 3) if delta_capital > 0 else None,
        "minimum_cash_above_operating_reserve_before_asset_sales_through_year10": round(min_headroom,2),
        "minimum_cash_above_reserve_after_asset_sales_through_year10": round(min_after_sales,2),
        "operating_pv": round(enterprise, 2), "financial_bridge": round(start["bridge"], 2),
        "current_conditional_cny_per_share": round(equity_per_share(enterprise,start["bridge"],start["shares"]), 2)
    }


def run(data):
    # 同一正式函数的手算特例：期初待验2+发运10-期末待验3=确认9；
    # 五年每期1、无增长续期每年1、资本成本10%，现值10，加净现金2/2股=6。
    assert realized_revenue(2, 10, 3) == 9
    test_value, _ = operating_value([1]*5, 1, 0, 0.1)
    assert math.isclose(equity_per_share(test_value,2,2), 6)
    facts, c = data["facts"], data["common"]
    paths = {name: conditional_path(facts,c,p) for name,p in data["paths"].items()}
    ref = data["paths"]["reference"]
    same_sales_rd = conditional_path(facts,c,dict(ref,rd_mature=0.312))
    same_sales_ar = conditional_path(facts,c,dict(ref,ar_mature=0.32))
    state = opening(facts,c,ref["portfolio_recovery"],ref["rate"],ref["financial_sale_schedule"])
    epv = data["epv"]
    sustainable = state["trailing"] * (epv["gross"] - c["sga"] - epv["maintenance_rd"]) * (1 - c["tax"])
    cash9 = facts["operating_cash"] - facts["physical_cash"] - facts["capitalized_development_cash"]
    cash25 = facts["fy25_ocf"] - facts["fy25_physical_cash"] - facts["fy25_development_cash"]
    return {
        "symbol":"CN:688012", "report_period":"2026-Q3", "information_cutoff":"2026-12-01T16:00:00+08:00",
        "value_range":None, "return_model":None, "scenarios":None,
        "valuation_note":data["valuation_note"], "return_model_note":data["return_model_note"],
        "conditional_scenarios":{"horizon_note":data["horizon_note"],"paths":paths},
        "reference_sensitivity":{"ongoing_rd_31_2pct":same_sales_rd["current_conditional_cny_per_share"],
                                 "receivable_ratio_32pct":same_sales_ar["current_conditional_cny_per_share"]},
        "current_capacity_epv":{"normal_cash":round(sustainable,2),"rate":epv["rate"],
            "conditional_cny_per_share":round(equity_per_share(sustainable/epv["rate"],state["bridge"],state["shares"]),2)},
        "opening":{"trailing_revenue":round(state["trailing"],2),"debt":round(state["debt"],2),
                   "trade_capital":round(state["trade"],2),"conditional_diluted_shares":round(state["shares"],5),
                   "adjusted_cash_after_capital_payments_9m":round(cash9,2),"same_measure_fy25":round(cash25,2)}
    }


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    payload = json.loads((here/"2026-Q3-input.json").read_text(encoding="utf-8"))
    out = json.dumps(run(payload),ensure_ascii=False,indent=2)+"\n"
    (here/"2026-Q3-output.json").write_text(out,encoding="utf-8")
