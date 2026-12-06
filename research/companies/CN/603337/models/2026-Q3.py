"""杰克科技普通股现金分配、第五年权益与经营终态，金额以亿元表示。"""
import argparse
from copy import deepcopy
import json
from math import floor, isclose
from pathlib import Path


HERE = Path(__file__).resolve().parent


def present_value(cash_flows, discount_rate):
    return sum(cash / (1 + discount_rate) ** year
               for year, cash in enumerate(cash_flows, start=1))


def equity_present_value(distributions, terminal, discount_rate):
    return present_value(distributions, discount_rate) + terminal / (1 + discount_rate) ** len(distributions)


def opening_bridge(facts):
    ordinary = facts["issued_shares"] - facts["treasury_shares"]
    shares = (ordinary + facts["ungranted_reserved_shares"]) / 100_000_000
    debt = sum(facts["debt_accounts"].values())
    surplus_cash = (sum(facts["eligible_financial_assets"].values())
                    - facts["operating_cash_reserve"] - facts["q3_dividend_cash_payable"]
                    - facts["minority_financial_reserve"])
    net_operating_capital = (sum(facts["operating_assets"].values())
                             - sum(facts["operating_liabilities"].values())
                             - facts["minority_book"] + facts["minority_financial_reserve"])
    # 注销已经在库存股账户中的股份，发行股与库存股同时下降。
    cancellation = facts["pending_treasury_cancellation_shares"]
    assert facts["issued_shares"] - cancellation - (facts["treasury_shares"] - cancellation) == ordinary
    assert isclose(facts["parent_book"] + facts["minority_book"], facts["total_book"], abs_tol=1e-8)
    return {"actual_ordinary_shares": ordinary, "fully_diluted_shares_100m": shares,
            "debt": debt, "surplus_cash": surplus_cash,
            "operating_invested_capital": net_operating_capital,
            "recognized_financial_assets": sum(facts["eligible_financial_assets"].values())}


def continue_operations(year_five, assumptions):
    """显性过渡五年，再按照维持终态增速所需的资本留存资本化。"""
    earnings = year_five["parent_nopat"]
    previous_growth = year_five["parent_nopat_growth"]
    stable_growth = assumptions["steady_growth"]
    rate = assumptions["steady_operating_discount_rate"]
    incremental_return = assumptions["steady_incremental_return"]
    assert rate > stable_growth >= 0
    assert incremental_return > stable_growth
    flows = []
    for year in range(1, 6):
        growth = previous_growth + (stable_growth - previous_growth) * year / 5
        investment = max(0, earnings * growth) / incremental_return
        earnings *= 1 + growth
        flows.append(earnings - investment)
    continuing_cash = earnings * (1 + stable_growth) - earnings * stable_growth / incremental_return
    terminal_value = continuing_cash / (rate - stable_growth)
    y5_operation_value = equity_present_value(flows, terminal_value, rate)
    return y5_operation_value, terminal_value / (1 + rate) ** 5


