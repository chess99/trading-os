"""恒生电子普通股价值。金额为人民币亿元，股数为亿股。"""
import argparse
import json
from math import isclose
from pathlib import Path


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def holder_value(distributions, year_five_equity, rate):
    cash_flows = list(distributions)
    cash_flows[-1] += year_five_equity
    return present_value(cash_flows, rate)


def owner_nopat(revenue, margin, assumptions):
    return revenue * margin * (1 - assumptions["cash_tax"]) * (1 - assumptions["minority_profit_pct"])


def capital_bridge(balance, inputs, assumptions):
    cash_like = (
        balance["cash_equivalents"]
        + assumptions["trading_recovery"] * balance["trading_financial_assets"]
        + balance["deposits_within_one_year"]
        + balance["noncurrent_deposits"]
        + balance["other_debt_investments"]
    )
    financing_claims = sum(
        balance[item] for item in ("short_debt", "long_debt", "current_noncurrent_due", "lease_debt", "long_payables")
    )
    existing_capital_claims = sum(
        inputs[item] for item in ("preexisting_capex_payable", "cash_share_appreciation_claim", "approved_employee_share_cash_payment")
    )
    available_cash = (
        cash_like - financing_claims - existing_capital_claims - assumptions["operating_cash_reserve"]
        - assumptions["cash_access_and_financial_cost"] - balance["october_dividends"]
        - inputs["proposed_oceanbase_cash"]
    )
    ant_value = (
        inputs["ant_ownership_share"] * assumptions["ant_normalized_profit_y5"]
        * assumptions["ant_multiple"] * assumptions["ant_owner_access"]
    )
    stake_value = ant_value + sum(assumptions[item] for item in ("yss_y5", "other_stakes_y5", "oceanbase_y5"))
    other_financial_value = balance["other_noncurrent_financial_assets"] * assumptions["other_noncurrent_recovery"]
    return {
        "recoverable_cash_like": cash_like,
        "financing_claims": financing_claims,
        "existing_capital_claims": existing_capital_claims,
        "ant_y5": ant_value,
        "available_cash_net": available_cash,
        "year_five_stakes": stake_value,
        "other_financial_value": other_financial_value,
        "year_five_nonoperating_equity": available_cash + stake_value + other_financial_value,
    }


def normalized_history(history):
    metrics = {}
    for period, row in history.items():
        core_profit = row["pbt"] - row["investment_income"] - row["fair_value"] + row["financial_expense"]
        metrics[period] = {"core_pretax_operating_proxy": core_profit, "core_margin": core_profit / row["revenue"]}
        if "capex" in row:
            metrics[period]["cash_after_capex_and_minority_dividends"] = (
                row["operating_cash"] - row["capex"] - row["minority_cash_dividends"]
            )
    for key in ("core_pretax_operating_proxy", "cash_after_capex_and_minority_dividends"):
        metrics.setdefault("ttm_to_q3", {})[key] = (
            metrics["2025"][key] + metrics["2026_9m"][key] - metrics["2025_9m"][key]
        )
    ttm_revenue = history["2025"]["revenue"] + history["2026_9m"]["revenue"] - history["2025_9m"]["revenue"]
    metrics["ttm_to_q3"]["core_margin"] = metrics["ttm_to_q3"]["core_pretax_operating_proxy"] / ttm_revenue
    return metrics


def mother_liquidity(balance, capital, assumptions, owner_cash, dividend_cash):
    # 应付资本款已在合并桥扣除。母公司流动性预算另以折减后的H1资金为运营起点。
    mobilizable_deposits = assumptions["mother_mobilizable_long_deposits"]
    assert 0 <= mobilizable_deposits <= capital["mother_h1_long_deposits"]
    opening = (
        capital["mother_h1_cash"] + 0.98 * capital["mother_h1_trading_assets"]
        + capital["mother_h1_deposits_due_within_year"] + mobilizable_deposits
        - balance["october_dividends"] - capital["proposed_oceanbase_cash"]
        - capital["approved_employee_share_cash_payment"]
    )
    liquidity_floor = assumptions["mother_liquidity_floor"]
    headroom = [opening - liquidity_floor]
    for cash, dividend in zip(owner_cash, dividend_cash):
        attributable = cash * assumptions["mother_owner_cash_fraction"] if cash > 0 else cash
        headroom.append(headroom[-1] + attributable - dividend)
    assert capital["mother_h1_retained_earnings"] > sum(dividend_cash)
    return {
        "headroom_opening": headroom[0],
        "headroom_first_year": headroom[1],
        "headroom_min": min(headroom),
        "first_two_years_required_mobilizable_deposits": mobilizable_deposits - min(headroom[:3]),
    }


