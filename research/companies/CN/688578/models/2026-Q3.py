#!/usr/bin/env python3
"""艾力斯普通股现金模型。python 2026-Q3.py > 2026-Q3-output.json。

读取相邻的输入文件。常规运行仅用 Python 标准库，金额单位十亿元，
股本单位十亿股。--details 可单独保存逐年现金、法定利润和退出桥。
"""

import argparse
import json
from math import fsum, isclose
from pathlib import Path


YEARS_BEFORE_TERMINAL = 5


def path_value(values, index, default):
    return values[min(index, len(values) - 1)] if values else default


def operating_path(inputs, scenario):
    core, econ = inputs["domestic_core"], inputs["economics"]
    result = []
    for index, core_main in enumerate(core["main_revenue"]):
        main = core_main * path_value(scenario.get("main_factors"), index, 1.0)
        other = core["other_revenue"][index] * path_value(
            scenario.get("other_factors"), index, scenario.get("other_factor", 1.0)
        )
        overseas = path_value(scenario.get("overseas_receipts"), index, 0.0)
        domestic = main + other
        sale_rate = core["sales_rate"][index] + scenario.get("sales_increment", 0.0)
        early_selling = scenario.get("early_sales_increments", [])
        if index < len(early_selling):
            sale_rate += early_selling[index]
        if index >= YEARS_BEFORE_TERMINAL:
            sale_rate += scenario.get("late_sales_increment", 0.0)
        nwc_rate = scenario.get("nwc_rate", core["nwc_rate"])
        early_nwc = scenario.get("early_nwc_rates", [])
        if index < len(early_nwc):
            nwc_rate = early_nwc[index]
        rd = core["rd"][index] * path_value(scenario.get("rd_factors"), index, scenario.get("rd_factor", 1.0))
        license_cost = core["licenses"][index] * scenario.get("license_factor", 1.0)
        depreciation = core["depreciation"][index]
        pretax = (
            domestic + overseas - main * econ["main_cogs_rate"] - other * econ["other_cogs_rate"]
            - domestic * (sale_rate + econ["admin_rate"] + econ["revenue_surtax"])
            - econ["admin_fixed"] - rd - license_cost - depreciation
        )
        after_tax = pretax - max(pretax, 0) * econ["tax_rate"]
        result.append({
            "year": 2027 + index, "main_revenue": main, "other_revenue": other,
            "overseas_receipts": overseas, "revenue": domestic + overseas,
            "earnings": after_tax, "rd": rd, "license_cost": license_cost,
            "depreciation": depreciation, "sales_rate": sale_rate,
            "capex": core["capex"][index] * scenario.get("capex_factor", 1.0),
            "nwc": domestic * nwc_rate,
        })
    return result


def opening_equity(inputs):
    facts, econ = inputs["facts"], inputs["economics"]
    cash_trading = facts["cash_q3"] + facts["trading_assets_q3"]
    deposits = facts["current_deposits_q3"] + facts["other_long_assets_q3"] - facts["nonfinancial_exclusion_h1"]
    claim = facts["arbitration_cash_award"]
    accrued = facts["arbitration_previously_accrued"]
    main_cash = econ["parent_cash_trading_share_amount"]
    return {
        "financial_pool_before_post_period_payments": cash_trading + deposits,
        "parent_cash": main_cash - facts["buyback_paid_to_november"] - claim,
        "subs_cash": cash_trading - main_cash,
        "deposits": deposits,
        "parent_retained": facts["parent_retained_h1"] - facts["q3_dividend_already_paid"] - (claim - accrued),
        "parent_reserve": facts["parent_reserve"], "parent_capital": facts["parent_capital"],
        "subsidiary_capital": facts["subsidiary_capital"],
        # 已计提部分从期初经营应付款划出，随裁决总额在母公司现金一次结算。
        "nwc": facts["operating_current_assets_q3"] - facts["operating_current_liabilities_q3"] + accrued,
        "pending_buyback": facts["buyback_budget"] - facts["buyback_paid_to_november"],
        "strategic_equity": facts["strategic_equity_book_q3"] - facts["strategic_equity_tax_q3"],
        "shares": facts["shares"],
    }


def apply_legal_reserve(retained, reserve, capital, profit):
    addition = min(max(0.0, capital * 0.5 - reserve), max(0.0, profit + min(0.0, retained)) * 0.1)
    return retained + profit - addition, reserve + addition


def present_value(flows, rate):
    return fsum(cash / (1 + rate) ** year for year, cash in enumerate(flows, start=1))


