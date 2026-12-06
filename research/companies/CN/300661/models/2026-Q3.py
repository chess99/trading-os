"""Rebuild the Q3 common-equity valuation from the adjacent JSON inputs."""
import argparse
import json
import math
from copy import deepcopy
from pathlib import Path


def present_value(cash_flows, rate):
    return sum(flow / (1 + rate) ** year for year, flow in enumerate(cash_flows, 1))


def terminal_earnings_value(revenue, margin, multiple, net_cash):
    return revenue * margin * multiple + net_cash


def distribution_capacity(cash_before_dividend, profit_available, planned_dividend):
    return max(0, min(cash_before_dividend, profit_available, planned_dividend))


def run_projection(opening, common, scenario, exercise_options=False):
    shares = (
        opening["ordinary_shares_a_registered_nov"]
        + opening["ordinary_shares_h_registered_nov"]
        - opening["treasury_shares_nov"]
    )
    cash = (
        opening["cash_equivalents"]
        + opening["trading_financial_assets"]
        + opening["near_maturity_deposit_proxy_h1"]
        + opening["observed_oct_nov_exercise_cash"]
        - opening["minority_liquidity_buffer"]
    )
    if exercise_options:
        shares += opening["unexercised_options_nov"]
        cash += (
            opening["unexercised_options_nov"] * opening["option_share_cash_assumption"]
        )
    initial_cash = cash
    initial_shares = shares
    revenue = scenario["revenue_2026"]
    working_capital = opening["operating_working_capital"]
    fixed_capital = opening["operating_fixed_assets"]
    retained = opening["opening_parent_retained_earnings_h1"]
    legal_reserve = opening["opening_parent_statutory_reserve_h1"]
    existing_debt = opening["debt_q3_including_lease"]
    acquisition_debt = 0.0
    target_sales = 0.0
    target_cash_path = []
    acquisition_cost_path = []
    cash_dividends = []
    rows = []
    deal_year = scenario["acquisition_year"]
    ipo_cash = opening["ipo_proceeds_cny_budget"]
    ipo_uses = common["ipo_capital_uses"]
    earmarked_operations = ipo_cash * (1 - ipo_uses["mna"])
    earmarked_investments = ipo_cash * ipo_uses["mna"]
    acquisition_half = opening["sensylink_total_price"] / 2
    fund_schedule = (80, 70, 50)
    other_recovery = (
        opening["remaining_other_associates_and_illiquid_holdings_proxy"]
        * scenario["other_financial_recovery_fraction"]
    )
    assert sum(fund_schedule) == opening["fund_commitment"]
    assert math.isclose(sum(common["legacy_contract_payments"]),
                        opening["existing_deferred_acquisition_face"])
    assert scenario["acquisition_loan"] <= opening["sensylink_loan_cap"]
    for year, growth in enumerate(scenario["growth"] + scenario["post5_growth"], 1):
        index = min(year, 5) - 1
        revenue *= 1 + growth
        # Other products use the power division gross margin as a cautious proxy.
        signal_share = scenario["signal_share"][index]
        gross_margin = (
            signal_share * scenario["signal_gm"][index]
            + (1 - signal_share) * scenario["power_gm"][index]
        )
        operating_profit = revenue * (
            gross_margin
            - scenario["rd"][index]
            - scenario["sga"][index]
            - scenario["inventory_and_credit_losses"][index]
        )
        nopat = operating_profit * (1 - common["tax_rate"])
        minority_operating_cash = revenue * 0.0015
        if year >= deal_year:
            target_growth = scenario["target_growth"] if year <= 5 else growth
            target_sales = (
                target_sales * (1 + target_growth) if year > deal_year
                else scenario["target_sales_start"]
            )
        target_parent_profit = (
            target_sales * scenario["target_profit_margin"] * opening["sensylink_interest"]
        )
        target_free_cash = target_parent_profit * scenario["target_conversion"]
        if year == deal_year:
            target_free_cash = (
                scenario["target_first_year_cash_100pct"] * opening["sensylink_interest"]
            )
        target_cash_path.append(target_free_cash)
        owner_earnings = nopat - minority_operating_cash + target_parent_profit

        next_working_capital = revenue * scenario["working_capital_ratio"]
        if year <= 2:
            next_working_capital = max(working_capital, next_working_capital)
        depreciation = revenue * 0.024
        next_fixed_capital = max(fixed_capital, revenue * scenario["fixed_capital_ratio"])
        gross_capex = next_fixed_capital - fixed_capital + depreciation
        if year == 1:
            gross_capex = max(gross_capex, opening["gross_capex_commitment_h1"])
        next_fixed_capital = fixed_capital + gross_capex - depreciation
        net_reinvestment = (
            next_working_capital - working_capital + next_fixed_capital - fixed_capital
        )
        operating_free_cash = nopat - minority_operating_cash + target_free_cash - net_reinvestment

        deal_payment = acquisition_half * (int(year == 1) + int(year == deal_year))
        acquisition_cost_path.append(deal_payment)
        debt_draw = scenario["acquisition_loan"] if year == deal_year else 0.0
        debt_repayment = min(acquisition_debt + debt_draw, scenario["acquisition_loan"] / 5)
        interest_expense = (
            existing_debt * common["existing_loan_rate"] * 0.5
            + (acquisition_debt + debt_draw - debt_repayment / 2) * scenario["acquisition_rate"]
        ) * (1 - common["tax_rate"])
        acquisition_debt += debt_draw - debt_repayment
        existing_debt_repayment, existing_debt = existing_debt, 0.0

        legacy_payments = sum((
            common["legacy_contract_payments"][year - 1] if year <= 3 else 0,
            opening["existing_contingent_put_face"] if year == common["legacy_put_year"] else 0,
            opening["legacy_long_term_employee_payment"] if year == 1 else 0,
        ))
        fund_capital_call = fund_schedule[year - 1] if year <= 3 else 0.0
        fund_fees = opening["fund_max_yearly_fee"] if year < scenario["fund_exit_year"] else 0.0
        fund_recovery = scenario["fund_exit"] if year == scenario["fund_exit_year"] else 0.0
        capital_extra = scenario["extra_capital_commitments"][index] if year <= 5 else 0
        yutai = scenario["yutai_recovery"] if year == scenario["yutai_recovery_year"] else 0
        other_investments = other_recovery if year == 8 else 0
        asset_sale = yutai + other_investments + fund_recovery
        realized_gain = (
            (yutai - opening["yutai_h1_equity_carrying_value"] if yutai else 0)
            + (other_investments - opening["remaining_other_associates_and_illiquid_holdings_proxy"]
               if other_investments else 0)
            + (fund_recovery - opening["fund_commitment"] if fund_recovery else 0)
        )
        interest_income = cash * common["near_term_after_tax_interest_rate"]
        earnings_after_financing = owner_earnings + interest_income - interest_expense - fund_fees
        net_cash_inflow = (
            operating_free_cash
            + interest_income - interest_expense
            - existing_debt_repayment + debt_draw - debt_repayment
            - deal_payment - legacy_payments - capital_extra
            - fund_capital_call - fund_fees + asset_sale
        )
        minimum_cash = max(opening["minimum_operating_cash"], revenue * scenario["min_cash_ratio"])
        if year <= 5:
            remaining_operating_earmark = earmarked_operations * (5 - year) / 5
            earmarked_investments = max(0, earmarked_investments - deal_payment - capital_extra)
            required_liquidity = max(
                minimum_cash, remaining_operating_earmark + earmarked_investments
            )
        else:
            required_liquidity = minimum_cash
        # Parent retains the H1 distributable balance plus an assumed share of subsequent
        # earnings. The statutory reserve and liquidity floor limit both regular and excess payouts.
        parent_profit = earnings_after_financing * scenario["parent_access_ratio"] + realized_gain
        reserve_addition = max(0, min(parent_profit * 0.10, shares * 0.5 - legal_reserve))
        legal_reserve += reserve_addition
        parent_capacity = retained + parent_profit - reserve_addition
        cash_before_dividend = cash + net_cash_inflow
        regular_limit = (
            earnings_after_financing * scenario["regular_payout"] if year <= 5
            else math.inf
        )
        dividend = distribution_capacity(
            cash_before_dividend - required_liquidity, parent_capacity, regular_limit
        )
        next_cash = cash_before_dividend - dividend
        retained = parent_capacity - dividend
        assert math.isclose(next_cash - cash, net_cash_inflow - dividend, abs_tol=1e-8)
        assert next_cash + 1e-8 >= required_liquidity
        assert not dividend or retained >= -1e-8
        assert acquisition_debt >= -1e-8
        assert gross_capex >= depreciation
        cash, working_capital, fixed_capital = next_cash, next_working_capital, next_fixed_capital
        cash_dividends.append(dividend / shares)
        rows.append({
            "year": year, "legacy_sales": revenue, "target_sales": target_sales,
            "gross_margin_legacy": gross_margin, "legacy_nopat": nopat,
            "owner_operating_earnings": owner_earnings,
            "owner_earnings_after_financing": earnings_after_financing,
            "operating_free_cash": operating_free_cash,
            "working_capital": working_capital, "fixed_capital": fixed_capital,
            "gross_capex": gross_capex, "financing_interest_after_tax": interest_expense,
            "minimum_liquidity": required_liquidity, "closing_cash": cash,
            "acquisition_loan": acquisition_debt, "parent_retained_room": retained,
            "distribution_per_share": cash_dividends[-1], "deal_payment": deal_payment,
            "private_asset_proceeds": asset_sale, "target_ordinary_free_cash": target_free_cash,
        })

    growth = scenario["steady_growth"]
    steady_reinvestment = (working_capital + fixed_capital) * growth
    next_earnings = rows[-1]["owner_operating_earnings"] * (1 + growth)
    next_conversion_cost = (
        target_parent_profit * (1 + growth) * (1 - scenario["target_conversion"])
    )
    next_operating_free_cash = next_earnings - next_conversion_cost - steady_reinvestment
    # Required cash grows with sales. Cash above the Y10 floor still blocked is valued
    # only at the yield we credit, so neither the cash stock nor past distributions recur.
    next_required_cash = minimum_cash * (1 + growth)
    next_cash_income = next_required_cash * common["near_term_after_tax_interest_rate"]
    next_operating_capacity = (
        next_operating_free_cash + next_cash_income - (next_required_cash - minimum_cash)
    )
    next_parent_capacity = (next_earnings + next_cash_income) * scenario["parent_access_ratio"]
    steady_dividend_per_share = distribution_capacity(
        next_operating_capacity, next_parent_capacity, math.inf
    ) / shares
    blocked_cash_interest = (
        max(0, cash - minimum_cash) * common["near_term_after_tax_interest_rate"]
        * scenario["parent_access_ratio"] / shares
    )
    return {
        "shares": initial_shares, "initial_cash": initial_cash, "rows": rows,
        "distributions": cash_dividends,
        "steady_dividend_per_share": steady_dividend_per_share,
        "blocked_cash_interest_per_share": blocked_cash_interest,
        "steady_growth": growth,
        "target_cash_path": target_cash_path, "acquisition_cash_path": acquisition_cost_path,
    }


