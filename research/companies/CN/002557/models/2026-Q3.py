"""洽洽食品普通股估值，金额单位亿元，股数单位亿股。

直接运行 python 2026-Q3.py。默认读取相邻的输入 JSON 并输出相邻的结果 JSON。
"""
from copy import deepcopy
import json
from math import fsum, isclose
from pathlib import Path


DIR = Path(__file__).resolve().parent
INPUT = DIR / "2026-Q3-input.json"
OUTPUT = DIR / "2026-Q3-output.json"
PRODUCTS = ("sunflower", "nuts", "other")
SCENARIOS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


def discounted_cash_flows(cash, terminal_equity, rate):
    return fsum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1)) + (
        terminal_equity / (1 + rate) ** len(cash)
    )


def cash_bridge(facts):
    convertible = facts["bond_redeemed_notes"] * facts["bond_redemption_cny_per_note"] / 1e8
    initial_liquidity = fsum(facts[key] for key in (
        "cash_equivalents", "trading_financial_assets", "current_debt_investments", "noncurrent_debt_investments"
    ))
    opening_surplus = initial_liquidity - convertible - fsum(facts[key] for key in (
        "bank_debt", "other_financial_claims", "noncontrolling_equity", "earmarked_securities",
        "seasonal_cash_floor", "buyback_cash_spent"
    ))
    assert opening_surplus > 0
    current_stock = facts["issued_after_conversion"] - facts["q3_treasury_stock"] - facts["new_treasury_stock"]
    diluted_stock = current_stock + facts["q3_treasury_stock"] + facts["new_treasury_stock"] + facts["option_upper_bound"]
    assert current_stock > 0 and diluted_stock >= facts["issued_after_conversion"]
    assert isclose(convertible, facts["actual_redemption_cash"], abs_tol=1e-8)
    return initial_liquidity, convertible, opening_surplus, current_stock / 1e8, diluted_stock / 1e8


def operating_path(opening, assumptions):
    sales = dict(opening["revenue_by_product"])
    starting_sales = fsum(sales.values())
    working_capital = starting_sales * opening["working_capital_rate"]
    seasonal_cash = opening["seasonal_cash_floor"]
    invested_capital = opening["operating_fixed_assets"] + working_capital + seasonal_cash
    rows = []
    tax = assumptions["cash_tax_rate"]
    for index in range(5):
        old_revenue = fsum(sales.values())
        sales = {product: sales[product] * (1 + assumptions["growth"][product][index]) for product in PRODUCTS}
        revenue = fsum(sales.values())
        gross_profit = fsum(sales[product] * assumptions["gross_margin"][product][index] for product in PRODUCTS)
        operating_earnings = (gross_profit - revenue * (
            assumptions["selling_rate"][index] + assumptions["other_operating_expense_rate"]
        )) * (1 - tax) - assumptions["minority_operating_leakage"][index]
        working_capital_next = revenue * assumptions["working_capital_rate"][index]
        change_in_working_capital = working_capital_next - working_capital
        seasonal_cash_next = opening["seasonal_cash_floor"] * revenue / starting_sales
        change_in_seasonal_cash = seasonal_cash_next - seasonal_cash
        maintenance_capex = revenue * assumptions["maintenance_capex_rate"]
        growth_capex = max(0, revenue - old_revenue) * assumptions["growth_capital_rate"]
        incremental_capex = growth_capex + assumptions["own_transition_capex"][index]
        cash_available = operating_earnings - incremental_capex - change_in_working_capital - change_in_seasonal_cash
        invested_capital += (
            incremental_capex + assumptions["earmarked_projects_capex"][index]
            + change_in_working_capital + change_in_seasonal_cash
        )
        rows.append({
            "revenue": revenue, "revenue_by_product": sales, "gross_margin": gross_profit / revenue,
            "operating_earnings_after_tax": operating_earnings, "maintenance_capex": maintenance_capex,
            "total_capex": maintenance_capex + incremental_capex + assumptions["earmarked_projects_capex"][index],
            "incremental_capex_unrestricted": incremental_capex, "working_capital": working_capital_next,
            "seasonal_cash_floor": seasonal_cash_next, "invested_capital": invested_capital,
            "cash_available": cash_available,
        })
        assert isclose(
            operating_earnings, cash_available + incremental_capex + change_in_working_capital + change_in_seasonal_cash
        )
        working_capital = working_capital_next
        seasonal_cash = seasonal_cash_next
    return rows


