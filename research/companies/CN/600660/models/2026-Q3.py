"""福耀玻璃2026年三季度。与同目录 -input.json 放在一起，运行 python 2026-Q3.py。"""
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def pv(flows, rate):
    return sum(flow / (1 + rate) ** year for year, flow in enumerate(flows, 1))


def cash_year(opening_cash, operating_cash, capex, capital_service, cash_floor,
              target_dividend, legal_profit, remittable_cash):
    before_dividend = opening_cash + operating_cash - capex - capital_service
    distribution = max(0, min(target_dividend, legal_profit, remittable_cash,
                              before_dividend - cash_floor))
    close = before_dividend - distribution
    assert close >= cash_floor - 1e-8, "现金底线不足，需另建融资或减支路径"
    assert isclose(opening_cash + operating_cash, capex + capital_service + distribution + close)
    return distribution, close


def five_years(facts, assumptions, path):
    sales = facts["annual_sales_2025"] + facts["nine_month_sales"] - facts["nine_month_prior_sales"]
    original_debt = debt = sum(facts["debts"].values())
    cash = (facts["group_cash_equivalent"] + facts["investments_trading"] * assumptions["trading_assets_recovery"]
            - facts["declared_dividend_payable"])
    floor = sales * assumptions["operating_cash_fraction_sales"]
    parent_cash = 0
    parent_retained = facts["parent_retained"] - facts["parent_nine_month_net_profit"] * assumptions["parent_reserve_policy"]
    rows = []
    for year, growth in enumerate(path["growth"]):
        new_sales = sales * (1 + growth)
        capex = path["capex"][year]
        da = new_sales * assumptions["depreciation_fraction_sales"]
        # 需求低迷时不假定客户提前付款或存货立刻变现。
        delta_working = max(new_sales - sales, 0) * path["working_capital_per_sales"]
        new_floor = new_sales * path["min_cash_ratio"]
        nopat = new_sales * path["margin"][year] * (1 - assumptions["tax"])
        financial_result = (cash * assumptions["cash_interest"] - debt * path["borrowing_rate"]) * (1 - assumptions["tax"])
        profit = nopat + financial_result
        remittance = max(profit * path["upstream"], 0)
        parent_retained += remittance * (1 - assumptions["parent_reserve_policy"])
        parent_cash += remittance
        principal = original_debt * assumptions["debt_repayment_fraction_of_opening"][year]
        cash_from_operations = profit + da - delta_working
        dividend, cash = cash_year(cash, cash_from_operations, capex, principal, new_floor,
                                   min(profit * path["payout"], cash_from_operations - capex),
                                   parent_retained, parent_cash)
        debt -= principal
        parent_retained -= dividend
        parent_cash -= dividend
        assert min(parent_retained, parent_cash, debt) >= -1e-8
        rows.append(dict(sales=new_sales, nopat=nopat, profit=profit, capex=capex,
                         operating_reinvestment=capex-da+delta_working+new_floor-floor,
                         cash=cash, debt=debt, floor=new_floor, dividend=dividend,
                         parent_cash=parent_cash, parent_retained=parent_retained))
        sales, floor = new_sales, new_floor
    assert sum(row["capex"] for row in rows[:2]) >= facts["h1_committed_capex"]
    return rows


def enterprise_at_five(rows, assumptions, path, valuation):
    """6至10年经营自由现金流折至Y5，随后增长须按稳态增量资本回报留存。"""
    sales = rows[-1]["sales"]
    tax = assumptions["tax"]
    growth_end = path["end_growth"]
    margin_end = path["end_margin"]
    asset_rate = valuation["asset_rate"]
    incremental_return = valuation["incremental_return"]
    capital_per_revenue = margin_end * (1 - tax) / incremental_return
    flows = []
    for step in range(1, 6):
        weight = step / 5
        growth = path["growth"][-1] * (1 - weight) + growth_end * weight
        margin = path["margin"][-1] * (1 - weight) + margin_end * weight
        previous_sales = sales
        sales *= 1 + growth
        nopat = sales * margin * (1 - tax)
        flows.append(nopat - max(sales - previous_sales, 0) * capital_per_revenue)
    # Y11依Y10至Y11销售增长投入净资本，时序同上。之后每年按g同比例扩张。
    next_flow = nopat * (1 + growth_end) - sales * growth_end * capital_per_revenue
    perpetuity = next_flow / (asset_rate - growth_end)
    return pv(flows, asset_rate) + perpetuity / (1 + asset_rate) ** 5


