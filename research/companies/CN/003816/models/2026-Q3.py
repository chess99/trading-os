"""民用核电普通股分配与正常化权益回报模型。仅需 Python 标准库。"""
from __future__ import annotations

import argparse
import json
from math import isclose
from pathlib import Path


def pv(cash, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1))


def holder_value(distributions, year_5_equity, rate):
    return pv(distributions, rate) + year_5_equity / (1 + rate) ** 5


def settle(opening, conversion_fraction):
    principal_through_dec3 = (
        opening["convertible_par_nov30"]
        - (opening["shares_dec3"] - opening["shares_nov30"]) * opening["convert_price"]
    )
    assert 0 < principal_through_dec3 < opening["convertible_par_nov30"]
    convert = principal_through_dec3 * conversion_fraction
    redeemed = principal_through_dec3 - convert
    redemption = redeemed * opening["redemption_per_100"] / 100
    shares = opening["shares_dec3"] + convert / opening["convert_price"]
    assert isclose(convert + redeemed, principal_through_dec3)
    assert isclose(shares - opening["shares_dec3"], convert / opening["convert_price"], abs_tol=1e-12)
    return shares, principal_through_dec3, redemption


def forecast(data, scenario, conversion_fraction=1.0):
    opening, common = data["opening"], data["operating"]
    shares, remaining, redeemed = settle(opening, conversion_fraction)
    assumed_parent_q3_debt = opening["parent_q3_ordinary_debt_estimate"]
    group_q3_debt = sum(opening["group_q3_gross_debt_components"].values())
    group_project_debt = group_q3_debt - assumed_parent_q3_debt - opening["convertible_book_h1"]
    owner_project_debt = group_project_debt * common["opening_owner_debt_share"]
    mother_debt = assumed_parent_q3_debt
    mother_cash = opening["parent_h1_cash"] - opening["paid_dividend_2026"] + opening["parent_h2_net_receipts_budget"] - redeemed
    retained_profit = opening["parent_h1_retained_profit"]
    statutory_reserve = opening["parent_h1_statutory_reserve"]
    prior_profit = common["2026_attributable_profit"]
    prior_revenue = common["2026_power_revenue"]
    rows = []

    for index in range(11):
        year = index + 1
        terminal = year == 11
        inflation = (1 + common["cost_inflation"]) ** index
        new_volume, new_owner_volume = 0.0, 0.0
        for cohort_year, size, owner in common["cohorts"]:
            service_year = cohort_year + (scenario["delay"] if cohort_year > 0 else 0)
            run_fraction = min(1.0, max(0.0, year - service_year + scenario["first_year_fraction"]))
            new_volume += size * scenario["new_net_hours"] * run_fraction
            new_owner_volume += size * scenario["new_net_hours"] * run_fraction * owner
        days_loss = scenario["legacy_loss_twh"][min(index, 2)]
        licence_loss = scenario["licence_loss_twh_after_2033"] if year >= 7 else 0.0
        old_volume = common["legacy_gw"] * scenario["legacy_net_hours"] - days_loss - licence_loss
        owner_old_volume = old_volume * common["legacy_owner_volume_share"]
        new_price = scenario["new_price"] * (1 + common["price_growth"]) ** index
        old_price = scenario["legacy_price"] * (1 + common["price_growth"]) ** index
        if terminal:
            new_price *= 1 + common["terminal_price_reset"]
            old_price *= 1 + common["terminal_price_reset"]
        if year <= 2:
            old_price += scenario["near_term_old_price_change"][index]
        revenue = old_volume * old_price + new_volume * new_price
        owner_revenue = owner_old_volume * old_price + new_owner_volume * new_price
        volume = old_volume + new_volume
        owner_fraction = (owner_old_volume + new_owner_volume) / volume
        var_cost = volume * common["variable_cash_cost_per_kwh"] * inflation * scenario["cost_factor"]
        fixed_cost = (common["legacy_fixed_cost"] + new_volume * common["new_fixed_cost_per_twh"]) * inflation * scenario["cost_factor"]
        operating_tax_cash = common["new_vat_refunds"][min(index, 10)] * scenario["vat_factor"]
        group_ebitda = revenue - var_cost - fixed_cost + operating_tax_cash + common["net_other_operating_cash"]
        owner_ebitda = owner_revenue + (group_ebitda - revenue) * owner_fraction
        depreciation = common["legacy_depreciation"] + new_volume * common["new_depreciation_per_twh"]
        maintenance = (common["legacy_maintenance"] + new_volume * common["new_maintenance_per_twh"]) * inflation * scenario["maintenance_factor"]
        decommission_allocation = volume * common["decommission_per_twh"] * inflation * scenario["decommission_factor"]
        if year == 7:
            maintenance += scenario["licence_cash_2033"]
        operating_wc = (revenue - prior_revenue) * common["working_capital_fraction"]
        growth_capex = (
            scenario["terminal_replacement_capex"]
            if terminal else common["growth_capex"][index] * scenario["build_factor"] + (
                scenario.get("additional_early_growth_capex", 0.0) if year <= 4 else 0.0
            )
        )
        debt_repayment = (scenario["terminal_debt_principal"] if terminal else common["debt_principal"][index] * scenario["repayment_factor"])
        target_new_debt = debt_repayment + group_project_debt * scenario["terminal_growth"] if terminal else growth_capex * scenario["debt_financing"]
        new_debt = min(growth_capex * scenario["debt_financing"], target_new_debt)
        owner_new_debt = new_debt * common["growth_capital_owner_share"]
        owner_debt_repayment = debt_repayment * owner_project_debt / group_project_debt
        next_group_debt = group_project_debt + new_debt - debt_repayment
        next_owner_debt = owner_project_debt + owner_new_debt - owner_debt_repayment
        project_interest = (group_project_debt + next_group_debt) / 2 * scenario["project_interest"]
        owner_interest = (owner_project_debt + next_owner_debt) / 2 * scenario["project_interest"]
        mother_interest = mother_debt * scenario["mother_interest"]
        # 付息采用全额现金。资本化比例只影响所得税与利润，不降低付息。
        expensed_interest_fraction = 1 - (common["terminal_capitalized_share"] if terminal else common["capitalized_interest_share"])
        tax_rate = common["income_tax"][min(index, 10)] + scenario["income_tax_add"]
        group_profit_before_tax = group_ebitda - depreciation - project_interest * expensed_interest_fraction
        income_tax = max(0.0, group_profit_before_tax) * tax_rate
        owner_income_tax = income_tax * owner_fraction
        project_owner_profit = owner_ebitda - depreciation * owner_fraction - owner_interest * expensed_interest_fraction - owner_income_tax
        owner_project_cash = (
            owner_ebitda - owner_income_tax - owner_interest - (maintenance + operating_wc + decommission_allocation) * owner_fraction
            - growth_capex * common["growth_capital_owner_share"] + owner_new_debt - owner_debt_repayment
        )
        distributable_before_growth = owner_project_cash + (
            growth_capex * common["growth_capital_owner_share"] - owner_new_debt
        )
        mature_upstream = min(common["mature_upstream_budget"] * scenario["upstream_fraction"], max(0.0, distributable_before_growth))
        upstream = mature_upstream + max(0.0, owner_project_cash - mature_upstream) * scenario["upstream_fraction"]
        parent_equity_support = max(0.0, mature_upstream - owner_project_cash)
        project_cash_retained = max(0.0, owner_project_cash - mature_upstream) * (1 - scenario["upstream_fraction"])
        all_associate_cash = common["associate_cash"] * scenario["associate_factor"]
        owner_profit = (
            project_owner_profit + common["associate_earnings"] * scenario["associate_factor"]
            - mother_interest - common["parent_cost"]
        )

        debt_reduction = 0.0 if terminal else min(common["parent_debt_repayment"], max(0.0, mother_debt - common["parent_debt_floor"]))
        projected_capital_contribution = (growth_capex - new_debt) * common["growth_capital_owner_share"]
        planned_parent_draw = 0.0 if terminal else min(
            projected_capital_contribution * scenario["parent_growth_financing_fraction"],
            max(0.0, scenario["parent_normal_debt_ceiling"] - mother_debt),
        )
        parent_fcf = upstream + all_associate_cash - common["parent_cost"] - mother_interest - parent_equity_support - debt_reduction
        parent_standalone_profit = upstream + all_associate_cash - common["parent_cost"] - mother_interest
        reserve_addition = min(max(0.0, parent_standalone_profit * common["statutory_reserve_rate"]), max(0.0, shares / 2 - statutory_reserve))
        legal_room = max(0.0, retained_profit + parent_standalone_profit - reserve_addition)
        resources_before_distribution = mother_cash + parent_fcf + planned_parent_draw
        available_cash = max(0.0, resources_before_distribution - common["parent_cash_floor"])
        if terminal:
            # 稳态使用当年流量并保留日常预算，既有现金余额在过去年度逐年计入。
            payout_target = max(0.0, parent_fcf * scenario["terminal_cash_payout"])
            available_cash = max(0.0, parent_fcf)
        else:
            payout_ratio = scenario["payout_first_five"] if year <= 5 else scenario["payout_next_five"]
            payout_target = max(0.0, prior_profit * payout_ratio)
            extra_cash = max(0.0, resources_before_distribution - common["parent_cash_ceiling"] - payout_target)
            payout_target += extra_cash * common["parent_excess_sweep"]
        distribution = min(legal_room, available_cash, payout_target)
        funding_gap = max(0.0, common["parent_cash_floor"] - resources_before_distribution)
        next_mother_cash = resources_before_distribution + funding_gap - distribution
        next_mother_debt = mother_debt - debt_reduction + planned_parent_draw + funding_gap

        assert -1e-9 <= owner_debt_repayment <= debt_repayment
        assert 0 <= next_owner_debt <= next_group_debt
        assert isclose(owner_project_cash + parent_equity_support, upstream + project_cash_retained, abs_tol=1e-12)
        assert distribution <= legal_room + 1e-9 and distribution <= available_cash + 1e-9
        assert next_mother_cash >= common["parent_cash_floor"] - 1e-9
        assert isclose(resources_before_distribution + funding_gap, next_mother_cash + distribution)
        assert isclose(group_project_debt + new_debt, next_group_debt + debt_repayment)
        assert isclose(mother_debt - debt_reduction + planned_parent_draw + funding_gap, next_mother_debt)
        rows.append({
            "year": 2026 + year,
            "legacy_sales_twh": old_volume,
            "new_sales_twh": new_volume,
            "net_price_cny_kwh": revenue / volume,
            "gross_power_revenue_bn": revenue,
            "group_operating_ebitda_bn": group_ebitda,
            "group_cash_interest_bn": project_interest + mother_interest,
            "group_growth_capex_bn": growth_capex,
            "group_maintenance_bn": maintenance,
            "group_decommission_allocation_bn": decommission_allocation,
            "group_project_debt_end_bn": next_group_debt,
            "owner_project_cash_bn": owner_project_cash,
            "parent_upstream_and_associate_cash_bn": upstream + all_associate_cash,
            "parent_project_equity_support_bn": parent_equity_support,
            "parent_fcf_before_dividends_bn": parent_fcf,
            "parent_growth_financing_bn": planned_parent_draw,
            "parent_revolver_draw_bn": funding_gap,
            "parent_debt_end_bn": next_mother_debt,
            "parent_cash_end_bn": next_mother_cash,
            "parent_post_dividend_legal_profit_bn": legal_room - distribution,
            "owner_profit_bn": owner_profit,
            "distribution_bn": distribution,
            "distribution_per_share": distribution / shares,
        })
        mother_cash, mother_debt = next_mother_cash, next_mother_debt
        prior_profit, prior_revenue = owner_profit, revenue
        group_project_debt, owner_project_debt = next_group_debt, next_owner_debt
        retained_profit = legal_room - distribution
        statutory_reserve += reserve_addition

    return {
        "shares_bn": shares, "estimated_dec3_remaining_par_bn": remaining,
        "redemption_cash_bn": redeemed, "estimated_group_q3_gross_debt_bn": group_q3_debt,
        "parent_opening_cash_bn": opening["parent_h1_cash"] - opening["paid_dividend_2026"] + opening["parent_h2_net_receipts_budget"] - redeemed,
        "rows": rows,
    }


