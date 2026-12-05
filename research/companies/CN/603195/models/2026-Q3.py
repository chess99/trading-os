"""公牛集团。运行 python3 2026-Q3.py；金额单位为亿元、亿股、元/股。"""
import json
from math import isclose
from pathlib import Path


ROOT = Path(__file__).resolve().parent


def present(distributions, terminal, rate):
    return sum(c / (1 + rate) ** n for n, c in enumerate(distributions, 1)) + terminal / (1 + rate) ** len(distributions)


def mature(free_cash, surplus, rate, growth, paid, release, yield_after_tax):
    """年末分出经营自由现金的一部分及存量资金利息和部分本金。"""
    assert rate > growth and 0 <= release <= 1 and 0 <= paid <= 1
    cash_factor = (yield_after_tax + release) / (rate + release)
    op_value = free_cash * (paid + (1 - paid) * cash_factor) / (rate - growth)
    return op_value + cash_factor * surplus, cash_factor


def path(f, a):
    shares = f["shares"]
    common = f["profit_common_9m"] / (f["profit_common_9m"] + f["minority_profit_9m"])
    sales = f["sales_9m"] + a["q4_sales"]
    q4_profit = a["q4_sales"] * a["q4_margin"] * (1 - a["tax"]) * common
    cash_sep = (f["cash"] + f["investments"] * (1 - a["treasury_loss"])
                - f["short_debt"] - f["long_debt"] - f["leases"]
                - f["capital_payables_h1"] - a["cash_reserve"]) * common
    q4_free = q4_profit - common * ((a["capex_first"] - a["depreciation_first"] + a["working_cash_first"]) / 4)
    surplus = (cash_sep + (q4_free + cash_sep * a["treasury_return"] / 4) * 2 / 3
               - (f["buyback_nov"] - f["buyback_sep"]))
    opening_surplus = surplus
    previous_profit = f["profit_common_9m"] + q4_profit + cash_sep * a["treasury_return"] / 4
    reserve_need = max(0.0, shares / 2 - f["statutory_reserve"])
    appropriation = min(reserve_need, (a["opening_parent_own_h2"] + a["opening_declaration"]) * 0.1)
    earnings = f["parent_retained_h1"] + a["opening_parent_own_h2"] + a["opening_declaration"] - appropriation
    # 上半年存量只使用一次。下半年自身盈利采用现金转化折扣，股利到账另入母公司资金。
    parent_cash = (f["parent_cash_and_investments_h1"] - a["parent_cash_reserve"]
                   + 0.85 * a["opening_parent_own_h2"] - (f["buyback_nov"] - f["buyback_sep"]))
    previous_declaration = a["opening_declaration"]
    old_receivable = f["parent_old_receivables_h1"]
    cumulative_capital = 0.0
    rows = []
    for idx, (growth, margin) in enumerate(zip(a["growth"], a["margin"])):
        previous_sales = sales
        sales *= 1 + growth
        profit = sales * margin * (1 - a["tax"]) * common
        scale = (1 + a["capital_inflation"]) ** idx
        capex = a["capex_first"] * scale
        depreciation = a["depreciation_first"] * scale
        wc = a["working_cash_first"] if idx == 0 else max(0, sales - previous_sales) * a["working_cash_later"]
        running_cash = max(0, sales - previous_sales) * a["cash_reserve"] / (f["sales_9m"] + a["q4_sales"])
        net_investment = (capex - depreciation + wc + running_cash) * common
        cumulative_capital += net_investment
        fcfe = profit - net_investment
        special = a["purchase_budget"] if idx == 0 else 0
        earnings_on_surplus = surplus * a["treasury_return"]
        pre_payment = surplus + fcfe + earnings_on_surplus - special
        # 支付端使用上年末母公司法定可分利润。现金保守地仅用期初余额和已排期的股利回款。
        parent_cash += previous_declaration + old_receivable
        old_receivable = 0.0
        limit = earnings
        dividend = max(0.0, min(previous_profit * a["payout_target"], earnings, parent_cash, pre_payment))
        parent_cash -= dividend
        surplus_before = surplus
        surplus = pre_payment - dividend
        own_income = profit * a["parent_own_share"] + earnings_on_surplus * 0.35
        parent_operating_cash = max(0, fcfe * a["parent_own_share"]) + earnings_on_surplus * 0.35
        sub_income = profit + earnings_on_surplus - own_income
        sub_cash = max(0, fcfe + earnings_on_surplus - parent_operating_cash - special)
        declaration = max(0.0, min(a["new_declaration_share"] * sub_income, sub_cash))
        earnings += own_income + declaration - dividend
        parent_cash += parent_operating_cash
        previous_profit = profit + earnings_on_surplus
        previous_declaration = declaration
        assert min(surplus, earnings, parent_cash) >= -1e-9 and parent_cash <= surplus + 1e-8
        assert isclose(surplus - surplus_before, fcfe + earnings_on_surplus - special - dividend, abs_tol=1e-8)
        rows.append(dict(sales=sales, op_profit=profit, investments=net_investment, capex=capex, fcfe=fcfe,
                         invested_since_open=cumulative_capital, dividend=dividend, per_share=dividend / shares,
                         surplus=surplus, declaration=declaration, parent_limit=limit, parent_free_cash=parent_cash))
    # 第6—10年渐次提高对子公司的宣派预算。先确认法定利润，次年收款，之后才向普通股支付。
    growth = a["terminal_growth"]
    transition = []
    for step in range(1, 6):
        opening_surplus_year = surplus
        sales *= 1 + growth
        profit = sales * a["terminal_margin"] * (1 - a["tax"]) * common
        fcfe = profit * (1 - growth / a["terminal_roic"])
        interest = surplus * a["treasury_return"]
        desired = a["terminal_fcfe_paid"] * fcfe + (a["terminal_principal_paid"] + a["treasury_return"]) * surplus
        weight = step / 5
        phased = (1 - weight) * rows[-1]["dividend"] * (1 + growth) ** step + weight * desired
        parent_cash += previous_declaration
        dividend = min(phased, earnings, parent_cash, surplus + fcfe + interest)
        surplus += fcfe + interest - dividend
        parent_cash -= dividend
        own_income = profit * a["parent_own_share"] + interest * 0.35
        parent_operating_cash = fcfe * a["parent_own_share"] + interest * 0.35
        parent_cash += parent_operating_cash
        retained_parent = earnings - dividend + own_income
        next_weight = min(1.0, (step + 1) / 5)
        next_desired = (a["terminal_fcfe_paid"] * fcfe * (1 + growth)
                        + (a["terminal_principal_paid"] + a["treasury_return"]) * surplus)
        next_phased = ((1 - next_weight) * rows[-1]["dividend"] * (1 + growth) ** (step + 1)
                       + next_weight * next_desired)
        # 增派可以使用本年利润和子公司历年留存；现金与归属于普通股的来源双重封顶。
        sub_income = profit + interest - own_income
        if step == 1:
            # 半年报合并留存扣母公司留存，按可实际动用的一部分估算子公司往年可分利润。
            sub_reserve = (f["group_retained_h1"] - f["parent_retained_h1"]) * a["available_sub_retained"]
        new_declaration = min(max(0, next_phased - retained_parent),
                              max(0, surplus - parent_cash), max(0, sub_reserve + sub_income))
        sub_reserve += sub_income - new_declaration
        earnings = retained_parent + new_declaration
        previous_declaration = new_declaration
        transition.append(dividend)
        assert min(surplus, parent_cash, sub_reserve, earnings) >= -1e-8
        assert isclose(surplus - opening_surplus_year, fcfe + interest - dividend, abs_tol=1e-8)
    next_fcfe = fcfe * (1 + growth)
    first_terminal_payment = a["terminal_fcfe_paid"] * next_fcfe + (a["treasury_return"] + a["terminal_principal_paid"]) * surplus
    assert first_terminal_payment <= min(earnings, parent_cash + previous_declaration) + 1e-7
    mature_equity, factor = mature(next_fcfe, surplus, a["discount"], growth, a["terminal_fcfe_paid"],
                                   a["terminal_principal_paid"], a["treasury_return"])
    terminal = present(transition, mature_equity, a["discount"]) / shares
    dividends = [r["per_share"] for r in rows]
    value = present(dividends, terminal, a["discount"])
    return dict(value=value, terminal=terminal, dividends=dividends, rows=rows, cash_factor=factor,
                initial_surplus=opening_surplus, sep_surplus=cash_sep, next_fcfe=next_fcfe, transition=transition,
                first_terminal_payment=first_terminal_payment, common=common,
                terminal_pv_share=terminal / (1 + a["discount"]) ** 5 / value)


