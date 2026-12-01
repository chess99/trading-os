"""华测检测，人民币亿元 / 亿股。与同名 input.json 放在同一目录，用 Python 3 直接运行。"""
import json
from copy import deepcopy
from pathlib import Path


def pv(payments, rate):
    return sum(payment / (1 + rate) ** year for year, payment in enumerate(payments, 1))


def holder_value(dividends, terminal, rate):
    return pv(dividends, rate) + terminal / (1 + rate) ** len(dividends)


def opening_balance(facts, assumptions):
    operating_reserve = ((facts["payroll_paid_9m"] + facts["purchases_paid_9m"])
                         * assumptions["reserve_months"] / 9)
    liquid = facts["cash_equivalents"] + facts["trading_assets"] + facts["current_other_h1_wealth"]
    debt = facts["short_debt"] + facts["long_debt"] + facts["h1_current_bank_maturity"]
    common_share = facts["common_book"] / (facts["common_book"] + facts["minority_book"])
    return (liquid - operating_reserve - debt - facts["h1_acquisition_payable"]) * common_share


def explicit_years(facts, assumptions, path):
    sales = facts["sales_9m"] + facts["sales_q4_prior"]
    common_share = facts["net_profit_parent_9m"] / facts["net_profit_group_9m"]
    savings = opening_balance(facts, assumptions)
    operating_capital = facts["common_book"] - savings
    legal_profit = facts["h1_parent_distributable"] - facts["h1_dividend_paid"]
    annual = []
    for growth, margin, capex, acquisitions in zip(
            path["sales_growth"], path["margin"], path["gross_capex"], path["acquisitions"]):
        increase = sales * growth
        sales += increase
        income = sales * margin
        # 衰退期暂不假设坏账及慢收款项可以释放；增量资金包括存货、应收减应付。
        working_capital = max(0, increase) * path["working_capital_per_increment"]
        physical = sales * (capex - assumptions["own_depreciation_ratio"])
        reinvest = (physical + sales * acquisitions + working_capital) * common_share
        lease_gap = sales * assumptions["lease_gap_ratio"] * common_share
        available = income - reinvest - lease_gap
        operating_capital += reinvest
        prior_savings = savings
        savings *= 1 + assumptions["treasury_after_tax"]
        legal_profit += income * assumptions["parent_earnings_share"] * (1 - assumptions["parent_reserve_rate"])
        # 实际派息仅使用本年可到账的经营现金；存量余款留待成熟期分期归还。
        dividend = min(income * path["payout_target"],
                       max(0, available) * path["remittable_current"], legal_profit)
        legal_profit -= dividend
        savings += available - dividend
        assert savings >= 0 and legal_profit >= 0
        assert abs(savings + dividend + reinvest + lease_gap -
                   (prior_savings * (1 + assumptions["treasury_after_tax"]) + income)) < 1e-8
        annual.append(dict(sales=sales, income=income, reinvest=reinvest, lease_gap=lease_gap,
                           available=available, dividend=dividend, cash=savings, capital=operating_capital))
    return annual


def recovered_savings(savings, years, interest, cost):
    # 等额返还本金；未支付余额赚取现金利息，利息随当年本金支付。
    principal = savings / years
    flows = [principal + (savings - principal * j) * interest for j in range(years)]
    return pv(flows, cost)


def continued_value(income, path, case):
    cost, g, roi = case["cost"], case["perpetual_growth"], case["incremental_return"]
    assert cost > g and roi > g
    growth = path["transition_growth"]
    free_flows = []
    for year, profit_growth in enumerate(growth):
        income *= 1 + profit_growth
        next_growth = growth[year + 1] if year + 1 < len(growth) else g
        # 本年留存为下一年的增量利润提供资本，成熟期包括净设备、并购与周转。
        free_flows.append(income * (1 - next_growth / roi))
    steady_cash = income * (1 + g) * (1 - g / roi)
    operating_value = pv(free_flows, cost) + steady_cash / (cost - g) / (1 + cost) ** len(growth)
    # 每批新经济现金当年到账一部分，余额晚一年支付；不与第五年存量重复。
    remittance = path["remittable_current"]
    return operating_value * (remittance + (1 - remittance) / (1 + cost))


