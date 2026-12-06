"""复算道通科技普通股价值。金额为人民币百万元，股份为百万股。

运行 python 2026-Q3.py [--input 文件] [--output 文件]。
"""
import argparse
import json
from math import fsum, isclose
from pathlib import Path


def present_value(distributions, terminal, rate):
    """每年末分配，第五年分配完成后另行计终值。"""
    years = len(distributions)
    distribution_value = fsum(
        cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1)
    )
    return distribution_value + terminal / (1 + rate) ** years


def basis(facts, budget):
    treasury = facts["treasury_q3"] + facts["post_q3_purchases"] - facts["post_q3_release"]
    circulating = facts["issued_q3"] - treasury
    liquid = (facts["cash_equivalents_q3"] + facts["trading_assets_q3"]
              - facts["post_q3_purchase_cash"] + facts["post_q3_vesting_cash"])
    return {
        "estimated_treasury_at_cutoff_m_shares": treasury,
        "estimated_outstanding_at_cutoff_m_shares": circulating,
        "diluted_m_shares": circulating + facts["outstanding_awards"],
        "q3_cash_excluded_from_equivalents_m_cny": facts["cash_book_q3"] - facts["cash_equivalents_q3"],
        "modeled_liquid_assets_m_cny": liquid,
        "operating_access_reserve_m_cny": budget["cash_reserve"],
        "old_withholding_tax_set_aside_m_cny": facts["old_withholding_tax"],
        "opening_parent_available_cash_m_cny": budget["parent_cash_estimate"] - budget["parent_reserve"],
        "opening_parent_legal_reserves_m_cny": budget["parent_retained_profit"],
        "opening_retained_cash_m_cny": liquid - budget["cash_reserve"],
        "opening_working_capital_m_cny": (
            fsum(facts["working_capital_assets_q3"]) - fsum(facts["working_capital_funding_q3"])
        ),
        "all_conversion_delta_m_shares": facts["bond_face"] / facts["bond_conversion_price"],
        "bond_redemption_m_cny": facts["bond_face"] * facts["bond_redemption_fraction"],
    }


def operating_year(revenues, margins, expense_rate, risk_rate, tax_rate, charge_margin,
                   minority_rate, prior_nwc, capex_rate, da_rate, working_capital_rate):
    assert len(revenues) == len(margins) == 4
    total = fsum(revenues)
    gross_profit = fsum(sales * margin for sales, margin in zip(revenues, margins))
    after_tax_operating = (gross_profit - total * (expense_rate + risk_rate)) * (1 - tax_rate)
    minority = revenues[2] * max(charge_margin, 0) * minority_rate
    owner_income = after_tax_operating - minority
    nwc = total * working_capital_rate
    capex = total * capex_rate
    da = total * da_rate
    reinvestment = capex - da + nwc - prior_nwc
    return {
        "revenue": total, "gross_margin": gross_profit / total, "owner_operating_income": owner_income,
        "minority_profit": minority, "working_capital": nwc, "net_capex": capex - da,
        "reinvestment": reinvestment, "common_cash_before_financing": owner_income - reinvestment,
    }


def finance_year(group_cash, parent_cash, financing_debt, rate, cap):
    """集团与母公司都须保住运营储备，借款及归还在母公司发生。"""
    interest = financing_debt * rate
    group_cash -= interest
    parent_cash -= interest
    debt_change = -min(financing_debt, group_cash, parent_cash)
    closing_debt = financing_debt + debt_change
    closing_group = group_cash + debt_change
    closing_parent = parent_cash + debt_change
    assert isclose(group_cash - financing_debt, closing_group - closing_debt, abs_tol=1e-8)
    assert isclose(parent_cash - financing_debt, closing_parent - closing_debt, abs_tol=1e-8)
    assert min(closing_group, closing_parent) >= -1e-8 and 0 <= closing_debt <= cap, (closing_debt, cap)
    return closing_group, closing_parent, closing_debt, interest


