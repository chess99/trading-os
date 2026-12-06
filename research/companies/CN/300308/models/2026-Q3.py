"""复算中际旭创 2026-Q3。python 2026-Q3.py [--output PATH]。金额人民币十亿元，股数十亿股。"""

import argparse
import json
from math import isclose
from statistics import mean, median
from pathlib import Path


def present_value(distributions, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(distributions, 1)) + (
        terminal / (1 + rate) ** len(distributions)
    )


def opening_balance(facts):
    working = sum(facts["operating_assets"].values()) - sum(facts["operating_liabilities"].values())
    fixed = sum(facts["productive_assets"].values())
    cash = facts["cash_equivalents_q3"] + facts["nonoperating_investments_budget"]
    cash -= sum(facts["opening_deductions"].values())
    cash += facts["unreported_stub_operating_cash_after_new_investment"]
    shares = (facts["a_registered_dec04"] - facts["a_treasury_dec04"] + facts["h_registered"]) / 1e9
    assert isclose(facts["q3_registered_a"] - facts["shares_cancelled_dec04"], facts["a_registered_dec04"])
    assert shares > 0 and cash > 0
    return {"working": working, "fixed": fixed, "cash": cash, "shares": shares}


def annual_operations(revenue, gross_margin, research_ratio, capital_ratios, ownership, prior):
    fixed_ratio, working_ratio, depreciation_ratio = capital_ratios
    fixed = revenue * fixed_ratio
    working = revenue * working_ratio
    depreciation = revenue * depreciation_ratio
    gross_profit = revenue * gross_margin
    ebit = gross_profit - revenue * (research_ratio + ownership["selling_admin_other"])
    after_tax_operating_profit = ebit * (1 - ownership["operating_tax"])
    capex = max(depreciation * ownership.get("maintenance_fraction", 0.0), fixed - prior["fixed"] + depreciation)
    fixed = prior["fixed"] + capex - depreciation
    assert isclose(prior["fixed"] + capex - depreciation, fixed)
    change_in_working = working - prior["working"]
    common_earnings = after_tax_operating_profit * ownership["parent_capture"]
    group_fcf = after_tax_operating_profit + depreciation - capex - change_in_working
    # Collection/capital support on an attributable basis, plus overseas remittance tax and cash friction.
    remittance_cost = max(0.0, group_fcf) * ownership["remittance_friction"]
    common_cash = group_fcf * ownership["parent_capture"] - remittance_cost
    return {
        "revenue": revenue, "gross_margin": gross_margin, "research_ratio": research_ratio,
        "fixed": fixed, "working": working, "ebit": ebit, "common_earnings": common_earnings,
        "depreciation": depreciation, "capex": capex, "change_in_working": change_in_working,
        "remittance_cost": remittance_cost, "common_cash": common_cash,
    }


def route_years(route, opening, facts, terms):
    years = []
    prior = opening
    awards = sum(facts["unvested_awards"]) / 1e9
    for row, ownership_ratio, fraction in zip(
        route["product_forecast"], route["parent_capture"], terms["vested_fraction"], strict=True
    ):
        n800, p800, n1600, p1600, next_revenue, other, gm, rd, fixed, working = row
        sales = [n800 * p800 / 1000, n1600 * p1600 / 1000, next_revenue, other]
        ownership = dict(terms, parent_capture=ownership_ratio, maintenance_fraction=route["maintenance_fraction"])
        year = annual_operations(sum(sales), gm, rd, (fixed, working, terms["depreciation_ratio"]), ownership, prior)
        year["product_sales"] = sales
        year["shares"] = opening["shares"] + awards * fraction
        years.append(year)
        prior = year
    return years


def remaining_value(route, years, terms):
    prior = years[-1]
    cash_after_year_five = prior["free_reserve_value"]
    # Y6–Y10 fade to a sustainable margin and capital requirement before applying perpetual growth.
    transition = []
    growth10 = route["growth_at_year_10"]
    perpetual = terms["perpetual_growth"]
    assert 0 <= perpetual < terms["discount_rate"]
    end_growth = route["growth_year_6"]
    last_margin = prior["gross_margin"]
    ending_margin = route["mature_margin"]
    for year in range(1, 7):
        weight = min(year / 5, 1.0)
        growth = perpetual if year == 6 else end_growth + (growth10 - end_growth) * (year - 1) / 4
        revenue = prior["revenue"] * (1 + growth)
        margin = last_margin + (ending_margin - last_margin) * weight
        ownership = dict(
            terms, parent_capture=route["parent_capture"][-1], maintenance_fraction=route["maintenance_fraction"]
        )
        current = annual_operations(
            revenue, margin, route["mature_rd_ratio"],
            (route["product_forecast"][-1][-2], route["product_forecast"][-1][-1], terms["depreciation_ratio"]),
            ownership, prior,
        )
        additional_cash = (current["revenue"] - prior["revenue"]) * terms["minimum_cash_ratio"]
        current["common_cash"] -= additional_cash
        transition.append(current)
        prior = current
    terminal_operations = present_value(
        [row["common_cash"] for row in transition[:5]],
        transition[-1]["common_cash"] / (terms["discount_rate"] - perpetual),
        terms["discount_rate"],
    )
    shares = years[-1]["shares"]
    return (terminal_operations + cash_after_year_five) / shares, terminal_operations, transition[-1]


