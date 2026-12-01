"""海尔智家每股人民币模型。直接运行写同目录结果，H股入口可导入 build(inputs)。"""
from __future__ import annotations

import json
import math
from pathlib import Path

BN = 1_000_000_000


def present(cash, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1)) + terminal / (1 + rate) ** len(cash)


def equity_bridge(f):
    h_count = sum(q for q, cost in f["h_repurchases"])
    h_cost = sum(cost for q, cost in f["h_repurchases"]) * f["cny_per_hkd_cost_proxy"]
    issued = sum(f["issued"].values())
    diluted = issued - h_count - f["d_before_q3"] - f["d_tender_shares"]
    d_cost = f["d_tender_shares"] * f["d_eur_per_share"] * f["cny_per_eur"]
    a_cost = sum(f["a_buys_after_q3_cny"])
    cash_spent = (h_cost + d_cost + a_cost) / BN
    a_remaining = (f["a_plan_min_cny"] - f["a_spent_q3_cny"] - a_cost) / BN
    return dict(registered=issued, diluted=diluted, dividend_eligible_now=diluted-f["a_treasury_employee"],
                h_pending=h_count, d_pending=f["d_before_q3"]+f["d_tender_shares"],
                paid_after_q3_bn=cash_spent, remaining_a_budget_bn=a_remaining)


def forecast(f, b, path, rate):
    shares = b["diluted"] / BN
    revenue = f["revenue_9m"] + f["prior_q4_revenue"]
    parent_cash = f["parent_cash"] - f["cash_floor_parent"] - b["paid_after_q3_bn"]
    # 子公司开账只释放已宣派的应收股利，集团其他存量资金继续支持经营和债务。
    receivable = f["parent_dividend_receivable"]
    sub_cash = receivable
    parent_legal = f["parent_retained"]
    sub_legal = 0.
    repaid_debt = 0.
    cumulative_capital = 0.
    rows = []
    for year in range(1, 11):
        i = year - 1
        g = path["steady_growth"]
        gain = path["incremental_equity_return"]
        previous = revenue
        growth = path["growth"][i] if year <= 5 else g
        revenue *= 1 + growth
        margin = path["net_margin"][min(i, 4)]
        # 利润已扣少数、正常税费、融资和租赁费用。较高息差只施加于剩余银行/债券本金。
        ordinary_earnings = (revenue * margin + repaid_debt * f["after_tax_interest_rate"]
                             - max(0., f["debt_for_rate_sensitivity"] - repaid_debt) * path["spread_after_tax"])
        tranche = b["remaining_a_budget_bn"] if year == 1 else 0.
        net_income = ordinary_earnings - tranche
        if year <= 5:
            net_investment = ((path["capex_ratio"][i] - f["historical_nonlease_da_ratio"]) * revenue
                              + .07 * max(0., revenue - previous) + path["extra_working_capital"][i]
                              + f["lease_principal_excess_over_amortization_ratio"] * revenue) * f["ordinary_share_of_investment"]
            repayment = path["net_debt_repayment"][i]
            pool_schedule = path["pool_principal_net_out"][i]
            target = f["dividend_plan"][i]
            remit = path["remit_share"]
            collect = path["collection"]
        else:
            # 成熟现金按增长/增量权益回报留存。第五年后让利润向可分派权益现金逐年过渡。
            net_investment = ordinary_earnings * g / gain
            repayment = 0.
            pool_schedule = 0.
            progress = (year - 5) / 5
            remit = path["remit_share"] + (1 - path["remit_share"]) * progress
            mature_collection = 1 / (1 + path["lag_years"])
            collect = path["collection"] + (mature_collection - path["collection"]) * progress
            target = .60 + .40 * progress
        cumulative_capital += net_investment
        repaid_debt += repayment
        free = ordinary_earnings - net_investment - repayment
        before = sub_cash + parent_cash
        # 此笔专项激励在归母利润一次费用化；下行现金只扣母公司实际回购，不再次扣费用。
        sub_legal += ordinary_earnings
        sub_cash += free
        parent_cash -= tranche
        parent_legal -= tranche
        # 已宣派股利属于母公司的应收；新宣派受当期预计上划意愿、可用现金和留存限制。
        declared = min(sub_legal, max(0., sub_cash - receivable), max(0., remit * ordinary_earnings))
        assert declared >= 0
        received = min(sub_cash, (receivable + declared) * collect)
        tax = received * path["cross_border_leak"]
        sub_cash -= received
        receivable += declared - received
        sub_legal -= declared
        parent_cash += received - tax
        parent_legal += declared - tax
        # 假设母子往来净退出部分在母公司保留现金底线之后支付，不增加合并现金。
        pool_payment = min(max(0., parent_cash), pool_schedule)
        parent_cash -= pool_payment
        sub_cash += pool_payment
        dividend = min(max(0., net_income * target), max(0., parent_legal), max(0., parent_cash))
        parent_cash -= dividend
        parent_legal -= dividend
        assert min(sub_cash, parent_cash, receivable, sub_legal, parent_legal) >= -1e-8
        assert math.isclose(sub_cash + parent_cash, before + free - tranche - tax - dividend, abs_tol=1e-8)
        rows.append(dict(revenue=revenue, income=net_income, free=free-tranche, capital=cumulative_capital,
                         remitted=received-tax, distribution=dividend/shares, reinvestment=net_investment))
    terminal_profit = (revenue * (1+g) * margin + repaid_debt * f["after_tax_interest_rate"]
                       - max(0., f["debt_for_rate_sensitivity"]-repaid_debt)*path["spread_after_tax"])
    # 所有存量股利和未来现金以同一稀释分母归属。期末自由余额及续期现金只各计一次。
    net_factor = 1 - path["cross_border_leak"]
    end_cash = min(parent_cash + sub_cash * net_factor, parent_legal + sub_legal * net_factor)
    # 若当年能收 q，未收部分次年继续按 q 收。新利润当年可收，期末余额最早在下一年支付。
    timing = collect / (rate + collect)
    ongoing = terminal_profit * (1 - g/gain) * net_factor / (rate-g)
    cash_at_parent = min(parent_cash, parent_legal, end_cash)
    terminal_10 = (cash_at_parent/(1+rate) + (end_cash-cash_at_parent)*timing
                   + ongoing*timing*(1+rate)) / shares
    payments = [row["distribution"] for row in rows]
    terminal_5 = present(payments[5:], terminal_10, rate)
    value = present(payments[:5], terminal_5, rate)
    assert math.isclose(value, present(payments, terminal_10, rate), abs_tol=1e-10)
    return dict(value=value, terminal=terminal_5, payments=payments[:5], rows=rows[:5],
                terminal_pv_share=terminal_5/(1+rate)**5/value,
                matched_incremental_return=(rows[4]["income"] - (rows[0]["income"] + b["remaining_a_budget_bn"]))/(rows[4]["capital"]-rows[0]["capital"]))


