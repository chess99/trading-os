"""三峰环境 2026Q3 普通股现金模型。仅依赖 Python 3 标准库。"""
import argparse
import json
from math import isclose
from pathlib import Path


def present_value(cashflows, discount):
    return sum(amount / (1 + discount) ** year for year, amount in enumerate(cashflows, 1))


def starting_bridge(facts):
    q3 = facts["q3"]
    h1 = facts["h1"]
    # Q3 未列到期负债细分，承接 H1 到期非融资类准备/利息量级。
    current_financial = q3["current_noncurrent_liabilities"] - h1["current_provisions"] - h1["current_accrued_interest"]
    assert isclose(q3["group_equity"] - q3["minority_equity"], q3["common_equity"], abs_tol=1e-8)
    return {
        "interest_bearing_debt_proxy": sum((q3["short_loans"], current_financial, q3["long_loans"], q3["ordinary_bonds"], q3["long_leases"])),
        "liquid_cash": q3["cash_equivalent"] + q3["trading_liquid_assets"],
        "restricted_excluded": q3["cash_and_bank"] - q3["cash_equivalent"],
        "ordinary_book_equity": q3["common_equity"],
        "ordinary_capex_spread_9m": q3["ocf_9m"] - q3["capex_9m"],
        "cash_interest_residual_9m": q3["cash_interest_and_dividends_paid_9m"] - q3["public_dividends"] - q3["minority_distributions_9m"],
    }


def after_tax_interest(debt, path):
    return debt * path["interest_rate"] * (1 - path["income_tax"]) * path["interest_common_share"]


def five_year_cash(path, bridge, shares):
    cash = bridge["liquid_cash"]
    debt = bridge["interest_bearing_debt_proxy"]
    rows = []
    for index, planned_dps in enumerate(path["planned_dividend_per_share"]):
        flow = {key: values[index] for key, values in path.items() if isinstance(values, list)}
        interest = after_tax_interest(debt, path)
        normalized_profit = flow["operating_profit_before_finance"] + flow["external_build_profit_after_tax"] - interest
        free_cash = (normalized_profit + flow["common_d_and_a"] - flow["maintenance_and_handover"]
                     - flow["expansion_and_equity_funding"] - flow["current_collection_drag"]
                     - flow["equity_accounting_to_cash_drag"] + flow["ipark2"] - flow["net_debt_repay"]
                     + flow["old_receivables_cash"] - flow["old_payables_cash"])
        dividend = min(planned_dps * shares, flow["upstream_cap"],
                       max(cash + free_cash - path["liquidity_reserve"], 0))
        debt -= flow["net_debt_repay"]
        cash += free_cash - dividend
        assert min(cash, debt, dividend) >= 0
        rows.append({"year": index + 1, "ordinary_profit_ex_dboproject": normalized_profit, "interest": interest,
                     "ordinary_free_cash_before_dividends": free_cash, "dividend_per_share": dividend / shares,
                     "closing_liquid_cash": cash, "closing_debt": debt})
    assert len(rows) == 5
    assert isclose(cash, bridge["liquid_cash"] + sum(row["ordinary_free_cash_before_dividends"] - row["dividend_per_share"] * shares for row in rows))
    assert isclose(debt, bridge["interest_bearing_debt_proxy"] - sum(path["net_debt_repay"]))
    return rows


def tail_cashflows(case, path, opening_debt):
    """首批较早期满，后续项目逐年到期。每年收回当年现金，期末移交资产残值为零。"""
    debt = opening_debt
    annual_principal = debt / case["tail_debt_years"]
    flat_years = case["tail_flat_years"]
    end_year = case["tail_end_years"]
    extra_first, extra_last = case["tail_extra_handover"]
    tail = []
    for year in range(1, end_year + 1):
        runway = 1.0 - max(0.0, (year - flat_years) / (end_year - flat_years + 1))
        organic = (1 + case["tail_pre_runoff_growth"]) ** (min(year, flat_years) - 1)
        debt_repay = min(annual_principal, debt)
        base_cash = case["tail_cash_before_debt"] * runway * organic
        extra_handover = (extra_first if year == flat_years else 0.0) + (extra_last if year == end_year else 0.0)
        dbo_project_cash = case["tail_dbo_cash"] if year <= case["tail_confirmed_dbo_years"] else 0.0
        available = base_cash - after_tax_interest(debt, path) - debt_repay - extra_handover + dbo_project_cash
        debt -= debt_repay
        tail.append(available * case["tail_cash_share"] if available > 0 else available)
    assert isclose(debt, 0.0, abs_tol=1e-9)
    return tail


