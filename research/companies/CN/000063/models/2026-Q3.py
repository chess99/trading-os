"""运行 python 2026-Q3.py，在同目录重建简明结果。仅用标准库。"""
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def equity_pv(dividends, terminal, cost):
    return sum(x / (1 + cost) ** t for t, x in enumerate(dividends, 1)) + terminal / (1 + cost) ** len(dividends)


def continuation(nopat, growth, incremental_return, cost):
    """永续增长必须配对增量资本，终态价值在第5年末。"""
    assert cost > growth >= 0 and incremental_return > growth
    return nopat * (1 + growth) * (1 - growth / incremental_return) / (cost - growth)


def transition_value(nopat, growth, initial_return, final_return, cost):
    """第6—10年分别保留下一年增长需要的资本，第11年进入稳态。"""
    cashflows = []
    for year in range(5):
        nopat *= 1 + growth
        earned_return = initial_return + (final_return - initial_return) * year / 4
        cashflows.append(nopat * (1 - growth / earned_return))
    end_value = continuation(nopat, growth, final_return, cost)
    return equity_pv(cashflows, end_value, cost)


def opening(b):
    assets = b["cash_equivalents"] + (1 - b["asset_haircut"]) * (
        b["trading_assets"] + b["deposits_current"] + b["deposits_noncurrent"]
    )
    debt = sum(b[x] for x in ["short_loans", "short_bonds", "factoring", "current_maturities",
                               "long_loans", "bonds", "lease_long", "misc_long"])
    market_debt_ex_cb = debt - b["cb_book"]
    free_balance = assets - b["operating_cash_floor"] - market_debt_ex_cb + b["new_perp"]
    return {"eligible_assets": assets, "funded_claims_ex_cb": market_debt_ex_cb,
            "free_before_cb_reserve": free_balance, "locked_for_cb": b["cb_face"]}


def project(b, o, p, convert, *, terminal_cost, incremental_return):
    shares = b["issued"]  # 激励股回归流通的长期上限
    starting = opening(b)
    liquid = starting["free_before_cb_reserve"] - starting["locked_for_cb"]
    old_perp = b["other_equity"] - b["cb_equity"]
    # 单体资金只做支付上限，不另加到集团价值。先留足短期到期和H债回售款。
    parent_liquid = (b["parent_cash_eq"] + (b["parent_trading"] + b["parent_deposits_current"])
                     * p["parent_asset_available"] - b["parent_floor"] - b["parent_short_loans"]
                     - b["parent_short_bonds"] - b["parent_current_maturity"] - b["cb_face"])
    parent_profit_ceiling = b["parent_retained"]
    # 投资收益现金包括股利与其他收益；这笔单体现金已在集团内，只限制付款。
    parent_flow = (b["parent_cfo_9m"] + b["parent_invest_income_cash_9m"] - b["parent_capex_9m"]) * 4 / 3
    old_revenue = [v * 2 for v in o["half_revenues"]]
    dividends, profits, capital, retained = [], [], [], []
    for i in range(5):
        fraction = (i + 1) / 5
        revenue = [v * (1 + g) for v, g in zip(old_revenue, p["growth"])]
        margin = [a + (z - a) * fraction for a, z in zip(o["half_gross_margins"], p["gross_margins"])]
        expense_ratio = o["starting_expense_ratio"] + (p["expense_ratio"] - o["starting_expense_ratio"]) * fraction
        expense_ratio += p.get("temporary_margin_drag", [0] * 5)[i]
        ebit = sum(a * m for a, m in zip(revenue, margin)) - sum(revenue) * expense_ratio
        nopat = ebit - max(ebit, 0) * o["tax"]
        growth_sales = max(0, sum(revenue) - sum(old_revenue))
        net_investment = growth_sales * (p["wc_on_growth"] + p["fixed_on_growth"]) + p["legacy_wc"][i]
        # 两类资金分开。回售备付金不赚取利息，2028年若转股才释放并扩大股本。
        release = b["cb_face"] if convert and i == 1 else 0
        if convert and i == 1:
            shares += b["cb_shares"]
        escrow_release = b["escrow_h1"] * p["escrow_recovery"] if i == 1 else 0
        interest = liquid * (o["deposit_rate_after_tax"] if liquid >= 0 else p["funding_rate"])
        coupon = b["old_coupon_budget"] + (b["new_coupon"] if i < 3 else 0)
        new_perp_redemption = b["new_perp"] if i == 2 else 0
        cash_earnings = nopat + interest - coupon - p["exceptional_cash"][i]
        distributable = cash_earnings - net_investment - new_perp_redemption
        parent_liquid += parent_flow + p["parent_yearly_extra_cash"] + release - new_perp_redemption - coupon
        payment = max(0, min(cash_earnings * p["cash_payout"], distributable * 0.75,
                             parent_liquid, parent_profit_ceiling))
        parent_liquid -= payment
        parent_profit_ceiling -= payment
        assert parent_profit_ceiling >= -1e-9
        dividends.append(payment / shares)
        next_liquid = liquid + release + escrow_release + distributable - payment
        assert isclose(next_liquid - liquid, release + escrow_release + cash_earnings - net_investment - new_perp_redemption - payment, abs_tol=1e-8)
        liquid = next_liquid
        profits.append(nopat)
        capital.append(net_investment)
        retained.append(liquid)
        old_revenue = revenue

    enterprise = transition_value(nopat, p["g"], p["transition_start_return"], incremental_return, terminal_cost)
    # 无单独经营利润入账的联营投资和非流动金融资产，仅在期末按折减本金认列。
    investments = b["associates"] * p["associate_realization"] + b["other_financial_assets"] * p["other_financial_realization"]
    terminal = max(0, (enterprise + investments + liquid - old_perp - b["minority"]) / shares)
    value = equity_pv(dividends, terminal, p["cost"])
    return {"value": value, "dividends": dividends, "terminal": terminal,
            "settlement": "convert" if convert else "cash_put", "shares": shares, "parent_liquid_y5": parent_liquid,
            "revenue_y5": sum(revenue), "nopat_y5": nopat, "nopat_margin_y5": nopat / sum(revenue),
            "terminal_operating_multiple": enterprise / nopat, "operating_capital_y2_to_y5": sum(capital[1:]),
            "nopat_increase_y1_to_y5": profits[-1] - profits[0], "closing_liquid": liquid,
            "terminal_financial_investments": investments, "net_capital_five_years": sum(capital), "min_liquid": min(retained),
            "terminal_pv_fraction": terminal / (1 + p["cost"]) ** 5 / value}