def project(start, facts, assumptions, distributions=None):
    shares = start["fully_diluted_shares_100m"]
    core = facts["normalized_2026_other_revenue"]
    systems = facts["normalized_2026_systems_revenue"]
    prior_nopat = (core + systems) * facts["normalized_2026_ebit_margin"] * (1 - assumptions["tax"])
    prior_nopat -= facts["normalized_2026_minority_nopat"]
    cash = start["surplus_cash"]
    debt = start["debt"]
    net_operating_capital = start["operating_invested_capital"]
    years = []
    margins = [gross - expenses - research - other for gross, expenses, research, other in
               zip(assumptions["gross_margin"], assumptions["selling_and_admin_ratio"],
                   assumptions["research_ratio"], assumptions["other_operating_cost_ratio"], strict=True)]
    inputs = zip(assumptions["other_growth"], assumptions["systems_growth"], margins,
                 assumptions["cash_capex"], assumptions["working_capital_investment"],
                 assumptions["principal_payments"], assumptions["acquisition_payments"], strict=True)
    for index, (other_growth, systems_growth, margin, capex, working_capital, principal, acquisition) in enumerate(inputs):
        core *= 1 + other_growth
        systems *= 1 + systems_growth
        revenue = core + systems
        minority = assumptions["minority_nopat_share_of_revenue"] * revenue
        nopat = revenue * margin * (1 - assumptions["tax"]) - minority
        amortization = assumptions["depreciation_rate"] * revenue
        after_tax_financing = ((debt - principal / 2) * assumptions["borrowing_rate"]
                               * (1 - assumptions["tax"]))
        cash_income = cash * assumptions["net_cash_yield"]
        fcfe = nopat + amortization - capex - working_capital - after_tax_financing + cash_income
        fcfe -= principal + acquisition
        if distributions is None:
            payout = min(max(0, fcfe), max(0, nopat - after_tax_financing) * assumptions["payout_ratio"])
            distribution = floor(payout / shares * 100) / 100
        else:
            distribution = distributions[index]
        cash_close = cash + fcfe - distribution * shares
        net_operating_capital += capex + working_capital - amortization + acquisition
        assert isclose(cash_close + distribution * shares - cash, fcfe, abs_tol=1e-10)
        assert debt >= principal and cash_close >= 0
        debt -= principal
        years.append({
            "other_revenue": core, "systems_revenue": systems, "revenue": revenue, "operating_margin": margin,
            "parent_nopat": nopat, "parent_nopat_growth": nopat / prior_nopat - 1,
            "depreciation": amortization, "cash_capex": capex, "working_capital_investment": working_capital,
            "debt_outstanding": debt, "principal_payment": principal, "acquisition_payment": acquisition,
            "after_tax_financing_cost": after_tax_financing, "cash_income": cash_income,
            "parent_normalized_profit": nopat - after_tax_financing + cash_income,
            "parent_fcfe_before_dividends": fcfe, "distribution": distribution, "surplus_cash": cash_close,
            "net_operating_capital": net_operating_capital,
        })
        prior_nopat = nopat
        cash = cash_close

    assert len(years) == 5
    y5 = years[-1]
    operating_value, distant_value = continue_operations(y5, assumptions)
    equity_bridge = y5["surplus_cash"] - y5["debt_outstanding"]
    end_equity_value = (operating_value + equity_bridge) / shares
    # 以Y5税后经营利润乘营业资产倍数，再用相同桥接得到普通股权益。
    matrix_end_equity_value = (y5["parent_nopat"] * assumptions["operating_nopat_multiple"] + equity_bridge) / shares
    cash = [year["distribution"] for year in years]
    rate = assumptions["equity_discount_rate"]
    current_value = equity_present_value(cash, end_equity_value, rate)
    terminal_pv = end_equity_value / (1 + rate) ** 5
    incremental_investment = y5["net_operating_capital"] - years[0]["net_operating_capital"]
    incremental_nopat = y5["parent_nopat"] - years[0]["parent_nopat"]
    return {
        "years": years, "distributions": cash, "discount_rate": rate, "current_value": current_value,
        "year_5_equity": end_equity_value, "year_5_operating_value": operating_value,
        "year_5_cash_debt_bridge": equity_bridge, "year_5_pv_share": terminal_pv / current_value,
        "distant_pv_share": distant_value / shares / (1 + rate) ** 5 / current_value,
        "matrix_current_value": equity_present_value(cash, matrix_end_equity_value, rate),
        "year_1_to_5_incremental_investment": incremental_investment,
        "year_1_to_5_incremental_nopat": incremental_nopat,
        "year_1_to_5_incremental_return": (incremental_nopat / incremental_investment
                                           if incremental_investment > 0 else None),
    }


