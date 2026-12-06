"""普通股估值。运行 python 2026-H1.py [输入 JSON]，向标准输出写入结果。"""
import json
import math
from pathlib import Path
from statistics import mean, median
import sys


def opening_equity(basis):
    cash = (basis["cash_and_deposits"] + basis["wealth_products"]
            - basis["pledged_deposits"] - basis["post_h1_buybacks_hkd"] * basis["cny_per_hkd"]
            - basis["construction_payable"] - basis["unpaid_acquisition"] - basis["operating_cash_reserve"])
    shares = basis["issued_shares_bn"] - basis["pending_buyback_shares_bn"]
    return cash, shares


def operating_year(previous, growth, net_margin, capex_rate, working_capital_rate):
    subscription, other = [amount * (1 + rate) for amount, rate in zip(previous, growth, strict=True)]
    revenue = subscription + other
    profit = revenue * net_margin
    net_capex = revenue * capex_rate
    working_capital = (revenue - sum(previous)) * working_capital_rate
    return {
        "subscription": subscription, "other": other, "revenue": revenue,
        "ordinary_operating_profit": profit, "net_capex": net_capex,
        "working_capital_investment": working_capital,
        "owner_free_cash": profit - net_capex - working_capital,
    }


def run_path(data, assumptions):
    basis = data["equity_basis"]
    opening_cash, shares = opening_equity(basis)
    fx = basis["cny_per_hkd"]
    discount = assumptions["discount"]
    financial_assets = sum(basis["nonoperating_assets"][key] * weight
                           for key, weight in assumptions["recoveries"].items())
    cash = opening_cash
    previous = data["start_revenue_bn"]
    years = []
    for growth, margin, capex, wc, payout in zip(
            assumptions["growth"], assumptions["margin"], assumptions["net_capex"],
            assumptions["working_capital"], assumptions["cash_payout_rate"], strict=True):
        row = operating_year(previous, growth, margin, capex, wc)
        available_cash = cash + row["owner_free_cash"]
        dividend = min(max(0, row["owner_free_cash"]) * payout, max(0, available_cash))
        cash = available_cash - dividend
        assert cash >= 0, "情景消耗全部可动用现金时，必须显式建模再融资"
        assert math.isclose(cash + dividend - row["owner_free_cash"], available_cash - row["owner_free_cash"])
        row.update(dividend=dividend, cash=cash)
        years.append(row)
        previous = row["subscription"], row["other"]

    profit_at_5 = years[-1]["ordinary_operating_profit"]
    # 主法采用成熟净经营收益倍数。倍数以第六年现金转换校正后的收益作基数，
    # 由场景输入表示所需回报和更远期质量，预收增强不会重复资本化。
    next_year = operating_year(
        previous, assumptions["transition_growth"][0], assumptions["transition_margin"][0],
        assumptions["transition_net_capex"], assumptions["transition_working_capital"])
    main_ops = next_year["owner_free_cash"] * assumptions["forward_cash_multiple"]
    # 辅法显性估计第6—10年，再按稳定现金增长率估计第10年余值。
    future_operating_cash = []
    for growth, margin in zip(assumptions["transition_growth"], assumptions["transition_margin"], strict=True):
        row = operating_year(previous, growth, margin, assumptions["transition_net_capex"],
                             assumptions["transition_working_capital"])
        previous = row["subscription"], row["other"]
        future_operating_cash.append(row["owner_free_cash"])
    steady_growth = assumptions["steady_growth"]
    steady_row = operating_year(previous, (steady_growth, steady_growth), assumptions["transition_margin"][-1],
                                assumptions["steady_net_capex"], assumptions["transition_working_capital"])
    perpetual_at_10 = steady_row["owner_free_cash"] / (discount - steady_growth)
    check_ops = (sum(cf / (1 + discount) ** t for t, cf in enumerate(future_operating_cash, 1))
                 + perpetual_at_10 / (1 + discount) ** len(future_operating_cash))
    per_share = 1 / (shares * fx)
    end_main = (main_ops + cash + financial_assets) * per_share
    end_check = (check_ops + cash + financial_assets) * per_share
    payouts = [row["dividend"] * per_share for row in years]
    payout_pv = sum(cf / (1 + discount) ** year for year, cf in enumerate(payouts, 1))
    pv_main_end = end_main / (1 + discount) ** 5
    pv_check_end = end_check / (1 + discount) ** 5
    assert len(years) == 5
    assert math.isclose(opening_cash + sum(row["owner_free_cash"] - row["dividend"] for row in years), cash)
    return {
        "current_value": payout_pv + pv_main_end,
        "current_value_cashflow_check": payout_pv + pv_check_end,
        "year_5_terminal": end_main, "year_5_terminal_cashflow_check": end_check,
        "owner_distributions": payouts, "year_5_revenue_bn_cny": years[-1]["revenue"],
        "year_5_subscription_bn_cny": years[-1]["subscription"],
        "year_5_ordinary_profit_bn_cny": profit_at_5, "year_6_owner_free_cash_bn_cny": next_year["owner_free_cash"],
        "year_5_operating_value_bn_cny": main_ops, "year_5_excess_cash_bn_cny": cash,
        "recognized_other_assets_bn_cny": financial_assets, "year_5_terminal_share_of_present_value": pv_main_end / (payout_pv + pv_main_end),
        "cash_generation_y1_y5_bn_cny": [row["owner_free_cash"] for row in years],
        "economic_profit_y1_y5_bn_cny": [row["ordinary_operating_profit"] for row in years],
    }