def scenario(data, assumptions, shares):
    capital = data["capital_inputs"]
    revenues = assumptions["revenues"]
    margins = assumptions["operating_margins"]
    nopat = [owner_nopat(revenue, margin, assumptions) for revenue, margin in zip(revenues, margins)]
    investment = [
        capex + project + nwc
        for capex, project, nwc in zip(assumptions["net_capex"], assumptions["project_capex"], assumptions["nwc_cost"])
    ]
    owner_cash = [profit - reinvestment for profit, reinvestment in zip(nopat, investment)]
    distributions = assumptions["dividends_per_share"]
    assert len(owner_cash) == len(distributions) == 5
    dividend_cash = [dividend * shares for dividend in distributions]
    retained_cash = sum(owner_cash) - sum(dividend_cash)
    realizable_retained_cash = retained_cash * assumptions["retained_cash_retention"] if retained_cash > 0 else retained_cash
    liquidity = mother_liquidity(data["q3_balance"], capital, assumptions, owner_cash, dividend_cash)
    rate = assumptions["discount_rate"]
    growth_rate = assumptions["steady_growth"]
    steady_roic = assumptions["incremental_return"]
    assert rate > growth_rate and steady_roic > growth_rate

    # 研发已在营业利润中费用化。影子研发资产仅用于检查增量资本回报率。
    research_asset = capital["base_economic_research_asset"]
    operating_capital = capital["base_operating_net_capital"]
    economic_profit = []
    economic_capital = []
    for revenue, research_share, profit, reinvestment in zip(
        revenues, assumptions["research_pct"], nopat, investment
    ):
        research_spend = revenue * research_share
        research_amortization = research_asset * 0.50
        research_asset += research_spend - research_amortization
        operating_capital += reinvestment
        economic_profit.append(
            profit + (research_spend - research_amortization) * (1 - assumptions["cash_tax"])
            * (1 - assumptions["minority_profit_pct"])
        )
        economic_capital.append(operating_capital + research_asset)
    capital_change = economic_capital[-1] - economic_capital[0]
    incremental_roic = (economic_profit[-1] - economic_profit[0]) / capital_change

    # 从第五年末再投五年，按经营利润增长所需的资本计算自由现金。
    last_revenue = revenues[-1]
    last_nopat = nopat[-1]
    transition = []
    for year, growth in enumerate(assumptions["years_6_to_10_growth"], 1):
        last_revenue *= 1 + growth
        margin = margins[-1] + (assumptions["steady_margin"] - margins[-1]) * year / 5
        next_nopat = owner_nopat(last_revenue, margin, assumptions)
        required_investment = max(0.0, next_nopat - last_nopat) / steady_roic
        transition.append(next_nopat - required_investment)
        last_nopat = next_nopat
    assert min(transition) >= 0
    steady_free_cash = last_nopat * (1 + growth_rate) * (1 - growth_rate / steady_roic)
    perpetual_value = steady_free_cash / (rate - growth_rate)
    operating_terminal = present_value(transition, rate) + perpetual_value / (1 + rate) ** len(transition)

    bridge = capital_bridge(data["q3_balance"], capital, assumptions)
    nonoperating = bridge["year_five_nonoperating_equity"] + realizable_retained_cash
    year_five = (operating_terminal + nonoperating) / shares
    value = holder_value(distributions, year_five, rate)
    check_year_five = (nopat[-1] * assumptions["normalized_multiple"] + nonoperating) / shares
    comparable = holder_value(distributions, check_year_five, rate)
    assert isclose(sum(owner_cash), retained_cash + sum(distributions) * shares)
    assert isclose(value - present_value(distributions, rate), year_five / (1 + rate) ** 5)
    return {
        "value_today": value, "year_five_equity_per_share": year_five, "discount_rate": rate,
        "year_five_operating_value": operating_terminal, "year_five_nonoperating_with_retention": nonoperating,
        "terminal_share_of_present_value": year_five / (1 + rate) ** 5 / value,
        "perpetuity_share_of_present_value": perpetual_value / (1 + rate) ** 10 / shares / value,
        "cross_check_value_today": comparable, "capital_bridge": bridge,
        "year_one_nopat": nopat[0], "year_five_nopat": nopat[-1],
        "year_one_owner_cash": owner_cash[0], "year_five_owner_cash": owner_cash[-1],
        "total_year_1_to_5_owner_cash": sum(owner_cash),
        "year_1_to_5_owner_cash": owner_cash,
        "mother_liquidity": liquidity,
        "retained_cash": retained_cash, "realizable_retained_cash": realizable_retained_cash,
        "year_one_economic_capital": economic_capital[0], "year_five_economic_capital": economic_capital[-1],
        "year_one_economic_profit": economic_profit[0], "year_five_economic_profit": economic_profit[-1],
        "incremental_economic_roic_year_1_to_5": incremental_roic,
    }


