"""青岛啤酒普通股分配折现。与同目录本期输入一起运行，默认写入并打印本期结果。"""
import argparse
import copy
import json
from pathlib import Path


def interpolate(values, years, year):
    if year <= years[0]:
        return values[0]
    for left, right, start, end in zip(years, years[1:], values, values[1:]):
        if year <= right:
            return start + (end-start) * (year-left) / (right-left)
    return values[-1]


def pay(account, net_profit, inflow, request, settings):
    before_cash, before_legal = account["cash"], account["legal"]
    reserve = min(max(0, net_profit + min(0, before_legal)) * settings["statutory_profit_reserve"],
                  max(0, settings["statutory_declared_payout_cap"] * account["capital"] - account["reserve"]))
    account["reserve"] += reserve
    account["legal"] += net_profit - reserve
    account["cash"] += inflow
    dividend = max(0, min(request, account["legal"], account["cash"] - account["floor"]))
    account["cash"] -= dividend
    account["legal"] -= dividend
    assert account["cash"] >= -1e-8
    assert abs(before_legal + net_profit - (account["legal"] + reserve + dividend)) < 1e-7
    assert abs(before_cash + inflow - (account["cash"] + dividend)) < 1e-7
    return dividend


def operating_budget(case, s, year, accumulated_investment, previous_revenue, auxiliary):
    knots = s["years_per_knot"]
    v = {k: interpolate(path, knots, year) for k, path in case.items() if isinstance(path, list)}
    volume = v["volume"]
    net_price = v["main_mix"] * v["main_net"] + (1-v["main_mix"]) * v["other_net"]
    revenue = volume * net_price / 1000 + s["other_sales"]
    depreciation = s["initial_da"] + accumulated_investment / s["asset_life"]
    net_invest = v["net_invest"] * min(1, max(0, (s["transition_to_steady_year"] - year) /
                                                     (s["transition_to_steady_year"] - knots[-1])))
    route = v["channel_cash"] + v["platform_volume_share"] * v["platform_extra_cost"]
    unit_margin = net_price - v["production_cash"] - route - v["excise"]
    ebit = volume * unit_margin / 1000 - v["fixed_cash"] - depreciation + s["other_ebit"]
    if auxiliary:
        ebit = revenue * interpolate(s["auxiliary_product_ebit_margin"], knots, year)
    working_capital = (revenue - previous_revenue) * s["min_operating_working_capital_per_yuan"]
    return dict(volume=volume, net_price=net_price, channel_cash=route, platform_share=v["platform_volume_share"], revenue=revenue,
                ebit=ebit, operating_margin=ebit/revenue, depreciation=depreciation,
                capex=depreciation+net_invest, net_invest=net_invest, working_capital=working_capital)


