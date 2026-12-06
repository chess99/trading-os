"""Meitu 2026-H1, in millions of CNY and millions of ordinary shares."""
import argparse
import json
from math import isclose
from pathlib import Path


def pv(amount, discount, years):
    return amount / (1 + discount) ** years


def blend(start, end, fraction):
    return start + (end - start) * fraction


def shareholder_bridge(facts, fx, policy):
    repurchases = facts["repurchases_after_h1"]
    assert isclose(sum(row["shares_m"] for row in repurchases),
                   facts["cancelled_shares_m"] - facts["h1_treasury_shares_m"])
    assert isclose(
        facts["june_issued_shares_m"] + facts["post_june_option_issue_m"] - facts["cancelled_shares_m"],
        facts["november_outstanding_shares_m"],
    )
    dividend = facts["interim_dividend_hkd"] * facts["dividend_estimated_eligible_shares_m"] * fx["cny_per_hkd"]
    repurchase_cash = sum(row["hkd_m"] for row in repurchases) * fx["cny_per_hkd"]
    clean_liquidity = sum(facts["liquid_components_cny_m"].values())
    enflame = facts["enflame_investment"]
    enflame_mark = enflame["shares_m"] * enflame["closing_cny"]
    other_long_investments = sum(facts["long_investments_cny_m"].values()) - enflame["h1_book_cny_m"]
    linked_value = facts["linked_investments_cny_m"] * policy["linked_investment_recovery"]
    enflame_value = enflame_mark * policy["enflame_investment_recovery"]
    other_long_value = other_long_investments * policy["long_investment_recovery"]
    outstanding_awards = facts["june_unvested_awards_m"] + facts["july_awards_m"] + facts["october_awards_m"]
    stock_award_reserve = outstanding_awards - facts["open_market_awards_m"]
    basic = facts["november_outstanding_shares_m"] + stock_award_reserve
    assert basic > facts["november_outstanding_shares_m"]
    surplus = (
        clean_liquidity + linked_value + enflame_value + other_long_value
        - dividend - repurchase_cash - facts["ordinary_bank_debt_cny_m"] - facts["operating_cash_reserve_cny_m"]
        - facts["remittance_reserve_cny_m"] - facts["investment_commitments_cny_m"]
        - facts["minority_equity_reserve_cny_m"] - facts["open_market_award_cash_reserve_cny_m"]
    )
    return {
        "clean_liquidity_cny_m": clean_liquidity,
        "linked_investments_after_haircut_cny_m": linked_value,
        "enflame_value_before_haircut_cny_m": enflame_mark,
        "enflame_value_after_haircut_cny_m": enflame_value,
        "other_long_investments_after_haircut_cny_m": other_long_value,
        "interim_dividend_cny_m": dividend,
        "repurchases_post_h1_cny_m": repurchase_cash,
        "repurchases_post_h1_shares_m": sum(row["shares_m"] for row in repurchases),
        "cash_bridge_before_convertible_cny_m": surplus,
        "ordinary_shares_m": basic,
        "shares_if_bond_fully_converted_m": basic + facts["bond"]["conversion_shares_m"],
    }


def ordinary_equity(value_before_bond, bridge, bond, fx):
    principal = bond["principal_usd_m"] * fx["cny_per_usd"]
    coupons = sum(
        pv(principal * bond["annual_coupon"] / 2, bond["debt_discount_rate"], due)
        for due in bond["payment_times_years"]
    )
    redemption = pv(principal, bond["debt_discount_rate"], bond["payment_times_years"][-1])
    cash_settlement = (value_before_bond - coupons - redemption) / bridge["ordinary_shares_m"]
    conversion = (value_before_bond - coupons) / bridge["shares_if_bond_fully_converted_m"]
    return {
        "redeem_hkd": cash_settlement / fx["cny_per_hkd"],
        "convert_hkd": conversion / fx["cny_per_hkd"],
        "adopted_hkd": max(0, min(cash_settlement, conversion) / fx["cny_per_hkd"]),
        "bond_treatment": "cash_redemption" if cash_settlement <= conversion else "full_conversion",
        "redemption_principal_pv_cny_m": redemption,
        "coupon_pv_cny_m": coupons,
    }