def calculate(data):
    paths = {key: run_path(data, params) for key, params in data["paths"].items()}
    order = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = [round(paths[key]["current_value"], 2) for key in order]
    assert anchors == sorted(anchors) and anchors[0] >= 0
    terminals = [round(paths[key]["year_5_terminal"], 2) for key in ("base_low", "base_high")]
    assert terminals == sorted(terminals)
    payouts = paths["base_low"]["owner_distributions"]
    assert payouts == paths["base_high"]["owner_distributions"] == [0] * 5
    main_mid = mean(paths[key]["current_value"] for key in ("base_low", "base_high"))
    check_mid = mean(paths[key]["current_value_cashflow_check"] for key in ("base_low", "base_high"))
    assert abs(main_mid / check_mid - 1) < 0.25
    opening_cash, shares = opening_equity(data["equity_basis"])
    turnover = data["turnover"]
    assert len(turnover) == 20 == len({row["date"] for row in turnover})
    assert turnover[0]["date"] == "2026-12-04"
    weaker = dict(data["paths"]["base_low"])
    weaker["margin"] = [rate - 0.02 * (i + 1) / 5 for i, rate in enumerate(weaker["margin"])]
    weaker["transition_margin"] = [rate - 0.02 for rate in weaker["transition_margin"]]
    weaker_value = run_path(data, weaker)["current_value"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "information_cutoff": data["information_cutoff"],
        "value_range": {"currency": "HKD", "low": anchors[2], "high": anchors[3]},
        "scenarios": {"currency": "HKD", **dict(zip(order, anchors, strict=True)), "horizon_note": data["horizon_note"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "HKD",
            "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": [round(x, 4) for x in payouts],
            "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": terminals[0], "high": terminals[1]}},
        },
        "return_model_note": data["return_model_note"],
        "valuation_note": data["valuation_note"],
        "equity_bridge": {"opening_excess_cash_bn_cny": opening_cash, "economic_shares_bn": shares},
        "path_details": paths,
        "sensitivity": {"base_low_minus_2pt_ordinary_margin_value": round(weaker_value, 2)},
        "historical_owner_cash": {year: round(row["cfo"] - row["ppe"] - row["intangibles"] - row["lease_principal"], 6)
                                  for year, row in data["cash_history"].items()},
        "turnover_20d": {
            "start": turnover[-1]["date"], "end": turnover[0]["date"], "currency": "HKD",
            "mean": mean(row["amount_hkd"] for row in turnover), "median": median(row["amount_hkd"] for row in turnover),
        },
    }


def check_arithmetic():
    # 零净投资、两条业务各自不增长时，自由现金等于两项收入合计乘经营净利率。
    row = operating_year((6, 4), (0, 0), 0.2, 0, 0)
    assert row["revenue"] == 10 and row["owner_free_cash"] == 2
    # 收入增2、净固定投资0.12、净营运投资0.10，利润2.4，自由现金2.18。
    row = operating_year((6, 4), (1 / 3, 0), 0.2, 0.01, 0.05)
    assert math.isclose(row["owner_free_cash"], 2.18)


if __name__ == "__main__":
    check_arithmetic()
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("2026-H1-input.json")
    print(json.dumps(calculate(json.loads(path.read_text())), ensure_ascii=False, indent=2))
