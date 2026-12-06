"""东方财富普通股现金模型。全部金额为十亿元人民币，成交额为万亿元，股数为十亿股。"""
import argparse
import json
import math
from pathlib import Path


INPUT_FILE = Path(__file__).with_name("2026-Q3-input.json")


def legal_reserve(profit, retained, rate, room=math.inf):
    """先弥补亏损，再按仍可提取的额度提取。"""
    return min(max(0, room), max(0, profit + min(0, retained)) * rate)


def taxable_profit(pretax, carryover, rate):
    tax = max(0, pretax - carryover) * rate
    carryover = max(0, carryover - max(0, pretax)) + max(0, -pretax)
    return pretax - tax, carryover


def payable(desired, cash, legal_profit):
    return max(0, min(desired, cash, legal_profit))


def release_capital(recovered_assets, debt, costs, tax):
    """先足额覆盖具有优先权的付款，才计算普通股净回收。"""
    if recovered_assets < debt + costs + tax:
        return None
    return recovered_assets - debt - costs - tax


def discounted_cash(cash, discount, tail_growth):
    """年末现金，最后一期后的现金增速独立于前五年。"""
    assert len(cash) >= 5 and discount > tail_growth
    tail_value = cash[-1] * (1 + tail_growth) / (discount - tail_growth)
    explicit_pv = sum(value / (1 + discount) ** i for i, value in enumerate(cash, 1))
    current = explicit_pv + tail_value / (1 + discount) ** len(cash)
    after_year5 = sum(value / (1 + discount) ** i for i, value in enumerate(cash[5:], 1))
    year5 = after_year5 + tail_value / (1 + discount) ** (len(cash) - 5)
    first_five = sum(value / (1 + discount) ** i for i, value in enumerate(cash[:5], 1))
    assert math.isclose(first_five + year5 / (1 + discount) ** 5, current, abs_tol=1e-10)
    return {
        "current_value": current,
        "year_5_value": year5,
        "year_5_tail_pv_share": year5 / (1 + discount) ** 5 / current,
    }


