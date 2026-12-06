"""珀莱雅普通股估值。默认读取同目录输入并生成精简结果，金额以亿元计。"""

import argparse
from copy import deepcopy
import json
import math
from pathlib import Path
from statistics import median, mean


HERE = Path(__file__).resolve().parent
STEM = "2026-Q3"


def present_value(distributions, terminal, rate):
    future_cash = sum(cash / (1 + rate) ** year
                      for year, cash in enumerate(distributions, start=1))
    return future_cash + terminal / (1 + rate) ** len(distributions)


def opening_equity(inputs):
    facts = inputs["equity_bridge"]
    dividend = facts["interim_dividend_per_share"] * facts["interim_eligible_shares"] / 1e8
    recent_purchase = facts["repurchase_total"] - facts["repurchase_already_in_q3"]
    debt = facts["convertible_face"] * (facts["redemption_multiple"] + facts["coupon_2026"])
    actual_shares = facts["issued_shares"] - facts["treasury_shares"]
    diluted = actual_shares + facts["reissuable_treasury"]
    assert diluted == facts["issued_shares"] - facts["older_treasury_pending_cancellation"]
    assert facts["treasury_shares"] == (facts["reissuable_treasury"]
                                       + facts["older_treasury_pending_cancellation"])
    opening = facts["cash"] + facts["marketable_instruments"] - sum([
        dividend, recent_purchase, debt, facts["lease_as_debt"], facts["illiquid_cash_haircut"],
        facts["business_minimum_cash"], facts["minority_existing_cash"], facts["fund_reserve"],
    ])
    assert 0 <= facts["parent_opening_cash_budget"] <= opening
    return {
        "current_outstanding_shares": actual_shares,
        "fully_diluted_shares": diluted,
        "convertible_redemption_and_coupon_reserved": debt,
        "incremental_repurchase_since_q3": recent_purchase,
        "post_q3_interim_dividend": dividend,
        "common_opening_excess_cash": opening,
        "parent_opening_cash_budget": facts["parent_opening_cash_budget"],
    }


