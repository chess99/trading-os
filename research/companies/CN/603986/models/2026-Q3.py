"""兆易创新 A 股普通股研究。运行 python 2026-Q3.py [--output FILE]。"""
from __future__ import annotations

import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path

PERIOD = "2026-Q3"
HERE = Path(__file__).resolve().parent
INPUT = HERE / f"{PERIOD}-input.json"
BASE_NOTE = (
    "2027—2031年普通股现金股利按母公司法定利润预算、已到账资金及安全现金上限，以经营现金流为基础估计。"
    "两端使用同一组五笔分配和7.7百万股现存已授激励的保守全稀释口径，并将已支付拟注销回购同时用于现金和股数桥。"
    "第5年权益含第6—10年经营现金流、成熟期经营价值、留存后可实现的现金和单列后的金融资产及长鑫权益。"
    "基准两端折现率均为11.5%，个人红利税按持有A股满一年口径。"
)


def pv(cash_flows, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash_flows, start=1))


def holder_value(distributions, terminal_equity, rate):
    return pv(distributions, rate) + terminal_equity / (1 + rate) ** len(distributions)


def opening_bridge(data):
    q3 = data["q3_actual"]
    post = data["post_q3"]
    budget = data["capital_assumptions"]
    deposits = min(budget["eligible_long_deposits"], q3["monetary_funds"] - q3["cash_and_equivalents"])
    post_q3_repurchases = post["buyback_cumulative_cost"] - q3["buyback_cumulative_cost"]
    assert post_q3_repurchases >= 0
    free_cash = (
        q3["cash_and_equivalents"] + deposits - post_q3_repurchases - budget["fixed_minimum_cash"]
        - q3["bank_borrowings"] - q3["lease_floor_obligation"] - budget["minority_cash_reserve"]
        - budget["contingent_reserve"]
    )
    other_assets = (
        q3["trade_financial_assets"] * budget["trade_financial_assets_recovery"]
        + q3["noncurrent_financial_assets"] * budget["noncurrent_financial_assets_recovery"]
        + q3["equity_method_investments"] * budget["equity_method_recovery"]
        + budget["other_FVOCI_economic_value"] - budget["other_financial_exit_tax_reserve"]
    )
    nwc = (
        q3["inventory"] + q3["receivables_and_notes"] + q3["prepayments"]
        - q3["payables"] - q3["contract_liabilities"]
    )
    shares = (
        q3["A_issued"] + q3["H_issued"] - post["repurchased_for_cancellation"]
        + sum(post["A_outstanding_options"]) + post["H_granted_pending"]
    )
    parent_cash = budget["parent_opening_free_cash"]
    assert 0 < parent_cash < free_cash
    return {
        "economic_shares": shares, "free_cash": free_cash, "parent_opening_free_cash": parent_cash,
        "subsidiary_opening_free_cash": free_cash - parent_cash, "eligible_long_deposits": deposits,
        "post_q3_buyback_cash": post_q3_repurchases, "other_assets_net": other_assets, "nwc": nwc,
        "net_operating_capital": nwc + q3["fixed_and_construction"] + q3["intangible_and_development"],
    }


def operating_year(revenues, margins, rd_rate, opex_rate, nwc_rate, deposit, capex_rate, rd_cap_rate,
                   tax_rate, minority_rate, da_rate, previous_nwc, previous_capital, funding_charge=0.0):
    revenue = sum(revenues)
    gross_profit = sum(sales * margin for sales, margin in zip(revenues, margins))
    research = revenue * rd_rate
    operating_profit = gross_profit - research - revenue * opex_rate
    earnings_pre_tax = operating_profit - funding_charge
    minority = min(revenue * minority_rate, max(earnings_pre_tax, 0.0))
    normal_parent_net = earnings_pre_tax - max(earnings_pre_tax, 0.0) * tax_rate - minority
    da = revenue * da_rate
    fixed_capex = revenue * capex_rate
    rd_capex = revenue * rd_cap_rate
    nwc = revenue * nwc_rate + deposit
    net_investment = fixed_capex + rd_capex - da + nwc - previous_nwc
    operating_capital = previous_capital + net_investment
    fcfe = normal_parent_net - net_investment
    assert isclose(fcfe, normal_parent_net + da - fixed_capex - rd_capex - (nwc - previous_nwc), abs_tol=1e-9)
    return {
        "product_revenue": revenues, "revenue": revenue, "gross_margin": gross_profit / revenue,
        "research_expense": research, "parent_normal_profit": normal_parent_net, "minority_profit": minority,
        "da": da, "fixed_capex": fixed_capex, "capitalized_rd": rd_capex, "nwc_and_deposits": nwc,
        "net_operating_capital": operating_capital, "fcfe": fcfe, "financing_charge": funding_charge,
    }