def cash_path(inputs, scenario, years):
    facts = inputs["financial_facts"]
    opening = inputs["opening_estimates"]
    assumptions = inputs["common_assumptions"]
    config = inputs["base"] | scenario
    business = config["business"]
    shares = facts["issued_shares"] + facts["undelivered_incentive_shares"]
    equity_sec = opening["securities_equity"]
    equity_other = facts["group_common_equity"] - equity_sec
    equity_sub = facts["fund_distributor_equity"]
    capital_sec = opening["securities_required_capital"]
    capital_other = opening["other_required_capital"]
    capital_sub = equity_sub - opening["nonsecurities_historical_earnings"]
    legal_sec = opening["securities_retained"]
    legal_parent = facts["parent_h1_retained"]
    reserve_sec = facts["securities_h1_statutory_reserve"]
    fund_risk_reserve = facts["securities_h1_risk_reserves"]
    reserve_parent = facts["parent_h1_statutory_reserve"]
    cash_parent = opening["parent_cash"]
    parent_loan = opening["parent_loan"]
    parent_portfolio = opening["parent_financial_principal"]
    sub_historical_earnings = opening["nonsecurities_historical_earnings"]
    loss_sec = loss_parent = loss_sub = 0
    activity = 1
    rows = []

    for year in range(1, years + 1):
        growth = config["growth"] if year <= 5 else config["mature_growth"]
        if year > 1:
            activity *= 1 + growth
        cyclical = config["cyclical_factors"].get(str(year), {})
        securities_activity = cyclical.get("risk_assets", 1)
        sec_capital_multiplier = config["securities_capital_multiplier"] * cyclical.get("capital_multiplier", 1)
        required_sec = opening["securities_required_capital"] * (1 + config["growth"]) * activity
        required_sec *= sec_capital_multiplier * (0.5 + 0.5 * securities_activity)
        required_other = capital_other * (1 + growth)
        required_sub = capital_sub * (1 + growth)
        delta_other = required_other - capital_other
        delta_sub = required_sub - capital_sub

        commission = business["brokerage_trillion"] * business["net_commission_bps"] / 10
        commission *= cyclical.get("brokerage", 1)
        other_fees = business["other_fee"] * cyclical.get("other_revenue", 1)
        interest = business["net_interest"] * cyclical.get("net_interest", 1)
        proprietary = business["investment_income"] * cyclical.get("investment_income", 1)
        gross_assets = opening["securities_risk_assets"] * (1 + config["growth"]) * activity
        gross_assets *= securities_activity * config["securities_asset_multiplier"]
        funded = gross_assets - required_sec
        assert funded >= parent_loan
        spread = config["funding_spread"] + cyclical.get("funding_spread", 0)
        financing_delta = funded * (assumptions["funding_cost"] + spread)
        financing_delta -= gross_assets * (1 - opening["securities_required_capital"] /
                                            opening["securities_risk_assets"]) * assumptions["funding_cost"]
        pretax_sec = (commission + other_fees + interest + proprietary - business["securities_cost"]) * activity
        cash_yield = assumptions["surplus_yield"]
        pretax_sec += max(0, equity_sec - capital_sec) * cash_yield - financing_delta
        sec_rate = assumptions["securities_tax_first_years"] if year < assumptions["tax_reset_year"] else assumptions["securities_tax_mature"]
        net_sec, loss_sec = taxable_profit(pretax_sec, loss_sec, sec_rate)
        stat_sec_add = legal_reserve(net_sec, legal_sec, 0.10, facts["securities_registered_capital"] / 2 - reserve_sec)
        risk_add = legal_reserve(net_sec, legal_sec, assumptions["securities_risk_reserve_rate"])
        reserve_sec += stat_sec_add
        fund_risk_reserve += risk_add
        legal_sec += net_sec - stat_sec_add - risk_add

        phase = min(1, max(0, (year - config["release_start"] + 1) / assumptions["release_transition_years"]))
        regular_sec = max(0, net_sec) * config["initial_securities_upstream_ratio"]
        maturity_sec = max(0, net_sec - (required_sec - capital_sec)) + config["surplus_release_ratio"] * max(0, equity_sec - capital_sec)
        sec_up_target = (1 - phase) * regular_sec + phase * maturity_sec
        if year <= config["securities_upstream_delay"]:
            sec_up_target = 0
        regulatory_capital_deduction = opening["securities_core_deduction"] * gross_assets / opening["securities_risk_assets"]
        risk_capital = opening["securities_risk_requirement"] * gross_assets / opening["securities_risk_assets"]
        min_reg_equity = regulatory_capital_deduction + max(assumptions["risk_coverage_buffer"] * risk_capital,
                                                           assumptions["capital_leverage_buffer"] * gross_assets)
        securities_floor = max(required_sec, min_reg_equity)
        upstream_sec = payable(sec_up_target, equity_sec + net_sec - securities_floor, legal_sec)
        legal_sec -= upstream_sec
        equity_sec += net_sec - upstream_sec
        core_capital = equity_sec - regulatory_capital_deduction

        # 非证子公司现金按经济上划容量估计。母公司自身业务以税后实现的净额入账。
        fund_revenue = business["fund_distribution_revenue"] * cyclical.get("fund_revenue", 1)
        ex_sec_pretax = (fund_revenue + business["data_other_revenue"] - business["other_cost"]) * activity
        return_on_excess_sub = max(0, equity_sub - capital_sub) * cash_yield
        pretax_sub = business["other_subs_pretax"] * cyclical.get("fund_revenue", 1) * activity + return_on_excess_sub
        net_sub, loss_sub = taxable_profit(pretax_sub, loss_sub, assumptions["other_tax"])
        parent_own_pretax = ex_sec_pretax - (pretax_sub - return_on_excess_sub)
        parent_own_pretax += max(0, equity_other - capital_other - config["parent_cash_buffer"]) * cash_yield - return_on_excess_sub
        one_time_loss = config["parent_loss_first_year"] if year == 1 else 0
        # 担保可能产生付款和资产减值。本情景损失按未给出可抵税凭证处理。
        net_parent, loss_parent = taxable_profit(parent_own_pretax, loss_parent, assumptions["other_tax"])
        net_parent -= one_time_loss
        net_group = net_sec + net_sub + net_parent

        old_earnings = sub_historical_earnings if year >= config["principal_release_year"] else 0
        sub_ongoing_target = max(0, net_sub - delta_sub) * config["nonsecurities_current_upstream"]
        sub_up_target = sub_ongoing_target + old_earnings * config["nonsecurities_historical_release"]
        upstream_sub = payable(sub_up_target, equity_sub + net_sub - required_sub, math.inf)
        released_sub = min(old_earnings, max(0, upstream_sub - sub_ongoing_target))
        sub_historical_earnings -= released_sub
        equity_sub += net_sub - upstream_sub

        new_parent_profit = net_parent + upstream_sec + upstream_sub
        parent_stat_add = legal_reserve(new_parent_profit, legal_parent, 0.10,
                                       facts["parent_registered_capital"] / 2 - reserve_parent)
        legal_parent += new_parent_profit - parent_stat_add
        reserve_parent += parent_stat_add
        exercise_cash = facts["undelivered_incentive_shares"] * facts["undelivered_incentive_price"] if year == 1 else 0
        parent_collections = 0
        if year >= config["principal_release_year"]:
            loan_repaid = parent_loan * config["principal_recovery"]
            investment_redeemed = parent_portfolio * config["principal_recovery"]
            parent_loan -= loan_repaid
            parent_portfolio -= investment_redeemed
            parent_collections = loan_repaid + investment_redeemed
        cash_parent += new_parent_profit - (delta_other - delta_sub) + exercise_cash + parent_collections

        regular_ratio = config["ordinary_payout_ratios"][min(year, 5) - 1]
        regular_distribution = max(0, net_group * regular_ratio)
        operating_distribution = max(0, net_sub + net_parent + upstream_sec - delta_other)
        surplus = max(0, equity_other - capital_other - config["parent_cash_buffer"] -
                      parent_collections - released_sub)
        mature_distribution = operating_distribution + config["surplus_release_ratio"] * surplus
        historic_release = parent_collections + released_sub
        desired_external = (1 - phase) * regular_distribution + phase * mature_distribution + historic_release
        dividend = payable(desired_external, cash_parent - config["parent_cash_buffer"], legal_parent)
        cash_parent -= dividend
        legal_parent -= dividend
        old_group = equity_other + equity_sec - net_sec + upstream_sec
        equity_other += net_sub + net_parent + upstream_sec + exercise_cash - dividend
        assert math.isclose(equity_sec + equity_other, old_group + net_group + exercise_cash - dividend, rel_tol=1e-12)
        assert dividend >= 0 and parent_loan >= 0

        uncovered = max(securities_floor - equity_sec, config["parent_cash_buffer"] - cash_parent, required_sub - equity_sub)
        if uncovered > 1e-8:
            raise ValueError(f"第{year}年未覆盖必要资本或母公司现金缓冲 {uncovered:.3f} 十亿元")
        rows.append({
            "year": inputs["first_payment_label"] + year - 1,
            "group_profit": net_group,
            "net_brokerage_commission": commission * activity,
            "securities_risk_assets": gross_assets,
            "securities_required_capital": required_sec,
            "securities_funded_capital": funded,
            "securities_equity": equity_sec,
            "securities_core_capital": core_capital,
            "securities_legal_retained": legal_sec,
            "securities_risk_reserves": fund_risk_reserve,
            "securities_upstream": upstream_sec,
            "other_economic_equity": equity_other,
            "nonsecurities_upstream": upstream_sub,
            "parent_cash_after_dividend": cash_parent,
            "parent_legal_retained": legal_parent,
            "historical_capital_realization": historic_release,
            "ordinary_dividend": dividend,
            "ordinary_dividend_per_share": dividend / shares,
        })
        capital_sec, capital_other, capital_sub = required_sec, required_other, required_sub
    return rows