def run(data):
    specifications = data["scenario_inputs"]
    shares = data["q3_balance"]["october_registered_shares"] + data["capital_inputs"]["employee_option_dilution_reserve_shares"]
    paths = {name: scenario(data, assumptions, shares) for name, assumptions in specifications.items()}
    assert all(path["mother_liquidity"]["headroom_min"] >= 0 for path in paths.values())
    order = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    values = {name: round(paths[name]["value_today"], 2) for name in order}
    assert 0 <= values["structural_bear"] and list(values.values()) == sorted(values.values())
    assert specifications["base_low"]["dividends_per_share"] == specifications["base_high"]["dividends_per_share"]
    distributions = specifications["base_low"]["dividends_per_share"]
    terminals = {side: round(paths[f"base_{side}"]["year_five_equity_per_share"], 4) for side in ("low", "high")}
    for side, terminal in terminals.items():
        assert round(holder_value(distributions, terminal, paths[f"base_{side}"]["discount_rate"]), 2) == values[f"base_{side}"]
    assert isclose(holder_value([1.1, 0, 0, 0, 0], 16.1051, 0.10), 11.0)
    stresses = {}
    for side in ("low", "high"):
        baseline = specifications[f"base_{side}"]
        weaker_margin = {
            **baseline,
            "operating_margins": [margin - 0.02 for margin in baseline["operating_margins"]],
            "steady_margin": baseline["steady_margin"] - 0.02,
        }
        no_ant_access = {**baseline, "ant_owner_access": 0}
        less_mobilizable_cash = {**baseline, "mother_mobilizable_long_deposits": 2.0}
        stresses[side] = {
            "two_point_operating_margin_decline": scenario(data, weaker_margin, shares)["value_today"],
            "no_ant_stake_realization": scenario(data, no_ant_access, shares)["value_today"],
            "only_2_renminbi_100m_long_deposit_mobilized_mother_headroom":
                scenario(data, less_mobilizable_cash, shares)["mother_liquidity"]["headroom_min"],
        }
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["model_as_of"], "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminals},
        },
        "scenarios": {"currency": "CNY", **values, "horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"],
        "fully_diluted_shares_100m": shares, "normalized_history": normalized_history(data["history"]),
        "scenario_diagnostics": paths, "sensitivity": stresses,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("output", nargs="?", type=Path)
    args = parser.parse_args()
    result = run(json.loads(args.input.read_text(encoding="utf-8")))
    formatted = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        print(formatted, end="")
    else:
        args.output.write_text(formatted, encoding="utf-8")


if __name__ == "__main__":
    main()