def distribute(parent_cash, subsidiary_cash, legal, subsidiary_legal, row, policy, fund_call, option_cash):
    total_before = parent_cash + subsidiary_cash
    operating_cash = row["fcfe"]
    own = operating_cash * policy["parent"]
    declaration = min(
        max(0.0, subsidiary_cash - policy["floor"]) * policy["upstream"],
        subsidiary_legal,
    )
    internal_receipt = declaration * (1 - policy["upstream_tax"])
    parent_cash += own + internal_receipt + option_cash
    subsidiary_cash += operating_cash - own - declaration - fund_call

    normal_earnings = row["parent_normal_profit"]
    legal = max(0.0, legal + normal_earnings * policy["legal_share"] * 0.90 + internal_receipt)
    subsidiary_legal = max(0.0, subsidiary_legal - declaration + normal_earnings * (1 - policy["legal_share"]) * 0.90)
    dividend = min(
        max(0.0, operating_cash * policy["dividend"]),
        max(0.0, parent_cash - policy["floor"]),
        legal,
    )
    parent_cash -= dividend
    legal -= dividend
    movement = operating_cash - dividend - fund_call + option_cash - (declaration - internal_receipt)
    assert isclose(parent_cash + subsidiary_cash, total_before + movement, abs_tol=1e-9)
    return parent_cash, subsidiary_cash, legal, subsidiary_legal, dividend, internal_receipt, declaration - internal_receipt


def investment_end(data, path):
    cxmt = data["CXMT"]
    cash_to_parent = path["CXMT_normal_parent_net"] * path["CXMT_cash_conversion"]
    gross_stake = (cash_to_parent * path["CXMT_multiple"] * cxmt["shares_held"] / cxmt["shares_in_issue"]
                   * (1 - path["CXMT_holding_discount"]))
    exit_tax = max(0.0, gross_stake - cxmt["investment_cost"]) * cxmt["sale_tax_rate"]
    return gross_stake - exit_tax