def runoff(inputs, assumptions):
    """存量客户有序退场。同行的费率与客户流失通过正常化收入约束。"""
    facts = inputs["financial_facts"]
    shares = facts["issued_shares"] + facts["undelivered_incentive_shares"]
    equity = facts["group_common_equity"] - facts["goodwill"] + (
        facts["undelivered_incentive_shares"] * facts["undelivered_incentive_price"])
    capital = assumptions["required_capital"]
    surplus = equity - capital
    debt = facts["non_client_liabilities_budget"]
    life = assumptions["years"]
    loss = value = 0
    for year in range(1, life + 1):
        erosion = assumptions["revenue_erosion"]
        revenue = assumptions["year_one_client_revenue"] * (1 - erosion) ** (year - 1)
        cost = assumptions["year_one_cost"] * (1 - erosion / 2) ** (year - 1)
        tax = 0.17 if year < 5 else 0.25
        profit, loss = taxable_profit(revenue - cost, loss, tax)
        debt_repayment = debt / life
        capital_recovery = release_capital(debt_repayment + capital / life, debt_repayment, 0, 0)
        old_recovery = surplus / 3 if year <= 3 else 0
        capital_income = assumptions["runoff_capital_yield"] * capital * (1 - (year - 1) / life)
        surplus_income = assumptions["surplus_yield"] * surplus * max(0, 1 - (year - 1) / 3)
        final_cost = assumptions["exit_cost"] if year == life else 0
        payout = profit + capital_income + surplus_income + (
            capital_recovery + old_recovery) * (1 - assumptions["realization_friction"]) - final_cost
        value += payout / (1 + assumptions["discount"]) ** year
    return value / shares