def scenario(b, o, p, terminal_cost=None, incremental_return=None):
    kwargs = {"terminal_cost": terminal_cost or p["cost"], "incremental_return": incremental_return or p["incremental_return"]}
    options = [project(b, o, p, convert, **kwargs) for convert in (False, True)]
    # 两种合同结算中取原普通股索取权较低者。所有情景均测试相同的完全稀释股本。
    chosen = min(options, key=lambda option: option["value"])
    return dict(chosen, settlement_pvs={x["settlement"]: x["value"] for x in options})


def rounded_output(value):
    if isinstance(value, float):
        return round(value, 8)
    if isinstance(value, list):
        return [rounded_output(item) for item in value]
    if isinstance(value, dict):
        return {key: rounded_output(item) for key, item in value.items()}
    return value


def main():
    d = json.loads((HERE / "2026-Q3-input.json").read_text())
    b, o, paths = d["balance"], d["operating"], d["paths"]
    results = {k: scenario(b, o, paths[k]) for k in ("structural_bear", "cyclical_bear", "bull")}
    for side, args in d["base_endpoints"].items():
        results["base_" + side] = scenario(b, o, paths["base"], **args)
    lo, hi = results["base_low"], results["base_high"]
    assert lo["dividends"] == hi["dividends"]
    order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    values = [round(results[key]["value"], 2) for key in order]
    assert min(values) >= 0 and values == sorted(values)
    # 手算：永续无增长经营利润1、资金成本10%，期末价值10；一年分1、期末10，现值10。
    assert isclose(continuation(1, 0, .1, .1), 10) and isclose(equity_pv([1], 10, .1), 10)
    assert isclose(transition_value(1, .02, .1, .1, .09), continuation(1, .02, .1, .09))
    common_book = b["parent_equity"] - b["other_equity"]
    book = d["book_check"]
    alternate = []
    for roe, cost in zip(book["roe"], book["cost"]):
        multiple = (roe - book["g"]) / (cost - book["g"])
        alternate.append(min(common_book * multiple / b["issued"],
                             (common_book * multiple + b["cb_face"]) / (b["issued"] + b["cb_shares"])))
    dividends = [round(v, 4) for v in lo["dividends"]]
    term_range = {"low": round(lo["terminal"], 4), "high": round(hi["terminal"], 4)}
    out = {
        "symbol": "CN:000063", "report_period": "2026-Q3",
        "value_range": {"low": values[2], "high": values[3], "currency": "CNY"},
        "scenarios": {"currency": "CNY", **dict(zip(order, values)), "horizon_note": d["horizon_note"]},
        "valuation_note": d["valuation_note"], "return_model_note": d["return_model_note"],
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": d["cutoff"], "base_case_distributions_per_share": dividends,
                         "base_case_terminal_equity_value_range_per_share": {"year_5": term_range}},
        "balance_bridge_bn": {**opening(b), "common_book": common_book, "diluted_shares": b["issued"] + b["cb_shares"]},
        "crosscheck_book_value": [round(v, 2) for v in alternate],
        "path_results": results,
        "hkd_per_share_pretax_equivalent": {key: round(results[key]["value"] / b["fx_cny_per_hkd"], 2) for key in order},
        "sensitivity": {"base_lower_margin_1pt": round(scenario(b, o, dict(paths["base"], expense_ratio=paths["base"]["expense_ratio"] + 0.01))["value"], 2),
                        "base_mid": round(scenario(b, o, paths["base"])["value"], 2),
                        "no_escrow_release": round(scenario(b, o, dict(paths["base"], escrow_recovery=0))["value"], 2)}
    }
    (HERE / "2026-Q3-output.json").write_text(json.dumps(rounded_output(out), ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
