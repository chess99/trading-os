"""保隆科技 2026-Q3 普通股模型。金额为人民币十亿元，股数为十亿股。"""
import argparse
import json
from math import isclose
from pathlib import Path


def present_value(cash_flows, terminal_value, rate):
    discount = 1 + rate
    return sum(amount / discount**year for year, amount in enumerate(cash_flows, 1)) + (
        terminal_value / discount**len(cash_flows)
    )


def initial_bridge(facts):
    issued = facts["registered_shares"]
    nonbond_debt = sum(facts["q3_nonbond_debt"].values())
    usable_cash = facts["q3_cash_equivalents"] - facts["operating_cash_floor"] - (
        facts["h1_cash_outside_china"] * facts["foreign_cash_reserve_fraction"]
    )
    liquid_investments = min(
        facts["q3_trading_financial_assets"],
        facts["h1_wealth_management"] * facts["wealth_management_recovery"]
        + facts["h1_listed_stocks"] * facts["listed_stock_recovery"],
    )
    # 募投专户现金只用于已建模工程支出。临补对应的资金归还另做流动性核验。
    funded_cash = usable_cash + liquid_investments
    return {
        "ordinary_shares_bn": issued,
        "ordinary_registered_shares": round(issued * 1e9),
        "gross_nonbond_debt_bn": nonbond_debt,
        "convertible_face_bn": facts["q3_convertible_face"],
        "usable_cash_equivalents_bn": usable_cash,
        "recognized_trading_assets_bn": liquid_investments,
        "economic_net_debt_bn": nonbond_debt + facts["q3_convertible_face"] - funded_cash,
        "net_nonbond_debt_bn": nonbond_debt - funded_cash,
        "potential_convertible_shares_bn": facts["q3_convertible_face"] / facts["conversion_price"],
        "opening_nwc_bn": sum(facts["q3_commercial_nwc"].values()),
        "opening_fixed_capital_bn": sum(facts["q3_operating_fixed_capital"].values()),
    }


def simulate(case, facts, bridge, distributions, convert_at_maturity=False):
    sales = case["opening_sales"].copy()
    nwc = bridge["opening_nwc_bn"]
    fixed_capital = bridge["opening_fixed_capital_bn"]
    debt = bridge["net_nonbond_debt_bn"]
    convertible = facts["q3_convertible_face"]
    opening_convertible = convertible
    cash_for_parent = facts["q3_parent_cash"] - facts["parent_cash_floor"]
    legal_profit = facts["q3_parent_retained_profits"]
    shares = bridge["ordinary_shares_bn"]
    rows = []

    for i, dividend in enumerate(distributions):
        for line, current_sales in sales.items():
            volume = case["volumes"][line][i]
            net_price_and_mix = case["net_price_and_mix"][line]
            sales[line] = current_sales * (1 + volume) * (1 + net_price_and_mix)

        revenue = sum(sales.values())
        gross = sum(sales[line] * case["gross_margins"][line][i] for line in sales)
        ebit = gross - revenue * case["opex_ratio"][i] - case["incremental_warranty_cost"][i]
        nopat = ebit * (1 - case["tax"])
        new_nwc = case["nwc_ratio"][i] * revenue
        da = revenue * case["depreciation_ratio"]
        growth_capex = sum(case["growth_capex"][place][i] for place in case["growth_capex"])
        capitalized_capex = da * case["maintenance_share"] + growth_capex
        previous_project_payables = facts["h1_old_equipment_payables"] if i == 0 else 0
        capex = capitalized_capex + previous_project_payables
        fcff = nopat + da - capex - (new_nwc - nwc)
        new_cash_floor = max(0, revenue - case["opening_revenue_for_cash_floor"]) * 0.015
        previous_floor = rows[-1]["extra_operating_cash_bn"] if rows else 0

        bank_interest = max(0, bridge["gross_nonbond_debt_bn"] + debt - bridge["net_nonbond_debt_bn"]) * case["bank_rate"]
        bond_interest = convertible * facts["future_coupons"][i]
        redemption_premium = 0
        cash_redemption = 0
        if i + 1 == facts["maturity_year"]:
            if convert_at_maturity:
                shares += bridge["potential_convertible_shares_bn"]
            else:
                cash_redemption = convertible * facts["maturity_cash_factor"]
                redemption_premium = cash_redemption - convertible
            convertible = 0

        minority_profit = case["minority_profit"][i]
        minority_cash = minority_profit * case["minority_cash_payout"]
        ordinary_cash = shares * dividend
        tax_shield = min(max(ebit, 0), bank_interest) * case["tax"]
        after_tax_bank_interest = bank_interest - tax_shield
        ordinary_income = nopat - after_tax_bank_interest - bond_interest - minority_profit

        cash_for_parent += case["parent_dividend_receipts"][i] - case["parent_own_cash_cost"][i]
        legal_profit += case["parent_net_statutory_profit"][i]
        assert ordinary_cash <= min(cash_for_parent, legal_profit) + 1e-10
        cash_for_parent -= ordinary_cash
        legal_profit -= ordinary_cash
        new_parent_refinancing = max(0, cash_redemption - cash_for_parent)
        assert new_parent_refinancing <= facts["parent_redemption_refinancing_budget"]
        cash_for_parent -= min(cash_for_parent, cash_redemption)

        old_total_debt = debt + (rows[-1]["convertible_bn"] if rows else opening_convertible)
        debt += (
            after_tax_bank_interest + bond_interest + cash_redemption + minority_cash
            + ordinary_cash + (new_cash_floor - previous_floor) - fcff
        )
        conversion_release = opening_convertible if i + 1 == facts["maturity_year"] and convert_at_maturity else 0
        new_total_debt = debt + convertible
        assert isclose(
            new_total_debt - old_total_debt,
            after_tax_bank_interest + bond_interest + redemption_premium + minority_cash
            + ordinary_cash + (new_cash_floor - previous_floor) - fcff - conversion_release,
            abs_tol=1e-9,
        )
        fixed_capital += capitalized_capex - da
        nwc = new_nwc
        rows.append({
            "sales_bn": sales.copy(), "revenue_bn": revenue, "gross_margin": gross / revenue,
            "ebit_bn": ebit, "nopat_bn": nopat, "net_income_ordinary_bn": ordinary_income,
            "da_bn": da, "cash_capex_bn": capex, "nwc_bn": nwc, "invested_capital_bn": fixed_capital + nwc,
            "unlevered_cash_bn": fcff, "cash_interest_bn": bank_interest + bond_interest,
            "bank_only_net_debt_bn": debt, "convertible_bn": convertible,
            "net_debt_bn": new_total_debt, "extra_operating_cash_bn": new_cash_floor,
            "minority_profit_bn": minority_profit, "minority_distribution_bn": minority_cash,
            "parent_remaining_cash_bn": cash_for_parent, "parent_undistributed_profit_bn": legal_profit,
            "bond_redemption_bn": cash_redemption, "parent_new_redemption_financing_bn": new_parent_refinancing,
            "ordinary_distribution_per_share": dividend,
        })
    return rows, shares