def project(data, case, rate, years=500, auxiliary=False):
    s, f = data["settings"], data["facts"]
    states = copy.deepcopy(data["entities"])
    mother = states["parent"]
    # 9月末原表校准可计息及运营资金总和；四季度淡季耗现采用去年同期量级。
    financial_total = (f["q3_money"] + f["q3_trading_securities"] + f["q3_long_financial_assets"] +
                       s["estimated_q3_term_deposits_outside_financial_lines"])
    allocated = sum(a["cash"] + a["ring"] for a in states.values())
    mother["cash"] += financial_total - allocated - s["q4_treasury_draw"]
    mother["legal"] = s["parent_retained_estimate"]
    assigned_ring = sum(a["ring"] for a in states.values())
    ring_weights = {key: a["ring"]/assigned_ring for key, a in states.items()}
    assert abs(sum(a["weight"] for a in states.values())-1) < 1e-9
    debt = f["h1_parent_internal_debt"]
    prior_earnings = f["q3_parent_profit"] + s["estimated_q4_parent_profit"]
    previous_revenue = s["estimated_fy26_revenue"]
    ring_target = previous_revenue * s["ring_as_share_of_sales"]
    net_investment = 0
    payments, snapshot = [], {}
    for year in range(1, years+1):
        op = operating_budget(case, s, year, net_investment, previous_revenue, auxiliary)
        op["utilisation_proxy"] = (op["volume"] * f["fy25_own_production_million_kl"] / f["fy25_sales_million_kl"] / f["effective_capacity_million_kl"])
        opening = sum(a["cash"] + a["ring"] for a in states.values())
        new_ring = op["revenue"] * s["ring_as_share_of_sales"]
        for key, a in states.items():
            transfer = (new_ring-ring_target) * ring_weights[key]
            a["cash"] -= transfer
            a["ring"] += transfer
        ring_target = new_ring
        # 集团起点的现金已消除内部本金。偿还一笔内部借款只是母子银行存款的重新分配。
        interest = debt * s["internal_rate"]
        mother["cash"] -= debt + interest
        states["finance"]["cash"] += debt + interest
        debt = 0
        ordinary_profit = upstream = minority_distribution = outside_flow = 0
        parent_op = None
        for key, a in states.items():
            finance_income = a["cash"] * s["cash_yield"]
            operating = (op["ebit"] - s["lease_interest"]) * a["weight"]
            internal_interest = interest if key=="finance" else (-interest if key=="parent" else 0)
            pretax = operating + finance_income + internal_interest
            tax = max(0, pretax) * s["tax"]
            earnings = pretax-tax
            cashflow = operating + finance_income - tax - (op["net_invest"]+op["working_capital"])*a["weight"]
            ordinary_profit += earnings * a["stake"]
            outside_flow += cashflow
            if key == "parent":
                parent_op = (earnings, cashflow)
                continue
            request = max(0, earnings) * s["sub_payout"] + s["subsidiary_cash_release"] * max(0, a["cash"]-a["floor"])
            paid = pay(a, earnings, cashflow, request, s)
            upstream += paid*a["stake"]
            minority_distribution += paid*(1-a["stake"])
        # 股东收取上一个财年的分红；2026年分红只按基本比率测算，现金释放从第二年开始。
        target = max(0, prior_earnings)*case["payout"]
        if year > 1:
            target += max(0, mother["cash"]-s["additional_parent_payout_cash_floor"]) * case["parent_sweep"]
        dividend = pay(mother, parent_op[0]+upstream, parent_op[1]+upstream, target, s)
        closing = sum(a["cash"]+a["ring"] for a in states.values())
        assert abs(closing-(opening+outside_flow-dividend-minority_distribution))<1e-7
        net_investment += op["net_invest"]
        if year in (1,2,3,4,5,10,15):
            snapshot[str(year)] = dict(**op, ordinary_profit=ordinary_profit, upstream=upstream,
                                       distribution=dividend, closing_resources=closing,
                                       invested_above_depreciation=net_investment,
                                       ring=ring_target, parent_cash=mother["cash"], parent_legal=mother["legal"])
        previous_revenue, prior_earnings = op["revenue"], ordinary_profit
        payments.append(dividend/f["shares_billion"])
    # 第15年后实体量价、营运资金与净投资均停止增长；尾期分派仍受相同规则约束。
    beyond = payments[-1]/rate
    terminal = sum(p/(1+rate)**t for t,p in enumerate(payments[5:], 1))+beyond/(1+rate)**(years-5)
    value = sum(p/(1+rate)**t for t,p in enumerate(payments[:5], 1))+terminal/(1+rate)**5
    assert abs(value - (sum(p/(1+rate)**t for t,p in enumerate(payments,1))+beyond/(1+rate)**years)) < 1e-8
    assert beyond/(1+rate)**years < 1e-9
    y1,y5=snapshot["1"],snapshot["5"]
    operating_capital = (y5["invested_above_depreciation"]-y1["invested_above_depreciation"] +
                         (y5["revenue"]-y1["revenue"])*s["min_operating_working_capital_per_yuan"] +
                         y5["ring"]-y1["ring"])
    capital_return = (y5["ebit"]-y1["ebit"])*(1-s["tax"])/operating_capital if operating_capital>0 else None
    return dict(value=value, rate=rate, terminal=terminal, payments=payments[:5],
                terminal_pv_share=terminal/(1+rate)**5/value, incremental_return=capital_return,
                operating_capital_change=operating_capital, audit=snapshot)


def owner_earnings(data):
    """辅助法：经营资金按可提取自由现金定价，存量超额理财单独按缓慢返还定价。"""
    f, s = data["facts"], data["settings"]
    rate = data["cases"]["base"]["rate"]
    entities = data["entities"]
    ownership = sum(a["weight"]*a["stake"] for a in entities.values())
    ring_stake = sum(a["ring"]*a["stake"] for a in entities.values())/sum(a["ring"] for a in entities.values())
    liquid = sum((a["cash"]-a["floor"])*a["stake"] for a in entities.values())
    modelled_opening = sum(a["cash"]+a["ring"] for a in entities.values())
    actual = f["q3_money"]+f["q3_trading_securities"]+f["q3_long_financial_assets"]+s["estimated_q3_term_deposits_outside_financial_lines"]
    liquid += actual-modelled_opening-s["q4_treasury_draw"]
    # 当期收回部分本金，另收期初本金产生的税后利息。其余本金按同样速度递减。
    release = s["auxiliary_surplus_release"]
    net_yield = s["cash_yield"]*(1-s["tax"])
    treasury_pv = liquid*(release+net_yield)/(rate+release)
    permanent_interest = sum(a["floor"]*a["stake"] for a in entities.values())*net_yield
    reinvested = operating_pv = 0
    previous = s["estimated_fy26_revenue"]
    for year in range(1,s["transition_to_steady_year"]+1):
        row = operating_budget(data["cases"]["base"],s,year,reinvested,previous,True)
        net = (row["ebit"]-s["lease_interest"])*(1-s["tax"])
        ring_investment = (row["revenue"]-previous)*s["ring_as_share_of_sales"]
        cashflow = (net-row["net_invest"]-row["working_capital"])*ownership-ring_investment*ring_stake
        operating_pv += cashflow/(1+rate)**year
        reinvested += row["net_invest"]
        previous = row["revenue"]
    operating_pv += cashflow/rate/(1+rate)**year
    total = (operating_pv+treasury_pv+permanent_interest/rate)/f["shares_billion"]
    return {"value":round(total,5),"operating_pv_billion":round(operating_pv,5),
            "surplus_common_principal_billion":round(liquid,5),"surplus_pv_billion":round(treasury_pv,5),
            "capital_floor_interest_pv_billion":round(permanent_interest/rate,5)}