def parent_payment_capacity(start, facts, parent_path, distributions, stress_payment=0):
    cash = facts["assumed_distributable_parent_open_cash"] - stress_payment
    retained_earnings = facts["historical_h1_parent_retained_earnings"]
    for earnings, received, per_share in zip(parent_path["qualified_parent_earnings"],
                                             parent_path["cash_upstream"], distributions, strict=True):
        payout = per_share * start["fully_diluted_shares_100m"]
        cash += received - payout
        retained_earnings += earnings * (1 - parent_path["statutory_reserve_rate"]) - payout
        if cash < facts["parent_cash_buffer"] or retained_earnings < 0:
            return {"meets_cash_and_profit_constraints": False, "cash_on_first_breach": cash}
    return {"meets_cash_and_profit_constraints": True, "closing_cash": cash,
            "closing_retained_earnings": retained_earnings}


def solve(inputs):
    facts = inputs["facts"]
    assumptions = inputs["paths"]
    start = opening_bridge(facts)
    base_cash = inputs["base_cash_distributions_per_share"]
    paths = {name: project(start, facts, assumptions[name], base_cash if name.startswith("base_") else None)
             for name in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")}
    anchors = {key: round(value["current_value"], 2) for key, value in paths.items()}
    assert list(anchors.values()) == sorted(anchors.values())
    assert min(anchors.values()) > 0
    low, high = paths["base_low"], paths["base_high"]
    assert low["distributions"] == high["distributions"] == base_cash
    assert all(year["parent_fcfe_before_dividends"] >= year["distribution"] * start["fully_diluted_shares_100m"]
               for path in (low, high) for year in path["years"])
    value_range = {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"}
    terminal = {label: round(path["year_5_equity"], 4) for label, path in (("low", low), ("high", high))}
    for label, path in (("low", low), ("high", high)):
        assert round(equity_present_value(base_cash, terminal[label], path["discount_rate"]), 2) == value_range[label]
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": base_cash,
        "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
    }
    sensitivity = {}
    for label in ("base_low", "base_high"):
        base_assumptions = assumptions[label]
        trial = deepcopy(base_assumptions)
        trial["research_ratio"] = [ratio + 0.01 for ratio in trial["research_ratio"]]
        high_dividend_adjustment = facts["half_year_announced_dividend_total"] - facts["q3_dividend_cash_payable"]
        sensitivity[label] = {
            "operating_margin_minus_1pp": project(start, facts, trial, base_cash)["current_value"],
            "extra_100m_cny_acquisition_payment_in_y1": project(
                start, facts, {**base_assumptions,
                               "acquisition_payments": [base_assumptions["acquisition_payments"][0] + 1,
                                                        *base_assumptions["acquisition_payments"][1:]]}, base_cash
            )["current_value"],
            "one_point_higher_equity_discount": equity_present_value(
                base_cash, paths[label]["year_5_equity"], base_assumptions["equity_discount_rate"] + .01
            ),
            "quarter_end_all_interim_dividend_cash_still_unpaid": project(
                {**start, "surplus_cash": start["surplus_cash"] - high_dividend_adjustment},
                facts, base_assumptions, base_cash
            )["current_value"],
            "extra_200m_cny_unverified_q4_operating_cash_drain": project(
                {**start, "surplus_cash": start["surplus_cash"] - 2},
                facts, base_assumptions, base_cash
            )["current_value"],
        }
    parent_capacity = parent_payment_capacity(start, facts, inputs["parent_path"], base_cash)
    assert parent_capacity["meets_cash_and_profit_constraints"]
    return {
        "symbol": inputs["symbol"], "report_period": inputs["report_period"],
        "value_range": value_range, "return_model": return_model,
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": inputs["horizon_note"]},
        "return_model_note": inputs["return_model_note"],
        "opening_bridge": start, "paths": paths, "sensitivity": sensitivity,
        "parent_payment_capacity": parent_capacity,
        "parent_incremental_bill_settlement_stress": parent_payment_capacity(
            start, facts, inputs["parent_path"], base_cash,
            stress_payment=inputs["parent_path"]["first_year_incremental_bill_settlement_stress"],
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    # 单年回报手算：第1年股息1元，期末普通股10元，折现10%，现值10元。
    assert isclose(equity_present_value([1], 10, .10), 10)
    result = solve(json.loads(args.input.read_text()))
    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload)
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