def operate(previous, forecast, spend, assumptions, working_capital, transition_reinvestment=None):
    sales = sum(forecast.values())
    core = forecast["leisure"] + forecast["productivity"]
    payment_channels = core * assumptions["payment_channel_rate"]
    delivery = forecast["leisure"] * spend["leisure_delivery"] + forecast["productivity"] * spend["productivity_delivery"]
    other_direct = forecast["other"] * (1 - assumptions["other_gross_margin"])
    gross_profit = sales - payment_channels - delivery - other_direct
    ebit = gross_profit - sales * (spend["selling"] + spend["rd"] + spend["admin"] + spend["future_awards"])
    tax = max(ebit, 0) * assumptions["cash_tax_rate"]
    owner_earnings = ebit - tax - sales * assumptions["minority_operating_share_of_sales"]
    net_capex = sales * spend["net_capex"]
    working_capital_cash = max(sales - sum(previous.values()), 0) * working_capital
    reinvestment = net_capex + working_capital_cash
    if transition_reinvestment is not None:
        fade, steady_ratio = transition_reinvestment
        reinvestment = blend(reinvestment, max(owner_earnings, 0) * steady_ratio, fade)
    return {
        "sales_cny_m": sales,
        "productivity_sales_cny_m": forecast["productivity"],
        "gross_margin": gross_profit / sales,
        "ebit_margin": ebit / sales,
        "owner_earnings_cny_m": owner_earnings,
        "reinvestment_cny_m": reinvestment,
        "owner_operating_cash_cny_m": owner_earnings - reinvestment,
    }


def case_value(name, case, inputs, bridge):
    assumptions = inputs["operating_assumptions"]
    previous = inputs["2026_revenue_estimate_cny_m"]
    discount = case["discount_rate"]
    steady_growth = case["steady_growth"]
    steady_reinvest = steady_growth / case["steady_incremental_return"]
    assert 0 <= steady_growth < discount and 0 <= steady_reinvest < 1
    rows = []
    for year in range(1, 11):
        progress = min((year - 1) / 4, 1)
        fade = max((year - 5) / 5, 0)
        growth = {key: rates[year - 1] if year <= 5 else blend(rates[-1], steady_growth, fade)
                  for key, rates in case["growth"].items()}
        forecast = {key: amount * (1 + growth[key]) for key, amount in previous.items()}
        spend = {key: blend(start, case["spend_y5"][key], progress) for key, start in case["spend_y1"].items()}
        row = operate(
            previous, forecast, spend, assumptions, case["working_capital_cost"],
            (fade, steady_reinvest) if year > 5 else None,
        )
        row["reinvestment_cny_m"] += inputs["bridge"]["construction_commitments_cny_m"] if year == 1 else 0
        row["owner_operating_cash_cny_m"] = row["owner_earnings_cny_m"] - row["reinvestment_cny_m"]
        assert isclose(row["owner_earnings_cny_m"], row["owner_operating_cash_cny_m"] + row["reinvestment_cny_m"])
        rows.append(row)
        previous = forecast

    five_year_pv = sum(pv(row["owner_operating_cash_cny_m"], discount, year) for year, row in enumerate(rows[:5], 1))
    year_five_terminal = rows[4]["owner_earnings_cny_m"] * case["year_five_multiple"]
    year_five_terminal_pv = pv(year_five_terminal, discount, 5)
    matrix_operating_pv = five_year_pv + year_five_terminal_pv

    year_ten_terminal = (
        rows[-1]["owner_earnings_cny_m"] * (1 + steady_growth) * (1 - steady_reinvest) / (discount - steady_growth)
    )
    dcf_terminal_pv = pv(year_ten_terminal, discount, 10)
    dcf_operating_pv = dcf_terminal_pv + sum(
        pv(row["owner_operating_cash_cny_m"], discount, year) for year, row in enumerate(rows, 1)
    )

    def apply_bridge(operating_pv):
        return ordinary_equity(operating_pv + bridge["cash_bridge_before_convertible_cny_m"], bridge,
                               inputs["bridge"]["bond"], inputs["fx"])

    return {
        "name": name,
        "discount_rate": discount,
        "year_five": rows[4],
        "year_five_terminal_operating_cny_m": year_five_terminal,
        "matrix_terminal_share_of_operating_pv": year_five_terminal_pv / matrix_operating_pv,
        "dcf_terminal_share_of_operating_pv": dcf_terminal_pv / dcf_operating_pv,
        "matrix": apply_bridge(matrix_operating_pv),
        "dcf": apply_bridge(dcf_operating_pv),
        "five_year_operating_cash_cny_m": [row["owner_operating_cash_cny_m"] for row in rows[:5]],
    }


