"""赤子城科技 2026-H1 普通股模型。金额为百万美元，股份为百万股。"""
from __future__ import annotations

import argparse
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
STEM = Path(__file__).stem


def reconcile(actual: dict) -> dict:
    """验算损益和经营现金，并去除回购前股东现金不包含的项目。"""
    revenue = sum(actual["revenue"])
    margins = [
        (sales - cost) / sales
        for sales, cost in zip(actual["revenue"], actual["cost_of_revenue"])
    ]
    gross = revenue - sum(actual["cost_of_revenue"])
    operating = (
        gross - actual["sales"] - actual["rd"] - actual["admin"]
        - actual["impairment_financial"] + actual["other_income"]
        - actual["other_net_loss"] + actual["disposal_gain"]
    )
    assert isclose(operating, actual["operating_profit"], abs_tol=1e-8)
    assert isclose(
        operating + actual["net_finance_income"] + actual["associates_result"]
        + actual["revaluation_gain"] - actual["book_tax"],
        actual["parent_profit"] + actual["nci_profit"],
        abs_tol=1e-8,
    )
    assert isclose(
        actual["cash_from_operations_before_interest_tax"] + actual["cash_interest_received"]
        - actual["cash_income_tax"],
        actual["cash_from_operations"],
        abs_tol=1e-8,
    )
    operating_cash = (
        actual["cash_from_operations"] - actual["cash_interest_received"]
        - actual["property_and_intangible_capex"] - actual["lease_cash"]
    )
    cash_net_of_employee_awards_and_nci = (
        operating_cash - actual["expense_equity_compensation"] - actual["nci_cash_dividend"]
    )
    return {
        "revenue": revenue,
        "segment_gross_margins": margins,
        "gross_profit": gross,
        "sales_expense_pct": actual["sales"] / revenue,
        "operating_profit_excluding_disposals": operating - actual["disposal_gain"],
        "reported_adjusted_ebitda_excluding_disposals":
            operating - actual["disposal_gain"] + actual["expense_equity_compensation"]
            + actual["depreciation_and_amortization"],
        "cash_after_leases_and_capex_ex_interest": operating_cash,
        "cash_after_economic_awards_and_nci_before_capital_transactions":
            cash_net_of_employee_awards_and_nci,
        "cash_after_historical_deferred_acquisition_payment":
            cash_net_of_employee_awards_and_nci - actual["prior_acquisition_cash_paid"],
    }


