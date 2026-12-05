"""纽威股份普通股现金预算。金额为人民币亿元，股数为亿股。"""
import copy
import json
from math import isclose
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INPUT = ROOT / "2026-Q3-input.json"
OUTPUT = ROOT / "2026-Q3-output.json"


def opening(data):
    a = data["actual"]
    sales = a["revenue_2025"] - a["revenue_9m_prior"] + a["revenue_9m"]
    working = sum(a[key] for key in ("receivables", "notes_receivable", "receivables_financing",
                                     "inventory", "contract_assets", "prepayments"))
    working -= a["supplier_payables"] + a["supplier_notes"] + a["customer_advances"]
    common = 1 - a["minority_equity"] / a["total_equity"]
    liquid = (a["cash_equivalents"] + a["treasury_products"]) * common
    parent_ratio = (a["parent_cash_h1"] + a["parent_treasury_h1"]) / (a["group_money_h1"] + a["group_treasury_h1"])
    refund = sum(n * price for n, price in a["cancellations"]) / 1e8
    parent_cash = liquid * parent_ratio - a["dividend_paid_oct"] - refund
    debt = (a["short_debt"] + a["lease_current"] + a["lease_long"]) * common
    shares = (a["registered_shares"] - sum(n for n, _ in a["cancellations"])) / 1e8
    return dict(sales=sales, wc=working, common=common, debt=debt, shares=shares,
                cash=[parent_cash, liquid * (1-parent_ratio)], refund=refund)


def present_value(distributions, terminal, rate):
    return sum(d/(1+rate)**t for t,d in enumerate(distributions, 1)) + terminal/(1+rate)**len(distributions)