def forecast(inputs, path, common, fixed_dividends=None):
    facts = inputs["equity_bridge"]
    assumptions = inputs["operating_base"]
    brands = list(assumptions["brand_revenue"])
    share_units = common["fully_diluted_shares"] / 1e8
    revenue = assumptions["brand_revenue"].copy()
    working_capital = assumptions["starting_common_working_capital"]
    parent_cash = common["parent_opening_cash_budget"]
    legal_buffer = facts["parent_h1_retained_profit"] - common["post_q3_interim_dividend"]
    retained = common["common_opening_excess_cash"]
    rows = []
    for year in range(1, 12):
        index = min(year, 5) - 1
        convergence = min(max(year - 5, 0) / 5, 1)
        contribution = {}
        minority_captured = 0.0
        for brand in brands:
            driver = path["brands"][brand]
            growth = (1 - convergence) * driver["growth"][index] + convergence * path["g"]
            revenue[brand] *= 1 + growth
            margin = driver["gross"][index] - driver["channel_and_brand_spend"][index]
            margin -= driver["other_direct_operating"][index]
            contribution[brand] = revenue[brand] * margin
            minority_captured += (
                contribution[brand] * (1 - path["tax"]) * (1 - assumptions["cash_ownership"][brand])
            )
        total_sales = sum(revenue.values())
        brand_common_earnings = {
            brand: profit * (1 - path["tax"]) * assumptions["cash_ownership"][brand]
            for brand, profit in contribution.items()
        }
        group_ebit = sum(contribution.values()) - total_sales * path["shared_operating_ratio"]
        common_earnings = group_ebit * (1 - path["tax"]) - minority_captured
        # A positive expense or investment number is a use of common-equity cash.
        common_capital_revenue = sum(revenue[brand] * assumptions["cash_ownership"][brand]
                                     for brand in brands)
        new_working_capital = common_capital_revenue * path["nwc_ratio"][index]
        delta_working_capital = new_working_capital - working_capital
        working_capital = new_working_capital
        factory_cash = path["factory_cash"][index] if year <= 5 else 0.0
        capex = common_capital_revenue * path["capex_ratio"][index] + factory_cash
        depreciation = common_capital_revenue * assumptions["depreciation_ratio"]
        extra_budget = (path["additional_investment_budget"][index] if year <= 5
                        else common_capital_revenue * path["tail_investment_ratio"])
        common_free_cash = common_earnings + depreciation - capex - delta_working_capital - extra_budget
        distribution = 0.0
        if year <= 5:
            # Parent can distribute only accumulated statutory profits that have a cash counterpart.
            parent_self = min(common_earnings, max(contribution["proya"] * (1 - path["tax"])
                             - total_sales * path["shared_operating_ratio"] * (1 - path["tax"]), 0))
            subsidiary_common = common_earnings - parent_self
            transfer = parent_self + subsidiary_common * path["subsidiary_upstream"]
            parent_legal_earnings = transfer * assumptions["parent_legal_recognition"]
            legal_buffer += parent_legal_earnings
            parent_cash += transfer - (common_earnings - common_free_cash)
            budget = max(0.0, min(legal_buffer, parent_cash, retained + common_free_cash))
            if fixed_dividends is not None:
                distribution = fixed_dividends[index] * share_units
                assert distribution <= budget
            else:
                distribution = min(max(common_earnings * path["payout"], 0.0), budget)
            retained_before = retained
            retained += common_free_cash - distribution
            parent_cash -= distribution
            legal_buffer -= distribution
            assert math.isclose(retained_before + common_free_cash, retained + distribution,
                                abs_tol=1e-10)
            assert min(parent_cash, legal_buffer, retained) >= -1e-9
        rows.append({
            "year": year, "revenue": total_sales, "brand_revenue": revenue.copy(),
            "brand_common_earnings_before_shared": brand_common_earnings,
            "ebit": group_ebit, "common_earnings": common_earnings,
            "minority_profit": minority_captured, "capex": capex, "depreciation": depreciation,
            "working_capital": working_capital, "delta_working_capital": delta_working_capital,
            "factory_cash": factory_cash,
            "other_brand_maintenance_capex": (common_capital_revenue - revenue["proya"])
                                              * path["capex_ratio"][index],
            "other_brand_working_capital": (common_capital_revenue - revenue["proya"])
                                           * path["nwc_ratio"][index],
            "incremental_investment_budget": extra_budget, "common_free_cash": common_free_cash,
            "distributions_per_share": distribution / share_units,
            "retained_common_cash": retained, "parent_cash": parent_cash,
            "parent_legal_buffer": legal_buffer,
        })

    rate, growth = path["discount_rate"], path["g"]
    assert rate > growth >= 0
    assert math.isclose(rows[10]["common_free_cash"],
                        rows[9]["common_free_cash"] * (1 + growth), rel_tol=1e-9)
    year5_cash = rows[4]["retained_common_cash"] * path["cash_recovery"]
    year10_operating_value = rows[10]["common_free_cash"] / (rate - growth)
    year5_operating_value = present_value([row["common_free_cash"] for row in rows[5:10]],
                                         year10_operating_value, rate)
    terminal = (year5_operating_value + year5_cash) / share_units
    distributions = [row["distributions_per_share"] for row in rows[:5]]
    value = present_value(distributions, terminal, rate)
    alternate_terminal = (rows[4]["common_earnings"] * path["normalized_pe"] + year5_cash) / share_units
    alternate_value = present_value(distributions, alternate_terminal, rate)
    incremental_capital = sum(
        row["capex"] - row["depreciation"] + row["delta_working_capital"]
        + row["incremental_investment_budget"]
        for row in rows[1:5]
    )
    return {
        "y1_to_y5_common_earnings_gain": rows[4]["common_earnings"] - rows[0]["common_earnings"],
        "y1_to_y5_incremental_capital_cash": incremental_capital,
        "discount_rate": rate, "perpetual_growth": growth,
        "distributions_per_share": distributions, "year5_equity_per_share": terminal,
        "value_per_share": value, "year5_pv_share": (terminal / (1 + rate) ** 5) / value,
        "retained_cash_y5": rows[4]["retained_common_cash"],
        "recognized_cash_y5": year5_cash, "normalized_pe": path["normalized_pe"],
        "method2_value_per_share": alternate_value,
        "y1_y3_y5_operating_data": [rows[i] for i in (0, 2, 4)],
        "parent_payout_checks": [
            {field: row[field] for field in ("year", "common_free_cash", "retained_common_cash",
                                              "parent_cash", "parent_legal_buffer")}
            for row in rows[:5]
        ],
        "y6_y10_free_cash": [row["common_free_cash"] for row in rows[5:10]],
        "y11_free_cash": rows[10]["common_free_cash"],
    }


