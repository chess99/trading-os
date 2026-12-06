"""安克创新普通股估值。仅使用标准库，金额为人民币亿元，股数另注明。"""
import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path


def present_value(cashflows, rate, terminal_equity):
    """在第 1—N 年末收到现金分配，第 N 年末同时实现股权终值。"""
    return sum(value / (1 + rate) ** year
               for year, value in enumerate(cashflows, start=1)) + (
        terminal_equity / (1 + rate) ** len(cashflows)
    )


def pct_path(start, end, steps):
    return [start + (end - start) * step / steps for step in range(1, steps + 1)]


def starting_cash(bridge, stock_haircut, reserve_multiplier):
    return (
        bridge["money_funds"] - bridge["restricted_cash_budget"]
        - bridge["operating_cash_floor"] * reserve_multiplier
        + bridge["traded_financial_assets"] * (1 - stock_haircut)
        + bridge["long_term_investments"] * bridge["long_term_value_fraction"]
        - bridge["existing_litigation_and_contract_reserve"]
        - bridge["unpaid_past_distribution_budget"]
        - bridge["known_minor_acquisition_budget"]
    )


def operating_path(inputs, scenario):
    bridge = inputs["bridge"]
    parent = inputs["parent_distribution"]
    opening_cash = starting_cash(bridge, scenario["financial_asset_haircut"], scenario["reserve_multiplier"])
    cash = opening_cash
    parent_cash = parent["opening_financial_resources"]
    parent_earnings = parent["opening_distributable_retained"]
    trade_capital = inputs["trade_capital_opening"]
    fixed_capital = inputs["fixed_capital_opening"]
    working_cash = bridge["operating_cash_floor"] * scenario["reserve_multiplier"]
    net_debt = bridge["bank_debt"]
    product_sales = inputs["sales_2026"].copy()
    previous_sales = sum(product_sales.values())
    equity_share = 1 - inputs["minority_operating_profit_fraction"]
    rows = []
    for index, (growth, gross_margin, sales_cost, research_cost, trade_ratio, net_fixed_rate,
                quality_cost, past_recall, debt_payment, payout) in enumerate(zip(
                    scenario["product_growth"], scenario["gross_margin"], scenario["sales_cost"],
                    scenario["research_cost"], scenario["trade_ratio"], scenario["net_fixed_rate"],
                    scenario["incremental_quality_cost"], scenario["past_recall_cash"],
                    inputs["bank_principal_repayment"], scenario["target_cash_distributions"],
                    strict=True,
                ), start=1):
        product_sales = {name: amount * (1 + growth[name]) for name, amount in product_sales.items()}
        sales = sum(product_sales.values())
        # Gross margin includes normal tariffs, ordinary returns and recurring inventory obsolescence.
        ebit_margin = (gross_margin - sales_cost - research_cost - scenario["other_operating_cost"]
                       - quality_cost - scenario["ongoing_employment_compliance_rate"])
        ebit = sales * ebit_margin
        bank_interest = net_debt * scenario["bank_interest"]
        subsidiary_share_gain = inputs["minority_acquired_normal_profit_2027"] * sales / (
            sum(inputs["sales_2026"].values()) * 1.14
        )
        common_profit = (ebit - bank_interest) * (1 - scenario["tax_rate"]) * equity_share + subsidiary_share_gain
        new_trade_capital = sales * trade_ratio
        delta_trade_capital = new_trade_capital - trade_capital
        net_fixed = net_fixed_rate * sales
        new_working_cash = working_cash + max(sales - previous_sales, 0) * inputs["extra_operating_cash_rate"]
        delta_working_cash = new_working_cash - working_cash
        # Minority claims enter operating profit and the related capital investment consistently.
        common_reinvestment = (delta_trade_capital + net_fixed + delta_working_cash) * equity_share
        historical_compliance = inputs["historical_employment_cash"] if index == 1 else 0
        distributable_fcfe = common_profit - common_reinvestment - debt_payment - past_recall - historical_compliance
        cash_income = cash * inputs["cash_carry_rate"]
        cash_capacity = max(0, cash + cash_income + distributable_fcfe)
        # Parent balance is an allocation constraint within the group, never additional group cash.
        parent_cash += (
            common_profit * (parent["parent_operating_cash_fraction"] + scenario["upstream_cash_fraction"])
            - parent["annual_cash_deployment"] - historical_compliance
        )
        parent_earnings += common_profit * (
            parent["parent_own_ordinary_profit_fraction"] + scenario["upstream_cash_fraction"]
        ) - (parent["incremental_statutory_reserve"] if index == 1 else 0)
        parent_cash_capacity = max(0, parent_cash - parent["minimum_cash"])
        dividend = min(payout, cash_capacity, parent_cash_capacity, max(0, parent_earnings))
        parent_cash -= dividend
        parent_earnings -= dividend
        cash += cash_income + distributable_fcfe - dividend
        assert cash >= 0 and dividend >= 0
        assert isclose(cash, opening_cash + sum(
            row["fcfe_before_distribution"] + row["cash_income"] - row["distribution"] for row in rows
        ) + distributable_fcfe + cash_income - dividend, abs_tol=1e-9)
        trade_capital = new_trade_capital
        fixed_capital += net_fixed
        working_cash = new_working_cash
        net_debt -= debt_payment
        previous_sales = sales
        rows.append({
            "year": 2026 + index,
            "product_sales": product_sales,
            "sales": sales,
            "ebit": ebit,
            "ebit_margin": ebit_margin,
            "ordinary_profit": common_profit,
            "trade_capital": trade_capital,
            "fixed_capital": fixed_capital,
            "operating_cash": working_cash,
            "bank_debt": net_debt,
            "reinvestment": common_reinvestment,
            "prior_recall_cash": past_recall,
            "fcfe_before_distribution": distributable_fcfe,
            "cash_income": cash_income,
            "distribution": dividend,
            "retained_financial_assets": cash,
            "parent_financial_resources": parent_cash,
            "parent_distributable_retained": parent_earnings,
        })
    assert isclose(net_debt, 0, abs_tol=1e-9)
    return opening_cash, rows


