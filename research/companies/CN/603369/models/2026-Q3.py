"""今世缘五年股息和剩余普通股权益模型。运行 python3 2026-Q3.py，将 JSON 输出到标准输出。"""
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


def present_value(payments, residual, rate):
    return sum(cash / (1 + rate) ** t for t, cash in enumerate(payments, 1)) + residual / (1 + rate) ** len(payments)


def next_year_continuing_value(profit, growth, roi, rate):
    assert 0 <= growth < min(rate, roi)
    return profit * (1 + growth) * (1 - growth / roi) / (rate - growth)


def model_path(facts, common, path):
    shares = facts["shares"]
    debt = sum(facts[key] for key in ("debt_short", "debt_long", "debt_due", "lease"))
    liquid = (facts["cash_equivalents"] + facts["trading_assets"] * common["trading_recovery"]
              - debt - common["operating_cash_reserve"])
    opening_liquid = liquid
    long_assets = max(0, facts["noncurrent_financial"] * path["financial_recovery"] - common["exit_tax_reserve"])
    parent_cash = path["parent_headroom"]   # 母公司留足运营款后的可用部分，已包含于集团权益
    parent_legal = facts["parent_retained_h1"]
    previous_profit = facts["profit_9m26"] + facts["profit_q4_25"]
    dividends, profits, capital, free_cash = [], [], [], []
    for i, revenue in enumerate(path["revenue"]):
        profit = revenue * path["margin"][i]
        net_investment = (path["growth_capex"][i] + path["maintenance"][i] - common["depreciation"][i]
                          + path["working_capital"][i])
        year_cash = profit - net_investment - path["accrual_settlement"][i]
        cash_income = liquid * common["cash_rate"]
        before_dividend = liquid + year_cash + cash_income
        # 上划和内部结算仅改变付款主体。负的经营自由现金全部先由母现金承担。
        parent_cash += min(year_cash, year_cash * path["upstream_rate"])
        parent_legal += profit * path["parent_profit_share"]
        dividend = min(previous_profit * path["payout"], max(parent_cash, 0), parent_legal, max(before_dividend, 0))
        parent_cash -= dividend
        parent_legal -= dividend
        liquid = before_dividend - dividend
        assert liquid >= 0 and parent_cash >= -1e-8 and parent_cash <= liquid + 1e-8
        assert isclose(opening_liquid + sum(free_cash) + year_cash + cash_income - sum(dividends) - dividend, liquid, abs_tol=1e-8)
        dividends.append(dividend)
        free_cash.append(year_cash + cash_income)
        capital.append(net_investment)
        profits.append(profit)
        previous_profit = profit

    residuals, estimates, terminal_pv_shares = [], [], []
    for rate, growth in path["terminal_cases"]:
        operating = next_year_continuing_value(profits[-1], growth, path["terminal_roic"], rate)
        # 无法即时上划部分按延后领取折现，压力情景延伸至显性期以后。
        delay = (1 + rate) ** -path["terminal_transfer_lag"]
        accessible = path["upstream_rate"] + (1 - path["upstream_rate"]) * delay
        residual = (operating * accessible + parent_cash + (liquid - parent_cash + long_assets) * delay
                    - path["remaining_expansion"])
        estimate = present_value(dividends, residual, rate)
        residuals.append(residual / shares)
        estimates.append(estimate / shares)
        terminal_pv_shares.append(residual / (1 + rate)**5 / estimate)

    return {
        "values": estimates, "residuals": residuals, "dividends": [amount / shares for amount in dividends],
        "terminal_pv_fraction": terminal_pv_shares, "opening_liquid": opening_liquid, "long_financial_net": long_assets,
        "residual_cash": liquid, "parent_closing_headroom": parent_cash, "y5_profit": profits[-1],
        "cash_capex": sum(path["growth_capex"]) + sum(path["maintenance"]),
        "working_capital": sum(path["working_capital"]), "y1_to_y5_incremental_roic": (profits[-1] - profits[0]) / sum(capital[1:]),
    }


