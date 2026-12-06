"""爱美客普通股价值。运行 python 2026-Q3.py，可选 --input 与 --output。"""

import argparse
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


PRODUCTS = ("solution_sales", "gel_sales", "powder_sales", "other_sales")


def present_value(distributions, terminal, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal / (1 + rate) ** len(distributions)
    )


def starting_cash(capital):
    liquid_gross = sum(capital[name] for name in (
        "cash_q3", "financial_assets_current_q3", "current_maturities_q3",
        "debt_investments_q3",
    ))
    known_additions = capital["esop_payment_increment_assumed"]
    excluded = sum(capital[name] for name in (
        "traded_equity_exclusion_h1_proxy", "short_term_debt_q3",
        "current_lease_or_other_financing_q3", "long_term_lease_q3",
        "h1_contingent_acquisition_payables", "operating_liquidity",
        "minority_transfer_and_restricted_reserve", "ry001_future_commitment",
        "investment_fund_parent_commitment_ceiling",
    ))
    return liquid_gross, liquid_gross + known_additions - excluded


def forecast_year(products, foreign_sales, selling_rate, rd_rate, capex, previous_nwc, assumptions, basis):
    sales = sum(products)
    gross = sum(revenue * margin for revenue, margin in zip(
        products, assumptions["category_gross_margin"], strict=True
    ))
    selling = sales * selling_rate
    rd = sales * rd_rate
    ebit = gross - selling - rd - sales * assumptions["management_and_surcharges_rate"]
    group_profit = ebit * (1 - basis["tax_rate"])
    international_minority = (
        foreign_sales * assumptions["international_net_margin"]
        * (1 - basis["international_effective_parent_share"])
    )
    minority = international_minority + sales * assumptions["other_minority_rate"]
    profit = group_profit - minority
    nwc = sales * assumptions["nwc_rate"]
    da = sales * assumptions["da_rate"]
    reinvestment = capex - da + nwc - previous_nwc
    owner_cash = profit - reinvestment
    assert foreign_sales <= sales
    assert isclose(owner_cash + reinvestment, profit)
    return {
        "sales": sales, "profit": profit, "minority": minority, "nwc": nwc,
        "rd": rd, "selling": selling, "cash_capex": capex, "da": da,
        "owner_cash": owner_cash, "net_reinvestment": reinvestment,
    }


def project(assumptions, basis, capital, opening_cash):
    shares = capital["diluted_shares"]
    rate = assumptions["discount_rate"]
    stable_growth = assumptions["long_growth"]
    assert -1 < stable_growth < rate
    balance = opening_cash
    previous_nwc = basis["fy2026_nwc"]
    actual_distributions = []
    forecast = []
    for index in range(5):
        products = [assumptions[name][index] for name in PRODUCTS]
        row = forecast_year(
            products, assumptions["international_sales"][index], assumptions["selling_rate"][index],
            assumptions["rd_rate"][index], assumptions["cash_capex"][index], previous_nwc,
            assumptions, basis,
        )
        fraction = assumptions["cash_distribution_fraction"]
        distribution = (basis["distribution_per_share"][index] if fraction is None
                        else max(row["owner_cash"], 0) * fraction / shares)
        exceptional = assumptions["owner_arbitration_budget_y2"] if index == 1 else 0
        cash_yield = balance * capital["cash_net_yield"]
        assert distribution * shares <= row["owner_cash"]
        balance += row["owner_cash"] - exceptional + cash_yield - distribution * shares
        assert balance >= 0
        row.update(cash_balance=balance, cash_yield=cash_yield, claim_cash=exceptional)
        forecast.append(row)
        actual_distributions.append(distribution)
        previous_nwc = row["nwc"]

    assert isclose(balance, opening_cash + sum(
        row["owner_cash"] + row["cash_yield"] - row["claim_cash"] for row in forecast
    ) - sum(actual_distributions) * shares)
    foreign = assumptions["international_sales"][-1]
    bridge = []
    for step in range(6):
        growth = stable_growth + (assumptions["year6_growth"] - stable_growth) * (5 - step) / 5
        products = [revenue * (1 + growth) for revenue in products]
        foreign *= 1 + growth
        transition_capex = sum(products) * (
            assumptions["da_rate"] + 0.003 + basis["terminal_growth_capital_per_incremental_sales"] * growth
        )
        row = forecast_year(
            products, foreign, assumptions["selling_rate"][-1], assumptions["rd_rate"][-1],
            transition_capex, previous_nwc, assumptions, basis,
        )
        bridge.append(row["owner_cash"] / shares)
        previous_nwc = row["nwc"]
    year10_perpetuity = bridge[5] / (rate - stable_growth)
    year5_operating_value = present_value(bridge[:5], year10_perpetuity, rate)
    cash_recovery = assumptions["cash_recovery_fraction_from_y6"]
    year5_cash_value = balance * cash_recovery / (rate + cash_recovery - capital["cash_net_yield"])
    terminal = year5_operating_value + year5_cash_value / shares
    secondary_terminal = (forecast[-1]["profit"] * assumptions["secondary_pe"] + year5_cash_value) / shares
    value = present_value(actual_distributions, terminal, rate)
    secondary = present_value(actual_distributions, secondary_terminal, rate)
    return {
        "value": value, "secondary": secondary, "terminal": terminal,
        "terminal_operations": year5_operating_value, "terminal_net_cash": year5_cash_value / shares, "cash_balance_y5": balance,
        "terminal_pv_fraction": terminal / (1 + rate) ** 5 / value,
        "secondary_terminal": secondary_terminal, "distributions": actual_distributions,
        "forecast": forecast, "discount_rate": rate,
    }


