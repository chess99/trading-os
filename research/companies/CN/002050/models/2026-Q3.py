"""三花智控的普通股现金模型。将本文件和同名 -input.json 放在同一目录后运行。"""
import json
from math import isclose
from pathlib import Path


def bridge(data):
    a, h = data["actual"], data["assumptions"]
    starting_sales = a["nine_month_revenue"] + a["prior_fourth_revenue"]
    issued = a["a_shares"] + a["h_shares"]
    debt = sum(a[k] for k in ["short_debt", "current_maturities", "long_debt", "leases"])
    repurchased = a["nov5_buy_total"] + a["nov20_buy"] + a["nov24_buy"]
    after_quarter = repurchased - a["sept_buy_total"]
    reserved_future = a["repurchase_limit"] - repurchased
    assert isclose(after_quarter + reserved_future, a["repurchase_limit"] - a["sept_buy_total"])
    floor = starting_sales * h["cash_floor_share"]
    # 先分配合并金融净头寸中的少数权益，再扣仅由上市主体承担的股利和激励付款。
    common_net_cash = (a["cash_and_deposits"] + a["marketable_investments"] - debt - floor) * (1 - a["minority_fraction"])
    common_net_cash -= after_quarter + reserved_future + a["old_dividend_payable"] + a["refund"] + h["extra_legacy_obligations"]
    return dict(shares=issued - a["eligible_cancel"], opening_sales=starting_sales, opening_cash=common_net_cash,
                treasury_shares=a["treasury"], issued_shares=issued, debt=debt, operating_cash_floor=floor,
                legal_opening=a["h1_parent_retained"] - a["interim_dps"] * a["eligible_interim_shares"],
                new_buybacks=after_quarter, available_buyback_budget=reserved_future)


def explicit_period(data, opening, case):
    a, h = data["actual"], data["assumptions"]
    common = 1 - a["minority_fraction"]
    revenue = opening["opening_sales"]
    cooling = revenue * a["h1_cooling_share"]
    automotive = revenue - cooling
    cash, legal, cash_floor = opening["opening_cash"], opening["legal_opening"], opening["operating_cash_floor"]
    parent_cash = 0.0  # 母公司存量现金含专项募集资金，前五年派息只动用新增资金。
    rows = []
    for year in range(5):
        cooling *= 1 + case["cooling_growth"][year]
        automotive *= 1 + case["automotive_growth"][year]
        sales = cooling + automotive
        nopat = sales * case["ebit_margin"][year] * (1 - h["tax"])
        capex = sales * case["capex_share"][year]
        depreciation = sales * case["da_share"][year]
        if year < len(h["earmark_use"]):
            fraction = h["earmark_use"][year]
            assert sales * h["rd_share"] >= a["remaining_ipo_rd"] * fraction
            assert capex >= a["remaining_ipo_investment"] * fraction
        # 下行情景假设存货与应收消化缓慢，缩量时周转资本仅按一半速度回收。
        sales_change = sales - revenue
        working_increase = case["incremental_working_capital_share"] * (sales_change if sales_change >= 0 else sales_change * .5)
        next_floor = max(cash_floor, sales * h["cash_floor_share"])
        capital = (capex - depreciation + working_increase + next_floor - cash_floor) * common
        operating_earnings = nopat * common
        free_cash = operating_earnings - capital
        parent_share = h["parent_standalone_profit_share"]
        upstream = min(operating_earnings * (1 - parent_share) * case["upstream_profit_share"],
                       max(0., free_cash) * (1 - parent_share))
        parent_income = operating_earnings * parent_share + upstream
        parent_cash += free_cash * parent_share + upstream
        legal += (1 - h["legal_retention"]) * parent_income
        dividend = max(0., min(operating_earnings * case["dividend_target"], legal, parent_cash,
                               max(0., free_cash) * h["free_cash_payout_cap"]))
        parent_cash -= dividend
        interest = cash * h["deposit_return"]
        following_cash = cash + interest + free_cash - dividend
        legal -= dividend
        assert following_cash >= 0 and legal >= -1e-10 and parent_cash >= -1e-10
        assert isclose(following_cash - cash + dividend, interest + operating_earnings - capital)
        rows.append(dict(sales=sales, operating_earnings=operating_earnings, capex=capex, net_investment=capital,
                         depreciation=depreciation, added_working_capital=working_increase, free_cash=free_cash,
                         dividend=dividend, end_cash=following_cash, parent_retained=legal, upstream_cash=upstream, parent_cash=parent_cash))
        revenue, cash, cash_floor = sales, following_cash, next_floor
    return rows


def present_value(distributions, terminal, rate):
    return sum(v / (1 + rate)**t for t, v in enumerate(distributions, 1)) + terminal / (1 + rate)**len(distributions)