def terminal_cash_value(last, discount, first_growth, steady_growth, capital_intensity, steady_net_capex_rate):
    """第6—10年逐步降速。维持固定的普通股经营净利率，增长配同口径营运资本与净资本开支。"""
    owner_margin = last["owner_operating_income"] / last["revenue"]
    revenue = last["revenue"]
    cash_flows = []
    for year in range(1, 7):
        growth = steady_growth + (first_growth - steady_growth) * max(0, (5 - year) / 4)
        next_revenue = revenue * (1 + growth)
        net_investment = (next_revenue - revenue) * capital_intensity + next_revenue * steady_net_capex_rate
        cash_flows.append(next_revenue * owner_margin - net_investment)
        revenue = next_revenue
    assert discount > steady_growth
    return present_value(cash_flows[:5], cash_flows[5] / (discount - steady_growth), discount)


def scenario(data, assumptions, opening, conversion=False):
    facts, budget = data["facts"], data["budget"]
    bond_payment = [facts["bond_face"] * facts["bond_year_5_coupon"], opening["bond_redemption_m_cny"]]
    if conversion:
        bond_payment[1] = 0  # 2028年到期前全转，2027年息照付
    share_count = opening["diluted_m_shares"] + conversion * opening["all_conversion_delta_m_shares"]
    retained = opening["opening_retained_cash_m_cny"]
    parent_cash = opening["opening_parent_available_cash_m_cny"]
    parent_profit_reserve = opening["opening_parent_legal_reserves_m_cny"]
    prior_nwc = opening["opening_working_capital_m_cny"]
    debt = 0
    forecast = []
    revenues = budget["segment_revenue_2026"]
    per_share = assumptions.get("distributions", budget["base_distributions"])
    for index, growth in enumerate(assumptions["growth"]):
        assert len(growth) == 4
        revenues = [sales * (1 + segment_growth) for sales, segment_growth in zip(revenues, growth)]
        annual = operating_year(
            revenues, assumptions["gross_margins"][index], assumptions["expense_rates"][index],
            assumptions["risk_rates"][index], assumptions["tax_rate"], assumptions["charging_net_margins"][index],
            budget["external_charging_equity"], prior_nwc, assumptions["capex_rates"][index],
            budget["da_rate"], assumptions["nwc_rates"][index],
        )
        # 全转压力测试的增量股自第2年分配起参与，年1公司支付总额仍保持原金额。
        actual_shares = opening["diluted_m_shares"] if conversion and index == 0 else share_count
        dividend = per_share[index] * actual_shares
        bond = bond_payment[index] if index < len(bond_payment) else 0
        op_cash = annual["common_cash_before_financing"]
        parent_cash_flow = op_cash * assumptions["parent_cash_capture"]
        parent_income = annual["owner_operating_income"] * assumptions["parent_income_capture"]
        interest_cost = bond if index == 0 else (budget["parent_bond_accounting_y2"] if index == 1 and not conversion else 0)
        parent_earnings = parent_income - interest_cost - debt * assumptions["bridge_rate"]
        parent_profit_reserve += parent_earnings - max(parent_earnings, 0) * budget["statutory_reserve_rate"] - dividend
        assert parent_profit_reserve >= 0
        retained, parent_cash, debt, interest = finance_year(
            retained + op_cash - bond - dividend, parent_cash + parent_cash_flow - bond - dividend,
            debt, assumptions["bridge_rate"], assumptions["bridge_limit"],
        )
        annual.update(segment_revenue=revenues, distribution=dividend, bond_payment=bond,
                      financing_interest=interest, year_end_retained_cash=retained,
                      year_end_parent_retained_cash=parent_cash, year_end_parent_legal_reserves=parent_profit_reserve,
                      year_end_bridge_debt=debt)
        forecast.append(annual)
        prior_nwc = annual["working_capital"]

    last = forecast[-1]
    access_discount = max(retained - parent_cash, 0) * budget["terminal_nonparent_cash_haircut"]
    retained_net = retained - debt - access_discount
    terminal = (last["owner_operating_income"] * assumptions["terminal_pe"] + retained_net) / share_count
    terminal_alt = (terminal_cash_value(
        last, assumptions["discount"], assumptions["transition_growth_start"], assumptions["steady_growth"],
        assumptions["nwc_rates"][-1], assumptions["steady_net_capex_rate"],
    ) + retained_net) / share_count
    rate = assumptions["discount"]
    first = forecast[0]
    delta_capital = fsum(year["reinvestment"] for year in forecast[1:])
    return {
        "discount_rate": rate, "diluted_m_shares": share_count, "distribution_per_share": per_share,
        "value": present_value(per_share, terminal, rate),
        "crosscheck_value": present_value(per_share, terminal_alt, rate),
        "terminal_access_discount_m_cny": access_discount, "terminal_available_net_cash_m_cny": retained_net,
        "terminal_per_share": terminal, "crosscheck_terminal_per_share": terminal_alt,
        "terminal_pv_weight": terminal / (1 + rate) ** 5 / present_value(per_share, terminal, rate),
        "year_1_to_5_income_increase_m_cny": last["owner_operating_income"] - first["owner_operating_income"],
        "year_1_to_5_reinvestment_m_cny": delta_capital,
        "forecast": forecast,
    }