def evaluate(path, opening, econ, scenario):
    """股利取目标、母公司可分配利润、母公司可到账资金三项之小。"""
    parent_cash, subs_cash, deposits = opening["parent_cash"], opening["subs_cash"], opening["deposits"]
    parent_retained, parent_reserve, nwc = opening["parent_retained"], opening["parent_reserve"], opening["nwc"]
    subs_retained = subs_reserve = debt = pending = 0.0
    initial_deposits = deposits
    rate = scenario["rate"]
    debt_rate = scenario.get("parent_debt_rate", econ["parent_debt_rate"])
    fraction = econ["parent_operating_fraction"]
    parent_floor, subs_floor = econ["parent_cash_floor"], econ["subsidiary_cash_floor"]
    years = []
    for index, row in enumerate(path):
        opening_net = parent_cash + subs_cash + deposits - debt
        parent_cash += pending
        subs_cash -= pending
        pending = 0.0
        if econ["deposit_start_delay"] <= index < econ["deposit_start_delay"] + econ["deposit_maturities"]:
            matured = min(deposits, initial_deposits / econ["deposit_maturities"])
            deposits -= matured
            parent_cash += matured
        parent_yield = (parent_cash + deposits) * econ["after_tax_cash_yield"]
        sub_yield = subs_cash * econ["after_tax_cash_yield"]
        interest = debt * debt_rate
        fcf = row["earnings"] + row["depreciation"] - row["capex"] - (row["nwc"] - nwc)
        nwc = row["nwc"]
        parent_profit = row["earnings"] * fraction + parent_yield - interest
        subs_profit = row["earnings"] * (1 - fraction) + sub_yield
        subs_retained, subs_reserve = apply_legal_reserve(subs_retained, subs_reserve, opening["subsidiary_capital"], subs_profit)
        buyback = opening["pending_buyback"] if index == 0 else 0.0
        internal = econ["internal_settlements"][index] if index < len(econ["internal_settlements"]) else 0.0
        parent_cash += fcf * fraction + parent_yield - interest - buyback - internal
        subs_cash += fcf * (1 - fraction) + sub_yield + internal
        new_debt = max(0.0, parent_floor - parent_cash)
        parent_cash += new_debt
        debt += new_debt
        if debt > econ["max_parent_debt"] + 1e-9:
            raise ValueError("母公司资金不足，情景超过融资预算")
        repay = min(debt, max(0.0, parent_cash - parent_floor))
        parent_cash -= repay
        debt -= repay
        payout = econ["initial_payout"]
        release = 0.0
        if index >= YEARS_BEFORE_TERMINAL:
            pending = min(max(0.0, subs_retained), max(0.0, subs_cash - subs_floor)) * econ["late_subsidiary_payout"]
            subs_retained -= pending
            parent_profit += pending
            payout = scenario.get("late_payout", econ["late_payout"])
            release = max(0.0, parent_cash - parent_floor) * scenario.get("late_release_rate", econ["late_release_rate"])
        parent_retained, parent_reserve = apply_legal_reserve(parent_retained, parent_reserve, opening["parent_capital"], parent_profit)
        dividend = min(max(0.0, row["earnings"] * payout) + release, max(0.0, parent_retained), max(0.0, parent_cash - parent_floor))
        parent_cash -= dividend
        parent_retained -= dividend
        closing_net = parent_cash + subs_cash + deposits - debt
        assert isclose(closing_net, opening_net + fcf + parent_yield + sub_yield - interest - buyback - dividend, abs_tol=1e-9)
        assert min(parent_cash, subs_cash, deposits) >= -1e-9
        years.append(dict(row, free_cash=fcf, dividend=dividend, parent_financial_cash=parent_cash,
                          subsidiary_financial_cash=subs_cash, deposits=deposits, net_financial=closing_net,
                          parent_retained=parent_retained, subsidiary_retained=subs_retained,
                          parent_debt=debt, subsidiary_declared_dividend=pending))
    exit_operating = scenario.get("net_operating_asset_exit", econ["net_operating_asset_exit"])
    exit_cash = closing_net + nwc + exit_operating + opening["strategic_equity"]
    flows = [row["dividend"] / opening["shares"] for row in years]
    flows[-1] += exit_cash / opening["shares"]
    value = present_value(flows, rate)
    terminal = present_value(flows[YEARS_BEFORE_TERMINAL:], rate)
    if len(path) > YEARS_BEFORE_TERMINAL:
        same_path = present_value(flows[:YEARS_BEFORE_TERMINAL], rate) + terminal / (1 + rate) ** YEARS_BEFORE_TERMINAL
        assert isclose(value, same_path, abs_tol=1e-10)
    unrestrained_flows = [row["free_cash"] for row in years]
    unrestrained_flows[-1] += nwc + exit_operating + opening["strategic_equity"]
    free_cash_value = (opening["parent_cash"] + opening["subs_cash"] + opening["deposits"]
                       - opening["pending_buyback"] + present_value(unrestrained_flows, rate)) / opening["shares"]
    return {"value": value, "terminal_5": terminal, "years": years,
            "dividends_5": [row["dividend"] / opening["shares"] for row in years[:YEARS_BEFORE_TERMINAL]],
            "terminal_pv_fraction": terminal / (1 + rate) ** YEARS_BEFORE_TERMINAL / value,
            "exit_pv_fraction": exit_cash / opening["shares"] / (1 + rate) ** len(path) / value,
            "exit_cash": exit_cash, "unrestrained_cash_value": free_cash_value}