def summarize(data):
    basis, capital = data["forecast_basis"], data["capital"]
    gross_cash, opening_cash = starting_cash(capital)
    assert isclose(present_value([11.0] * 5, 110.0, 0.1), 110.0)
    assert isclose(present_value([0.0] * 5, 161.051, 0.1), 100.0)
    cases = {name: project(assumptions, basis, capital, opening_cash)
             for name, assumptions in data["scenarios"].items()}
    order = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    for field in ("value", "secondary", "terminal"):
        values = [cases[name][field] for name in order]
        assert 0 <= min(values) and values == sorted(values)
    low, high = cases["base_low"], cases["base_high"]
    distributions = basis["distribution_per_share"]
    assert low["distributions"] == high["distributions"] == distributions
    terminals = {"low": round(low["terminal"], 4), "high": round(high["terminal"], 4)}
    values = {end: round(present_value(distributions, terminals[end], case["discount_rate"]), 2)
              for end, case in (("low", low), ("high", high))}
    assert values == {end: round(case["value"], 2) for end, case in (("low", low), ("high", high))}
    main_mid = (low["value"] + high["value"]) / 2
    secondary_mid = (low["secondary"] + high["secondary"]) / 2
    assert abs(secondary_mid / main_mid - 1) < 0.25

    def compact(case):
        rows = case["forecast"]
        return {
            "value": round(case["value"], 2), "secondary": round(case["secondary"], 2),
            "discount_rate": case["discount_rate"],
            "year5_terminal": round(case["terminal"], 4),
            "year5_operating_value": round(case["terminal_operations"], 4),
            "year5_cash_value_per_share": round(case["terminal_net_cash"], 4),
            "year5_cash_balance_hundred_million": round(case["cash_balance_y5"], 4),
            "terminal_pv_fraction": round(case["terminal_pv_fraction"], 4),
            "sales": [round(row["sales"], 3) for row in rows],
            "parent_operating_profit_after_tax": [round(row["profit"], 3) for row in rows],
            "parent_fcfe_before_special_items": [round(row["owner_cash"], 3) for row in rows],
            "net_reinvestment": [round(row["net_reinvestment"], 3) for row in rows],
            "cash_capex": [row["cash_capex"] for row in rows],
            "arbitration_cash_y2": rows[1]["claim_cash"],
        }

    sensitivities = {}
    for key, value_changes in {
        "discount_rate_up_1pp": {"discount_rate": 0.01},
        "long_growth_down_1pp": {"long_growth": -0.01},
        "selling_rate_up_2pp": {"selling_rate": 0.02},
        "cash_recovery_down_to_8pct": {"cash_recovery_fraction_from_y6": -0.08},
        "legacy_net_realization_down_5pct": {"solution_sales": -0.05, "gel_sales": -0.05},
        "full_legal_claim_at_current_group_attribution": {"owner_arbitration_budget_y2": 16 * basis["international_effective_parent_share"] - 1.75},
    }.items():
        changed = deepcopy(data["scenarios"]["base_low"])
        for field, delta in value_changes.items():
            if field in PRODUCTS:
                changed[field] = [sales * (1 + delta) for sales in changed[field]]
            elif field == "selling_rate":
                changed[field] = [rate + delta for rate in changed[field]]
            else:
                changed[field] += delta
        sensitivities[key] = round(project(changed, basis, capital, opening_cash)["value"] - low["value"], 2)

    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {**values, "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["model_as_of"], "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminals},
        },
        "scenarios": {
            "currency": "CNY",
            **dict(zip(order, (round(cases[name]["value"], 2) for name in order), strict=True)),
            "horizon_note": "单位为当前人民币元/完全稀释普通股。四档同时调整各品类收入、费率、资本开支和仲裁占用。基准两端使用同一组现金分配及各自第五年终值。",
        },
        "return_model_note": "两端均采用每股1.40、1.55、1.75、1.95、2.15元五笔普通股现金分配，分别按12.0%和11.0%折现各自第五年末权益。终值计入第六至十年经营过渡、稳态再投资和净金融储备分期回收价值。采用3.02592061亿完全稀释股，无净注销回购。",
        "opening_cash_cny": {"gross_hundred_million": round(gross_cash, 4),
                                "parent_adjusted_hundred_million": round(opening_cash, 4)},
        "cases": {name: compact(cases[name]) for name in order},
        "base_low_change_in_value_per_share": sensitivities,
    }


def main():
    script = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=script.with_name(f"{script.stem}-input.json"))
    parser.add_argument("--output", type=Path, default=script.with_name(f"{script.stem}-output.json"))
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    result = summarize(data)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