def scenario_value(opening, assumptions, opening_surplus, shares, shared_distribution):
    rows = operating_path(opening, assumptions)
    parent_capacity = assumptions["parent_payment_capacity"]
    if shared_distribution is None:
        distributions = [
            round(max(0, min(capacity, operations["cash_available"] * payout)) / shares, 2)
            for capacity, operations, payout in zip(parent_capacity, rows, assumptions["payout_rate"])
        ]
    else:
        distributions = shared_distribution
    eligible_surplus = opening_surplus
    parent_cash = min(eligible_surplus, opening["parent_cash_budget"])
    parent_legal_distribution_capacity = opening["parent_retained_earnings_budget"]
    for year, row in enumerate(rows):
        cash_payment = distributions[year] * shares
        assert cash_payment <= parent_capacity[year] + (0.005 * shares)
        first_cash = eligible_surplus
        eligible_surplus += row["cash_available"] - cash_payment
        assert eligible_surplus > 0
        # 子公司利润宣派及到账节奏未分项披露。用可支付经营现金的一部分约束母公司流动性，
        # 同一笔内部付款只改变集团现金所在地。
        parent_receipts = row["cash_available"] * assumptions["parent_cash_access"]
        parent_cash += parent_receipts - cash_payment
        parent_legal_distribution_capacity += max(0, parent_receipts) - cash_payment
        assert parent_cash >= 0 and parent_legal_distribution_capacity >= 0
        assert isclose(first_cash + row["cash_available"], eligible_surplus + cash_payment)
        row["distribution_per_share"] = distributions[year]
        row["surplus_end"] = eligible_surplus
        row["parent_cash_budget_end"] = parent_cash

    first, last = rows[0], rows[-1]
    invested_capital_change = last["invested_capital"] - first["invested_capital"]
    assert invested_capital_change > 0
    incremental_roic = (last["operating_earnings_after_tax"] - first["operating_earnings_after_tax"]) / invested_capital_change

    terminal_growth = assumptions["terminal_growth"]
    terminal_rate = assumptions["terminal_incremental_roic"]
    discount_rate = assumptions["equity_discount_rate"]
    assert 0 <= terminal_growth < min(discount_rate, terminal_rate)
    next_year_earnings = last["operating_earnings_after_tax"] * (1 + terminal_growth)
    terminal_reinvestment = next_year_earnings * terminal_growth / terminal_rate
    operating_terminal = (next_year_earnings - terminal_reinvestment) / (discount_rate - terminal_growth)
    realizable_surplus = eligible_surplus * assumptions["surplus_realization_rate"]
    terminal_equity = round((operating_terminal + realizable_surplus) / shares, 4)
    present_value = discounted_cash_flows(distributions, terminal_equity, discount_rate)
    crosscheck_terminal = (
        last["operating_earnings_after_tax"] * assumptions["exit_earnings_multiple"] + realizable_surplus
    ) / shares
    crosscheck = discounted_cash_flows(distributions, crosscheck_terminal, discount_rate)

    return {
        "present_value": round(present_value, 2),
        "crosscheck_value": round(crosscheck, 2),
        "terminal_equity_per_share": terminal_equity,
        "terminal_present_value_share": round(terminal_equity / (1 + discount_rate) ** 5 / present_value, 4),
        "equity_discount_rate": discount_rate,
        "terminal_reinvestment": round(terminal_reinvestment, 3),
        "operating_terminal_value": round(operating_terminal, 3),
        "realizable_terminal_surplus": round(realizable_surplus, 3),
        "incremental_return_on_capital_year_1_to_5": round(incremental_roic, 4),
        "annual_cash_and_earnings": [
            {key: {name: round(amount, 4) for name, amount in value.items()} if isinstance(value, dict)
             else round(value, 4) for key, value in row.items()}
            for row in rows
        ],
    }


