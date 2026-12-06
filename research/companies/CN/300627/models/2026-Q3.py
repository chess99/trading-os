"""华测导航 2026-Q3 普通股回报。Python 3 标准库，输入与脚本同目录。"""
import argparse
import json
from math import isclose
from pathlib import Path
from statistics import mean, median


def discounted(cash, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1))


def five_year_value(cash, terminal, rate):
    assert len(cash) == 5
    return discounted(cash, rate) + terminal / (1 + rate) ** 5


def annual_irr(cost, cash, terminal):
    left, right = -0.95, 1.0
    assert five_year_value(cash, terminal, left) > cost > five_year_value(cash, terminal, right)
    for _ in range(100):
        middle = (left + right) / 2
        if five_year_value(cash, terminal, middle) > cost:
            left = middle
        else:
            right = middle
    return (left + right) / 2


def phased(last, steady, year):
    return last + (steady - last) * min(1.0, (year - 5) / 5)


def initial_bridge(observed, settings):
    liquid = observed["cash_and_deposits"]
    obligations = observed["obligations"]
    company = observed["parent_legal_bridge"]
    shares = observed["capitalization"]
    capital = observed["operating_capital"]
    term_deposits = max(0.0, liquid["other_current_assets"] - liquid["other_current_assets_operating_h1"])
    estimated_other_cash = term_deposits * settings["other_current_assets_financial_fraction"]
    gross = (
        liquid["monetary_assets"] + liquid["trading_financial_assets"]
        + liquid["current_maturity_debt_investment"] + liquid["long_term_debt_investment"]
        + estimated_other_cash
    )
    parent_fraction = settings["start_parent_share_of_liquid_group_before_debits"]
    bank_and_leases = sum(obligations[field] for field in (
        "short_term_bank_debt", "long_term_bank_debt",
        "current_maturity_finance_liabilities", "long_term_lease_liabilities"
    ))
    fund_remaining = obligations["fund_commitment"] - obligations["fund_paid"]
    restricted = liquid["h1_restricted_monetary_assets"]
    minority = obligations["minority_equity_q3"]
    parent = (
        gross * parent_fraction + shares["november_secondary_grant_cash"]
        - company["november_2026_paid"] - bank_and_leases - obligations["first_class_stock_refund"]
        - settings["parent_operating_cash_floor"] - restricted * parent_fraction
    )
    subsidiary = (
        gross * (1 - parent_fraction) - settings["subs_operating_cash_floor"]
        - fund_remaining - minority - restricted * (1 - parent_fraction)
    )
    total = (
        gross + shares["november_secondary_grant_cash"] - company["november_2026_paid"]
        - bank_and_leases - obligations["first_class_stock_refund"] - fund_remaining - restricted
        - minority - settings["parent_operating_cash_floor"] - settings["subs_operating_cash_floor"]
    )
    assert parent > 0 and subsidiary > 0 and isclose(parent + subsidiary, total)
    assert isclose(shares["issued_q3"] + shares["november_secondary_grant_qty"], shares["issued_november"])
    assert isclose(shares["issued_november"] * company["november_2026_paid_per_share"], company["november_2026_paid"])
    wc = sum(capital[k] for k in (
        "trade_receivables", "trade_notes", "receivables_financing", "payments_in_advance",
        "inventory", "contract_assets"
    )) - sum(capital[k] for k in ("trade_payables", "payable_notes", "contract_liabilities", "accrued_payroll"))
    fixed = sum(capital[k] for k in (
        "property_plant_equipment", "intangible_assets", "right_of_use_assets", "deferred_long_term_costs"
    ))
    return {
        "gross_cash_like_estimate": gross, "unparsed_other_current_assets_cash_included": estimated_other_cash,
        "bank_and_leases_reserved": bank_and_leases, "fund_remaining_reserved": fund_remaining,
        "minority_reserved": minority, "restricted_cash_excluded": restricted,
        "parent_opening_excess_cash": parent, "subsidiary_opening_excess_cash": subsidiary,
        "parent_opening_retained_legal": company["announced_q3_distributable"] - company["november_2026_paid"],
        "parent_opening_statutory_reserve_estimate": (
            company["h1_statutory_parent_reserve"] + company["q3_2026_reserve_provided"]
        ),
        "working_capital_q3": wc, "operating_fixed_capital_q3": fixed,
        "cash_dividend_paid_post_q3": company["november_2026_paid"],
        "shares_post_q3": shares["issued_november"],
        "registration_cash_post_q3": shares["november_secondary_grant_cash"],
    }