def run(data):
    s, scenarios = data["settings"], data["cases"]
    # 可手算的同函数用例：先抵8亏损，再提10%法定公积，剩余1.8可分。
    account=dict(cash=20, legal=-8, reserve=0, floor=0, capital=10)
    assert abs(pay(account,10,10,99,s)-1.8)<1e-12 and abs(account["cash"]-28.2)<1e-12
    results={k:project(data,c,c["rate"]) for k,c in scenarios.items()}
    for label,rate,adjustment in zip(("base_low","base_high"),data["core_discount_rates"],s["core_long_run_main_net_adjustments"]):
        branch=copy.deepcopy(scenarios["base"])
        branch["main_net"][-1] += adjustment
        results[label]=project(data,branch,rate)
        assert results[label]["payments"]==results["base"]["payments"]
    horizon="以2027—2031年实际分派、同一股本及第五年后产品净价和产能更新义务折现。结构路径保留销量与单位贡献永久损失，周期路径在第三年后逐步修复。"
    anchors={k:round(results[k]["value"],2) for k in ("structural_bear","cyclical_bear","base_low","base_high","bull")}
    assert list(anchors.values())==sorted(anchors.values())
    core={"low":anchors["base_low"],"high":anchors["base_high"],"currency":"CNY"}
    model={"schema_version":1,"method":"annual_common_equity_irr_v1","currency":"CNY","model_as_of":data["information_cutoff"],
           "base_case_distributions_per_share":[round(x,5) for x in results["base"]["payments"]],
           "base_case_terminal_equity_value_range_per_share":{"year_5":{k:round(results["base_"+k]["terminal"],4) for k in ("low","high")}}}
    note="主法按品牌销量、厂家净价、渠道费用与更新投资推导普通股实际分配；基准前五年共用，低、高两端第十年主品牌净价相差160元/千升，权益折现率分别为9.5%和8.5%。辅助法以全周期经营利润率估计扣除维持与增长资本后的普通股自由现金，再估算存量理财的分期回收。"
    return_note="2027—2031年每年付款取上财年归母利润目标和母公司合法可付现金的较低额。以13.64195亿股计算，扣除少数权益，保留财务公司资本、运营资金及搬迁支出。第五年末继续按售酒和返还现金的同一政策估值，已支付的股利与理财本金均不在终值重复加入。"
    sensitivity = {}
    variant = copy.deepcopy(scenarios["base"])
    variant["channel_cash"] = [v+50 for v in variant["channel_cash"]]
    sensitivity["channel_extra_50_per_kl"] = project(data,variant,variant["rate"])["value"]
    variant = copy.deepcopy(scenarios["base"])
    variant["net_invest"] = [v+0.5 for v in variant["net_invest"]]
    sensitivity["net_invest_extra_0_5bn"] = project(data,variant,variant["rate"])["value"]
    altered = copy.deepcopy(data)
    altered["settings"]["cash_yield"]=0.01
    sensitivity["financial_yield_1pct"] = project(altered,scenarios["base"],scenarios["base"]["rate"])["value"]
    compact={}
    for k,p in results.items():
        compact[k]={field:round(p[field],6) for field in ("value","rate","terminal","terminal_pv_share","incremental_return","operating_capital_change") if p[field] is not None}
        compact[k]["payments"]=[round(x,5) for x in p["payments"]]
        compact[k]["operating"]={y:{kk:round(v,5) for kk,v in row.items()} for y,row in p["audit"].items() if y in ("1","5","10")}
    return {"symbol":data["symbol"],"report_period":data["report_period"],"information_cutoff":data["information_cutoff"],"value_range":core,
            "scenarios":dict(currency="CNY",**anchors,horizon_note=horizon),"return_model":model,"valuation_note":note,"return_model_note":return_note,
            "units":data["units"],"owner_earnings":owner_earnings(data),"sensitivity":{k:round(v,4) for k,v in sensitivity.items()},"diagnostics":compact}


if __name__=="__main__":
    here=Path(__file__).resolve().parent
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=here/"2026-Q3-output.json")
    args=parser.parse_args()
    data=json.loads((here/"2026-Q3-input.json").read_text())
    output=json.dumps(run(data),indent=2,ensure_ascii=False)+"\n"
    args.output.write_text(output)
    print(output,end="")
