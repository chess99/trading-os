"""Reproduce the pharmacy-chain DDM and the common-profit cross-check.

Run python 2026-Q3.py > 2026-Q3-output.json. Standard library only.
Company amounts and share counts are in billions; per-share values are in yuan.
"""
import json
from copy import deepcopy
from math import isclose
from pathlib import Path


def pv(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def holder_value(distributions, terminal_per_share, rate):
    flows = list(distributions)
    flows[-1] += terminal_per_share
    return pv(flows, rate)


def share_and_cash_bridge(facts):
    treasury = (
        facts["november_cumulative_buyback_shares"] - facts["treasury_shares_reissued"]
    )
    legal_shares = facts["shares_at_q3"] + facts["new_incentive_shares"]
    assert isclose(legal_shares, facts["total_shares_after_registration"])
    outstanding = legal_shares - treasury
    dilution = facts["cb_face_remaining"] / facts["cb_conversion_price"]
    post_q3_repurchases = facts["november_cumulative_buyback_cash"] - facts["q3_treasury_cash"]
    buyback_commitment_remaining = max(0, facts["buyback_authorized_floor"] - facts["november_cumulative_buyback_cash"])
    deployable_before_operating_reserve = (
        facts["cash_equivalents"]
        + facts["trading_financial_assets"]
        + facts["employee_subscription_cash"]
        - post_q3_repurchases
        - buyback_commitment_remaining
        - facts["unused_project_budget"]
        - facts["unclosed_acquisitions"]
    )
    return {
        "cash_excluded_from_cash_equivalents_billion": facts["monetary_funds"] - facts["cash_equivalents"],
        "deployable_before_operating_reserve_billion": deployable_before_operating_reserve,
        "treasury_shares_billion": treasury,
        "shares_excluding_treasury_billion": outstanding,
        "conversion_shares_billion": dilution,
        "fully_diluted_common_shares_billion": outstanding + dilution,
        "post_q3_repurchases_billion": post_q3_repurchases,
        "buyback_authorized_floor_remaining_billion": buyback_commitment_remaining
    }


def annual_cash(previous_revenue, growth, margin, reset, path, assumptions):
    revenue = previous_revenue * (1 + growth)
    increment = max(revenue - previous_revenue, 0)
    after_tax_ebit = revenue * margin * (1 - assumptions["tax_rate"])
    parent_profit = after_tax_ebit * path["parent_share"]
    cash_lease_adjustment = revenue * (
        assumptions["accounting_rent_rate"] - path["cash_rent_rate"]
    )
    depreciation = revenue * assumptions["nonlease_da_rate"]
    upkeep = revenue * path["maintenance_rate"]
    growth_investment = increment * path["growth_investment_per_increment"]
    acquisitions = revenue * path["acquisition_rate"]
    working_capital = increment * path["working_capital_per_increment"] + reset
    group_cash = (
        after_tax_ebit + cash_lease_adjustment + depreciation
        - upkeep - growth_investment - acquisitions - working_capital
    )
    return {
        "revenue": revenue,
        "parent_operating_profit": parent_profit,
        "cash_rent": revenue * path["cash_rent_rate"],
        "maintenance": upkeep,
        "growth_investment": growth_investment,
        "acquisitions": acquisitions,
        "working_capital": working_capital,
        "parent_available_cash": group_cash * path["parent_share"] * path["cash_access_rate"],
    }


def evaluate(path, assumptions, bridge, facts):
    shares = bridge["fully_diluted_common_shares_billion"]
    distributions = path.get("distributions", assumptions["formal_distributions"])
    assert len(distributions) == 5 == len(path["revenue_growth"]) == len(path["ebit_margin"]) == len(path["working_capital_reset"])
    rate = path["discount_rate"]
    terminal_growth = path["long_run_growth"]
    assert rate > terminal_growth >= 0
    revenue = assumptions["fy26_revenue"]
    opening_excess = (
        bridge["deployable_before_operating_reserve_billion"] - path["core_liquidity"]
    ) * path["parent_share"]
    available_cash = []
    selected_years = {}
    for year, (growth, margin, reset) in enumerate(zip(
        path["revenue_growth"], path["ebit_margin"], path["working_capital_reset"]
    ), 1):
        line = annual_cash(revenue, growth, margin, reset, path, assumptions)
        revenue = line["revenue"]
        available_cash.append(line["parent_available_cash"])
        if year in (1, 2, 5):
            selected_years[str(year)] = line

    dividends = [per_share * shares for per_share in distributions]
    assert all(cash >= payment >= 0 for cash, payment in zip(available_cash, dividends))
    retained = sum(available_cash) - sum(dividends)
    final_reserve = opening_excess + retained
    assert isclose(final_reserve + sum(dividends), opening_excess + sum(available_cash))
    y5_excess_cash = final_reserve * path["cash_release_rate"]

    y5_margin = path["ebit_margin"][-1]
    y5_growth = path["revenue_growth"][-1]
    transition = []
    for step in range(1, 7):
        fraction = min(step / 5, 1)
        growth = y5_growth + (terminal_growth - y5_growth) * fraction
        margin = y5_margin + (path["long_run_ebit_margin"] - y5_margin) * fraction
        line = annual_cash(revenue, growth, margin, 0, path, assumptions)
        revenue = line["revenue"]
        transition.append(line["parent_available_cash"])
    terminal_operating = pv(transition[:5], rate) + (
        transition[5] / (rate - terminal_growth) / (1 + rate) ** 5
    )
    terminal_equity = terminal_operating + y5_excess_cash
    terminal_per_share = terminal_equity / shares
    value = holder_value(distributions, terminal_per_share, rate)
    redemption_nominal = facts["cb_face_remaining"] * (
        facts["cb_redemption_multiple"] + sum(facts["cb_coupon_rates_by_model_year"])
    )
    # Alternative only: hold the cash dividends in aggregate constant and fund the
    # unconverted bonds from the Y1–Y5 excess balance as the payments fall due.
    redeem_shares = bridge["shares_excluding_treasury_billion"]
    available_for_debt = opening_excess
    for year, (cash, payment) in enumerate(zip(available_cash, dividends)):
        available_for_debt += cash - payment
        if year < len(facts["cb_coupon_rates_by_model_year"]):
            available_for_debt -= facts["cb_face_remaining"] * facts["cb_coupon_rates_by_model_year"][year]
        if year == 3:
            available_for_debt -= facts["cb_face_remaining"] * facts["cb_redemption_multiple"]
        assert available_for_debt >= 0
    assert isclose(available_for_debt, final_reserve - redemption_nominal)
    terminal_redemption = terminal_operating + available_for_debt * path["cash_release_rate"]
    redemption_value = holder_value(
        [dividend / redeem_shares for dividend in dividends], terminal_redemption / redeem_shares, rate
    )

    result = {
        "value_per_share": value,
        "year_5_equity_per_share": terminal_per_share,
        "year_5_operating_equity_billion": terminal_operating,
        "year_5_realisable_excess_billion": y5_excess_cash,
        "pv_share_of_year_5_equity": terminal_per_share / (1 + rate) ** 5 / value,
        "pv_share_of_perpetuity": transition[5] / (rate - terminal_growth) / (1 + rate) ** 10 / shares / value,
        "opening_parent_excess_billion": opening_excess,
        "combined_retained_cash_billion": retained,
        "distribution_per_share": distributions,
        "available_cash_billion": available_cash,
        "discount_rate": rate,
        "long_run_growth": terminal_growth,
        "year_11_owner_cash_billion": transition[5],
        "unconverted_bond_sensitivity_per_share": redemption_value,
        "selected_years_billion": selected_years
    }
    if "normal_profit_multiple" in path:
        normal_profit_y5 = selected_years["5"]["parent_operating_profit"]
        multiple_terminal = normal_profit_y5 * path["normal_profit_multiple"] + y5_excess_cash
        result["normal_profit_multiple_value_per_share"] = holder_value(
            distributions, multiple_terminal / shares, rate
        )
    return result


def compact(data):
    if isinstance(data, float):
        return round(data, 6)
    if isinstance(data, dict):
        return {key: compact(value) for key, value in data.items()}
    if isinstance(data, list):
        return [compact(value) for value in data]
    return data


def main(inputs):
    assert isclose(holder_value([0, 0, 0, 0, 2], 30.2102, 0.10), 20.0)
    assert isclose(holder_value([0.50, 0, 0, 0, 0.50], 16.410355, 0.10), 10.95454545454545)
    assumptions = inputs["assumptions"]
    facts = inputs["facts"]
    bridge = share_and_cash_bridge(facts)
    results = {
        name: evaluate(path, assumptions, bridge, facts) for name, path in inputs["paths"].items()
    }
    anchors = {name: round(result["value_per_share"], 2) for name, result in results.items()}
    assert 0 <= anchors["structural_bear"] <= anchors["cyclical_bear"] <= anchors["base_low"] <= anchors["base_high"] <= anchors["bull"]
    low = results["base_low"]
    high = results["base_high"]
    assert low["distribution_per_share"] == high["distribution_per_share"] == assumptions["formal_distributions"]
    assert low["year_5_equity_per_share"] <= high["year_5_equity_per_share"]
    valuation = {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"}
    scenarios = {
        "currency": "CNY",
        **anchors,
        "horizon_note": "按同一完全稀释股数折现。结构受损下药品利润空间和供应商信用永久缩小，周期偏弱路径在三年后修复，基准和乐观路径为加密网点明确保留投资和周转预算。"
    }
    return_model = {
        "schema_version": 1,
        "method": "annual_common_equity_irr_v1",
        "currency": "CNY",
        "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": assumptions["formal_distributions"],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {
                "low": round(low["year_5_equity_per_share"], 4),
                "high": round(high["year_5_equity_per_share"], 4)
            }
        }
    }
    for name, end in (("base_low", "low"), ("base_high", "high")):
        terminal = return_model["base_case_terminal_equity_value_range_per_share"]["year_5"][end]
        recovered = holder_value(assumptions["formal_distributions"], terminal, results[name]["discount_rate"])
        assert round(recovered, 2) == valuation[end]
    sensitivity = {}
    for name, update in {
        "rent_up_0.50pp": {"cash_rent_rate": 0.055},
        "discount_up_1pp": {"discount_rate": 0.118},
        "long_run_margin_down_1pp": {"long_run_ebit_margin": 0.098},
        "cash_access_down_6pp": {"cash_access_rate": 0.85}
    }.items():
        policy = deepcopy(inputs["paths"]["base_low"])
        policy.update(update)
        sensitivity[name] = round(evaluate(policy, assumptions, bridge, facts)["value_per_share"], 2)
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": valuation,
        "return_model": return_model,
        "scenarios": scenarios,
        "return_model_note": "基准两端共同采用未来五年每股现金分红预算，按10.8%与9.3%分别折现各自的第五年普通股终值。终值含第六至十年门店现金、稳态必要投入及可上划余款，承接母公司法定分配能力，以约12.724亿完全稀释股计算，已实施分配和回购现金不作为持有人未来分红。",
        "share_and_cash_bridge": compact(bridge),
        "paths": compact(results),
        "base_low_sensitivity": sensitivity
    }


if __name__ == "__main__":
    inputs = json.loads(Path(__file__).with_name("2026-Q3-input.json").read_text(encoding="utf-8"))
    print(json.dumps(main(inputs), ensure_ascii=False, indent=2))