def operating_year(revenue, wc_open, fixed_open, growth, margin, wc_ratio, fixed_ratio, assumptions):
    sales = revenue * (1 + growth)
    wc = sales * wc_ratio
    fixed = sales * fixed_ratio
    ebit = sales * (margin - assumptions["rent_and_fx_operating_cost_sales"])
    nopat = ebit - max(0.0, ebit) * assumptions["tax"] - sales * assumptions["minority_profit_sales"]
    depreciation = fixed_open * assumptions["fixed_capital_depreciation"]
    capex = max(0.0, fixed - fixed_open + depreciation)
    asset_writeoff = max(0.0, fixed_open - depreciation - fixed)
    assert isclose(fixed_open - depreciation + capex - asset_writeoff, fixed)
    owner_cash = nopat - (wc - wc_open) + depreciation - capex
    return {
        "sales": sales, "ebit_after_rent_and_fx": ebit, "nopat_ordinary": nopat, "wc": wc,
        "fixed_capital": fixed, "delta_wc": wc - wc_open, "depreciation": depreciation,
        "capex": capex, "asset_writeoff": asset_writeoff, "free_operating_cash_ordinary": owner_cash,
    }


def withholding_amount(line, assumptions):
    child_cash = max(0.0, line["free_operating_cash_ordinary"]) * (1 - assumptions["parent_cash_share"])
    child_profit = max(0.0, line["nopat_ordinary"]) * (1 - assumptions["parent_profit_share"])
    return min(child_cash, 0.9 * child_profit) * assumptions["subs_new_cash_remittance_fraction"]


def remittable_current_cash(line, assumptions):
    gross_child_sweep = withholding_amount(line, assumptions)
    return (
        line["free_operating_cash_ordinary"] * assumptions["parent_cash_share"]
        + gross_child_sweep * (1 - assumptions["subs_cash_remittance_haircut"])
    )


def distribution(parent_cash_start, parent_inflows, legal_start, profit, reserve, reserve_limit, policy_amount, settings):
    reserve_change = min(
        max(0.0, profit) * settings["statutory_reserve_rate"], max(0.0, reserve_limit - reserve)
    )
    legal_capacity = legal_start + profit - reserve_change
    liquidity_capacity = parent_cash_start + parent_inflows
    paid = max(0.0, min(policy_amount, legal_capacity, liquidity_capacity))
    cash_end = liquidity_capacity - paid
    earnings_end = legal_capacity - paid
    assert isclose(parent_cash_start + parent_inflows, cash_end + paid, abs_tol=1e-8)
    assert isclose(legal_start + profit, earnings_end + reserve_change + paid, abs_tol=1e-8)
    return paid, cash_end, earnings_end, reserve_change


