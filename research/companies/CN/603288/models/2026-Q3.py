"""海天味业发行人模型。python 2026-Q3.py 输出 JSON。calculate(data) 供 H 股换算调用。"""
import json
from math import isclose
from pathlib import Path


def opening(data):
    q, h, rights = data["quarter"], data["half"], data["shares"]
    trades = data["post_quarter_repurchases"]
    a_paid = sum(t["a_cash_cny"] for t in trades) / 1e9
    h_paid = sum(t["h_cash_hkd"] * t["cny_per_hkd"] for t in trades) / 1e9
    a_added = sum(t["a_shares"] for t in trades)
    h_added = sum(t["h_shares"] for t in trades)
    treasury = (rights["q3_a_treasury"] + a_added) / 1e9
    h_pending = (rights["q3_h_pending"] + h_added) / 1e9
    assert isclose(treasury, rights["last_reported_a_treasury"] / 1e9)
    assert isclose(h_pending, rights["last_reported_h_pending"] / 1e9)
    issued = (rights["issued_h"] + rights["issued_a"]) / 1e9
    financial = (q["monetary_funds"] + q["trading_assets"] + q["derivatives_and_other_financial"]
                 + q["other_noncurrent_assets"] - q["estimated_project_prepayment"])
    liabilities = sum(q[k] for k in ("financing_bills", "short_loans", "long_loans", "due_1y", "lease", "other_long_debt"))
    a = data["a_buyback"]
    return dict(financial=financial, debt=liabilities, treasury=treasury,
                shares=issued-treasury-h_pending, h_pending=h_pending, a_added=a_added/1e9,
                paid=a_paid+h_paid, remaining_buy=max(0, a["minimum_cash"]-a["september_paid"]-a_paid),
                parent_retained=h["parent_retained"] + data["capital"]["parent_q3_profit_estimate"],
                a_paid=a_paid, h_paid=h_paid, issued=issued)


def legal(retained, profit, reserve, capital):
    taxable = max(0., profit - max(0., -retained))
    transfer = min(.1 * taxable, max(0., .5 * capital - reserve))
    return retained + profit - transfer, reserve + transfer


def available(cash, floor, retained, wanted):
    return max(0., min(cash - floor, retained, wanted))


def holder_value(distributions, terminal, rate):
    return sum(d/(1+rate)**year for year, d in enumerate(distributions, 1)) + terminal/(1+rate)**len(distributions)