def verify_math():
    assert isclose(present([1] * 5, 10, 0.1), 10)
    terminal, factor = mature(10, 20, 0.10, 0.02, 0.75, 0.05, 0.025)
    # 1元留存价值0.5元，经营价值为10×(0.75+0.25×0.5)/0.08。
    assert isclose(factor, 0.5) and isclose(terminal, 119.375)
    stock, flow, direct = 20, 10, 0
    for year in range(1, 701):
        direct += (0.75 * flow + 0.075 * stock) / 1.10 ** year
        stock = stock * 0.95 + 0.25 * flow
        flow *= 1.02
    assert isclose(direct, terminal)


def calculate(data):
    verify_math()
    facts, base = data["facts"], data["base"]
    results = {name: path(facts, base | changes) for name, changes in data["scenarios"].items()}
    low, high = results["base_low"], results["base_high"]
    assert low["dividends"] == high["dividends"]
    dividends = [round(x, 6) for x in low["dividends"]]
    terminals = {name: round(results["base_" + name]["terminal"], 6) for name in ("low", "high")}
    values = {k: round(results[k]["value"], 2) for k in results}
    ordered = [values[k] for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert ordered == sorted(ordered) and ordered[0] > 0
    for side in ("low", "high"):
        rate = data["scenarios"]["base_" + side]["discount"]
        assert round(present(dividends, terminals[side], rate), 2) == values["base_" + side]
    # 无特定上划时滞的成熟经营资产对照；与主法使用同一普通股归属和期初资产。
    cross = data["cross_check"]
    sales = facts["sales_9m"] + base["q4_sales"]
    cash_profit = (sales * cross["margin"] * (1 - cross["tax"])
                   + facts["depreciation_fixed_intangible_2025"] - cross["maintenance"]) * low["common"]
    cash_flow = cash_profit * (1 + cross["growth"]) * (1 - cross["growth"] / cross["roic"])
    cross_value = (cash_flow / (cross["discount"] - cross["growth"]) + low["initial_surplus"]
                   - base["purchase_budget"]) / facts["shares"]
    return_note = "前五年按母公司已形成可分利润、可动用现金及集团资金约束预计股利；第五年末按剩余经营现金、未派本金收益及逐年上划重新估值。使用18.03446亿股，低、高端年折现率9.5%、8.5%。"
    valuation_note = "主法折现普通股现金分配和第五年末持续价值。分销利润部分修复，受限于母公司上划和剩余资金低收益。辅法按正常经营现金和净金融资产资本化，衡量资金可充分调配时的价值。"
    return dict(symbol=data["symbol"], report_period=data["report_period"],
                value_range=dict(low=values["base_low"], high=values["base_high"], currency="CNY"),
                return_model=dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                                  model_as_of=data["as_of"], base_case_distributions_per_share=dividends,
                                  base_case_terminal_equity_value_range_per_share=dict(year_5=terminals)),
                valuation_note=valuation_note, return_model_note=return_note,
                scenarios=dict(currency="CNY", **values, horizon_note="均为资料日的每股现值。结构与周期路径同步改变利润、补货占款、资本开支、派息和资金回收；基准两端共享前五年股利，随后分配速度及持续经营收益不同。"),
                normalized_unrestricted_value=round(cross_value, 4),
                measures={k:dict(discount=(base | data["scenarios"][k])["discount"],
                                 opening_surplus=round(s["initial_surplus"], 3),
                                 sep_surplus=round(s["sep_surplus"], 3), terminal=round(s["terminal"], 4),
                                 terminal_pv_share=round(s["terminal_pv_share"], 4),
                                 terminal_cash_factor=round(s["cash_factor"], 4),
                                 transition_payouts=[round(v, 3) for v in s["transition"]],
                                 next_annual_fcfe=round(s["next_fcfe"], 3),
                                 first_terminal_payment=round(s["first_terminal_payment"], 3),
                                 fifth_surplus=round(s["rows"][-1]["surplus"], 3)) for k, s in results.items()},
                base_years=[{k:round(v, 4) for k, v in row.items()} for row in low["rows"]])


if __name__ == "__main__":
    inputs = json.loads((ROOT / "2026-Q3-input.json").read_text())
    output = calculate(inputs)
    (ROOT / "2026-Q3-output.json").write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