def price_earnings_endpoint(row, shares, multiple):
    return (row["ordinary_profit"] * multiple + row["retained_financial_assets"]) / shares


def secondary_dcf(inputs, opening_cash, rows, rate, shares):
    """按可动用股权现金流、后五年竞争收敛及稳定期再投资交叉校验。"""
    last = rows[-1]
    transition = inputs["dcf_transition"]
    sales = last["sales"]
    net_margin = last["ordinary_profit"] / sales
    trade_ratio = last["trade_capital"] / sales
    equity_share = 1 - inputs["minority_operating_profit_fraction"]
    free_cashflows = [row["fcfe_before_distribution"] for row in rows]
    for growth, margin, net_fixed in zip(
        transition["sales_growth"], pct_path(net_margin, transition["ordinary_margin"], 5),
        transition["net_fixed_investment_rate"], strict=True,
    ):
        new_sales = sales * (1 + growth)
        reinvestment = ((new_sales - sales) * (trade_ratio + inputs["extra_operating_cash_rate"])
                        + net_fixed * new_sales) * equity_share
        free_cashflows.append(new_sales * margin - reinvestment)
        sales = new_sales
    stable_growth = transition["perpetual_growth"]
    assert rate > stable_growth >= 0
    net_income_2037 = sales * (1 + stable_growth) * transition["ordinary_margin"]
    terminal = net_income_2037 * (1 - stable_growth / transition["incremental_roe"]) / (rate - stable_growth)
    value = (opening_cash + present_value(free_cashflows, rate, terminal)) / shares
    return {"per_share": value, "terminal_pv_share": terminal / (1 + rate) ** 10 / (value * shares),
            "year_10_fcfe": free_cashflows[-1], "year_10_terminal": terminal}