def cash_flow_terminal(case, final, minority_value, shares):
    # 年6–10的无杠杆现金。稳态新增资本按税后经营利润增量除以增量资本回报率计算。
    wacc, growth, reinvestment_return = (case[key] for key in ("wacc", "steady_growth", "steady_roic"))
    previous_nopat = final["nopat_bn"]
    revenue = final["revenue_bn"]
    cash_flows = []
    starting_margin = final["ebit_bn"] / revenue
    for year in range(1, 6):
        fade = year / 5
        revenue *= 1 + (1 - fade) * case["year_6_near_growth"] + fade * growth
        margin = (1 - fade) * starting_margin + fade * case["steady_ebit_margin"]
        nopat = revenue * margin * (1 - case["tax"])
        reinvestment = max(0.0, nopat - previous_nopat) / reinvestment_return
        cash_flows.append(nopat - reinvestment)
        previous_nopat = nopat
    assert 0 <= growth < min(wacc, reinvestment_return)
    perpetual_cash = previous_nopat * (1 + growth) * (1 - growth / reinvestment_return)
    enterprise = present_value(cash_flows, perpetual_cash / (wacc - growth), wacc)
    equity_per_share = max(0, enterprise - final["net_debt_bn"] - minority_value) / shares
    return equity_per_share, enterprise