def self_test():
    bridge = {"ordinary_shares_m": 100, "shares_if_bond_fully_converted_m": 120}
    bond = {"principal_usd_m": 100, "annual_coupon": 0, "debt_discount_rate": 0, "payment_times_years": [2]}
    fx = {"cny_per_usd": 1, "cny_per_hkd": 1}
    assert ordinary_equity(500, bridge, bond, fx)["adopted_hkd"] == 4
    assert ordinary_equity(1_200, bridge, bond, fx)["adopted_hkd"] == 10
    revenue = {"leisure": 100, "productivity": 0, "other": 0}
    spend = {"leisure_delivery": .1, "productivity_delivery": 0, "selling": .1, "rd": .2, "admin": .1,
             "future_awards": 0, "net_capex": .05}
    assumptions = {"payment_channel_rate": .2, "other_gross_margin": 1, "cash_tax_rate": .2,
                   "minority_operating_share_of_sales": 0}
    assert isclose(operate(revenue, revenue, spend, assumptions, 0)["owner_operating_cash_cny_m"], 19)


def calculate(inputs):
    self_test()
    policy = inputs["bridge_policy"]
    bridge = shareholder_bridge(inputs["bridge"], inputs["fx"], policy)
    cases = {name: case_value(name, case, inputs, bridge) for name, case in inputs["cases"].items()}
    ordering = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    adoption = {name: round(cases[name]["matrix"]["adopted_hkd"], 2) for name in ordering}
    assert all(list(values) == sorted(values) for values in (list(adoption.values()),
               [cases[name]["dcf"]["adopted_hkd"] for name in ordering]))
    sensitivity_base = inputs["cases"]["base_low"]
    costly = dict(sensitivity_base)
    costly["spend_y1"] = sensitivity_base["spend_y1"] | {
        "productivity_delivery": sensitivity_base["spend_y1"]["productivity_delivery"] + .10,
    }
    costly["spend_y5"] = sensitivity_base["spend_y5"] | {
        "productivity_delivery": sensitivity_base["spend_y5"]["productivity_delivery"] + .10,
    }
    costly_value = case_value("productivity_delivery_10pp_higher", costly, inputs, bridge)["matrix"]["adopted_hkd"]
    asset_down_bridge = shareholder_bridge(inputs["bridge"], inputs["fx"], dict.fromkeys(policy, 0))
    asset_down_value = case_value("zero_investment_recovery", sensitivity_base, inputs, asset_down_bridge)["matrix"]["adopted_hkd"]
    cash = inputs["h1_cash_cny_m"]
    notes = inputs["model_notes"]
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "information_cutoff": inputs["information_cutoff"],
        "value_range": {"low": adoption["base_low"], "high": adoption["base_high"], "currency": "HKD"},
        "scenarios": {"currency": "HKD", **adoption, "horizon_note": notes["scenario_horizon_note"]},
        "valuation_note": notes["valuation_note"],
        "return_model": None,
        "return_model_note": notes["return_model_note"],
        "bridge": bridge,
        "h1_cash_after_actual_capex_and_leases_cny_m": cash["operating"] - cash["equipment"] - cash["intangibles"] - cash["leases"],
        "simplified_h1_cash_after_share_awards_cny_m": cash["operating"] - cash["equipment"] - cash["intangibles"] - cash["leases"] - cash["share_compensation"],
        "cases": cases,
        "base_low_sensitivity_hkd": {
            "base": cases["base_low"]["matrix"]["adopted_hkd"],
            "productivity_delivery_10pp_higher": costly_value,
            "zero_investment_recovery": asset_down_value,
        },
    }


def main():
    model = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=model.with_name(f"{model.stem}-input.json"))
    parser.add_argument("--output", type=Path, default=model.with_name(f"{model.stem}-output.json"))
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