def run_path(data, name, horizon=320):
    q, h, a = data["quarter"], data["half"], data["a_buyback"]
    c, prod, path = data["capital"], data["products"], data["paths"][name]
    start = opening(data)
    base_sales = sum(prod["starting_sales"])
    sales = list(prod["starting_sales"])
    prev_sales = base_sales
    debt = start["debt"]
    fixed = sum(q["fixed_plus_construction_and_intangibles"])
    wc = sum(q["operating_current_assets"]) - sum(q["operating_current_liabilities"])
    capital = fixed + wc
    parent = c["parent_start_funds"] - start["paid"]
    sub = start["financial"] - c["parent_start_funds"] - q["minority_equity"]
    retained_p = start["parent_retained"]
    receivable = h["parent_dividend_receivable"]
    retained_s = q["consolidated_retained"] - retained_p + receivable
    book_equity = q["parent_group_equity"] - start["paid"]
    other_net_operating = book_equity + debt - parent - sub - capital
    reserve_p, reserve_s = h["parent_reserve"], c["sub_reserve"]
    statutory_capital = start["issued"]
    loan = h["internal_loan"]
    prev_profit = q["net_profit_fy"] - q["net_profit_9m_25"] + q["net_profit_9m_26"]
    shares, treasury = start["shares"], start["treasury"]
    payouts, first = [], []
    for year in range(1, horizon + 1):
        params = data["paths"]["base"] if year <= path["years_common"] else path
        fade = max(0., min(1., (15-year)/10.))
        for i, initial_growth in enumerate(prod["annual_growth"]):
            growth = params["g"] + fade * (initial_growth + params["growth"] - params["g"])
            sales[i] *= 1 + growth
        revenue = sum(sales)
        ebit = sum(s*(m+params["margin"]-prod["steady_margin_erosion"]*(1-fade))
                   for s, m in zip(sales, prod["operating_margin"]))
        if name == "cyclical_bear" and year <= 3:
            demand = (.92, .95, .98)[year-1]
            revenue *= demand
            ebit = ebit * demand - revenue * (.025,.015,.005)[year-1]
        if name == "structural_bear" and year <= 3:
            ebit -= revenue * .015
        common_nopat = ebit*(1-c["operating_tax"])*(1-c["minority_profit_share"])
        scale = revenue/base_sales
        new_wc = revenue*(c["receivables_and_inventory_net_other_rate"] + params["extra_wc"] - params["advance"])
        change_wc = new_wc - wc
        depreciation = fixed*c["annual_depreciation"]
        capex = c["maintenance_at_start"]*scale + c["growth_capex_per_sales"]*max(0.,revenue-prev_sales)
        if year == 1:
            capex = max(h["ipp_contracts"], capex)
        net_capex = capex - depreciation
        fixed += net_capex
        capital += net_capex + change_wc
        target_bills = c["debt_first_year_bills"] if year == 1 else c["debt_long_term_bills"]*scale
        new_debt = target_bills + q["short_loans"]*scale + q["long_loans"] + q["other_long_debt"]
        debt_flow = new_debt - debt
        interest = (debt + new_debt)/2*(c["bank_short_rate"]+params["interest_spread"])*(1-c["operating_tax"])
        # 募资用途和存款期限可重叠，按两者较大额留存，经营费用及购建付款在各自科目实际扣除。
        locked_term = max(0.,1-year/3)
        earmarked = h["unspent_ipo_proceeds"]*max(0.,1-year/c["released_ipo_years"])
        deposits = q["other_noncurrent_assets"] - q["estimated_project_prepayment"]
        p_floor = (c["liquidity_floor"]*scale*c["parent_floor_share"] +
                   max(h["parent_term_assets"]*locked_term, earmarked*c["parent_ipo_share"]))
        s_floor = (c["liquidity_floor"]*scale*(1-c["parent_floor_share"]) +
                   max((deposits-h["parent_term_assets"])*locked_term,earmarked*(1-c["parent_ipo_share"])))
        p_floor += h["restricted"]*.70
        s_floor += h["restricted"]*.30
        opening_cash = parent + sub
        income_p = common_nopat*c["parent_direct_share"] + parent*c["net_financial_yield"] - interest*c["parent_finance_share"]
        income_s = common_nopat*(1-c["parent_direct_share"]) + sub*c["net_financial_yield"] - interest*(1-c["parent_finance_share"])
        prior_tax = q["deferred_tax_liability"]/5 if year <= 5 else 0.
        fcf = income_p + income_s - net_capex - change_wc + debt_flow - prior_tax
        flow_p = (income_p - net_capex*c["parent_net_capex_share"] - change_wc*c["parent_working_capital_share"]
                  + debt_flow*c["parent_finance_share"] - prior_tax*.70)
        parent += flow_p
        sub += fcf - flow_p
        collection = min(receivable, max(0.,sub-s_floor)) * (1-params["collection_delay"] if year == 1 else 1.)
        repayment = min(loan, h["internal_loan"]/5, max(0.,sub-s_floor-collection))
        parent += collection + repayment
        sub -= collection + repayment
        loan -= repayment
        receivable -= collection
        retained_s, reserve_s = legal(retained_s, income_s, reserve_s, c["sub_paid_capital"])
        declared = available(sub, s_floor, retained_s, params["upstream"]*max(0.,income_s)+.10*max(0.,sub-3*scale))
        remitted = declared * (1-params["collection_delay"] if year <= 2 else 1.)
        leakage = remitted*c["upstream_tax_budget"]
        retained_s -= declared
        receivable += declared - remitted
        sub -= remitted
        parent += remitted - leakage
        retained_p, reserve_p = legal(retained_p, income_p+declared-leakage, reserve_p, statutory_capital)
        buy = start["remaining_buy"] if year == 1 else 0.
        if year == 1:
            bought = buy/a["assumed_cost_per_share"]
            cancelled = (a["september_plan_shares"] + start["a_added"] + bought)*a["cancel_fraction"]
            shares -= bought
            treasury += bought - cancelled
            statutory_capital -= cancelled + start["h_pending"]
            parent -= buy
        if year == 2:
            shares += treasury
            treasury = 0.
        support = max(0.,s_floor-sub)
        if support > max(0.,parent-p_floor) + 1e-9:
            raise ValueError(f"{name} Y{year} 缺少可用融资")
        parent -= support
        sub += support
        loan += support
        wanted = c["ordinary_payout"]*prev_profit + c["extra_cash_payout"]*max(0.,parent-p_floor)
        dividend = available(parent,p_floor,retained_p,wanted)
        parent -= dividend
        retained_p -= dividend
        assert min(parent-p_floor,sub-s_floor,retained_s,retained_p,treasury) >= -1e-8
        assert isclose(parent+sub, opening_cash+fcf-leakage-dividend-buy, rel_tol=1e-9, abs_tol=1e-8)
        prev_profit = income_p + income_s - leakage
        book_equity += prev_profit - dividend - buy
        other_net_operating += prior_tax
        assert isclose(book_equity, parent + sub + capital + other_net_operating - new_debt, rel_tol=1e-9, abs_tol=1e-7)
        payouts.append(dividend/shares)
        if year <= 5:
            first.append(dict(sales=revenue,operating_ebit=ebit,common_nopat=common_nopat,
                              operating_capital=capital,capex=capex,working_capital=new_wc,net_income=prev_profit,
                              shares=shares,parent_post_dividend_retained=retained_p,
                              parent_funds=parent,subsidiary_funds=sub,dividend=dividend))
        prev_sales, debt, wc = revenue, new_debt, new_wc
    rate = path["rate"]
    terminal = holder_value(payouts[5:], 0., rate)
    value = holder_value(payouts[:5], terminal, rate)
    assert isclose(value, holder_value(payouts, 0., rate),rel_tol=1e-10)
    return dict(value=value,terminal=terminal,dps=payouts[:5],rate=rate,terminal_share=terminal/(1+rate)**5/value,first=first)


