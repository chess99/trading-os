"""Reproduce Richful's ordinary-share valuation using the adjacent JSON input."""
import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path


def present_value(amounts, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(amounts, 1))


def distribute(cash, floor, accessible_fraction, legal_reserve, policy_limit):
    assert cash >= floor - 1e-8, "Required operating cash is unfunded"
    return max(0, min((cash - floor) * accessible_fraction, legal_reserve, policy_limit))


class FundingGap(ValueError):
    pass


def run_five_years(opening, path):
    wc = opening["working_capital"]
    ring = opening["project_cash_budget"]
    cash = (opening["cash_equivalents"] + opening["trading_assets"] - ring
            - opening["executed_buyback"])
    debt = opening["ordinary_debt"]
    repurchase_debt = 0
    parent_retained = opening["parent_retained_h1"]
    reserve = opening["parent_statutory_reserve_h1"]
    reserve_target = opening["fully_diluted_shares_m"] * 0.5
    fund_book = opening["financial_investments"]
    capital = opening["operating_fixed_capital"] + wc
    results = []
    for index, units in enumerate(path["volume_kt"]):
        start_cash, start_debt, start_buyback_debt = cash, debt, repurchase_debt
        revenue = units * path["price_thousand"][index] + path["other_sales"][index]
        gross = path["gross_margin"][index]
        expenses = path["operating_expense_ratio"][index]
        domestic_ebit = revenue * (gross - expenses)
        jv_sales = path["jv_sales"][index]
        jv_ebit = jv_sales * path["jv_margin"][index] * opening["jv_ownership"]
        nopat = domestic_ebit * opening["legacy_ownership"] * (1 - path["tax"])
        nopat += jv_ebit * (1 - path["jv_cash_tax"])
        target_wc = revenue * path["wc_ratio"][index] + jv_sales * opening["jv_ownership"] * path["jv_wc_ratio"]
        wc_change = target_wc - wc
        wc = target_wc
        domestic_net_capex = path["domestic_net_capex"][index]
        jv_net_capex = path["jv_net_capex_attributable"][index]
        total_net_capex = domestic_net_capex + jv_net_capex
        capital += total_net_capex + wc_change
        project_release = min(ring, domestic_net_capex, path["eligible_project_use"][index])
        ring -= project_release
        debt -= path["ordinary_principal"][index]
        draw = path["buyback_loan_draw"][index]
        repurchase = path["buyback_spend"][index]
        repurchase_debt += draw - path["buyback_loan_repay"][index]
        assert 0 <= draw <= repurchase and 0 <= repurchase_debt <= opening["buyback_loan_limit"]
        assert debt >= -1e-8
        if index >= 2:
            assert repurchase_debt == 0, "The buyback facility expires within three years"
        interest = (start_debt + debt) / 2 * path["borrowing_rate"]
        interest += (start_buyback_debt + repurchase_debt) / 2 * path["buyback_loan_rate"]
        interest *= 1 - path["tax"]
        equity_earnings = nopat - interest
        contribution = path["fund_calls"][index]
        fund_book += contribution
        free_cash = equity_earnings - total_net_capex - wc_change
        old_capital_payable = opening["capital_payable_budget"] if index == 0 else 0
        cash += free_cash + project_release - contribution - repurchase - old_capital_payable
        cash += (debt - start_debt) + (repurchase_debt - start_buyback_debt)
        before_dividend = cash
        parent_profit = (domestic_ebit * (1 - path["tax"]) - interest) * path["parent_profit_fraction"]
        reserve_transfer = max(0, min(reserve_target - reserve, parent_profit * 0.1))
        reserve += reserve_transfer
        parent_retained += parent_profit - reserve_transfer
        if before_dividend < path["cash_floor"] - 1e-8:
            raise FundingGap(index + 1, round(path["cash_floor"] - before_dividend, 2))
        dividend = distribute(
            cash, path["cash_floor"], path["parent_cash_access"],
            parent_retained, max(0, equity_earnings * path["payout_ratio"]),
        )
        cash -= dividend
        parent_retained -= dividend
        assert isclose(
            cash + dividend + contribution + repurchase + path["ordinary_principal"][index]
            + path["buyback_loan_repay"][index] + old_capital_payable,
            start_cash + free_cash + project_release + draw, abs_tol=1e-8,
        )
        assert cash >= path["cash_floor"] - 1e-8 and parent_retained >= 0
        results.append({
            "year": index + 1, "domestic_sales": revenue, "jv_sales_full": jv_sales,
            "gross_margin": gross, "operating_expense_ratio": expenses, "domestic_ebit": domestic_ebit,
            "owner_nopat": nopat, "owner_net_interest": interest, "recurring_equity_profit": equity_earnings,
            "owner_working_capital": wc, "working_capital_change": wc_change,
            "domestic_net_capex": domestic_net_capex, "jv_net_capex_attributable": jv_net_capex,
            "owner_operating_capital": capital, "free_cash_before_funding": free_cash,
            "project_cash_used": project_release, "project_cash_left": ring, "fund_call": contribution,
            "buyback_spend": repurchase, "buyback_loan_draw": draw,
            "old_capital_payable": old_capital_payable,
            "cash_before_dividend": before_dividend, "cash_after_dividend": cash,
            "ordinary_debt": max(0, debt), "buyback_debt": repurchase_debt,
            "parent_retained_budget_after_dividend": parent_retained,
            "parent_statutory_reserve": reserve, "dividend": dividend,
            "financial_investments_book_basis": fund_book,
        })
    return results