def hand_check(inputs):
    opening = dict(opening_equity(inputs), parent_cash=10.0, subs_cash=0.0, deposits=0.0,
                   parent_retained=3.0, parent_reserve=0.5, parent_capital=1.0,
                   nwc=0.0, pending_buyback=0.0, strategic_equity=0.0, shares=1.0)
    econ = dict(inputs["economics"], parent_operating_fraction=1.0, after_tax_cash_yield=0.0,
                internal_settlements=[], parent_cash_floor=0.0, initial_payout=0.5, net_operating_asset_exit=0.0)
    path = [{"earnings": 2.0, "depreciation": 0.0, "capex": 0.0, "nwc": 0.0}]
    row = evaluate(path, opening, econ, {"rate": 0.1})
    assert row["dividends_5"] == [1.0] and row["exit_cash"] == 11.0
    assert isclose(row["value"], 12.0 / 1.1, abs_tol=1e-12)
    assert isclose(apply_legal_reserve(-2.0, 0.0, 1.0, 3.0)[0], 0.9, abs_tol=1e-12)


def concise_case(case, scenario):
    keys = ("value", "terminal_5", "dividends_5", "terminal_pv_fraction", "exit_pv_fraction", "exit_cash", "unrestrained_cash_value")
    result = {key: case[key] for key in keys}
    result["rate"] = scenario["rate"]
    result["selected_years"] = {
        row["year"]: {key: row[key] for key in ("main_revenue", "other_revenue", "overseas_receipts", "revenue", "earnings", "rd", "license_cost", "capex", "nwc", "free_cash", "net_financial", "parent_debt")}
        for row in case["years"] if row["year"] in (2027, 2028, 2029, 2030, 2031, 2034, 2035)
    }
    return result


def calculations(inputs):
    hand_check(inputs)
    opening, economics = opening_equity(inputs), inputs["economics"]
    scenarios = inputs["scenarios"]
    cases = {name: evaluate(operating_path(inputs, case), opening, economics, case) for name, case in scenarios.items()}
    anchors = {name: round(case["value"], 2) for name, case in cases.items()}
    ordered = [anchors[name] for name in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert ordered == sorted(ordered) and ordered[0] >= 0
    low, high = cases["base_low"], cases["base_high"]
    assert low["dividends_5"] == high["dividends_5"]
    value_range = {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"}
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": inputs["information_cutoff"], "base_case_distributions_per_share": low["dividends_5"],
        "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": low["terminal_5"], "high": high["terminal_5"]}},
    }
    central = {"rate": economics["initial_exit_discount_rate"]}
    central_path = operating_path(inputs, central)
    center = evaluate(central_path, opening, economics, central)
    pressure = {
        "无额外返还存量现金": evaluate(central_path, opening, dict(economics, late_release_rate=0.0), central)["value"],
        "主品各年收入低10%": evaluate(operating_path(inputs, {"main_factors": [0.9]}), opening, economics, central)["value"],
        "第六年以后其他产品收入低25%": evaluate(operating_path(inputs, {"other_factors": [1.0] * 5 + [0.75]}), opening, economics, central)["value"],
    }
    volume_scale = inputs["facts"]["main_ytd_annualized_for_volume_index"]
    price_indices = inputs["domestic_core"]["early_main_net_price_index"]
    assert len(price_indices) == YEARS_BEFORE_TERMINAL
    volume_indices = [row["main_revenue"] / (volume_scale * price_index)
                      for row, price_index in zip(central_path[:YEARS_BEFORE_TERMINAL], price_indices)]
    terminal_matrix = {}
    for name in ("base_low", "base_high"):
        assumptions = scenarios[name]
        case_path = operating_path(inputs, assumptions)
        terminal_matrix[name] = {
            str(rate): evaluate(case_path, opening, economics, dict(assumptions, rate=rate))["terminal_5"]
            for rate in (scenarios["base_low"]["rate"], scenarios["base_high"]["rate"])
        }
    output = {
        "schema": "trading_os_research_result_v1", "symbol": inputs["symbol"],
        "report_period": inputs["report_period"], "information_cutoff": inputs["information_cutoff"],
        "units": inputs["units"], "value_range": value_range, "return_model": return_model,
        "scenarios": dict(currency="CNY", **anchors, horizon_note=inputs["horizon_note"]),
        "valuation_note": inputs["valuation_note"], "return_model_note": inputs["return_model_note"],
        "common_equity_opening": opening,
        "cases": {name: concise_case(case, scenarios[name]) for name, case in cases.items()},
        "central_value": center["value"], "sensitivity_value_per_share": pressure,
        "base_main_implied_volume_index_5": volume_indices,
        "year_5_terminal_matrix_per_share": terminal_matrix,
    }
    return output, cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", type=Path)
    args = parser.parse_args()
    input_path = Path(__file__).with_name("2026-Q3-input.json")
    inputs = json.loads(input_path.read_text(encoding="utf-8"))
    output, cases = calculations(inputs)
    if args.details:
        args.details.write_text(json.dumps(cases, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