def calc_path(observed, settings, assumptions, bridge):
    cap = observed["capitalization"]
    cash = bridge["parent_opening_excess_cash"]
    legal = bridge["parent_opening_retained_legal"]
    reserve = bridge["parent_opening_statutory_reserve_estimate"]
    opening_child_accessible = bridge["subsidiary_opening_excess_cash"] * assumptions["subs_old_cash_accessible_fraction"]
    child_opening_left = opening_child_accessible
    other_child_cash_left = bridge["subsidiary_opening_excess_cash"] - child_opening_left
    revenue = settings["base_fy2026_revenue"]
    wc, fixed = bridge["working_capital_q3"], bridge["operating_fixed_capital_q3"]
    issued = cap["issued_november"]
    past_dividends = observed["parent_legal_bridge"]["november_2026_paid_per_share"]
    uncredited_subscription_cash = 0.0
    permanently_retained_parent_cash = 0.0
    rows = []
    for year in range(1, 22):
        params = [assumptions[name + "_y1_y5"] for name in (
            "revenue_growth", "ebit_margin", "working_capital", "fixed_capital"
        )]
        stable = [assumptions[name] for name in (
            "stable_growth_y10_and_after", "stable_margin_y10", "stable_working_capital", "stable_fixed_capital"
        )]
        points = [path[year - 1] if year <= 5 else phased(path[-1], end, year) for path, end in zip(params, stable)]
        line = operating_year(revenue, wc, fixed, *points, assumptions)
        revenue, wc, fixed = line["sales"], line["wc"], line["fixed_capital"]
        grants = next((item for item in cap["cash_dilution_buffer"] if item["year"] == year), None)
        added_shares = grant_cash = 0.0
        if grants:
            older, newer = grants["2023_plan_quantity_budget"], grants["2025_plan_quantity_budget"]
            added_shares = older + newer
            full_subscription = (
                older * max(0.0, cap["legacy_grant_strike_after_may"] - past_dividends)
                + newer * max(0.0, cap["newer_grant_strike_after_may"] - past_dividends)
            )
            grant_cash = full_subscription * settings["known_equity_cash_credit_fraction"]
            uncredited_subscription_cash += full_subscription - grant_cash
        issued += added_shares
        child_gross_new = withholding_amount(line, assumptions)
        child_gross_old = min(opening_child_accessible / 10, child_opening_left) if year <= 10 else 0.0
        child_opening_left -= child_gross_old
        parent_cash_new = remittable_current_cash(line, assumptions)
        old_child_received = child_gross_old * (1 - assumptions["subs_cash_remittance_haircut"])
        child_owner_cash = line["free_operating_cash_ordinary"] * (1 - assumptions["parent_cash_share"])
        other_child_cash_left += child_owner_cash - child_gross_new
        flows = parent_cash_new + old_child_received + grant_cash
        # 子公司实际收取新股利增厚母公司法定利润，存量往来本金收回仅移动现金。
        parents_profit = (
            line["nopat_ordinary"] * assumptions["parent_profit_share"]
            + child_gross_new * (1 - assumptions["subs_cash_remittance_haircut"])
        )
        if year == 11:
            withheld = max(0.0, cash) * (1 - settings["surplus_release_fraction"])
            permanently_retained_parent_cash += withheld
            cash -= withheld
        if year <= 5:
            target = (
                max(0.0, line["nopat_ordinary"]) * assumptions["dividend_profit_target"]
                + bridge["parent_opening_excess_cash"] * assumptions["opening_cash_supplement_ratio_y1_y5"]
            )
        elif year <= 10:
            target = (
                parent_cash_new * assumptions["ongoing_cash_sweep_y6_y10"]
                + old_child_received + 0.1 * max(0.0, cash)
            )
        elif year <= 20:
            target = parent_cash_new + max(0.0, cash) / (21 - year)
        else:
            target = parent_cash_new
        payout, cash, legal, reserved = distribution(
            cash, flows, legal, parents_profit, reserve,
            issued * settings["statutory_reserve_to_registered_capital"], target, settings
        )
        reserve += reserved
        dps = payout / issued
        past_dividends += dps
        rows.append(dict(
            year=year, **line, added_shares=added_shares, issued_shares=issued, cash_from_grants=grant_cash,
            parent_cash_new=parent_cash_new, old_subsidiary_cash_received=old_child_received,
            gross_new_child_dividends=child_gross_new, subsidiary_new_cash_retained=other_child_cash_left,
            subsidiary_opening_cash_remaining=child_opening_left, parent_legal_profit=parents_profit,
            parent_statutory_reserve=reserve, parent_legal_unallocated=legal, parent_excess_cash_remaining=cash,
            parent_target_distribution=target, ordinary_cash_distribution=payout, dps=dps,
            parent_blocked_surplus=permanently_retained_parent_cash
        ))
    assert max(abs(r["parent_excess_cash_remaining"]) for r in rows[19:]) < 1e-7
    assert all(r["parent_legal_unallocated"] >= 0 and r["parent_excess_cash_remaining"] >= -1e-7 for r in rows)
    return rows, uncredited_subscription_cash