def continuation(earnings, case, rate):
    growth, roic = case["transition_growth"], case["transition_roic"]
    steady_g, steady_roic = case["steady_growth"], case["steady_roic"]
    assert rate > steady_g and growth < roic and steady_g < steady_roic
    flows = []
    for t in range(5):
        earnings *= 1 + growth
        next_growth, next_roic = (growth, roic) if t < 4 else (steady_g, steady_roic)
        flows.append(earnings * (1 - next_growth / next_roic))
    terminal = earnings * (1 + steady_g) * (1 - steady_g / steady_roic) / (rate - steady_g)
    return present_value(flows, terminal, rate) / (1 + rate)**case["remittance_lag"]


def release_value(balance, years, interest, rate):
    tranche = balance / years
    payments = []
    for _ in range(years):
        payments.append(tranche + interest * balance)
        balance -= tranche
    assert abs(balance) < 1e-7
    return present_value(payments, 0, rate)


def evaluate(data, opening, case):
    rows = explicit_period(data, opening, case)
    shares = opening["shares"]
    distributions = [r["dividend"] / shares for r in rows]
    final = rows[-1]
    results = []
    for rate, multiple in zip(case["discount_rates"], case["terminal_earnings_multiples"], strict=True):
        cash_value = release_value(final["end_cash"], case["financial_release_years"], data["assumptions"]["deposit_return"], rate)
        operations = continuation(final["operating_earnings"], case, rate)
        terminal = (operations + cash_value) / shares
        value = present_value(distributions, terminal, rate)
        # 对照倍数针对企业经营权益，已吸收未来融资、留存与股利上划摩擦。
        alternative = (multiple * final["operating_earnings"] + cash_value) / shares
        results.append(dict(rate=rate, operating_claim_at_y5=operations, financial_claim_at_y5=cash_value,
                            terminal_per_share=terminal, today=value, terminal_pv_share=terminal / (1+rate)**5 / value,
                            alternative_today=present_value(distributions, alternative, rate)))
    invested = sum(r["net_investment"] for r in rows[1:])
    paired_return = (rows[-1]["operating_earnings"]-rows[0]["operating_earnings"]) / invested if invested else None
    return dict(years=rows, distributions=distributions, endpoints=results, paired_return=paired_return)


def build(data):
    # 静态手算：三年各收1元、期末另收10元，折现率10%得到10元；无增长永续12元/10%=120元。
    assert isclose(present_value([1]*3, 10, .1), 10)
    assert isclose(continuation(12, dict(transition_growth=0,transition_roic=.15,steady_growth=0,steady_roic=.15,remittance_lag=0), .1), 120)
    assert isclose(release_value(10, 2, 0, 0), 10)
    opening = bridge(data)
    cases = {name:evaluate(data,opening,case) for name,case in data["path"].items()}
    base = cases["base"]
    lo, hi = base["endpoints"]
    anchors = [cases["structural_bear"]["endpoints"][0]["today"], cases["cyclical_bear"]["endpoints"][0]["today"],
               lo["today"], hi["today"], cases["bull"]["endpoints"][0]["today"]]
    assert anchors == sorted(anchors) and anchors[0] >= 0
    ranges = dict(low=round(anchors[2],2),high=round(anchors[3],2),currency="CNY")
    horizon = "同一普通股权益从五年预算折现至资料日。结构受损压低长期回报并延缓汇回，周期低谷先负增长后修复，较乐观路径同时加大产能和营运投入。"
    scenarios = dict(currency="CNY", **dict(zip(["structural_bear","cyclical_bear","base_low","base_high","bull"], map(lambda v:round(v,2),anchors))), horizon_note=horizon)
    holder=dict(schema_version=1,method="annual_common_equity_irr_v1",currency="CNY",model_as_of=data["cutoff"],
                base_case_distributions_per_share=base["distributions"],
                base_case_terminal_equity_value_range_per_share=dict(year_5=dict(low=lo["terminal_per_share"],high=hi["terminal_per_share"])))
    return dict(symbol=data["symbol"],report_period=data["period"],value_range=ranges,return_model=holder,scenarios=scenarios,
                valuation_note=f"以普通股现金折现为主，按{lo['rate']:.1%}至{hi['rate']:.1%}折算同一基准。第五年正常经营盈利资本化对照为{lo['alternative_today']:.2f}—{hi['alternative_today']:.2f}元，核心只采用现金折现。",
                return_model_note="五年分红受普通股自由现金、母公司利润和子公司上划预算约束。第五年终值合计过渡期及稳态经营现金和分期释放的净金融权益，已扣已派分红。分母包括可能重授的全部库存股，另扣已批准退款注销股份。",
                starting_bridge=opening,operating_paths=cases)


if __name__ == "__main__":
    folder=Path(__file__).resolve().parent
    data=json.loads((folder / "2026-Q3-input.json").read_text())
    result=build(data)
    (folder / "2026-Q3-output.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