def compute(inputs):
    # 手算校验使用与正式计算相同的函数。
    assert legal_reserve(10, -6, 0.10, 5) == 0.4
    assert payable(6, 4, 5) == 4
    assert release_capital(30, 20, 2, 0) == 8
    assert release_capital(15, 20, 1, 0) is None
    simple = discounted_cash([0, 0, 0, 0, 1], 0.10, 0)
    assert math.isclose(simple["year_5_value"], 10)
    assert math.isclose(simple["current_value"], 11 / 1.1 ** 5)

    precision = inputs["common_assumptions"]["forecast_years"]
    settings = inputs["scenario_settings"]
    details = {}
    for name, parameters in settings.items():
        overrides = parameters.get("overrides", {})
        path = cash_path(inputs, overrides, precision)
        growth = overrides.get("mature_growth", inputs["base"]["mature_growth"])
        valuation = discounted_cash([row["ordinary_dividend_per_share"] for row in path], parameters["discount"], growth)
        shortened_path = path[:-40]
        shorter = discounted_cash([row["ordinary_dividend_per_share"] for row in shortened_path], parameters["discount"], growth)
        assert abs(shorter["current_value"] - valuation["current_value"]) < 0.002
        details[name] = valuation | {"first_5_years": path[:5], "first_release": path[5]}
    low, high = details["base_low"], details["base_high"]
    assert low["first_5_years"] == high["first_5_years"]
    keys = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = {name: round(details[name]["current_value"], 2) for name in keys}
    values = list(anchors.values())
    assert 0 <= values[0] < values[1] < values[2] < values[3] < values[4]
    stress_result = None
    try:
        cash_path(inputs, inputs["liquidity_stress"], 5)
    except ValueError as error:
        stress_result = str(error)
    assert stress_result is not None
    metadata = inputs["metadata"]
    common = inputs["runoff"]["common"]
    comparison = {name: runoff(inputs, common | settings) for name, settings in inputs["runoff"]["bounds"].items()}
    sensitivities = {name: round(data["current_value"], 2) for name, data in details.items() if name not in keys}
    output_keys = ("year", "group_profit", "securities_required_capital", "securities_upstream",
                   "parent_cash_after_dividend", "parent_legal_retained", "ordinary_dividend",
                   "ordinary_dividend_per_share")
    return metadata | {
        "schema": "trading_os_research_result_v1",
        "value_range": {"currency": "CNY", "low": anchors["base_low"], "high": anchors["base_high"]},
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": inputs["horizon_note"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": metadata["information_cutoff"],
            "base_case_distributions_per_share": [row["ordinary_dividend_per_share"] for row in low["first_5_years"]],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["year_5_value"], "high": high["year_5_value"]}},
        },
        "method_comparison": {side: round(value, 2) for side, value in comparison.items()},
        "sensitivities": sensitivities,
        "liquidity_stress": {"value": None, "reason": stress_result},
        "major_paths": {
            name: {**{key: value for key, value in details[name].items() if key not in ("first_5_years", "first_release")},
                   "first_5_years": [{key: row[key] for key in output_keys} for row in details[name]["first_5_years"]]}
            for name in keys if name != "base_high"
        },
        "base_high_year_5_tail_pv_share": high["year_5_tail_pv_share"],
        "base_year_6": {key: low["first_release"][key] for key in (*output_keys, "historical_capital_realization")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=INPUT_FILE)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = compute(json.loads(args.input.read_text(encoding="utf-8")))
    text = json.dumps(output, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