def valuations(rows, assumptions):
    rate = assumptions["cost"]
    growth = assumptions["stable_growth_y10_and_after"]
    maturity_cash = rows[20]["dps"]
    assert isclose(rows[19]["parent_cash_new"] / rows[19]["issued_shares"] * (1 + growth), maturity_cash, abs_tol=1e-10)
    terminal_year_20 = maturity_cash / (rate - growth)
    cash_5 = [row["dps"] for row in rows[:5]]
    remaining_cash = [row["dps"] for row in rows[5:20]]
    terminal = discounted(remaining_cash, rate) + terminal_year_20 / (1 + rate) ** 15
    core_value = five_year_value(cash_5, terminal, rate)
    assert isclose(core_value, discounted(cash_5 + remaining_cash, rate) + terminal_year_20 / (1 + rate) ** 20)
    # 辅法在 Y5 按正常化经营利润及稳态资本回报立即收敛，免用远期增长与利润率过渡。
    y5 = rows[4]
    steady_income = y5["sales"] * (
        (assumptions["stable_margin_y10"] - assumptions["rent_and_fx_operating_cost_sales"])
        * (1 - assumptions["tax"]) - assumptions["minority_profit_sales"]
    )
    steady_roic = steady_income / (y5["wc"] + y5["fixed_capital"])
    year_6_nopat = steady_income * (1 + growth)
    retained_for_growth = year_6_nopat * growth / steady_roic
    quick_steady = dict(free_operating_cash_ordinary=year_6_nopat - retained_for_growth, nopat_ordinary=year_6_nopat)
    steady_parent_fcf = remittable_current_cash(quick_steady, assumptions)
    funding = y5["parent_excess_cash_remaining"] + (
        y5["subsidiary_opening_cash_remaining"] * (1 - assumptions["subs_cash_remittance_haircut"])
    )
    y5_crosscheck = (
        steady_parent_fcf / (rate - growth) + funding / (1 + rate) ** 5
    ) / y5["issued_shares"]
    return {
        "cost": rate,
        "dps_first_five": cash_5,
        "terminal_year_5": terminal,
        "year_5_terminal_present_value_share": terminal / (1 + rate) ** 5 / core_value,
        "year_20_perpetuity_present_value_share": terminal_year_20 / (1 + rate) ** 20 / core_value,
        "equity_dcf": core_value,
        "steady_capitalisation": five_year_value(cash_5, y5_crosscheck, rate),
        "steady_y5_operating_roic": steady_roic,
        "steady_y6_reinvested": retained_for_growth,
        "steady_multiple_on_y5_profit": y5_crosscheck * y5["issued_shares"] / steady_income,
    }