def equity_bridge(data: dict, exercise_options: bool = True) -> dict:
    june = data["june_equity"]
    shares = data["shares_and_post_h1"]
    fx = data["exchange"]["hkd_per_usd"]
    cash_and_deposits = (
        june["cash_equivalents"] + june["current_deposits"] + june["noncurrent_deposits"]
        + june["current_wealth_management_products"]
    )
    debt_like = (
        june["overdraft"] + june["former_nci_consideration_current"]
        + june["other_noncurrent_liabilities_as_former_nci_max"]
        + june["former_nci_dividend_payable"]
    )
    issuer_cash = sum(shares[key] for key in (
        "july_new_buyback_cancelled_cash_hkdm", "oct_cancelled_cash_hkdm",
        "nov5_cancelled_cash_hkdm", "nov16_cancelled_cash_hkdm",
        "dec03_pending_buyback_cash_hkdm",
    ))
    trust_cash = shares["july_employee_trust_cash_hkdm"] + shares["august_employee_trust_cash_hkdm"]
    option_cash_received = shares["new_options_exercised_post_june_m"] * shares["options_hkd_strike"]
    post_june_net_cash_use = (issuer_cash + trust_cash - option_cash_received) / fx
    starting_cash = (
        cash_and_deposits - debt_like - june["nci_book_proxy_for_starting_cash"]
        - june["start_operating_cash_excluded"] - post_june_net_cash_use
    )
    outstanding = shares["dec03_issued_m"] - shares["dec03_pending_cancellation_m"]
    options = shares["options_outstanding_m"] if exercise_options else 0.0
    diluted_shares = outstanding + options + shares["potential_incremental_oct_rsu_m"]
    june_economic = shares["june_issued_m"] - shares["june_pending_cancellation_m"]
    issuer_buys_after_june = june_economic + shares["new_options_exercised_post_june_m"] - outstanding
    certified_post_june_cancellations = (
        shares["june_issued_m"] + shares["new_options_exercised_post_june_m"] - shares["dec03_issued_m"]
    )
    assert isclose(june["group_parent_equity"] + june["nci_book_proxy_for_starting_cash"],
                   june["group_total_equity"], abs_tol=1e-8)
    assert isclose(issuer_buys_after_june,
                   certified_post_june_cancellations + shares["dec03_pending_cancellation_m"]
                   - shares["june_pending_cancellation_m"], abs_tol=1e-8)
    return {
        "consolidated_cash_and_liquid_investments": cash_and_deposits,
        "debt_like_items": debt_like,
        "post_june_consolidated_issuer_buyback_hkdm": issuer_cash,
        "post_june_employee_trust_cash_hkdm": trust_cash,
        "post_june_net_cash_use_usdm": post_june_net_cash_use,
        "initial_surplus_cash_usdm": starting_cash,
        "shares_excluding_repurchased_for_cancellation_m": outstanding,
        "diluted_shares_m": diluted_shares,
        "conditional_option_proceeds_at_y5_usdm": options * shares["options_hkd_strike"] / fx,
        "documented_cancellations_ytd_m": shares["h1_issuer_cancelled_m"] + certified_post_june_cancellations,
        "documented_repurchase_ytd_m": shares["h1_gross_issuer_buybacks_m"] + issuer_buys_after_june,
        "grants_ytd_m": (
            shares["h1_rsu_awards_m"] + shares["aug_rsu_existing_share_grants_m"]
            + shares["potential_incremental_oct_rsu_m"]
        ),
        "cash_tax_rate_southbound_personal": 0.20,
    }


def forecast_revenue_start(data: dict) -> list[float]:
    q3 = data["q3_evidence"]
    return [
        sum(q3[key]) / 2 + q4
        for key, q4 in zip(("social_revenue_range", "innovation_revenue_range"),
                           q3["forecast_q4_revenue"])
    ]


def forecast_year(prior: list[float], assumptions: dict, common: dict, year: int) -> dict:
    """显性预测的前五年逐年设定，后五年逐步过渡至稳定状态。"""
    horizon = common["holding_years"]
    mature_year = common["dcf_explicit_years"]
    maturity = min(1.0, (year - horizon) / (mature_year - horizon))

    def annual_rate(key: str) -> float:
        rates = assumptions[key]
        if year <= horizon:
            return rates[year - 1]
        return rates[horizon - 1] + maturity * (rates[-1] - rates[horizon - 1])

    def growth(key: str) -> float:
        rates = assumptions[key]
        if year <= horizon:
            return rates[year - 1]
        return rates[-1] + maturity * (assumptions["mature_growth"] - rates[-1])

    social, innovation = [
        last * (1 + growth(key))
        for last, key in zip(prior, ("growth_social", "growth_innovation"))
    ]
    revenue = social + innovation
    gross_before_new_grants = (
        social * annual_rate("gross_social") + innovation * annual_rate("gross_innovation")
    )
    sales = revenue * annual_rate("sales_pct")
    operating_profit = gross_before_new_grants - sales - revenue * (
        annual_rate("rd_admin_and_loss_pct") + common["new_grant_equivalent_cash_wage_pct"]
    )
    cash_tax = max(0.0, operating_profit) * annual_rate("cash_tax_pct")
    da = revenue * assumptions["da_pct"]
    leases = revenue * assumptions["lease_pct"]
    equipment_cash = revenue * assumptions["core_capex_pct"]
    content_cash = innovation * assumptions["capitalized_content_pct_of_innovation"]
    # 缩量路径不假定可以出售资产或立即回收保证金及内容承诺。
    working_capital_cash = (
        max(0.0, social - prior[0]) * assumptions["new_social_working_capital_per_revenue"]
        + max(0.0, innovation - prior[1]) * assumptions["new_innovation_working_capital_per_revenue"]
    )
    extra_spending = revenue * annual_rate("extra_spending_pct")
    cash_before_nci = (
        operating_profit - cash_tax + da - leases - equipment_cash - content_cash
        - working_capital_cash - extra_spending
    )
    nci = max(0.0, cash_before_nci) * assumptions["nci_operating_cash_share"]
    return {
        "revenue_by_segment": [social, innovation],
        "revenue": revenue,
        "op_margin": operating_profit / revenue,
        "cash_tax": cash_tax,
        "marketing_pct": sales / revenue,
        "owner_profit_ex_interest": (operating_profit - cash_tax) - nci,
        "owner_cash": cash_before_nci - nci,
        "cash_equivalent_new_employee_awards": revenue * common["new_grant_equivalent_cash_wage_pct"],
        "nci_cash": nci,
        "reinvestment_beyond_book_depreciation":
            leases + equipment_cash + content_cash + working_capital_cash + extra_spending - da,
        "core_equipment_cash": equipment_cash,
        "incremental_working_capital": working_capital_cash,
        "content_cash_outside_expensed_content": content_cash,
        "additional_reinvestment_cash": extra_spending,
    }