def calculate(inputs):
    shares_data = inputs["shares"]
    assert shares_data["a_shares"] + shares_data["h_shares"] == shares_data["november_total"]
    assert shares_data["treasury"] == 0
    shares = (shares_data["november_total"] - shares_data["treasury"] + shares_data["convertible_max"]
              + shares_data["unvested_plan_max"]) / 1e8
    assert isclose(sum(inputs["bank_principal_repayment"]), inputs["bridge"]["bank_debt"])
    opening_cash, base_rows = operating_path(inputs, inputs["paths"]["base"])
    payouts = [round(row["distribution"] / shares, 4) for row in base_rows]
    details = {}
    for name, endpoint in inputs["valuation_endpoints"].items():
        path = endpoint["path"]
        cash, rows = (opening_cash, base_rows) if path == "base" else operating_path(inputs, inputs["paths"][path])
        end = rows[-1]
        path_payouts = [round(row["distribution"] / shares, 4) for row in rows]
        terminal = round(price_earnings_endpoint(end, shares, endpoint["multiple"]), 4)
        rate = endpoint["rate"]
        value = present_value(path_payouts, rate, terminal)
        details[name] = {
            "value": round(value, 2), "rate": rate, "terminal_multiple": endpoint["multiple"],
            "payouts": path_payouts, "terminal_per_share": terminal,
            "terminal_pv_share": round(terminal / (1 + rate) ** 5 / value, 4),
            "opening_financial_assets": round(cash, 3),
            "sales_y1": round(rows[0]["sales"], 3), "ebit_margin_y1": round(rows[0]["ebit_margin"], 4),
            "ordinary_profit_y1": round(rows[0]["ordinary_profit"], 3),
            "owner_cash_y1": round(rows[0]["fcfe_before_distribution"], 3),
            "sales_y5": round(end["sales"], 3), "ordinary_profit_y5": round(end["ordinary_profit"], 3),
            "retained_cash_y5": round(end["retained_financial_assets"], 3),
            "ebit_margin_y5": round(end["ebit_margin"], 4), "trade_capital_ratio_y5": round(end["trade_capital"] / end["sales"], 4),
        }
    names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    values = [details[key]["value"] for key in names]
    assert values == sorted(values) and values[0] >= 0
    for key in ("base_low", "base_high"):
        assert details[key]["payouts"] == payouts
        assert round(present_value(payouts, details[key]["rate"], details[key]["terminal_per_share"]), 2) == details[key]["value"]
    low, high = details["base_low"], details["base_high"]
    dcf = secondary_dcf(inputs, opening_cash, base_rows,
                        inputs["dcf_transition"]["discount_rate"], shares)
    first, latest = base_rows[0], base_rows[-1]
    incremental_capital = sum(latest[key] - first[key] for key in ("trade_capital", "fixed_capital", "operating_cash"))
    assert incremental_capital > 0
    # 支配性参数分别独立重跑，其他输入保持原值。
    altered = deepcopy(inputs["paths"]["base"])
    altered["gross_margin"] = [value - 0.01 for value in altered["gross_margin"]]
    _, lower_margin_rows = operating_path(inputs, altered)
    altered = deepcopy(inputs["paths"]["base"])
    altered["trade_ratio"] = [value + 0.03 for value in altered["trade_ratio"]]
    _, slower_turn_rows = operating_path(inputs, altered)
    base_rate = (low["rate"] + high["rate"]) / 2
    base_multiple = (low["terminal_multiple"] + high["terminal_multiple"]) / 2
    mid = present_value(payouts, base_rate, price_earnings_endpoint(latest, shares, base_multiple))

    def discounted_path_value(rows):
        return present_value([row["distribution"] / shares for row in rows], base_rate,
                             price_earnings_endpoint(rows[-1], shares, base_multiple))

    output = {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": {"low": low["value"], "high": high["value"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": payouts,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["terminal_per_share"], "high": high["terminal_per_share"]}},
        },
        "scenarios": {"currency": "CNY", **dict(zip(names, values, strict=True)),
                      "horizon_note": inputs["horizon_note"]},
        "return_model_note": inputs["return_model_note"],
        "fully_diluted_shares": round(shares * 1e8),
        "opening_financial_assets": round(opening_cash, 3),
        "valuation_endpoints": details,
        "base_operating_path": [
            {key: round(row[key], 4) for key in ("year", "sales", "ebit_margin", "ordinary_profit", "trade_capital",
                                                   "reinvestment", "fcfe_before_distribution", "distribution",
                                                   "retained_financial_assets", "parent_financial_resources",
                                                   "parent_distributable_retained")}
            for row in base_rows
        ],
        "base_year_5_product_sales": {key: round(value, 2) for key, value in latest["product_sales"].items()},
        "incremental_operating_return_y1_to_y5": round(
            (latest["ebit"] - first["ebit"]) * (1 - inputs["paths"]["base"]["tax_rate"]) / incremental_capital, 4),
        "incremental_operating_capital_y1_to_y5": round(incremental_capital, 3),
        "secondary_dcf": {key: round(value, 4) for key, value in dcf.items()},
        "sensitivity_value_per_share": {
            "mid": round(mid, 2), "gross_margin_minus_one_point": round(discounted_path_value(lower_margin_rows), 2),
            "trade_capital_share_plus_three_points": round(discounted_path_value(slower_turn_rows), 2),
            "discount_rate_plus_one_point": round(present_value(
                payouts, base_rate + 0.01, price_earnings_endpoint(latest, shares, base_multiple)), 2),
        },
    }
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    # 同一正式公式，连续五年每年领取 10，第五年末再收到 100，按 10% 恰好值 100。
    assert isclose(present_value([10] * 5, 0.10, 100), 100)
    output = calculate(json.loads(args.input.read_text(encoding="utf-8")))
    formatted = json.dumps(output, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(formatted, encoding="utf-8")
    else:
        print(formatted, end="")


if __name__ == "__main__":
    main()