def evaluate(route, opening, facts, terms, fixed_distribution=None):
    years = route_years(route, opening, facts, terms)
    cash = opening["cash"]
    legal_profit = max(0.0, facts["h1_mother_retained"] - facts["gross_h1_dividend"])
    legal_reserve_remaining = facts["mother_statutory_reserve_topup_budget"]
    actual_distributions = []
    for index, row in enumerate(years):
        # Treasury funding leaves the cash pool once. Proceeds on unvested awards are prudently omitted.
        interest = max(0.0, cash) * terms["net_cash_yield"]
        friction = route["strategic_commitments"][index]
        funding_used = terms["working_facility_fraction"] * (row["capex"] + max(0, row["change_in_working"]))
        funding_cost = funding_used * route["funding_rate"] * terms["facility_duration_years"]
        cash_before_payout = cash + interest + row["common_cash"] - friction - funding_cost
        operational_floor = row["revenue"] * terms["minimum_cash_ratio"] + route["ringfenced_cash"]
        upstream_available = min(
            max(0.0, row["common_earnings"]) * route["mother_upstream_cap"],
            max(0.0, cash_before_payout - operational_floor),
        )
        legal_reserve_add = min(upstream_available * 0.10, legal_reserve_remaining)
        legal_reserve_remaining -= legal_reserve_add
        legal_profit += upstream_available - legal_reserve_add
        statutory_budget = min(legal_profit, max(0.0, cash_before_payout - operational_floor))
        desired = route["distribution_plan"] if fixed_distribution is None else fixed_distribution
        payout = min(desired[index], statutory_budget / row["shares"])
        if fixed_distribution is not None:
            assert isclose(payout, fixed_distribution[index]), (index, desired[index], statutory_budget)
        cash = cash_before_payout - payout * row["shares"]
        legal_profit -= payout * row["shares"]
        assert isclose(cash + payout * row["shares"], cash_before_payout)
        assert cash >= 0, "资金吃紧的路径需要单列融资情景"
        row.update(
            interest=interest, strategic_commitments=friction, cash_after_payout=cash, funding_cost=funding_cost,
            minimum_cash=operational_floor, statutory_budget=statutory_budget,
            legal_profit_after_payout=legal_profit,
            free_reserve_value=(
                max(0.0, cash - operational_floor + route["ringfenced_cash"] - route["terminal_option_loss"])
                / (1 + terms["discount_rate"]) ** route["cash_availability_delay"]
            ),
        )
        actual_distributions.append(payout)
    terminal, operating_terminal, year_eleven = remaining_value(route, years, terms)
    value = present_value(actual_distributions, terminal, terms["discount_rate"])
    steady_capital = year_eleven["fixed"] + year_eleven["working"]
    return {
        "value": value, "distributions": actual_distributions, "terminal": terminal,
        "terminal_pv_share": terminal / (1 + terms["discount_rate"]) ** 5 / value,
        "fifth_year_operating_value": operating_terminal,
        "steady_margin": year_eleven["gross_margin"],
        "steady_common_cash": year_eleven["common_cash"],
        "steady_operating_capital": steady_capital,
        "years": years,
    }


def market_matrix(settings, central, terms):
    # Demand/participation input replaces the main path's product units. Required reinvestment
    # follows target incremental ROIC before applying a no-growth/low-growth earnings multiple.
    size = settings["major_customer_capex_y5_usd_bn"]
    high_speed_optics_ratio = settings["optical_budget_fraction"]
    remaining = settings["other_market_y5_usd_bn"]
    demand_cny = (size * high_speed_optics_ratio + remaining) * settings["cny_per_usd"]
    sales = demand_cny * settings["supplier_share"]
    earnings = sales * settings["sustainable_parent_earnings_margin"]
    growth = terms["perpetual_growth"]
    roic = settings["incremental_roic"]
    rate = terms["discount_rate"]
    multiple = (1 + growth) * (1 - growth / roic) / (rate - growth)
    reserve = central["years"][-1]["free_reserve_value"]
    terminal = (earnings * multiple + reserve) / central["years"][-1]["shares"]
    return {
        "addressable_demand_y5": demand_cny, "sales_y5": sales, "parent_earnings_y5": earnings,
        "earnings_multiple": multiple, "terminal": terminal,
        "value": present_value(central["distributions"], terminal, rate),
    }