def discount(cash: float, rate: float, years: int) -> float:
    return cash / (1 + rate) ** years


def value_path(data: dict, path: dict, rate: float | None = None, exercise_options: bool = True) -> dict:
    """持有期积余与第五年后经营权益单列。同一现金只计一次。"""
    rate = path["discount"] if rate is None else rate
    common = data["forecast_common"]
    hold = common["holding_years"]
    horizon = common["dcf_explicit_years"]
    equity = equity_bridge(data, exercise_options)
    initial_cash = equity["initial_surplus_cash_usdm"]
    fx_per_share = data["exchange"]["hkd_per_usd"] / equity["diluted_shares_m"]
    reserve = initial_cash
    prepaid_payroll = common["prefunded_existing_share_pool_payroll_capacity_usdm"]
    distributions = common["cash_distributions_years_1_to_5"]
    assert len(distributions) == hold
    rows = []
    prior = forecast_revenue_start(data)

    for year in range(1, horizon + 2):
        row = forecast_year(prior, path, common, year)
        funded_from_existing_shares = min(prepaid_payroll, row["cash_equivalent_new_employee_awards"])
        prepaid_payroll -= funded_from_existing_shares
        row["owner_cash"] += funded_from_existing_shares
        row["payroll_funded_from_already_diluted_shares"] = funded_from_existing_shares
        if year <= hold:
            release = distributions[year - 1]
            proceeds = equity["conditional_option_proceeds_at_y5_usdm"] if year == hold else 0
            cash_interest = reserve * common["after_tax_cash_yield"]
            reserve += cash_interest + row["owner_cash"] + proceeds - release
            row["reserve_end"] = reserve
            row["reserve_interest"] = cash_interest
        prior = row["revenue_by_segment"]
        rows.append(row)

    assert isclose(
        reserve,
        initial_cash + sum(row["reserve_interest"] + row["owner_cash"] for row in rows[:hold])
        + equity["conditional_option_proceeds_at_y5_usdm"] - sum(distributions),
        abs_tol=1e-8,
    )
    assert isclose(
        prepaid_payroll + sum(row["payroll_funded_from_already_diluted_shares"] for row in rows),
        common["prefunded_existing_share_pool_payroll_capacity_usdm"],
        abs_tol=1e-8,
    )
    after_hold = path["post_y5_cash_access"]
    mature_growth = path["mature_growth"]
    y5_cash_value = reserve * path["retained_cash_recovery"] if reserve >= 0 else reserve
    y5_transition = sum(
        discount(row["owner_cash"] * after_hold, rate, year - hold)
        for year, row in enumerate(rows[hold:horizon], hold + 1)
    )
    steady_cash = rows[-1]["owner_cash"] * after_hold
    assert rate > mature_growth
    # 负现金持续时以持续投入侵蚀价值，普通股总价值有零的下限。
    y5_perpetuity = discount(steady_cash / (rate - mature_growth), rate, horizon - hold)
    y5_terminal = y5_cash_value + y5_transition + y5_perpetuity
    distribution_pv = sum(discount(cash, rate, year) for year, cash in enumerate(distributions, 1))
    present = distribution_pv + discount(y5_terminal, rate, hold)
    return {
        "rate": rate,
        "current_hkd_per_share": max(0.0, present * fx_per_share),
        "annual_cash_distributions_hkd_per_share": [cash * fx_per_share for cash in distributions],
        "y5_terminal_hkd_per_share": max(0.0, y5_terminal * fx_per_share),
        "y5_terminal_present_share": discount(y5_terminal, rate, hold) / present if present > 0 else 0,
        "terminal_after_y10_present_share": discount(y5_perpetuity, rate, hold) / present if present > 0 else 0,
        "initial_cash_y5_present_share":
            discount(initial_cash * (1 + common["after_tax_cash_yield"]) ** hold
                     * path["retained_cash_recovery"], rate, hold) / present if present > 0 else 0,
        "y5_recoverable_cash_usdm": y5_cash_value,
        "y5_cash_balance_before_recovery_usdm": reserve,
        "y5_y6_to_y10_operating_value_usdm": y5_transition,
        "y5_y11_plus_operating_value_usdm": y5_perpetuity,
        "y1_operations": rows[0],
        "y5_operations": rows[hold - 1],
        "y10_operations": rows[horizon - 1],
        "y11_operations": rows[-1],
        "y1_to_y5_operating_cash": [row["owner_cash"] for row in rows[:hold]],
        "y2_to_y5_additional_investment_cash": sum(
            row["reinvestment_beyond_book_depreciation"] for row in rows[1:hold]
        ),
    }