def build(data):
    facts, common, paths = data["facts"], data["common"], data["paths"]
    cases = {key: model_path(facts, common, path) for key, path in paths.items()}
    base = cases["base"]
    low, high = [round(v, 2) for v in base["values"]]
    ds = [round(v, 4) for v in base["dividends"]]
    yl, yh = [round(v, 2) for v in base["residuals"]]
    anchors = [round(cases["structural_bear"]["values"][0], 2), round(cases["cyclical_bear"]["values"][0], 2),
               low, high, round(cases["bull"]["values"][0], 2)]
    assert 0 <= anchors[0] and anchors == sorted(anchors)
    assert all(isclose(present_value(ds, term, rate), price, abs_tol=0.012)
               for term, (rate, _), price in zip((yl, yh), paths["base"]["terminal_cases"], (low, high)))
    ttm_revenue = facts["revenue_fy25"] - facts["revenue_9m25"] + facts["revenue_9m26"]
    expansion_charge = present_value(paths["base"]["growth_capex"], paths["base"]["remaining_expansion"], common["cross_check_discount_rate"])
    cross = [(ttm_revenue * margin * multiple + base["opening_liquid"] + base["long_financial_net"]
              - expansion_charge) / facts["shares"]
             for margin, multiple in zip(common["cross_check_profit_margin"], common["cross_check_multiples"])]
    margin_stress = deepcopy(paths["base"])
    margin_stress["margin"] = [m - 0.02 for m in margin_stress["margin"]]
    stress = model_path(facts, common, margin_stress)
    retained = [base["residual_cash"], base["long_financial_net"]]
    valuation_note = (f"主法以五年实际股息和第五年剩余普通股权益折现。基准酒业税后经营利润率由24%至25.5%，"
                      f"五年购建付现51亿元、净周转投入15.5亿元。要求回报9.25%—10.25%、成熟增长1.75%—2.25%，"
                      f"核心区间{low:.2f}—{high:.2f}元。以滚动收入及正常化商品盈利倍数独立复核为{cross[0]:.2f}—{cross[1]:.2f}元。")
    return_note = (f"按12.468亿股，未来五次每股现金分红预算分别为{'、'.join(format(x,'.2f') for x in ds)}元；"
                   f"按上期利润参考额55%并受母公司可用款和累计可分配利润限制。第5年末经营价值加扣完股息后的超额流动资金"
                   f"{retained[0]:.1f}亿元和长期金融权益净值{retained[1]:.1f}亿元，减工程尾款3亿元，折合{yl:.2f}—{yh:.2f}元/股。"
                   "2026年6月已派股息不计入未来五次。剩余期权已注销，股本不变。")
    scenario_note = ("各锚点均为五年显性期及持续经营权益折现到资料日的每股人民币价值。分档联动苏酒销售、"
                     "促销后利润、酿储投入、基酒等周转占款、既有经营欠款净结算及母公司可用资金。")
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"currency": "CNY", "low": low, "high": high}, "valuation_note": valuation_note,
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": data["as_of"], "base_case_distributions_per_share": ds,
                         "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": yl, "high": yh}}},
        "return_model_note": return_note,
        "scenarios": {"currency": "CNY", "structural_bear": anchors[0], "cyclical_bear": anchors[1],
                      "base_low": low, "base_high": high, "bull": anchors[4], "horizon_note": scenario_note},
        "diagnostics": {
            "expansion_present_value": round(expansion_charge, 2),
            "normal_earnings_cross_check": [round(v, 2) for v in cross],
            "base_margin_minus_two_points": [round(v, 2) for v in stress["values"]],
            "paths": {name: {k: [round(y, 4) for y in x] if isinstance(x, list) else round(x, 4)
                             for k, x in case.items()} for name, case in cases.items()}
        }
    }


if __name__ == "__main__":
    # 无增长、税后利润10，10%资本成本为100；第一年付10且仍值100，现值仍为100。
    assert isclose(next_year_continuing_value(10, 0, 0.15, 0.1), 100)
    assert isclose(present_value([10], 100, 0.1), 100)
    inputs = Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(build(json.loads(inputs.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2, allow_nan=False))