def model_path(data, opening, label):
    base = data["base"]
    path = data["scenarios"][label]
    zero = [0.0] * len(data["product_columns"])
    rate = path.get("r", base["r"])
    q_delta = path.get("quantity_delta", zero)
    p_delta = path.get("price_delta", zero)
    m_delta = path.get("margin_delta", zero)
    cycle_effect = path.get("early_cycle_revenue_delta", [0.0] * 5)
    financing_rate = path.get("financing_rate", base["financing_rate"])
    recovery = path.get("asset_recovery", base["asset_recovery"])
    minority = path.get("minority_profit_on_sales", base["minority_profit_on_sales"])
    budget = data["capital_assumptions"]
    policy = {
        "parent": path.get("parent_generated_share", base["parent_generated_share"]),
        "upstream": path.get("upstream_rate", base["subsidiary_prior_cash_upstream_rate"]),
        "dividend": path.get("dividend_target", base["cash_dividend_target"]),
        "floor": path.get("parent_cash_floor", base["parent_safety_cash"]),
        "legal_share": base["statutory_earnings_proxy_rate"],
        "upstream_tax": budget["upstream_tax"],
    }
    parent_cash = opening["parent_opening_free_cash"]
    subsidiary_cash = opening["subsidiary_opening_free_cash"]
    h1 = data["h1_inherited"]
    legal = h1["parent_retained_earnings"] - h1["parent_valuation_gains_pre_tax"]
    subsidiary_legal = (
        h1["consolidated_retained_earnings"] - h1["parent_retained_earnings"]
    ) * budget["opening_subsidiary_legal_fraction"]
    nwc, capital = opening["nwc"], opening["net_operating_capital"]
    quantity_index = [1.0] * len(zero)
    price_index = [1.0] * len(zero)
    years, payments = [], []
    for index in range(5):
        for i in range(len(zero)):
            quantity_index[i] *= 1 + base["quantity_growth"][index][i] + q_delta[i]
            price_index[i] *= 1 + base["price_growth"][index][i] + p_delta[i]
        realized_prices = [
            p * (1 + cycle_effect[index] * weight)
            for p, weight in zip(price_index, [0.55, 0.85, 1.0, 0.18, 0.12])
        ]
        revenues = [
            sales * q * p for sales, q, p in
            zip(data["product_revenue_2026e"], quantity_index, realized_prices)
        ]
        margins = [
            margin + delta + cycle_effect[index] * weight
            for margin, delta, weight in zip(base["gross_margin"][index], m_delta, [0.32, 0.6, 0.72, 0.15, 0.1])
        ]
        deposit = base["supply_deposit"][index] * path.get("deposit_multiplier", 1.0)
        row = operating_year(
            revenues, margins, base["research_expense_rate"][index] + path.get("rd_expense_delta", 0.0),
            base["selling_admin_and_tax_rate"][index], base["nwc_rate"][index] + path.get("nwc_delta", 0.0),
            deposit, base["fixed_capex_rate"][index] + path.get("capex_delta", 0.0),
            base["capitalized_rd_rate"][index], base["tax_rate"], minority, base["da_rate"], nwc, capital,
            funding_charge=deposit * financing_rate,
        )
        nwc, capital = row["nwc_and_deposits"], row["net_operating_capital"]
        fund_call = budget["due_commitment_cash"][index]
        option_cash = budget["option_and_award_proceeds"][index]
        parent_cash, subsidiary_cash, legal, subsidiary_legal, dividend, receipt, leakage = distribute(
            parent_cash, subsidiary_cash, legal, subsidiary_legal, row, policy, fund_call, option_cash,
        )
        row.update(
            year=2027 + index, quantity_index=quantity_index.copy(), price_index=realized_prices,
            gross_per_2026_price_unit=[p * m for p, m in zip(realized_prices, margins)],
            parent_cash=parent_cash, subsidiary_cash=subsidiary_cash, parent_legal_capacity=legal,
            upstream_receipt=receipt, upstream_tax=leakage, dividend=dividend,
            fund_call=fund_call, option_proceeds=option_cash,
        )
        years.append(row)
        payments.append(dividend)

    tail = []
    terminal_growth = path["tail_growth"]
    for index in range(6):
        weight = min(index / 4, 1)
        revenues = [
            sales * (1 + initial_growth * (1 - weight) + terminal_growth * weight)
            for sales, initial_growth in zip(revenues, path["tail_quantity_growth"])
        ]
        rd_rate = base["research_expense_rate"][-1] + path.get("rd_expense_delta", 0.0)
        tail_opex = base["tail_operating_expense_rate"] - base["research_expense_rate"][-1]
        tail_deposit = 0.50 * path.get("deposit_multiplier", 1.0) * (1 + terminal_growth) ** (index + 1)
        row = operating_year(
            revenues, path["tail_margin"], rd_rate, tail_opex,
            base["tail_nwc_rate"] + path.get("nwc_delta", 0.0), tail_deposit,
            base["tail_capex_rate"] + path.get("capex_delta", 0.0), base["tail_rd_cap_rate"],
            base["tax_rate"], minority, base["da_rate"], nwc, capital, funding_charge=tail_deposit * financing_rate,
        )
        nwc, capital = row["nwc_and_deposits"], row["net_operating_capital"]
        tail.append(row)

    assert rate > terminal_growth and tail[-1]["fcfe"] > 0
    steady_value_at_y10 = tail[-1]["fcfe"] / (rate - terminal_growth)
    operating_end = pv([row["fcfe"] for row in tail[:-1]], rate) + steady_value_at_y10 / (1 + rate) ** 5
    cash_end = parent_cash + subsidiary_cash * recovery
    cxmt_end = investment_end(data, path)
    other_end = opening["other_assets_net"] * recovery + sum(budget["due_commitment_cash"]) * budget["fund_recovery"]
    investment_and_cash_end = cash_end + cxmt_end + other_end
    terminal_equity = operating_end + investment_and_cash_end
    matrix_terminal = tail[0]["parent_normal_profit"] * path["terminal_earnings_multiple"] + investment_and_cash_end
    cash_movements = sum(y["fcfe"] - y["dividend"] - y["fund_call"] + y["option_proceeds"] - y["upstream_tax"] for y in years)
    assert isclose(parent_cash + subsidiary_cash, opening["free_cash"] + cash_movements)
    share_unit = opening["economic_shares"] / 1e9
    by_share = [amount / share_unit for amount in payments]
    return {
        "discount_rate": rate, "terminal_growth": terminal_growth,
        "distributions": by_share, "terminal_per_share": terminal_equity / share_unit,
        "formal_pv": holder_value(by_share, terminal_equity / share_unit, rate),
        "matrix_pv": holder_value(by_share, matrix_terminal / share_unit, rate),
        "matrix_multiple": path["terminal_earnings_multiple"],
        "terminal_operating_value": operating_end, "terminal_net_cash": cash_end, "terminal_cxmt": cxmt_end,
        "terminal_other_financial": other_end, "Y6_parent_profit": tail[0]["parent_normal_profit"],
        "Y10_parent_profit": tail[4]["parent_normal_profit"], "Y11_fcfe": tail[-1]["fcfe"],
        "terminal_pv_weight": terminal_equity / share_unit / (1 + rate) ** 5 / holder_value(by_share, terminal_equity / share_unit, rate),
        "operating_years": years,
    }