def run(inputs):
    assert math.isclose(present_value([10.0, 10.0], 121.0, 0.10),
                        10 / 1.1 + 10 / 1.21 + 100.0, abs_tol=1e-10)
    common = opening_equity(inputs)
    keys = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    dividends = inputs["base_distributions_per_share"]
    paths = {
        key: forecast(inputs, inputs["paths"][key], common,
                      dividends if key in ("base_low", "base_high") else None)
        for key in keys
    }
    anchors = [round(paths[key]["value_per_share"], 2) for key in keys]
    assert 0 <= anchors[0] and anchors == sorted(anchors)
    low, high = paths["base_low"], paths["base_high"]
    assert all(math.isclose(a, b, abs_tol=1e-10)
               for item in (low, high) for a, b in zip(item["distributions_per_share"], dividends))
    y5_low, y5_high = (round(path["year5_equity_per_share"], 6) for path in (low, high))
    for path, terminal, anchor in zip((low, high), (y5_low, y5_high), anchors[2:4]):
        assert round(present_value(dividends, terminal, path["discount_rate"]), 2) == anchor

    sensitivity = {}
    for key in ("base_low", "base_high"):
        p = deepcopy(inputs["paths"][key])
        for brand in ("proya", "color", "or", "other", "flower"):
            p["brands"][brand]["channel_and_brand_spend"] = [
                ratio + .01 for ratio in p["brands"][brand]["channel_and_brand_spend"]
            ]
        cost_case = forecast(inputs, p, common, dividends)
        sensitivity[key] = {
            "extra_selling_cost_1pp_per_share": round(cost_case["value_per_share"]
                                                      - paths[key]["value_per_share"], 2)
        }

    # Apply the reserve once. The conversion stress releases cash, increases shares,
    # and pays the same total cash dividend as the base path rather than increasing it.
    conversion = deepcopy(common)
    added_shares = round(inputs["equity_bridge"]["convertible_face"] * 1e8
                         / inputs["equity_bridge"]["convertible_strike"])
    debt_released = inputs["equity_bridge"]["convertible_face"] * inputs["equity_bridge"]["redemption_multiple"]
    conversion["fully_diluted_shares"] += added_shares
    conversion["common_opening_excess_cash"] += debt_released
    conversion["parent_opening_cash_budget"] += debt_released
    conversion_dividends = [
        cash * common["fully_diluted_shares"] / conversion["fully_diluted_shares"]
        for cash in dividends
    ]
    conversion_values = {
        key: round(forecast(inputs, inputs["paths"][key], conversion,
                            conversion_dividends)["value_per_share"], 2)
        for key in ("base_low", "base_high")
    }

    turnover = inputs["daily_turnover_cny_100m"]
    volumes = [row[1] for row in turnover]
    assert len(volumes) == 20
    return {
        "symbol": inputs["symbol"], "report_period": inputs["report_period"],
        "value_range": {"low": anchors[2], "high": anchors[3], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": dividends,
            "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": y5_low, "high": y5_high}},
        },
        "scenarios": {"currency": "CNY", **dict(zip(keys, anchors)), "horizon_note": inputs["horizon_note"]},
        "return_model_note": inputs["return_model_note"],
        "common_equity_bridge_cny_100m_unless_shares": common,
        "scenarios_cny_100m_unless_per_share": paths,
        "sensitivity_cny_per_share": sensitivity,
        "interest_paid_then_full_conversion_stress": {
            "shares_added": added_shares, "cash_released_cny_100m": debt_released,
            "value_per_share": conversion_values,
        },
        "turnover_cny_100m": {
            "first_date": turnover[0][0], "last_date": turnover[-1][0],
            "days": len(volumes), "mean": mean(volumes), "median": median(volumes),
            "min": min(volumes), "max": max(volumes),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / f"{STEM}-input.json")
    parser.add_argument("--output", type=Path, default=HERE / f"{STEM}-output.json")
    args = parser.parse_args()
    result = run(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