def path(data, case, rate):
    start = opening(data)
    a, op = data["actual"], data["operating_assumptions"]
    projects = list(data["projects"].values())
    common, shares = start["common"], start["shares"]
    cash = start["cash"][:]
    debt = [start["debt"]*op["parent_share_debt"], start["debt"]*(1-op["parent_share_debt"])]
    original_debt = debt[:]
    retained = a["parent_retained_h1"] + (a["common_profit_9m"]-a["common_profit_h1"]) * op["parent_share_legacy"] - a["dividend_paid_oct"]
    subsidiary_retained = 0.0  # 未逐家披露期初法定留存，首次上划只依赖预测期新增利润。
    reserve = a["parent_statutory_reserve"]
    legacy = start["sales"]
    previous_sales = [0.0] * len(projects)
    lag = 0.0
    rows = []
    for year in range(1, 11):
        idx = min(year-1, 4)
        growth = case["legacy_growth"][idx]
        if year > 5:
            growth += (case["terminal_g"] - growth) * (year-5)/5
        new_legacy = legacy * (1 + growth)
        legacy_change = new_legacy - legacy
        project_sales = ([target*case["ramp"][idx] for target in case["y5_project_sales"]]
                         if year <= 5 else [v*(1+growth) for v in previous_sales])
        sales = new_legacy + sum(project_sales)
        share = op["parent_share_legacy"]
        proportional = [share, 1-share]
        sales_by_entity = [new_legacy * common * v for v in proportional]
        earnings = [v*case["legacy_margin"][idx] for v in sales_by_entity]
        if year == 1:
            lag_level = case["cash_drag_first_two"][0]
        elif year <= 2 or case["terminal_g"] <= 0.005:
            lag_level = sum(case["cash_drag_first_two"])
        else:
            lag_level = sum(case["cash_drag_first_two"]) * max(0, (5-year)/3)
        legacy_wc = (legacy_change*start["wc"]/start["sales"] * case["wc_multiplier"] *
                     (1 if legacy_change >= 0 else 0.4) + lag_level - lag) * common
        wc = [legacy_wc*v for v in proportional]
        new_pp = [max(0, legacy_change) * op["incremental_fixed_ratio"] * common*v for v in proportional]
        for j, project in enumerate(projects):
            entity = 0 if project["parent"] else 1
            sales_by_entity[entity] += project_sales[j]
            ramp_penalty = [0.10, 0.065, 0.035, 0.015, 0][idx]
            earnings[entity] += project_sales[j] * (case["project_margin"] - ramp_penalty)
            delta = project_sales[j] - previous_sales[j]
            wc[entity] += delta * project["wc_ratio"] * case["wc_multiplier"]
            if year <= 5:
                unpaid = project["fixed_budget"] - project["estimated_already_paid"]
                new_pp[entity] += unpaid * project["payment_weights"][idx] * case["fixed_multiplier"]
            else:
                new_pp[entity] += delta * op["incremental_fixed_ratio"]
        cash_before, debt_before = sum(cash), sum(debt)
        interest = [v*case["funding_rate"]*(1-op["tax"]) for v in debt]
        profit = [e-i for e,i in zip(earnings, interest)]
        maintenance = [s*op["maintenance_above_depreciation_ratio"] for s in sales_by_entity]
        free = [profit[k]-wc[k]-new_pp[k]-maintenance[k] for k in range(2)]
        cash = [cash[k]+free[k] for k in range(2)]
        floors = [s*op["cash_floor_ratio"] for s in sales_by_entity]
        # 已批准的孙公司资本需要优先由母公司补足。集团内部资金流相抵。
        injection = min(max(0, cash[0]-floors[0]), max(0, floors[1]-cash[1]))
        cash[0] -= injection
        cash[1] += injection
        borrowing = 0.0
        for k in range(2):
            due = original_debt[k]*op["debt_repayment_weights"][idx] if year<=3 else debt[k]
            repayment = min(debt[k], due, max(0, cash[k]-floors[k]))
            draw = max(0, floors[k]-cash[k])
            debt[k] += draw-repayment
            cash[k] += draw-repayment
            borrowing += draw
        # 上划以当年子企业收益为限，后五年逐步释放历史留存中的可动用余额。
        sub_release = max(0, cash[1]-floors[1]-max(0,profit[1])) * (0.25 if year>5 else 0)
        subsidiary_retained += profit[1] - 0.10*max(0,profit[1]+min(0,subsidiary_retained))
        upstream = min(max(0,subsidiary_retained),max(0,cash[1]-floors[1]), case["upstream"]*max(0,profit[1])+sub_release)
        subsidiary_retained -= upstream
        cash[1] -= upstream
        cash[0] += upstream
        legal_profit = profit[0]+upstream
        provision = min(max(0,shares*0.5-reserve), 0.1*max(0,legal_profit+min(0,retained)))
        reserve += provision
        retained += legal_profit-provision
        parent_release = max(0,cash[0]-floors[0]-max(0,sum(profit))) * (0.25 if year>5 else 0)
        target = case["payout"]*max(0,sum(profit))+parent_release
        dividend = min(max(0,retained),max(0,cash[0]-floors[0]),target) if borrowing<1e-9 else 0
        cash[0] -= dividend
        retained -= dividend
        assert isclose(sum(cash)-cash_before, sum(free)+sum(debt)-debt_before-dividend, abs_tol=1e-8)
        assert all(c >= f-1e-8 for c,f in zip(cash,floors))
        rows.append(dict(sales=sales, legacy=new_legacy, project_sales=sum(project_sales), profit=sum(profit),
                         operating_profit=sum(earnings), net_fixed=sum(new_pp), delta_wc=sum(wc), maintain=sum(maintenance),
                         dividend=dividend/shares, cash=sum(cash), debt=sum(debt), upstream=upstream,
                         borrowed=borrowing, common_sales=sum(sales_by_entity)))
        legacy, previous_sales, lag = new_legacy, project_sales, lag_level

    # 明确的稳态首年，维护资本超过折旧、成长固定资本与周转、必要现金同时收费。
    g = case["terminal_g"]
    last = rows[-1]
    steady_wc = (legacy*common*start["wc"]/start["sales"] +
                 sum(s*p["wc_ratio"] for s,p in zip(previous_sales,projects))) * case["wc_multiplier"]
    reinvest = g*(steady_wc + last["common_sales"]*(op["incremental_fixed_ratio"]+op["cash_floor_ratio"]))
    cash11 = (last["operating_profit"]-last["maintain"])*(1+g)-reinvest
    excess = sum(cash) - sum(floors) - sum(debt)
    year10 = (cash11/(rate-g)+excess)/shares
    divs = [r["dividend"] for r in rows]
    year5 = present_value(divs[5:],year10,rate)
    value = present_value(divs[:5],year5,rate)
    assert isclose(value,present_value(divs,year10,rate),rel_tol=1e-12)
    invested = sum(r["net_fixed"]+r["delta_wc"] for r in rows[1:5])
    invested += (rows[4]["common_sales"]-rows[0]["common_sales"]) * op["cash_floor_ratio"]
    delta_return = (rows[4]["operating_profit"]-rows[0]["operating_profit"])/invested if invested>0 else None
    return dict(value=value,terminal=year5,divs=divs[:5],rows=rows[:5],
                terminal_weight=year5/(1+rate)**5/value,incremental_return=delta_return,
                after_year10_cash=cash11,year10_other_net=excess)


def auxiliary(data, endpoint):
    start, op = opening(data), data["operating_assumptions"]
    spec = data["auxiliary"][endpoint]
    sales, rate = spec["normalized_sales"],spec["cap_rate"]
    existing = sales*(spec["normalized_ebit_margin"]*(1-op["tax"])-op["maintenance_above_depreciation_ratio"])*start["common"]
    committed = sum(p["fixed_budget"]-p["estimated_already_paid"] for p in data["projects"].values())
    excess = sum(start["cash"])-start["debt"]-start["sales"]*start["common"]*op["cash_floor_ratio"]
    projects = spec["mature_incremental_after_tax_cash"]/rate/(1+rate)**spec["delay"]
    return (existing/rate+excess-committed-data["auxiliary"]["project_wc"]+projects)/start["shares"]