def self_check():
    assert isclose(present_value([1.0] * 5, 10, 0.1), 10.0)
    result = annual_operations(
        100, 0.4, 0.1, (0.10, 0.05, 0.02),
        {"selling_admin_other": 0.10, "operating_tax": 0.25, "parent_capture": 0.8, "remittance_friction": 0},
        {"fixed": 9, "working": 4},
    )
    # 20 EBIT, 15 operating profit after tax, 2 depreciation, 3 capex, 1 tie-up.
    assert isclose(result["common_cash"], 10.4) and isclose(result["capex"], 3)


def round_public(value):
    return round(value, 2)


def endpoint_sensitivity(distributions, base_low, base_high, rate):
    return {
        "low": round_public(present_value(distributions, base_low["terminal"], rate)),
        "high": round_public(present_value(distributions, base_high["terminal"], rate)),
    }


def calculate(data):
    self_check()
    facts = data["facts"]
    terms = data["terms"]
    opening = opening_balance(facts)
    common_distributions = terms["common_distributions"]
    details = {}
    for name, route in data["routes"].items():
        fixed = common_distributions if name.startswith("base") else None
        details[name] = evaluate(route, opening, facts, terms, fixed)
    base_low = details["base_low"]
    base_high = details["base_high"]
    central = details["base_mid"]
    order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    anchors = [round_public(details[name]["value"]) for name in order]
    assert 0 <= min(anchors) and anchors == sorted(anchors)
    assert base_low["value"] < central["value"] < base_high["value"]
    assert base_low["terminal"] < central["terminal"] < base_high["terminal"]
    value_range = dict(low=anchors[2], high=anchors[3], currency="CNY")
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": data["model_as_of"], "base_case_distributions_per_share": common_distributions,
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {"low": base_low["terminal"], "high": base_high["terminal"]}
        },
    }
    for key in ("low", "high"):
        terminal = return_model["base_case_terminal_equity_value_range_per_share"]["year_5"][key]
        assert round_public(present_value(common_distributions, terminal, terms["discount_rate"])) == value_range[key]
    fx = facts["cny_per_hkd"]
    scenario_for_cash = data["routes"]["base_mid"]
    cash_delay_check = {
        "zero_extra_delay": evaluate(dict(scenario_for_cash, cash_availability_delay=0), opening, facts, terms, common_distributions)["value"],
        "five_year_extra_delay": evaluate(dict(scenario_for_cash, cash_availability_delay=5), opening, facts, terms, common_distributions)["value"],
    }
    margin_check = evaluate(
        dict(scenario_for_cash, mature_margin=scenario_for_cash["mature_margin"] - 0.03),
        opening, facts, terms, common_distributions,
    )["value"]
    market = data["market_data"]
    amounts = [row[1] for row in market["daily_turnover_cny_100m"]]
    assert len(amounts) == 20
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "value_range": value_range,
        "return_model": return_model, "return_model_note": data["return_model_note"],
        "scenarios": dict(zip(order, anchors, strict=True), currency="CNY", horizon_note=data["scenario_note"]),
        "opening_bridge_cny_bn": opening,
        "discount_rate": terms["discount_rate"], "perpetual_growth": terms["perpetual_growth"],
        "details": details,
        "secondary_valuation": market_matrix(data["matrix"], central, terms),
        "sensitivity": {"holding_terminals_fixed_at_10_percent": endpoint_sensitivity(common_distributions, base_low, base_high, 0.10),
                        "holding_terminals_fixed_at_12_percent": endpoint_sensitivity(common_distributions, base_low, base_high, 0.12),
                        "cash_delay": cash_delay_check,
                        "base_mid_mature_gross_margin_lower_by_3pp": margin_check},
        "a_share_liquidity": {
            "start": market["daily_turnover_cny_100m"][-1][0],
            "end": market["daily_turnover_cny_100m"][0][0],
            "mean_turnover_cny_100m": mean(amounts), "median_turnover_cny_100m": median(amounts),
            "minimum_turnover_cny_100m": min(amounts), "maximum_turnover_cny_100m": max(amounts),
        },
        "h_share_tax_and_conversion": {
            "cny_per_hkd": fx, "southbound_cash_dividend_tax_rate": facts["h_dividend_tax"],
            "intrinsic_value_hkd_per_share": {key: round_public(value_range[key] / fx) for key in ("low", "high")},
            "cash_distributions_net_hkd": [amount * (1 - facts["h_dividend_tax"]) / fx for amount in common_distributions],
        },
    }


def main():
    input_file = Path(__file__).with_name("2026-Q3-input.json")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=input_file)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text(encoding="utf-8")))
    content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(content, encoding="utf-8")
    else:
        print(content, end="")


if __name__ == "__main__":
    main()