def channel_crosscheck(data):
    """独立经销产出与正常盈利资本化，金融资产延迟五年可实现，加入占用准备金。"""
    ch, c, start = data["channel"], data["capital"], opening(data)
    ebit = (ch["dealers"]*ch["sales_per_dealer_million"]/1000*ch["offline_margin"]
            + ch["online_sales"]*ch["online_margin"]+ch["other_sales"]*ch["other_margin"])
    profit = ebit*(1-c["operating_tax"])*(1-c["minority_profit_share"])
    net_finance = (start["financial"]-start["paid"]-start["remaining_buy"]-start["debt"]
                   -data["quarter"]["minority_equity"]-c["liquidity_floor"]-data["quarter"]["deferred_tax_liability"])
    buy_shares = start["remaining_buy"]/data["a_buyback"]["assumed_cost_per_share"]
    cancellations = data["a_buyback"]["cancel_fraction"]*(data["a_buyback"]["september_plan_shares"]+start["a_added"]+buy_shares)
    shares = start["issued"] - start["h_pending"] - cancellations
    values = []
    for rate,growth in ((ch["discount_low_value"], ch["growth_low"]), (ch["discount_high_value"],ch["growth_high"])):
        operating = profit*(1+growth)*ch["mature_payout"]/(rate-growth)
        cash = net_finance*((1+c["net_financial_yield"])/(1+rate))**ch["cash_access_years"]
        values.append((operating+cash)/shares)
    return [round(v,4) for v in values]


def calculate(data):
    assert available(10,2,6,9) == 6 and legal(-1,2,0,4) == (.9,.1)
    assert holder_value([1,1],10,0) == 12 and isclose(holder_value([1],11,.1), 12/1.1)
    cases = {name:run_path(data,name) for name in data["paths"]}
    base, low, high = [cases[k] for k in ("base","base_low","base_high")]
    assert low["dps"] == base["dps"] == high["dps"]
    anchors = {k:round(cases[k]["value"],4) for k in ("structural_bear","cyclical_bear","base_low","base_high","bull")}
    assert list(anchors.values()) == sorted(anchors.values())
    horizon = "未来五年分红逐年折现，第五年终值来自第六年以后的可付普通股现金；渠道、投资、融资及母子分配约束随情景变化。"
    vr = dict(currency="CNY",low=anchors["base_low"],high=anchors["base_high"])
    rm = dict(schema_version=1,method="annual_common_equity_irr_v1",currency="CNY",model_as_of=data["information_cutoff"],
              base_case_distributions_per_share=[round(v,6) for v in base["dps"]],
              base_case_terminal_equity_value_range_per_share={"year_5":{"low":round(low["terminal"],6),"high":round(high["terminal"],6)}})
    aux = channel_crosscheck(data)
    valuation_note = (f"主方法按品类收入、投入和实际可付股息折现，基准两端人民币名义折现率9%和8%，"
                      f"对应每股{vr['low']:.2f}—{vr['high']:.2f}元。独立经销产出与成熟盈利资本化为{aux[0]:.2f}—{aux[1]:.2f}元。")
    return_note = "五年按上年归母盈利的80%及可用余款的5%预算，受经营与募资用途、子公司上划、母公司留存利润约束。逐年按实际享权股数计算税前分红，回购已扣现金并联动股数，第五年终值仅含其后可付股息。"
    summary = {k:dict(rate=v["rate"],terminal_pv_share=round(v["terminal_share"],4),
                      first_sales=round(v["first"][0]["sales"],4),year5_sales=round(v["first"][-1]["sales"],4)) for k,v in cases.items()}
    return dict(symbol=data["symbol"],report_period=data["report_period"],value_range=vr,return_model=rm,
                scenarios=dict(currency="CNY",**anchors,horizon_note=horizon),valuation_note=valuation_note,
                return_model_note=return_note,secondary_range=aux,opening_bridge={k:round(v,10) for k,v in opening(data).items()},path_summary=summary,
                base_first_five=[{k:round(v,5) for k,v in row.items()} for row in base["first"]])


if __name__ == "__main__":
    source = Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(calculate(json.loads(source.read_text(encoding="utf-8"))),ensure_ascii=False,indent=2,allow_nan=False))