def run(data):
    op, cases = data["operating_assumptions"], data["paths"]
    # 同一现值函数的无增长手算：连续年付1元，末年除息终值10元，10%折现得10元。
    assert isclose(present_value([1]*5,10,0.10),10,abs_tol=1e-12)
    for p in data["projects"].values():
        assert isclose(sum(p["payment_weights"]),1.0)
    paths = {k: path(data,v,v["rate"]) for k,v in cases.items()}
    base = cases["base"]
    lo = path(data,base,op["equity_rate_base_low"])
    hi = path(data,base,op["equity_rate_base_high"])
    assert lo["divs"] == hi["divs"]
    values = [round(x["value"],2) for x in (paths["structural_bear"],paths["cyclical_bear"],lo,hi,paths["bull"])]
    assert values == sorted(values) and min(values)>0
    scenarios = dict(zip(("structural_bear","cyclical_bear","base_low","base_high","bull"),values))
    scenarios.update(currency="CNY",horizon_note="截止日普通股价值。四条路径逐年调整订单交付、税后经营率、营运资金、建设成本、融资利率及母子公司实际付款；基准两端共享前五年股息，按11%和10%贯穿各自期限。")
    value_range = dict(low=values[2],high=values[3],currency="CNY")
    rm = dict(schema_version=1,method="annual_common_equity_irr_v1",currency="CNY",model_as_of=data["as_of"],
              base_case_distributions_per_share=[round(v,8) for v in lo["divs"]],
              base_case_terminal_equity_value_range_per_share={"year_5":{"low":round(lo["terminal"],8),"high":round(hi["terminal"],8)}})
    aux = [round(auxiliary(data,k),2) for k in ("low","high")]
    notes = f"主法按母公司可支付的普通股分配、第六至十年过渡及其后正常化现金折现，两端股权折现率为11%和10%，永续名义增长2.3%。辅助无增长盈利能力法估值{aux[0]:.2f}—{aux[1]:.2f}元，单列三项扩产的剩余投入和延迟收益。"
    ret = f"五年分配为运营周转、项目付款、债务与母公司法定留存约束后的每股普通股现金；2026年10月已付0.42元剔除。第五年末每股{lo['terminal']:.2f}—{hi['terminal']:.2f}元来自后续现金流与剩余金融权益；基准低、高端分别以11%、10%贯穿前五年和续期。"
    stress = {}
    for label,field,change in (("legacy_margin_minus_2pt","legacy_margin",-0.02),("sales_project_minus_25pct","y5_project_sales",-0.25),
                               ("wc_plus_20pct","wc_multiplier",0.20),("funding_plus_2pt","funding_rate",0.02)):
        altered = copy.deepcopy(base)
        if field=="legacy_margin":
            altered[field]=[m+change for m in base[field]]
        elif field=="y5_project_sales":
            altered[field]=[s*(1+change) for s in base[field]]
        else:
            altered[field] += change
        stress[label]=round(path(data,altered,base["rate"])["value"],2)
    # 重庆权益、工程重叠和短贷滚续分别检验，轻微尾差不并入核心区间。
    less_cq = copy.deepcopy(base)
    less_cq["y5_project_sales"][2] *= 0.6
    stress["chongqing_60pct_sales_full_fixed"] = round(path(data,less_cq,base["rate"])["value"],2)
    earlier = copy.deepcopy(data)
    for p in earlier["projects"].values():
        p["estimated_already_paid"] = 0
    stress["all_announced_fixed_unpaid"] = round(path(earlier,base,base["rate"])["value"],2)
    stress["extra_unmatched_h1_commitment_per_share_max"] = round(data["actual"]["capex_commitments_h1"]/opening(data)["shares"],2)
    # 立即无续借时先暂停分红，两主体可合并动用富余现金的首年资金缺口下界。
    first = lo["rows"][0]
    first_operating = first["profit"]-first["maintain"]-first["net_fixed"]-first["delta_wc"]
    unfinanced_gap = opening(data)["debt"]+first["common_sales"]*op["cash_floor_ratio"]-sum(opening(data)["cash"])-first_operating
    stress["full_repayment_year1_group_gap"] = round(max(0,unfinanced_gap),3)
    results = dict(symbol=data["symbol"],report_period=data["report_period"],value_range=value_range,return_model=rm,
                   scenarios=scenarios,valuation_note=notes,return_model_note=ret,auxiliary_epv=aux,
                   base_midpoint=round(paths["base"]["value"],4),base_projection=[{k:round(v,4) for k,v in row.items()} for row in lo["rows"]],
                   diagnostics={name:{k:round(r[k],4) if r[k] is not None else None for k in ("value","terminal_weight","incremental_return")} for name,r in paths.items()},
                   sensitivity=stress,opening={k:round(v,5) for k,v in opening(data).items() if isinstance(v,float)})
    for rate,terminal,target in zip((op["equity_rate_base_low"],op["equity_rate_base_high"]),
                                    rm["base_case_terminal_equity_value_range_per_share"]["year_5"].values(),values[2:4]):
        assert abs(present_value(rm["base_case_distributions_per_share"],terminal,rate)-target) <= 0.00501
    return results


if __name__ == "__main__":
    OUTPUT.write_text(json.dumps(run(json.loads(INPUT.read_text())),ensure_ascii=False,indent=2)+"\n")