def build_results(inputs):
    liquidity, redemption, opening_surplus, current_shares, diluted_shares = cash_bridge(inputs["capital_facts"])
    opening = {**inputs["operating_opening"], "seasonal_cash_floor": inputs["capital_facts"]["seasonal_cash_floor"]}
    shared_distribution = inputs["base_common_distributions_per_share"]
    results = {
        key: scenario_value(opening, inputs["paths"][key], opening_surplus, diluted_shares,
                            shared_distribution if key in ("base_low", "base_high") else None)
        for key in SCENARIOS
    }
    anchors = {key: row["present_value"] for key, row in results.items()}
    assert 0 <= anchors["structural_bear"] and list(anchors.values()) == sorted(anchors.values())
    assert all(
        results[key]["terminal_equity_per_share"] > anchors[key] for key in ("base_low", "base_high")
    )
    # 一期分配 10 元及期末权益 100 元、折现率 10%，现值恰为 100 元。
    assert isclose(discounted_cash_flows([10], 100, 0.10), 100.0)

    seed_cost_stress = deepcopy(inputs["paths"]["base_low"])
    seed_cost_stress["gross_margin"]["sunflower"] = [
        margin - 0.02 for margin in seed_cost_stress["gross_margin"]["sunflower"]
    ]
    seed_stress = scenario_value(opening, seed_cost_stress, opening_surplus, diluted_shares, shared_distribution)
    channel_stress = deepcopy(inputs["paths"]["base_low"])
    channel_stress["selling_rate"] = [rate + 0.005 for rate in channel_stress["selling_rate"]]
    channel_stress["working_capital_rate"] = [rate + 0.02 for rate in channel_stress["working_capital_rate"]]
    channel = scenario_value(opening, channel_stress, opening_surplus, diluted_shares, shared_distribution)
    higher_discount_rate = deepcopy(inputs["paths"]["base_low"])
    higher_discount_rate["equity_discount_rate"] += 0.01
    discount_stress = scenario_value(opening, higher_discount_rate, opening_surplus, diluted_shares, shared_distribution)
    return {
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": shared_distribution,
            "base_case_terminal_equity_value_range_per_share": {"year_5": {
                "low": results["base_low"]["terminal_equity_per_share"],
                "high": results["base_high"]["terminal_equity_per_share"],
            }},
        },
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": inputs["scenario_note"]},
        "return_model_note": inputs["return_model_note"],
        "cash_bridge": {
            "q3_before_redemption_financial_liquidity": round(liquidity, 4),
            "october_bond_cash_use": round(redemption, 4),
            "opening_common_surplus": round(opening_surplus, 4),
            "actual_stock_excluding_treasury_100m": round(current_shares, 8),
            "fully_diluted_stock_100m": round(diluted_shares, 8),
        },
        "valuation_bridge_by_scenario": results,
        "sensitivity": {
            "base_low_seed_gross_margin_minus_2pp_value": seed_stress["present_value"],
            "base_low_selling_rate_plus_0_5pp_and_working_capital_plus_2pp_value": channel["present_value"],
            "base_low_discount_rate_plus_1pp_value": discount_stress["present_value"],
        },
    }


if __name__ == "__main__":
    inputs = json.loads(INPUT.read_text())
    OUTPUT.write_text(json.dumps(build_results(inputs), ensure_ascii=False, indent=2) + "\n")