def round_for_display(value):
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, list):
        return [round_for_display(item) for item in value]
    if isinstance(value, dict):
        return {key: round_for_display(item) for key, item in value.items()}
    return value


def run(data):
    # 手算特例：每期0.10、末期1.00、五期贴现率10%，应等于1.00。
    assert isclose(present_value([0.10] * 5, 1.00, 0.10), 1.00)
    # 手算特例：储备上余20，新增30、需付60，形成10桥贷。
    assert finance_year(20 + 30 - 50 - 10, 0, 0, 0.06, 10) == (0, 10, 10, 0)
    opening = basis(data["facts"], data["budget"])
    paths = {key: scenario(data, row, opening) for key, row in data["scenarios"].items()}
    anchors = {key: round(row["value"], 2) for key, row in paths.items()}
    anchor_order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    ordered = [anchors[key] for key in anchor_order]
    assert 0 <= ordered[0] and ordered == sorted(ordered)
    low, high = paths["base_low"], paths["base_high"]
    distributions = data["budget"]["base_distributions"]
    for key, path in (("base_low", low), ("base_high", high)):
        assert path["distribution_per_share"] == distributions
        terminal = round(path["terminal_per_share"], 6)
        assert round(present_value(distributions, terminal, path["discount_rate"]), 2) == anchors[key]
    bridge_keys = ["base_low", "base_high"]
    funding_checks = {}
    for key in bridge_keys:
        first, second = paths[key]["forecast"][:2]
        parent_cash = first["year_end_parent_retained_cash"]
        early_fraction = data["budget"]["y2_cash_available_at_bond_maturity"]
        operating_cash = second["common_cash_before_financing"] * data["scenarios"][key]["parent_cash_capture"]
        peak_at_bond_maturity = max(0, second["bond_payment"] + second["distribution"] / 2
                                   - parent_cash - operating_cash * early_fraction)
        funding_checks[key] = {
            "y2_july_bridge_if_half_fcf_and_half_distribution_m_cny": peak_at_bond_maturity,
            "y2_year_end_bridge_if_y1_and_y2_dividends_suspended_m_cny": max(
                0, second["year_end_bridge_debt"] - first["distribution"] - second["distribution"]
            ),
        }
    conversion = {key: round(scenario(data, data["scenarios"][key], opening, True)["value"], 2) for key in bridge_keys}
    sensitivity = {}
    for name, change in {
        "诊断软件第1至5年各少增3个百分点": ("growth", -0.03),
        "充电设备第1至5年毛利率各少5个百分点": ("gross_margins", -0.05),
        "全部年份常态汇兑与跨境成本率加1个百分点": ("risk_rates", 0.01),
    }.items():
        low_path = data["scenarios"]["base_low"].copy()
        if change[0] == "risk_rates":
            low_path[change[0]] = [rate + change[1] for rate in low_path[change[0]]]
        else:
            rows = [row.copy() for row in low_path[change[0]]]
            for row in rows:
                row[1 if change[0] == "growth" else 2] += change[1]
            low_path[change[0]] = rows
        sensitivity[name] = round(scenario(data, low_path, opening)["value"], 2)

    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["as_of"], "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": round(low["terminal_per_share"], 6), "high": round(high["terminal_per_share"], 6)},
            },
        },
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"], "equity_bridge": opening,
        "scenario_details": paths, "parent_funding_sensitivity": funding_checks,
        "all_conversion_sensitivity_cny_per_share": conversion,
        "base_low_sensitivity_cny_per_share": sensitivity,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("2026-Q3-output.json"))
    args = parser.parse_args()
    result = round_for_display(run(json.loads(args.input.read_text(encoding="utf-8"))))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