def calculate(data, case):
    facts, assumptions = data["facts"], data["assumptions"]
    path = data["paths"][case["path"]]
    annual = explicit_years(facts, assumptions, path)
    year5 = annual[-1]
    shares, cost, g = facts["shares"], case["cost"], case["perpetual_growth"]
    dividend = [row["dividend"] / shares for row in annual]
    cash_value = recovered_savings(year5["cash"], path["cash_recovery_years"],
                                   assumptions["treasury_after_tax"], cost)
    operating = continued_value(year5["income"], path, case)
    terminal = (operating + cash_value) / shares
    value = holder_value(dividend, terminal, cost)
    # 辅助法改用全部存量资本的正常化收益率，商誉仍占用普通股资本。
    remittance = path["remittable_current"]
    residual_operating = year5["capital"] * (case["mature_roe"] - g) / (cost - g)
    residual_operating *= remittance + (1 - remittance) / (1 + cost)
    secondary = holder_value(dividend, (residual_operating + cash_value) / shares, cost)
    return dict(value=value, dividends=dividend, terminal=terminal, secondary=secondary,
                cash_value_y5=cash_value, operating_value_y5=operating,
                terminal_pv_fraction=terminal / (1 + cost) ** 5 / value, annual=annual)


def main():
    prefix = Path(__file__).with_suffix("")
    data = json.loads(prefix.with_name(prefix.name + "-input.json").read_text())
    # 同一正式付款、资金回收及永续函数的手算特例。
    assert abs(holder_value([1, 1], 10, 0.10) - 10) < 1e-10
    assert abs(recovered_savings(10, 2, 0, 0) - 10) < 1e-10
    flat = {"remittable_current": 1, "transition_growth": [0] * 5}
    assert abs(continued_value(1, flat, dict(cost=.1, perpetual_growth=0, incremental_return=.1)) - 10) < 1e-10
    cases = {k: calculate(data, case) for k, case in data["valuation"].items()}
    anchors = {k: round(x["value"], 2) for k, x in cases.items()}
    ordered = [anchors[k] for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert ordered == sorted(ordered)
    lo, hi = cases["base_low"], cases["base_high"]
    assert lo["dividends"] == hi["dividends"]
    costs = {k: v["cost"] for k, v in data["valuation"].items()}
    for key, x in cases.items():
        assert abs(holder_value(x["dividends"], x["terminal"], costs[key]) - anchors[key]) <= .00501
    diagnostic = deepcopy(data)
    diagnostic["paths"]["base"]["acquisitions"] = [.0745] * 5
    # 高收购路径可能需要外部融资。资金不允许为负；以缩减股息保持预算。
    stressed = calculate(diagnostic, diagnostic["valuation"]["base_low"])
    lower_roi = dict(data["valuation"]["base_low"], incremental_return=.11)
    result = dict(symbol=data["symbol"], report_period=data["report_period"],
                  value_range=dict(low=anchors["base_low"], high=anchors["base_high"], currency="CNY"),
                  return_model=dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                                    model_as_of=data["as_of"],
                                    base_case_distributions_per_share=[round(v, 7) for v in lo["dividends"]],
                                    base_case_terminal_equity_value_range_per_share={
                                        "year_5": {"low": round(lo["terminal"], 7), "high": round(hi["terminal"], 7)}}),
                  valuation_note=data["valuation_note"], return_model_note=data["return_model_note"],
                  scenarios={"currency": "CNY", **anchors, "horizon_note": data["horizon_note"]},
                  opening_excess=round(opening_balance(data["facts"], data["assumptions"]), 4),
                  diagnostics={
                      "historical_acquisition_intensity_base_low": round(stressed["value"], 4),
                      "lower_incremental_return_base_low": round(calculate(data, lower_roi)["value"], 4)},
                  base_annual=[{k: round(v, 4) for k, v in row.items()} for row in lo["annual"]],
                  path_checks={k: {key: round(x[key], 5)
                                   for key in ("value", "terminal", "secondary", "operating_value_y5",
                                               "cash_value_y5", "terminal_pv_fraction")}
                               for k, x in cases.items()})
    prefix.with_name(prefix.name + "-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