def year_five_value(opening, state, path, tail):
    rate = tail["equity_rate"]
    sales, jv_sales = state["domestic_sales"], state["jv_sales_full"]
    start_margin = state["domestic_ebit"] / sales
    previous = state["owner_nopat"]
    transition = []
    for index, growth in enumerate(tail["transition_growth"], 1):
        sales *= 1 + growth
        jv_sales *= 1 + tail["jv_growth"][index - 1]
        progress = index / len(tail["transition_growth"])
        margin = start_margin + progress * (tail["terminal_domestic_ebit_margin"] - start_margin)
        profit = sales * margin * opening["legacy_ownership"] * (1 - path["tax"])
        profit += jv_sales * tail["terminal_jv_ebit_margin"] * opening["jv_ownership"] * (1 - path["jv_cash_tax"])
        reinvestment = max(0, (profit - previous) / tail["transition_incremental_roic"])
        transition.append(profit - reinvestment)
        previous = profit
    growth = tail["terminal_growth"]
    roic = tail["terminal_incremental_roic"]
    assert 0 <= growth < min(rate, roic)
    terminal_fcf = previous * (1 + growth) * (1 - growth / roic)
    steady_pv_at_year_five = terminal_fcf / (rate - growth) / (1 + rate) ** len(transition)
    operating_value = present_value(transition, rate) + steady_pv_at_year_five
    excess_cash = max(0, state["cash_after_dividend"] - path["cash_floor"])
    iv = state["financial_investments_book_basis"] * tail["financial_net_recovery_fraction"]
    iv /= (1 + rate) ** tail["financial_realisation_years_after_y5"]
    end_debt = state["ordinary_debt"] + state["buyback_debt"]
    bridge = excess_cash + iv - end_debt
    year_five = operating_value + bridge
    return {
        "year_five_equity": year_five, "operating_value_y5": operating_value,
        "excess_cash_y5": excess_cash, "debt_y5": end_debt, "financial_recovery_pv_y5": iv,
        "cash_financial_debt_bridge_y5": bridge, "annual_transition_free_cash": transition,
        "steady_fcf_at_year_eleven": terminal_fcf, "steady_value_pv_y5": steady_pv_at_year_five,
    }