def present(forecast_result, rate, growth):
    d = [row["distribution_per_share"] for row in forecast_result["rows"]]
    assert rate > growth
    year_10_equity = d[10] / (rate - growth)
    year_5_equity = pv(d[5:10], rate) + year_10_equity / (1 + rate) ** 5
    value = holder_value(d[:5], year_5_equity, rate)
    assert isclose(value, pv(d[:10], rate) + year_10_equity / (1 + rate) ** 10)
    return {
        "rate": rate, "value": value, "five_distributions": d[:5],
        "year_5_equity": year_5_equity, "year_10_equity": year_10_equity,
        "year_5_equity_pv_weight": year_5_equity / (1 + rate) ** 5 / value if value else 0.0,
        "year_10_equity_pv_weight": year_10_equity / (1 + rate) ** 10 / value if value else 0.0,
    }


def recalc(data):
    # 每年付 1 元、第五年另有 10 元，在 10% 下恰好等于 10 元。
    assert isclose(holder_value([1] * 5, 10, 0.10), 10)
    opening = data["opening"]
    base = data["scenarios"]["base"]
    base_path = forecast(data, base)
    low = present(base_path, base["rate_low_value"], base["terminal_growth"])
    high = present(base_path, base["rate_high_value"], base["terminal_growth"])
    assert low["five_distributions"] == high["five_distributions"]
    other_values = {}
    for name in ("structural_bear", "cyclical_bear", "bull"):
        case = data["scenarios"][name]
        path = forecast(data, case)
        other_values[name] = {
            **present(path, case["rate"], case["terminal_growth"]),
            "2027": path["rows"][0], "2031": path["rows"][4], "steady_state": path["rows"][10],
        }
        assert path["shares_bn"] == base_path["shares_bn"]

    scenarios = {
        "currency": "CNY",
        "structural_bear": other_values["structural_bear"]["value"],
        "cyclical_bear": other_values["cyclical_bear"]["value"],
        "base_low": low["value"], "base_high": high["value"],
        "bull": other_values["bull"]["value"],
        "horizon_note": data["scenario_note"],
    }
    assert 0 <= scenarios["structural_bear"] <= scenarios["cyclical_bear"] <= low["value"] <= high["value"] <= scenarios["bull"]

    # 独立 PB–ROE 校验用归母普通股账面，以可比正常盈利/账面约束稳态 ROE。
    # 主要把长期留存视作赚取设定 ROE 的资本，主法则受真实可上划现金约束。
    pb = data["book_cross_check"]
    common_book = opening["group_q3_owner_book"] - opening["convertible_equity_q3"] + opening["convertible_book_h1"]
    book_per_share = common_book / base_path["shares_bn"]
    cross_low = book_per_share * (pb["roe_low"] - pb["growth"]) / (base["rate_low_value"] - pb["growth"])
    cross_high = book_per_share * (pb["roe_high"] - pb["growth"]) / (base["rate_high_value"] - pb["growth"])
    cash_call_path = forecast(data, base, conversion_fraction=0.0)
    cash_call = present(cash_call_path, base["rate_low_value"], base["terminal_growth"])
    price_shock = dict(base, legacy_price=base["legacy_price"] - 0.01, new_price=base["new_price"] - 0.01)
    price_check = present(forecast(data, price_shock), base["rate_low_value"], base["terminal_growth"])
    interest_shock = dict(base, project_interest=base["project_interest"] + 0.005, mother_interest=base["mother_interest"] + 0.005)
    interest_check = present(forecast(data, interest_shock), base["rate_low_value"], base["terminal_growth"])
    cgn_ex_legacy = dict(base, licence_loss_twh_after_2033=15)
    licence_check = present(forecast(data, cgn_ex_legacy), base["rate_low_value"], base["terminal_growth"])
    higher_retirement_cost = dict(base, decommission_factor=1.5)
    retirement_check = present(forecast(data, higher_retirement_cost), base["rate_low_value"], base["terminal_growth"])
    increased_build = dict(base, additional_early_growth_capex=17.0)
    build_check = present(forecast(data, increased_build), base["rate_low_value"], base["terminal_growth"])
    assert price_check["value"] < low["value"] and interest_check["value"] < low["value"]
    net_cash_pre_finance_q3 = opening["ocf_9m"] - opening["cash_capex_9m"]
    unit_roe = data["project_unit_check"]
    unit_sales = unit_roe["net_hours"] * unit_roe["net_tariff"]
    unit_ebit = unit_sales + unit_roe["other_cash"] - unit_roe["cash_cost"] - unit_roe["depreciation"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"currency": "CNY", "low": low["value"], "high": high["value"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["model_as_of"],
            "base_case_distributions_per_share": low["five_distributions"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": low["year_5_equity"], "high": high["year_5_equity"]}},
        },
        "scenarios": scenarios,
        "return_model_note": data["return_model_note"],
        "base": {"low": low, "high": high, **base_path},
        "scenario_details": other_values,
        "capital_bridge": {
            "group_q3_ocf_less_cash_capex_bn": net_cash_pre_finance_q3,
            "book_bn_proforma_all_conversion": common_book,
            "remaining_all_redeemed_cash_bn": cash_call_path["redemption_cash_bn"],
            "remaining_all_redeemed_share_count_bn": cash_call_path["shares_bn"],
            "remaining_all_redeemed_low_value": cash_call["value"],
        },
        "pb_roe_cross_check": {
            "current_book_per_share": book_per_share, "growth": pb["growth"],
            "low": cross_low, "high": cross_high,
        },
        "project_unit_check": {
            "group_sales_per_gw_bn": unit_sales, "ebit_per_gw_bn": unit_ebit,
            "unlevered_aftertax_return_on_gross_capital": unit_ebit * (1 - unit_roe["tax"]) / unit_roe["gross_cost_per_gw"],
        },
        "sensitivities_at_lower_value": {
            "net_price_minus_one_cent": price_check["value"],
            "debt_interest_plus_50bps": interest_check["value"],
            "daya_bay_no_renewal": licence_check["value"],
            "decommission_allocation_up_50pct": retirement_check["value"],
            "extra_early_growth_capex_17bn_per_year_no_early_cash_benefit": build_check["value"],
        },
    }


def main():
    here = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=here.with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=here.with_name("2026-Q3-output.json"))
    args = parser.parse_args()
    result = recalc(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