def book_check(f, bridge, book, dividends, rate):
    # 账面归母净资产已含金融资产、资本化并购、融资与Q3前回购。
    shares = bridge["diluted"]/BN
    opening = f["equity_common"] - bridge["paid_after_q3_bn"]
    equity = opening
    residuals = []
    for year, (roe, dividend) in enumerate(zip(book["roe"], dividends), 1):
        income = equity * roe
        residuals.append(income - equity * rate)
        equity += income - dividend*shares
        if year == 1:
            equity -= bridge["remaining_a_budget_bn"]
    # 专项回购的资金和库存放在首年作为权益持有成本，单独折现。
    extra_cost = bridge["remaining_a_budget_bn"]/(1+rate)
    tail = equity*(book["steady_roe"]-rate)/(rate-book["growth"])
    return (opening+present(residuals, tail, rate)-extra_cost)/shares


def build(data):
    f = data["facts"]
    b = equity_bridge(f)
    assert f["group_cash_equivalents"] > f["parent_cash"] + f["parent_dividend_receivable"]
    assert 0 <= b["dividend_eligible_now"] <= b["diluted"] <= b["registered"]
    # 同一折现函数手算：第一年分1、第二年分2并收尾值22，按10%折现。
    assert math.isclose(present([1, 2], 22, .1), 1/1.1+24/1.21)
    assert math.isclose(present([1]*5, 10, .1), 10)
    paths = data["paths"]
    rates = data["base_rates"]
    central = forecast(f, b, paths["base"], rates["central"])
    outputs = {key:forecast(f, b, path, path["discount"]) for key,path in paths.items() if key != "base"}
    outputs.update({f"base_{key}":forecast(f, b, paths["base"], rates[key]) for key in ("low","high")})
    anchors = {key:round(outputs[key]["value"],2) for key in ("structural_bear","cyclical_bear","base_low","base_high","bull")}
    assert list(anchors.values()) == sorted(anchors.values())
    vr = {"low":anchors["base_low"],"high":anchors["base_high"],"currency":"CNY"}
    dividends = [round(x,6) for x in central["payments"]]
    year5 = {k:round(outputs["base_"+k]["terminal"],6) for k in ("low","high")}
    for k in ("low","high"):
        assert abs(present(dividends, year5[k], rates[k])-vr[k])<=.006
    book = {k:round(book_check(f,b,data["book_check"],central["payments"],rate),2) for k,rate in rates.items()}
    return dict(symbol=data["symbol"], report_period=data["report_period"], information_cutoff=data["information_cutoff"],
        value_range=vr, return_model=dict(schema_version=1,method="annual_common_equity_irr_v1",currency="CNY",
             model_as_of=data["information_cutoff"],base_case_distributions_per_share=dividends,
             base_case_terminal_equity_value_range_per_share={"year_5":year5}),
        scenarios=dict(currency="CNY",**anchors,horizon_note="以资料日人民币每股计。结构性受损降低利润率与增量资本回报，周期弱路径在三年后修复，较乐观路径先增加设备投资。四条路径均计入母公司收款、必要资本及同一A/H/D稀释股数。"),
        valuation_note=f"主法折现普通股可分配现金，基准年权益折现率{rates['low']:.1%}及{rates['high']:.1%}，成熟增长{paths['base']['steady_growth']:.1%}、增量权益回报{paths['base']['incremental_equity_return']:.1%}。辅助剩余收益法中枢{book['central']:.2f}元。",
        return_model_note="首五年分配受母公司实际可用现金和单体留存双重限制。第五年终值含第六至十年分配、成熟再投资和释放资金的等待期。已接受的D股及已回购待注销H股连同付款处理，A股激励库存全数保留在稀释分母。",
        share_bridge=b, auxiliary_book_value=book, paths={key:dict(first_earnings_bn=round(out["rows"][0]["income"],3),
            fifth_earnings_bn=round(out["rows"][4]["income"],3),first_free_cash_bn=round(out["rows"][0]["free"],3),
            d1_to_5=[round(x,4) for x in out["payments"]],terminal_year5=round(out["terminal"],4),
            terminal_pv_weight=round(out["terminal_pv_share"],4)) for key,out in outputs.items()},
        base_audit=dict(incremental_common_return=round(central["matched_incremental_return"],4),
            rows_bn=[{k:round(v,4) for k,v in row.items()} for row in central["rows"]]))


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent
    data = json.loads((directory / "2026-Q3-input.json").read_text())
    result = build(data)
    (directory / "2026-Q3-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