def alternative(data: dict, base: dict, equity: dict) -> list[float]:
    """第五年正常化利润倍数与已积余权益相加，并按同一中值折现率折回。"""
    common = data["forecast_common"]
    normalized = base["y5_operations"]["owner_profit_ex_interest"]
    path = data["scenarios"]["base"]
    fx_per_share = data["exchange"]["hkd_per_usd"] / equity["diluted_shares_m"]
    return [
        discount(normalized * multiple * path["post_y5_cash_access"]
                 + base["y5_recoverable_cash_usdm"], base["rate"], common["holding_years"])
        * fx_per_share
        for multiple in common["aux_y5_normalized_earnings_multiples"]
    ]


def self_test(data: dict) -> None:
    """同一现金与终值计算函数验证零增长、零股息手算。"""
    from copy import deepcopy

    frozen = deepcopy(data)
    frozen["q3_evidence"].update({"social_revenue_range": [100, 100],
                                  "innovation_revenue_range": [0, 0],
                                  "forecast_q4_revenue": [0, 0]})
    frozen["forecast_common"].update({"new_grant_equivalent_cash_wage_pct": 0.0,
                                      "after_tax_cash_yield": 0.0})
    case = frozen["scenarios"]["base"]
    for key in ("growth_social", "growth_innovation", "sales_pct",
                "rd_admin_and_loss_pct", "cash_tax_pct", "extra_spending_pct"):
        case[key] = [0.0] * len(case[key])
    case["gross_social"] = [0.1] * 6
    for key in ("mature_growth", "da_pct", "lease_pct", "core_capex_pct", "nci_operating_cash_share"):
        case[key] = 0.0
    case["retained_cash_recovery"] = 1.0
    case["post_y5_cash_access"] = 1.0
    equity = equity_bridge(frozen, exercise_options=False)
    result = value_path(frozen, case, 0.1, exercise_options=False)
    # 五年每年留存10。第六年起每年10的永久年金在第五年值100。
    terminal = (equity["initial_surplus_cash_usdm"] + 50 + 100)
    terminal *= frozen["exchange"]["hkd_per_usd"] / equity["diluted_shares_m"]
    assert isclose(result["y5_terminal_hkd_per_share"], terminal)
    assert isclose(result["current_hkd_per_share"], terminal / 1.1 ** 5)