def equity_value(projection, rate, exposed_distributions=None):
    dividends = projection["distributions"]
    assert rate > projection["steady_growth"]
    end10 = (
        projection["steady_dividend_per_share"] / (rate - projection["steady_growth"])
        + projection["blocked_cash_interest_per_share"] / rate
    )
    terminal = present_value(dividends[5:], rate) + end10 / (1 + rate) ** 5
    exposed_cash = dividends[:5] if exposed_distributions is None else exposed_distributions
    current = present_value(exposed_cash, rate) + terminal / (1 + rate) ** 5
    return current, terminal


def render_number_tree(value):
    if isinstance(value, dict):
        return {key: render_number_tree(item) for key, item in value.items()}
    if isinstance(value, list):
        return [render_number_tree(item) for item in value]
    if isinstance(value, float):
        return round(value, 6)
    return value


def output_for(data):
    opening, common, assumptions = (data[key] for key in ("opening", "common", "scenarios"))
    projections = {
        label: run_projection(opening, common, scenario)
        for label, scenario in assumptions.items()
    }
    base = projections["base"]
    lo = common["discount_rate_base_low"]
    hi = common["discount_rate_base_high"]
    cash = [round(value, 6) for value in base["distributions"][:5]]
    _, end_lo = equity_value(base, lo, cash)
    _, end_hi = equity_value(base, hi, cash)
    end_lo, end_hi = round(end_lo, 2), round(end_hi, 2)
    value_lo = round(present_value(cash, lo) + end_lo / (1 + lo) ** 5, 2)
    value_hi = round(present_value(cash, hi) + end_hi / (1 + hi) ** 5, 2)
    other_values = {
        label: round(equity_value(projections[label], assumptions[label]["discount_rate"])[0], 2)
        for label in ("structural_bear", "cyclical_bear", "bull")
    }
    assert 0 <= other_values["structural_bear"] <= other_values["cyclical_bear"] <= value_lo
    assert value_lo <= value_hi <= other_values["bull"]
    assert all(round(present_value(cash, rate) + terminal / (1 + rate) ** 5, 2) == price
               for price, terminal, rate in ((value_lo, end_lo, lo), (value_hi, end_hi, hi)))

    last = base["rows"][4]
    total_sales = last["legacy_sales"] + last["target_sales"]
    normalized_margin = last["owner_operating_earnings"] / total_sales
    matrix = data["matrix"]
    terminal_bridge = (
        matrix["cash_recognition_fraction"] * (last["closing_cash"] - last["minimum_liquidity"])
        - last["acquisition_loan"]
    )
    terminal_matrix = []
    for factor in matrix["revenue_factors"]:
        for margin_offset in matrix["after_tax_margin_offsets"]:
            for multiple in matrix["multiples"]:
                year5_value = terminal_earnings_value(
                    total_sales * factor, normalized_margin + margin_offset, multiple, terminal_bridge
                ) / base["shares"]
                value = present_value(cash, matrix["discount_rate"]) + (
                    year5_value / (1 + matrix["discount_rate"]) ** 5
                )
                terminal_matrix.append({
                    "revenue": total_sales * factor, "profit_margin": normalized_margin + margin_offset,
                    "multiple": multiple, "year5_per_share": year5_value, "current_value": value,
                })
    margin_stress_input = deepcopy(assumptions["base"])
    for line in ("power_gm", "signal_gm"):
        margin_stress_input[line] = [x - 0.02 for x in margin_stress_input[line]]
    margin_stress = run_projection(opening, common, margin_stress_input)
    delayed_release_input = deepcopy(assumptions["base"])
    delayed_release_input["parent_access_ratio"] = 0.58
    delayed_release = run_projection(opening, common, delayed_release_input)
    exercise = run_projection(opening, common, assumptions["base"], exercise_options=True)
    share_only = run_projection(
        {**opening, "option_share_cash_assumption": 0},
        common, assumptions["base"], exercise_options=True,
    )
    midpoint_rate = matrix["discount_rate"]
    no_yutai_recovery = run_projection(
        opening, common, {**assumptions["base"], "yutai_recovery": 0}
    )
    target_terminal_y10 = (
        base["target_cash_path"][-1] * (1 + base["steady_growth"])
        / (midpoint_rate - base["steady_growth"])
    )
    standalone_target_value = present_value(base["target_cash_path"], midpoint_rate) + (
        target_terminal_y10 / (1 + midpoint_rate) ** 10
    )
    diagnostics = {
        "mid_rate": midpoint_rate, "base_mid_value": equity_value(base, midpoint_rate)[0],
        "gross_margin_minus_2_points": equity_value(margin_stress, midpoint_rate)[0],
        "parent_access_58pct": equity_value(delayed_release, midpoint_rate)[0],
        "no_yutai_recovery": equity_value(no_yutai_recovery, midpoint_rate)[0],
        "sensylink_acquired_cash_present_value": standalone_target_value,
        "sensylink_price_present_value": present_value(base["acquisition_cash_path"], midpoint_rate),
        "fully_exercised_with_proceeds": equity_value(exercise, midpoint_rate)[0],
        "share_only_dilution_sensitivity": equity_value(share_only, midpoint_rate)[0],
        "fully_exercised_shares_mn": exercise["shares"],
        "full_exercise_adjusted_opening_cash_mn": exercise["initial_cash"],
    }
    start = base["rows"][0]
    capital_change = (
        last["working_capital"] + last["fixed_capital"]
        - start["working_capital"] - start["fixed_capital"]
    )
    nopat_change = last["legacy_nopat"] - start["legacy_nopat"]
    note = (
        "人民币普通股税前现金。五年分配按母公司留存及最低资金预算约束。Y5 两端为 Y6–Y10 分配与随后"
        "稳态分配在 Y5 的折现，分别按 10.8% 和 9.5% 折回资料时点，两端使用同一组五年现金。"
        "起点按 11 月末 6.883 亿股 A+H 和三季报资金结构；持续股份报酬按现金等价计入，既有期权全行权"
        "另做股数和实收款的双向复核。收购、少数归属、贷款还本及非经常股权回收逐年进入现金预算。"
    )
    scenarios = {
        "currency": "CNY", "structural_bear": other_values["structural_bear"],
        "cyclical_bear": other_values["cyclical_bear"], "base_low": value_lo,
        "base_high": value_hi, "bull": other_values["bull"],
        "horizon_note": (
            "四条路径覆盖未来十年增长和资金安排，再过渡至稳态。结构性不利包含永久降价、库存损失"
            "和现金上划变慢，周期性弱走两年去库后恢复，基准按同一经营路径使用两端折现率。"
        ),
    }
    return render_number_tree({
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": value_lo, "high": value_hi, "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1",
            "currency": "CNY", "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": cash,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": end_lo, "high": end_hi}
            },
        },
        "scenarios": scenarios, "return_model_note": note,
        "method_details": {
            "base_discount_rates_for_value_low_high": [lo, hi],
            "terminal_present_value_share": [
                end_lo / (1 + lo) ** 5 / value_lo, end_hi / (1 + hi) ** 5 / value_hi,
            ],
            "base_opening_liquidity": base["initial_cash"], "base_shares_mn": base["shares"],
            "base_key_years": [base["rows"][index] for index in (0, 1, 4, 9)],
            "base_legacy_incremental_capital": {
                "year_1_to_5_nopat_increase": nopat_change,
                "year_1_to_5_working_and_fixed_capital_increase": capital_change,
                "incremental_return": nopat_change / capital_change,
            },
            "projected_scenario_paths": {
                label: [
                    {key: row[key] for key in ("year", "legacy_sales", "gross_margin_legacy",
                                               "owner_operating_earnings", "distribution_per_share")}
                    for row in (projection["rows"][0], projection["rows"][4])
                ] for label, projection in projections.items()
            },
            "matrix_terminal_bridge_y5": terminal_bridge,
            "normalized_earnings_matrix": terminal_matrix, "diagnostics": diagnostics,
        },
    })


def self_check():
    assert math.isclose(present_value([11, 121], 0.1), 110)
    assert terminal_earnings_value(200, 0.1, 10, 5) == 205
    assert distribution_capacity(5, 4, 6) == 4
    flat = {
        "distributions": [11] * 10, "steady_dividend_per_share": 11,
        "blocked_cash_interest_per_share": 0, "steady_growth": 0,
    }
    current, terminal = equity_value(flat, 0.1)
    assert math.isclose(current, 110) and math.isclose(terminal, 110)


def main():
    source = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=source.with_name(source.stem + "-input.json"))
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    self_check()
    data = json.loads(options.input.read_text(encoding="utf-8"))
    result = json.dumps(output_for(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if options.output:
        options.output.write_text(result, encoding="utf-8")
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