def compute(data):
    observed = data["observed"]
    settings = data["forecast_assumptions"]
    central = settings["base_central"]
    bridge = initial_bridge(observed, settings)
    paths = {}
    for name in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"):
        overrides = settings["scenario_overrides"].get(name, {})
        if name == "base_low":
            overrides = {"cost": settings["discount_low_value"]}
        if name == "base_high":
            overrides = {"cost": settings["discount_high_value"]}
        assumptions = central | overrides
        rows, uncredited_cash = calc_path(observed, settings, assumptions, bridge)
        paths[name] = valuations(rows, assumptions) | {
            "rows": [rows[i] for i in (0, 1, 2, 3, 4, 5, 9, 19, 20)],
            "grant_subscription_cash_discounted_out": uncredited_cash,
            "incremental_y1_y5_roic": (
                (rows[4]["nopat_ordinary"] - rows[0]["nopat_ordinary"])
                / (rows[4]["wc"] + rows[4]["fixed_capital"] - rows[0]["wc"] - rows[0]["fixed_capital"])
            ),
        }
    outcome = {name: round(result["equity_dcf"], 2) for name, result in paths.items()}
    assert list(outcome.values()) == sorted(outcome.values()) and min(outcome.values()) >= 0
    low, high = paths["base_low"], paths["base_high"]
    assert low["dps_first_five"] == high["dps_first_five"]
    tvs = {end: round(path["terminal_year_5"], 6) for end, path in (("low", low), ("high", high))}
    dps = [round(cash, 6) for cash in low["dps_first_five"]]
    end_points = {}
    for end, value, path in (("low", outcome["base_low"], low), ("high", outcome["base_high"], high)):
        transaction_fee = settings["turnover_broker_fee_each_way"] + settings["turnover_assumed_execution_cost_each_way"]
        net_di = [x * (1 - settings["dividend_tax_domestic_person_holding_more_than_one_year"]) for x in dps]
        net_sale = tvs[end] * (1 - transaction_fee - settings["sell_stamp_tax"])
        result = five_year_value(dps, tvs[end], path["cost"])
        assert isclose(value, result, abs_tol=0.00501)
        assert isclose(annual_irr(result, dps, tvs[end]), path["cost"], abs_tol=1e-9)
        end_points[end] = {
            "gross_pv_at_stated_cost": result,
            "gross_rate_from_rounded_value": annual_irr(value, dps, tvs[end]),
            "net_rate_from_rounded_value_assuming_round_trip_cost": annual_irr(
                value * (1 + transaction_fee), net_di, net_sale
            ),
        }

    sensitivities = {}
    tests = {
        "no_inherited_other_current_deposits": (central, settings | {"other_current_assets_financial_fraction": 0.0}),
        "perm_no_subs_remittances": (
            central | {"subs_old_cash_accessible_fraction": 0.0, "subs_new_cash_remittance_fraction": 0.0}, settings
        ),
        "corporate_cash_tax_to_25_percent": (central | {"tax": 0.25}, settings),
        "half_parent_surplus_never_distributed": (central, settings | {"surplus_release_fraction": 0.5}),
        "margin_minus_two_points": (
            central | {"ebit_margin_y1_y5": [x - 0.02 for x in central["ebit_margin_y1_y5"]],
                       "stable_margin_y10": central["stable_margin_y10"] - 0.02}, settings
        ),
        "full_cash_credit_on_modeled_grants": (
            central, settings | {"known_equity_cash_credit_fraction": 1.0}
        ),
        "parent_share_of_liquid_assets_sixty_percent": (
            central, settings | {"start_parent_share_of_liquid_group_before_debits": 0.60}
        ),
    }
    for label, (variant, cfg) in tests.items():
        rows, _ = calc_path(observed, cfg, variant, initial_bridge(observed, cfg))
        sensitivities[label] = round(valuations(rows, variant)["equity_dcf"], 2)
    # 第一批股份达标后的额外 40% 只作压力检验，基准口径已假设 FY26 扣非无法达到 6.66 亿元。
    cap = observed["capitalization"]
    first_amount = (cap["newer_grant_first_block"] + cap["newer_grant_reserved_granted"]) * cap["newer_grant_first_vest"]
    existing = cap["cash_dilution_buffer"]
    fully_vesting = [
        existing[0] | {"2025_plan_quantity_budget": first_amount}, *existing[1:]
    ]
    variant_observed = observed | {"capitalization": cap | {"cash_dilution_buffer": fully_vesting}}
    vest_rows, _ = calc_path(variant_observed, settings, central, bridge)
    sensitivities["new_plan_full_vest_y1_y3"] = round(valuations(vest_rows, central)["equity_dcf"], 2)
    central_rows, _ = calc_path(observed, settings, central, bridge)
    ordinary_income = [r["nopat_ordinary"] for r in central_rows[:2]]
    comparable_forecasts = [settings["base_fy2026_reported_income"], *(
        round(net + oneoffs, 3) for net, oneoffs in zip(ordinary_income, settings["base_income_oneoff_budget_y1_y2"])
    )]
    as_100 = [amount / 10000 for _, amount in data["liquidity"]["timestamps_and_turnover_in_cny_10k"]]
    assert len(as_100) == 20
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": data["cutoff"],
        "value_range": {"low": outcome["base_low"], "high": outcome["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "currency": "CNY", "method": "annual_common_equity_irr_v1",
            "model_as_of": data["cutoff"], "base_case_distributions_per_share": dps,
            "base_case_terminal_equity_value_range_per_share": {"year_5": tvs},
        },
        "return_model_note": data["return_model_note"],
        "scenarios": outcome | {
            "currency": "CNY",
            "horizon_note": "五年显性经营及普通股分配，之后按需求、利润率、周转、再投资、税、汇回摩擦及资本成本进入长期，全部情景沿用相同股数预算与期初资金桥。",
        },
        "endpoint_recalculation": end_points, "opening_equity_and_cash": bridge,
        "secondary_method_range": {
            "low": round(low["steady_capitalisation"], 2), "high": round(high["steady_capitalisation"], 2)
        },
        "scenario_audit": paths, "sensitivity_central_10_percent": sensitivities,
        "central_value_at_ten_percent": round(valuations(central_rows, central)["equity_dcf"], 2),
        "comparable_fy_2026_to_2028_reported_profit": comparable_forecasts,
        "base_fy2026_recurring_income": settings["base_fy2026_recurring_income"],
        "trading_liquidity": {
            "interval": data["liquidity"]["interval"], "sessions": len(as_100),
            "mean_turnover_cny_100m": mean(as_100), "median_turnover_cny_100m": median(as_100),
            "lowest_turnover_cny_100m": min(as_100)
        },
    }


def verify_hand_calculation():
    cfg = {"statutory_reserve_rate": 0.1}
    assert distribution(10, 5, 3, 4, 0, 100, 15, cfg) == (6.6, 8.4, 0.0, 0.4)
    test = {
        "rent_and_fx_operating_cost_sales": 0.0, "tax": 0.25,
        "minority_profit_sales": 0.0, "fixed_capital_depreciation": 0.1
    }
    operating = operating_year(100, 40, 20, 0.10, 0.2, 0.4, 0.2, test)
    assert isclose(operating["free_operating_cash_ordinary"], 10.5)
    assert isclose(five_year_value([0, 0, 0, 0, 1], 1.5, 1.0), 2.5 / 32)
    assert isclose(annual_irr(1.0, [0.1] * 5, 1.0), 0.1)


def main():
    script = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=script.with_name(f"{script.stem}-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    verify_hand_calculation()
    result = compute(json.loads(args.input.read_text(encoding="utf-8")))
    rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