def run(data: dict) -> dict:
    self_test(data)
    paths = data["scenarios"]
    base_path = paths["base"]
    equity = equity_bridge(data)
    base_low, base_high = [
        value_path(data, base_path, rate) for rate in data["forecast_common"]["core_discount_rates"]
    ]
    center = value_path(data, base_path)
    structural = value_path(data, paths["structural_bear"])
    cyclical = value_path(data, paths["cyclical_bear"])
    bull = value_path(data, paths["bull"])
    scenario_values = {
        label: round(path["current_hkd_per_share"], 2)
        for label, path in (("structural_bear", structural), ("cyclical_bear", cyclical),
                            ("base_low", base_low), ("base_high", base_high), ("bull", bull))
    }
    assert 0 <= min(scenario_values.values()) and list(scenario_values.values()) == sorted(scenario_values.values())
    sensitivities = {
        "social_gross_minus_2pt": value_path(
            data, base_path | {"gross_social": [x - 0.02 for x in base_path["gross_social"]]}
        )["current_hkd_per_share"],
        "marketing_plus_2pt": value_path(
            data, base_path | {"sales_pct": [x + 0.02 for x in base_path["sales_pct"]]}
        )["current_hkd_per_share"],
        "cash_tax_plus_7pt": value_path(
            data, base_path | {"cash_tax_pct": [x + 0.07 for x in base_path["cash_tax_pct"]]}
        )["current_hkd_per_share"],
        "content_investment_plus_5pct_of_innovation": value_path(
            data, base_path | {"capitalized_content_pct_of_innovation":
                               base_path["capitalized_content_pct_of_innovation"] + 0.05}
        )["current_hkd_per_share"],
        "retained_cash_recovery_minus_20pt": value_path(
            data, base_path | {"retained_cash_recovery": base_path["retained_cash_recovery"] - 0.20}
        )["current_hkd_per_share"],
        "structural_without_option_exercise": value_path(
            data, paths["structural_bear"], exercise_options=False
        )["current_hkd_per_share"],
        "base_without_option_exercise": value_path(
            data, base_path, exercise_options=False
        )["current_hkd_per_share"],
    }
    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "information_cutoff": data["information_cutoff"],
        "return_model_note": (
            "2024年至2026年上半年均无普通股分红。基准五年现金分配为零，已执行回购买款与股数接入起点，未来净注销取零。"
            "第五年终值包含经折让的积余资金及第六至十年经营过渡后的剩余权益。"
        ),
        "value_range": {"low": scenario_values["base_low"], "high": scenario_values["base_high"],
                        "currency": "HKD"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "HKD",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": base_low["annual_cash_distributions_hkd_per_share"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": {
                "low": round(base_low["y5_terminal_hkd_per_share"], 2),
                "high": round(base_high["y5_terminal_hkd_per_share"], 2),
            }},
        },
        "scenarios": {
            "currency": "HKD", **scenario_values,
            "horizon_note": "五年无现金分派，普通股积余与第六至十年经营过渡分别估值。结构风险包括社交用户流失、持续获客费用与上划摩擦。基准两端仅改变普通股折现率。"
        },
        "balance_bridge": equity,
        "historical": {key: reconcile(data[key]) for key in ("h1_2026", "h1_2025_translated")},
        "starting_revenue": forecast_revenue_start(data),
        "base": center,
        "core_lower_end": base_low,
        "core_upper_end": base_high,
        "other_paths": {"structural_bear": structural, "cyclical_bear": cyclical, "bull": bull},
        "sensitivity_hkd": sensitivities,
        "aux_earnings_matrix_hkd": alternative(data, center, equity),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / f"{STEM}-input.json")
    parser.add_argument("--output", type=Path, default=HERE / f"{STEM}-output.json")
    arguments = parser.parse_args()
    result = run(json.loads(arguments.input.read_text(encoding="utf-8")))
    arguments.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