def calculate(data):
    opening, base_path = data["opening"], data["base_path"]
    complete = {}
    values = {}
    shares = opening["fully_diluted_shares_m"]
    for case, case_description in data["cases"].items():
        path = base_path | case_description.get("path", {})
        tail = case_description["tail"]
        years = run_five_years(opening, path)
        y5 = year_five_value(opening, years[-1], path, tail)
        distributions = [state["dividend"] / shares for state in years]
        terminal = y5["year_five_equity"] / shares
        rate = tail["equity_rate"]
        value = present_value(distributions[:-1] + [distributions[-1] + terminal], rate)
        auxiliary_y5 = (years[-1]["owner_nopat"] * tail["aux_nopat_multiple"]
                        + y5["cash_financial_debt_bridge_y5"]) / shares
        auxiliary_value = present_value(distributions[:-1] + [distributions[-1] + auxiliary_y5], rate)
        values[case] = round(value, 2)
        complete[case] = {
            "value": value, "alternative_value": auxiliary_value, "equity_discount": rate,
            "distributions_per_share": distributions, "year_5_per_share": terminal,
            "y5_value_share_of_pv": terminal / (1 + rate) ** 5 / value,
            "y10_steady_value_share_of_pv": y5["steady_value_pv_y5"] / shares / (1 + rate) ** 5 / value,
            "y5_bridge": y5, "annual_cash_budget": years,
            "incremental_owner_roic_y1_y5": (years[-1]["owner_nopat"] - years[0]["owner_nopat"])
            / (years[-1]["owner_operating_capital"] - years[0]["owner_operating_capital"]),
        }
    ordered = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    assert [values[key] for key in ordered] == sorted(values.values())
    low, high = complete["base_low"], complete["base_high"]
    assert low["annual_cash_budget"] == high["annual_cash_budget"]
    for key in ("base_low", "base_high"):
        case = complete[key]
        assert isclose(case["value"], present_value(case["distributions_per_share"], case["equity_discount"])
                       + case["year_5_per_share"] / (1 + case["equity_discount"]) ** 5)
    sensitivity = {}
    for stress, changes in data["sensitivity_paths"].items():
        stress_path = base_path | changes
        try:
            years = run_five_years(opening, stress_path)
        except FundingGap as gap:
            year, shortfall = gap.args
            sensitivity[stress] = {"first_failed_year": year, "operating_cash_shortfall": shortfall}
            continue
        tail = data["cases"]["base_low"]["tail"]
        year_five = year_five_value(opening, years[-1], stress_path, tail)["year_five_equity"]
        distributions = [year["dividend"] for year in years]
        value = present_value(distributions, tail["equity_rate"])
        value += year_five / (1 + tail["equity_rate"]) ** 5
        sensitivity[stress] = {"value_at_low_case_rate": round(value / shares, 2),
                               "dividend_per_share_y1_y5": [dividend / shares for dividend in distributions]}
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": low["distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["year_5_per_share"], "high": high["year_5_per_share"]},
            },
        },
        "scenarios": {"currency": "CNY", **values, "horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"],
        "cases": complete,
        "sensitivity": sensitivity,
    }


def self_check(data):
    assert isclose(present_value([11], 0.10), 10)
    assert distribute(300, 180, 0.75, 200, 150) == 90
    fixture = deepcopy(data["base_path"])
    for key in (
        "volume_kt", "price_thousand", "other_sales", "gross_margin", "operating_expense_ratio",
        "jv_sales", "jv_margin", "wc_ratio", "domestic_net_capex", "jv_net_capex_attributable",
        "eligible_project_use", "ordinary_principal", "buyback_loan_draw", "buyback_loan_repay",
        "buyback_spend", "fund_calls",
    ):
        fixture[key] = [0] * 5
    fixture.update(volume_kt=[10] * 5, price_thousand=[10] * 5, gross_margin=[0.30] * 5,
                   operating_expense_ratio=[0.05] * 5, tax=0.20, payout_ratio=0.50,
                   cash_floor=20, parent_cash_access=1)
    simplified = data["opening"] | {
        "working_capital": 0, "project_cash_budget": 0, "cash_equivalents": 100,
        "trading_assets": 0, "ordinary_debt": 0, "legacy_ownership": 1,
        "executed_buyback": 0, "capital_payable_budget": 0,
    }
    years = run_five_years(simplified, fixture)
    assert all(isclose(row["owner_nopat"], 20) and isclose(row["dividend"], 10) for row in years)
    assert isclose(years[-1]["cash_after_dividend"], 150)
    simple_tail = data["cases"]["base_low"]["tail"] | {
        "equity_rate": 0.10, "terminal_growth": 0, "terminal_domestic_ebit_margin": 0.25,
        "transition_growth": [0] * 5, "financial_net_recovery_fraction": 0,
    }
    terminal = year_five_value(simplified, years[-1], fixture, simple_tail)
    assert isclose(terminal["year_five_equity"], 20 / 0.10 + 150 - 20)


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=here / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=here / "2026-Q3-output.json")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    self_check(data)
    result = calculate(data)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