def scenario(case, path, bridge, shares):
    rows = five_year_cash(path, bridge, shares)
    distributions = [step["dividend_per_share"] for step in rows]
    last = rows[-1]
    usable_surplus = max(0.0, last["closing_liquid_cash"] - path["liquidity_reserve"]) * path["upstream_cash_share"]
    tail = tail_cashflows(case, path, last["closing_debt"])
    tail_business_pv_year5 = present_value(tail, case["discount"])
    dcf_terminal = (tail_business_pv_year5 + usable_surplus) / shares
    normalized_year5_profit = last["ordinary_profit_ex_dboproject"]
    # 归母盈利倍数已经包含经营杠杆，期末只加受资金权限约束的超额现金。
    comparable_terminal = (normalized_year5_profit * case["earnings_multiple"] + usable_surplus) / shares
    dcf = present_value(distributions[:-1] + [distributions[-1] + dcf_terminal], case["discount"])
    comparable = present_value(distributions[:-1] + [distributions[-1] + comparable_terminal], case["discount"])
    return {
        "value": dcf, "comparable_value": comparable, "discount": case["discount"],
        "terminal_per_share": dcf_terminal, "comparable_terminal_per_share": comparable_terminal,
        "terminal_weight": dcf_terminal / (1 + case["discount"]) ** 5 / dcf,
        "distributions_per_share": [round(distribution, 8) for distribution in distributions],
        "year_5_usable_surplus": usable_surplus,
        "year_5_cash_tail_pv": tail_business_pv_year5,
        "year_6_tail_cash": tail[0],
        "year_5_profit": normalized_year5_profit,
        "year_5_debt": last["closing_debt"],
        "year_5_cash_before_reserve": last["closing_liquid_cash"],
        "five_year_ordinary_profit_ex_dboproject": [step["ordinary_profit_ex_dboproject"] for step in rows],
        "five_year_ordinary_free_cash_before_dividends": [step["ordinary_free_cash_before_dividends"] for step in rows],
    }


def build_result(data):
    bridge = starting_bridge(data["facts"])
    shares = data["facts"]["shares_100m"]
    cases = data["scenarios"]
    models = {name: scenario(case, data["paths"][case["path"]], bridge, shares) for name, case in cases.items()}
    ordered_anchors = [round(model["value"], 2) for model in models.values()]
    assert 0 <= ordered_anchors[0] and sorted(ordered_anchors) == ordered_anchors
    low, high = models["base_low"], models["base_high"]
    assert low["distributions_per_share"] == high["distributions_per_share"]
    value_range = {"low": round(low["value"], 2), "high": round(high["value"], 2), "currency": "CNY"}
    scenarios = {"currency": "CNY", **dict(zip(models, ordered_anchors)), "horizon_note": data["model_notes"]["horizon_note"]}
    terminal_range = {"low": round(low["terminal_per_share"], 6), "high": round(high["terminal_per_share"], 6)}
    for label, model in (("low", low), ("high", high)):
        payouts = low["distributions_per_share"]
        recomputed = present_value(payouts[:-1] + [payouts[-1] + terminal_range[label]], model["discount"])
        assert round(recomputed, 2) == value_range[label]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": value_range, "scenarios": scenarios,
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["as_of"], "base_case_distributions_per_share": low["distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminal_range}
        },
        "return_model_note": data["model_notes"]["return_model_note"],
        "model_diagnostics": {"starting_bridge": bridge, "scenarios": models}
    }


def verify_examples():
    assert isclose(present_value([11.0, 121.0], 0.10), 110.0)
    case = {"tail_debt_years": 1, "tail_flat_years": 1, "tail_end_years": 2, "tail_pre_runoff_growth": 0.0,
            "tail_cash_before_debt": 10.0, "tail_extra_handover": [0.0, 1.0],
            "tail_dbo_cash": 0.0, "tail_confirmed_dbo_years": 0, "tail_cash_share": 1.0}
    path = {"interest_rate": 0.0, "income_tax": 0.0, "interest_common_share": 1.0}
    assert tail_cashflows(case, path, 4.0) == [6.0, 4.0]


def main():
    default_input = Path(__file__).with_name(Path(__file__).stem + "-input.json")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=default_input)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    verify_examples()
    result = build_result(json.loads(args.input.read_text(encoding="utf-8")))
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(output, encoding="utf-8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