def value_case(case, facts, bridge, distributions, convert_at_maturity=False):
    rows, shares = simulate(case, facts, bridge, distributions, convert_at_maturity)
    final = rows[4]
    minority_value = (final["minority_profit_bn"] * case["minority_earnings_multiple"]
                      + facts["historic_huf_minority_claim_reserve"])
    matrix_enterprise = final["ebit_bn"] * case["terminal_ebit_multiple"]
    matrix_terminal = max(0, matrix_enterprise - final["net_debt_bn"] - minority_value) / shares
    terminal, enterprise = cash_flow_terminal(case, final, minority_value, shares)
    terminal_published = round(terminal, 4)
    price = present_value(distributions, terminal_published, case["equity_discount"])
    first = rows[0]
    incremental_capital = final["invested_capital_bn"] - first["invested_capital_bn"]
    inc_return = (final["nopat_bn"] - first["nopat_bn"]) / incremental_capital if incremental_capital > 0 else None
    credit_use = max(row["net_debt_bn"] for row in rows) + (
        bridge["usable_cash_equivalents_bn"] + bridge["recognized_trading_assets_bn"]
    )
    temporary_repayment = facts["december_project_budget"]["temporary_working_capital"]
    earmarked_deposit = facts["december_project_budget"]["designated_bank_balance"]
    nonrenewal = facts["q3_near_term_financial_maturities"] * facts["near_term_nonrenewal_stress"]
    near_term_gap = max(0, nonrenewal + first["net_debt_bn"] - bridge["economic_net_debt_bn"]
                        + temporary_repayment - (bridge["usable_cash_equivalents_bn"]
                        + bridge["recognized_trading_assets_bn"] - earmarked_deposit))
    return {
        "current_value": round(price, 2),
        "terminal_share_value": terminal_published,
        "equity_discount_rate": case["equity_discount"],
        "terminal_pv_share": (terminal_published / (1 + case["equity_discount"])**5) / price if price else None,
        "cross_check": round(present_value(distributions, matrix_terminal, case["equity_discount"]), 2),
        "end_share_count_bn": shares,
        "terminal_enterprise_value_bn": enterprise,
        "terminal_minority_value_bn": minority_value,
        "incremental_roic_y1_to_y5": inc_return,
        "net_debt_peak_bn": max(row["net_debt_bn"] for row in rows),
        "indicative_financing_peak_gross_bn": credit_use,
        "first_year_funding_gap_stress_bn": near_term_gap,
        "return_on_operating_capital_y5": final["nopat_bn"] / (
            (rows[3]["invested_capital_bn"] + final["invested_capital_bn"]) / 2
        ),
        "distributions": distributions,
        "key_years": rows,
    }


def clean_numbers(value):
    if isinstance(value, float):
        return round(value, 8)
    if isinstance(value, list):
        return [clean_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: clean_numbers(item) for key, item in value.items()}
    return value


def run(inputs):
    # 手算例：本金折现率10%，第一年分0.1，第二年分0.2、终值1.0，现值(0.11+1.2)/1.21。
    assert isclose(present_value([0.1, 0.2], 1.0, 0.1), 1.31 / 1.21)
    facts = inputs["facts"]
    bridge = initial_bridge(facts)
    cases = inputs["cases"]
    adopted_distributions = inputs["base_distributions"]
    base_low = value_case(cases["base_low"], facts, bridge, adopted_distributions)
    base_high = value_case(cases["base_high"], facts, bridge, adopted_distributions)
    results = {
        "structural_bear": value_case(cases["structural_bear"], facts, bridge, [0.0] * 5),
        "cyclical_bear": value_case(cases["cyclical_bear"], facts, bridge, inputs["cyclical_distributions"]),
        "base_low": base_low,
        "base_high": base_high,
        "bull": value_case(cases["bull"], facts, bridge, inputs["bull_distributions"]),
    }
    anchors = {key: result["current_value"] for key, result in results.items()}
    assert list(anchors.values()) == sorted(anchors.values())
    assert base_low["distributions"] == base_high["distributions"]
    assert all(result["end_share_count_bn"] == bridge["ordinary_shares_bn"] for result in results.values())
    for result in (base_low, base_high):
        assert result["current_value"] == round(present_value(
            adopted_distributions, result["terminal_share_value"], result["equity_discount_rate"]
        ), 2)
    # 转股替代路径在2030年消去索偿，同时调增第4及第5年股数。
    conversion = value_case(cases["bull"], facts, bridge, inputs["bull_distributions"], True)
    downside = cases["base_high"].copy()
    downside["gross_margins"] = cases["base_high"]["gross_margins"].copy()
    downside["gross_margins"]["suspension"] = [x - 0.02 for x in downside["gross_margins"]["suspension"]]
    suspension_sensitivity = value_case(downside, facts, bridge, adopted_distributions)
    stock_shock_facts = dict(facts, listed_stock_recovery=0.0)
    stock_sensitivity = value_case(cases["base_high"], stock_shock_facts, initial_bridge(stock_shock_facts), adopted_distributions)
    return clean_numbers({
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": {"currency": "CNY", "low": anchors["base_low"], "high": anchors["base_high"]},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": adopted_distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": {
                "low": base_low["terminal_share_value"], "high": base_high["terminal_share_value"],
            }},
        },
        "return_model_note": inputs["return_model_note"],
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": inputs["horizon_note"]},
        "initial_bridge": bridge,
        "case_details": results,
        "sensitivity": {
            "bull_full_conversion_y4_value": conversion["current_value"],
            "bull_full_conversion_shares_bn": conversion["end_share_count_bn"],
            "bull_full_conversion_y5_terminal_share_value": conversion["terminal_share_value"],
            "base_high_suspension_gross_margin_minus_2pp": suspension_sensitivity["current_value"],
            "base_high_recognized_stocks_writeoff": stock_sensitivity["current_value"],
        },
        "manual_check_pv": present_value([0.1, 0.2], 1.0, 0.1),
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("2026-Q3-output.json"))
    cli = parser.parse_args()
    result = run(json.loads(cli.input.read_text()))
    cli.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