def value_case(facts, assumptions, path, valuation):
    shares = facts["shares_a"] + facts["shares_h"]
    rows = five_years(facts, assumptions, path)
    last = rows[-1]
    # 终端经营价值已含最低营运现金。付完五次股息后，仅多余的金融资产归普通股。
    rate = valuation["equity_rate"]
    # 第6年以后新生成的自由现金，以及第5年末既有的超额资金，分别仅计价一次。
    delayed_pv = path["recovery"] / (1 + rate) ** path["delay_years"]
    realization = (1 - path["delayed_fraction"]) + path["delayed_fraction"] * delayed_pv
    bridge = ((last["cash"] - last["floor"]) * realization
              - last["debt"] - max(0, facts["minority_equity"]))
    asset = enterprise_at_five(rows, assumptions, path, valuation) * realization
    terminal = (asset + bridge) / shares
    distributions = [r["dividend"] / shares for r in rows]
    pv_terminal = terminal / (1 + rate) ** 5
    value = pv(distributions, rate) + pv_terminal
    assert isclose(value, pv(distributions[:-1]+[distributions[-1]+terminal], rate))
    return dict(value=value, terminal=terminal, dividends=distributions, share_of_terminal=pv_terminal/value,
                bridge=bridge, rows=rows)


def calculate(data):
    # 同一现金函数的手算例：10+8-3-1=14，保有6、母公司可上划4，派4，期末10。
    assert cash_year(10, 8, 3, 1, 6, 8, 7, 4) == (4, 10)
    assert isclose(pv([0, 121], 0.1), 100)
    facts, assumptions = data["facts"], data["assumptions"]
    cases = {key: value_case(facts, assumptions, data["paths"][v["path"]], v)
             for key, v in data["valuation"].items()}
    shares = facts["shares_a"] + facts["shares_h"]
    low, high = cases["base_low"], cases["base_high"]
    assert low["dividends"] == high["dividends"]
    anchors = {k: round(case["value"], 2) for k, case in cases.items()}
    assert list(anchors.values()) == sorted(anchors.values()) and anchors["structural_bear"] >= 0
    rows = low["rows"]
    matched_investment = sum(r["operating_reinvestment"] for r in rows[1:])
    equity_rate_mid = (data["valuation"]["base_low"]["equity_rate"] + data["valuation"]["base_high"]["equity_rate"])/2
    crosscheck = []
    for multiple in data["crosscheck"]["year_five_nopat_multiples"]:
        terminal = (rows[-1]["nopat"] * multiple + low["bridge"]) / shares
        crosscheck.append(round(pv(low["dividends"], equity_rate_mid) + terminal / (1 + equity_rate_mid) ** 5, 2))
    case_parameters = data["valuation"]["base_low"]
    base_path = data["paths"]["base"]
    margin_stress = dict(base_path, margin=[m - 0.01 for m in base_path["margin"]], end_margin=base_path["end_margin"]-0.01)
    stressed_value = value_case(facts, assumptions, margin_stress, case_parameters)["value"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": data["as_of"],
                         "base_case_distributions_per_share": [round(x,4) for x in low["dividends"]],
                         "base_case_terminal_equity_value_range_per_share": {
                             "year_5": {"low": round(low["terminal"],4), "high": round(high["terminal"],4)}}},
        "scenarios": {"currency": "CNY", **anchors,
                      "horizon_note": "截至2026年12月1日每股A股人民币税前现值。结构性不利假设客户双供及年降长期挤压利润，周期偏弱假设两年需求疲弱后修复，基准以功能玻璃支撑中个位数增长，较乐观要求海外产线良率提高。各路径共用A/H总股本并分别预算五年资本开支、还款与派息，第6—10年过渡至各自稳态，再对跨境资金到账时间折现。"},
        "valuation_note": "以五年普通股股利加第五年末经营价值及净金融桥折现。首五年股权成本8.7%—9.6%，第六至十年过渡至2.5%稳态增长和16%—19%增量资本回报。辅助法用第五年正常税后经营利润的13—16倍校验。",
        "return_model_note": "A/H共26.0974亿股。五年股利受集团购建、还款、现金底线和母公司净上划与分配利润约束。年五终值加入分配后金融资产并扣广义债务，经营价值不含金融利息；基准预计12%的自由现金延迟三年按97%回收。已宣告的中期股息不列入预测。",
        "crosscheck_value_per_share": crosscheck,
        "base_low_if_all_operating_margins_fall_1pp": round(stressed_value,2),
        "bridge_y5_cny_100m": round(low["bridge"],2),
        "terminal_pv_fraction_low_high": [round(cases[k]["share_of_terminal"],4) for k in ("base_low","base_high")],
        "fifth_year_by_case": {k: {a: round(case["rows"][-1][a],2) for a in ("sales","nopat","cash","debt","floor","dividend")}
                               for k,case in cases.items() if k != "base_high"},
        "matched_y1_y5": {"increase_in_nopat":round(rows[-1]["nopat"]-rows[0]["nopat"],2),
                          "capital_added_y2_y5":round(matched_investment,2),
                          "incremental_return":round((rows[-1]["nopat"]-rows[0]["nopat"])/matched_investment,4)}
    }


if __name__ == "__main__":
    data = json.loads((HERE / f"{PERIOD}-input.json").read_text())
    (HERE / f"{PERIOD}-output.json").write_text(json.dumps(calculate(data), ensure_ascii=False, indent=2)+"\n")