def base_low_sensitivity(data):
    variations = {}

    more_expensive_capital = deepcopy(data)
    more_expensive_capital["base"]["r"] += 0.01
    variations["discount_rate_plus_1pp"] = more_expensive_capital

    lower_memory_margin = deepcopy(data)
    tail = lower_memory_margin["scenarios"]["base_low"]["tail_margin"]
    tail[:3] = [margin - 0.03 for margin in tail[:3]]
    variations["long_run_memory_margins_minus_3pp"] = lower_memory_margin

    delayed_upstream_cash = deepcopy(data)
    delayed_upstream_cash["base"]["subsidiary_prior_cash_upstream_rate"] = 0.0
    variations["upstream_dividends_stop_for_five_years"] = delayed_upstream_cash

    extra_commitment = deepcopy(data)
    extra_commitment["capital_assumptions"]["contingent_reserve"] += data["h1_inherited"]["capital_commitment"]
    variations["capital_commitment_fully_additional"] = extra_commitment

    outcomes = {}
    for label, changed in variations.items():
        case = model_path(changed, opening_bridge(changed), "base_low")
        outcomes[label] = {"value_per_share": case["formal_pv"], "distributions": case["distributions"]}
    return outcomes


def calculate(data):
    # 与正式端点共用折现函数。10/1.1 + (20+100)/1.1² = 13,100/121。
    assert isclose(holder_value([10, 20], 100, 0.10), 13100 / 121)
    assert data["CXMT"]["no_forecast_distributions_through_Y5"]
    opening = opening_bridge(data)
    paths = {label: model_path(data, opening, label) for label in data["scenarios"]}
    lo, hi = paths["base_low"], paths["base_high"]
    assert lo["distributions"] == hi["distributions"] and lo["discount_rate"] == hi["discount_rate"]
    assert lo["operating_years"] == hi["operating_years"]
    anchors = [path["formal_pv"] for path in paths.values()]
    assert anchors == sorted(anchors) and anchors[0] > 0
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": lo["formal_pv"], "high": hi["formal_pv"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": lo["distributions"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": lo["terminal_per_share"], "high": hi["terminal_per_share"]},
            },
        },
        "scenarios": {
            "currency": "CNY", **{label: path["formal_pv"] for label, path in paths.items()},
            "horizon_note": "各情景均按相同普通股计数和起点权益建模。结构受损改变单位盈利、份额、备货、资金成本与上划，"
                            "周期偏弱在数年内恢复，较乐观路径增加验证后的产品出货及相应开发、备货投入。基准两端共享前五年现金。",
        },
        "return_model_note": BASE_NOTE,
        "opening_equity_bridge_cny_bn": opening,
        "base_low_sensitivity": base_low_sensitivity(data),
        "scenario_calculation": paths,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    report = json.dumps(calculate(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
