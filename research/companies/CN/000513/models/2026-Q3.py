"""丽珠集团普通股现金分配与终值。与同目录输入放在一起，运行 python 2026-Q3.py。"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def present_value(payments, terminal, rate):
    return sum(payment / (1 + rate) ** year for year, payment in enumerate(payments, 1)) + terminal / (1 + rate) ** len(payments)


def opening(data):
    facts, budget = data["facts"], data["bridge_budget"]
    claims = (facts["sept_dividends_payable"] + facts["q3_dividend"] + facts["nov_xinbeijiang_payment"]
              + facts["aug_xinbeijiang_settlement_uncertainty"])
    return {
        "cash": facts["cash_equivalents"] - claims - budget["minority_cash_reserve"] - budget["group_working_cash"],
        "parent": budget["parent_cash_at_september_estimate"] - claims - budget["parent_working_cash"],
        "debt": sum(facts["interest_bearing_items"]),
        "legal": facts["retained_parent"] - facts["q3_dividend"],
        "group_legal": facts["retained_group"] - facts["q3_dividend"],
    }


def attribution(data):
    sources = data["bridge_budget"]["profit_sources"]
    assert abs(sum(item["weight"] for item in sources.values()) - 1) < 1e-9
    return sum(item["weight"] * item["ownership"] for item in sources.values())


def run(data, name, **override):
    base, facts = data["base"], data["facts"]
    p = dict(data["paths"][name], **override)
    rate, growth = p["discount"], p["growth"]
    owner_share = attribution(data)
    shares = facts["shares"] / 1e8
    net = opening(data)
    cash, parent, debt = net["cash"], net["parent"], net["debt"]
    legal, group_legal = net["legal"], net["group_legal"]
    # 已确认历史留存收益这一法定上限独立于实际现金。备付母公司跨层认缴款为内部搬移，
    # 生物平台实际对外亏损逐年入账；已由母公司先行备付的部分逐年抵扣实际调用。
    prepaid_bio = 0
    rows = []
    shareholders_cash = []
    prior_payments = 0
    release_pool = max(0, cash-parent) * p["accessible_sub_cash"]
    for i in range(5):
        sales = base["revenue"][i] * p["sales_factors"][i]
        margin = base["gross_margin"][i] + p["gross_delta"]
        selling = base["selling_ratio"][i] + p["selling_delta"]
        ebit = sales * (margin - selling - base["rd_ratio"][i] - base["admin_and_levies"])
        operating_after_tax = ebit * (1 - data["bridge_budget"]["group_income_tax"])
        bio_loss = base["bio_loss"][i] * p["bio_loss_factor"]
        # 税后集团经营利润已经包含生物亏损。加回、分摊正收益、再扣全部亏损。
        profitable = operating_after_tax + bio_loss
        owner_profit = profitable * owner_share - bio_loss
        imp = data["bridge_budget"]["profit_sources"]["imexpharm"]
        foreign_friction = profitable * imp["weight"] * imp["ownership"] * p["upstream"] * 0.05
        investment = (base["net_physical_capital"][i] + base["capitalized_rd"][i]
                      + base["working_capital"][i] + p["extra_invest"][i])
        old_pay = base["legacy_promotion_cash"][i] * p["legacy_factor"]
        interest = debt * p["interest"]
        principal = min(debt, net["debt"] * p["debt_fraction"])
        operating_cash = owner_profit - investment - old_pay - interest - foreign_friction
        opening_cash = cash
        cash += operating_cash - principal
        debt -= principal
        subscription = facts["h1_unpaid_bio_subscription"] if i == 0 else 0
        prepaid_bio += subscription
        used = min(prepaid_bio, bio_loss)
        prepaid_bio -= used
        # 上划率作用于成熟业务扣除资本、旧费用及融资成本后的现金；母公司承担生物资金。
        received = max(0, operating_cash + bio_loss - principal) * p["upstream"]
        parent += received - subscription - (bio_loss - used)
        # 已宣可供分配利润的保守年度增量以成熟来源实际现金为限，排除已计入期初的旧收益。
        legal += received - bio_loss
        group_legal += owner_profit - interest
        ordinary = max(0, owner_profit - interest) * p["post_plan_payout"]
        target = max(facts["plan_minimum_2027_2028"], facts["plan_profit_ratio"] * (owner_profit - interest)) if i < 2 and p["plan_active"] else ordinary
        # 可上划旧现金的规模另受期初母子现金差额、年度额度和集团剩余资金约束。
        # 可由收回已宣金额或偿付母公司债权实现；不据此再创造法定利润。
        legacy_release = min(max(0, target - parent), release_pool, p["legacy_upstream_limits"][i],
                             max(0, cash-parent))
        parent += legacy_release
        release_pool -= legacy_release
        paid = min(target, max(0, cash), max(0, parent), max(0, legal), max(0, group_legal))
        cash -= paid
        parent -= paid
        legal -= paid
        group_legal -= paid
        prior_payments += paid
        shareholders_cash.append(paid / shares)
        assert min(cash, parent, debt) >= -1e-8, (name, i + 1, cash, parent, debt)
        assert abs(opening_cash + operating_cash - principal - paid - cash) < 1e-8
        rows.append(dict(year=i+1, revenue=sales, owner_operating_profit=owner_profit, operating_cash=operating_cash,
                         investment=investment, debt_service=principal+interest, parent_received=received, legacy_cash_upstream=legacy_release,
                         group_available_cash=cash, parent_available_cash=parent, parent_legal=legal, gross_dividend=paid))
    # 第六年起收益以新增投入所能支撑的速度增长。利息在五年内扣除，剩余债务在TV5中清偿。
    steady_cash = owner_profit * (1 + growth) * (1 - growth / p["return_on_new_capital"]) - foreign_friction * (1 + growth)
    cash_timing = p["upstream"] + (1 - p["upstream"]) / (1 + rate) ** p["remit_years"]
    operating_terminal = steady_cash / (rate - growth) * cash_timing
    realizations = [facts["portfolio_equity"], facts["portfolio_associates"]]
    financial_terminal = sum(book * recovery / (1 + rate) ** (year - 5)
                             for book, recovery, year in zip(realizations, p["asset_recovery"], p["asset_years"]))
    # 期末母公司可支配部分按面值，滞留在经营子公司的超额部分按移交时间折现。
    immediate = min(cash, parent, legal, group_legal)
    releasable_cash = immediate + (cash - immediate) / (1 + rate) ** p["remit_years"]
    terminal = (operating_terminal + financial_terminal + releasable_cash - debt) / shares
    current = present_value(shareholders_cash, terminal, rate)
    assert abs(prior_payments - sum(shareholders_cash) * shares) < 1e-8
    return dict(value=current, dps=shareholders_cash, terminal=terminal, terminal_weight=terminal / (1+rate)**5/current,
                rate=rate, terminal_operating=operating_terminal, terminal_financial=financial_terminal,
                terminal_cash=releasable_cash, terminal_debt=debt, next_owner_cash=steady_cash, years=rows)


def crosscheck(data, high):
    facts, a = data["facts"], data["cash_crosscheck"]
    p = data["paths"]["base"]
    i = int(high)
    rate = a["cash_required_return_range"][1-i]
    growth = a["near_term_normalized_cash_growth"][i]
    stable = a["terminal_growth"][i]
    release = a["working_cash_release_9m_range"][1-i]
    maintenance = a["annual_total_maintenance_capex_range"][1-i]
    mature_cash = ((facts["cfo_9m"] - release) * 4/3 - maintenance - a["year1_cash_financial_income_excluded"]) * attribution(data)
    # 正常经营现金另扣前进期增长留存，历史经营现金未含本金买卖；净现金与非经营投资各加一次。
    capital_return = data["core_bounds"]["high" if high else "low"]["return_on_new_capital"]
    cashflows = [mature_cash*(1+growth)**n*(1-growth/capital_return) for n in range(5)]
    terminal = mature_cash*(1+growth)**4*(1+stable)*(1-stable/capital_return)/(rate-stable)
    open_net = opening(data)
    investment_value = sum(book*recover/(1+rate)**year for book,recover,year in
                           zip([facts["portfolio_equity"],facts["portfolio_associates"]],p["asset_recovery"],p["asset_years"]))
    # 经营现金流量表的融资利息归入筹资；未来生物尾部损失及旧推广结算单列为普通股净额。
    extra_bio = (1 - attribution(data)) * sum(v/(1+rate)**(n+1) for n,v in enumerate(data["base"]["bio_loss"]))
    old = sum(v/(1+rate)**(n+1) for n,v in enumerate(data["base"]["legacy_promotion_cash"]))
    total = present_value(cashflows,terminal,rate) + open_net["cash"]-open_net["debt"]+investment_value-extra_bio-old
    return total / (facts["shares"] / 1e8)


def main():
    data = json.loads((HERE/"2026-Q3-input.json").read_text())
    assert data["facts"]["a_shares"] + data["facts"]["h_shares"] == data["facts"]["shares"]
    assert abs(present_value([1,1],10,0.10) - (1/1.1 + 11/1.21)) < 1e-12
    low, high = [run(data,"base",**data["core_bounds"][end]) for end in ("low","high")]
    assert low["dps"] == high["dps"]
    scenarios = {k:round(run(data, path)["value"],2) for k,path in
                 [("structural_bear","structural"),("cyclical_bear","cyclical"),("bull","bull")]}
    scenarios.update(currency="CNY", base_low=round(low["value"],2), base_high=round(high["value"],2),
                     horizon_note="以当前每股价值列示。五年内各路径分别改变制剂净收入、推广负担、资本占用、母公司现金上划与偿债；结构受损路径的经营收益长期零增长。")
    ordered=[scenarios[k] for k in ("structural_bear","cyclical_bear","base_low","base_high","bull")]
    assert ordered == sorted(ordered)
    dps=[round(x,5) for x in low["dps"]]
    tv={"low":round(low["terminal"],5),"high":round(high["terminal"],5)}
    for k, r in [("low",low),("high",high)]:
        assert abs(present_value(dps,tv[k],r["rate"]) - scenarios["base_"+k]) < .0051
    summary=lambda x:{k:v for k,v in x.items() if k!="years"}
    result=dict(symbol=data["symbol"],report_period=data["report_period"],
                value_range=dict(low=ordered[2],high=ordered[3],currency="CNY"),
                return_model=dict(schema_version=1,method="annual_common_equity_irr_v1",currency="CNY",
                                  model_as_of=data["cutoff"],base_case_distributions_per_share=dps,
                                  base_case_terminal_equity_value_range_per_share={"year_5":tv}),
                scenarios=scenarios,
                valuation_note="以五年普通股实际分配与剩余经营权益折现为主，低端10.2%、高端9.2%。另以去除一次性周转释放的经营现金、正常资本需求及可回收金融资产复核。",
                return_model_note="按8.8791亿股计算，首两年检验2026—2028年回报规划，后续依据可持续经营利润及母公司可支付现金分配。此前已除权的中期与三季度股息全部排除。第五年末另计经营价值、剩余金融权利、可上划余款及未偿外债。",
                base_years=low["years"],opening_bridge=opening(data),base_endpoints={"low":summary(low),"high":summary(high)},
                alternative_range=[round(crosscheck(data,False),2),round(crosscheck(data,True),2)],
                paths={key:summary(run(data,key)) for key in ("structural","cyclical","bull")})
    (HERE/"2026-Q3-output.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")


if __name__ == "__main__":
    main()
