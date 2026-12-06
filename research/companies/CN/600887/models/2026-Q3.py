"""伊利股份五年现金分配和普通股估值。单位为亿元、亿股、元/股。"""
import argparse
import json
import math
from pathlib import Path


def present_value(distributions, terminal, rate):
    discounts = [(1 + rate) ** year for year in range(1, len(distributions) + 1)]
    return sum(cash / discount for cash, discount in zip(distributions, discounts)) + terminal / discounts[-1]


def available_dividend(target, approved, cash_capacity, distributable_profit):
    available = min(max(0, cash_capacity), max(0, distributable_profit))
    assert approved <= available + 1e-9, "已批准付款应有独立流动性支持"
    return min(max(target, approved), available)


def operating_year(sales, previous_sales, previous_debt, forecast, rules):
    revenue = sum(sales.values())
    incremental_sales = max(0, revenue - previous_sales)
    milk_pressure = sales["liquid"] * rules["liquid_milk_cost_share"] * (forecast["raw_milk"] / rules["raw_milk_anchor"] - 1)
    liquid_price_growth = forecast["liquid_price"]
    liquid_price_variance = (
        sales["liquid"] * liquid_price_growth / (1 + liquid_price_growth)
        * (1 - forecast["gross_margin"]["liquid"])
    )
    gross = sum(amount * forecast["gross_margin"][key] for key, amount in sales.items()) + liquid_price_variance - milk_pressure
    operating = gross - revenue * forecast["expense_ratio"] - forecast["inventory_loss"]
    interest_income = forecast["deposit_balance"] * forecast["deposit_rate"]
    interest_cost = (previous_debt + forecast["debt"]) / 2 * forecast["borrow_rate"]
    ordinary_profit = (operating + interest_income - interest_cost) * (1 - forecast["tax"]) - forecast["minority_profit"]
    depreciation = revenue * rules["depreciation_ratio"]
    fixed_reinvestment = revenue * forecast["replacement_capex_ratio"] + incremental_sales * forecast["expansion_per_sales"]
    working_capital = incremental_sales * forecast["working_capital_per_sales"] + forecast["working_capital_extra"]
    debt_repayment = max(0, previous_debt - forecast["debt"])
    common_cash = (
        ordinary_profit + depreciation - fixed_reinvestment - working_capital
        - debt_repayment - forecast["exceptional_cash"]
    )
    # 应计库存损失保留为常态资金耗损，避免同时把损失全加回并假定无补库成本。
    return {
        "sales": sales, "revenue": revenue, "gross_profit": gross,
        "raw_milk_cost_variance": milk_pressure, "same_category_liquid_price_variance": liquid_price_variance,
        "operating_profit": operating,
        "interest_income": interest_income, "interest_expense": interest_cost,
        "ordinary_profit": ordinary_profit, "depreciation": depreciation,
        "fixed_reinvestment": fixed_reinvestment, "working_capital": working_capital,
        "debt_repayment": debt_repayment, "exceptional_cash": forecast["exceptional_cash"],
        "common_cash": common_cash, "upstreamable_cash": max(0, common_cash) * forecast["upstream"],
    }


def run_path(data, path):
    facts = data["facts"]
    rules = data["model"]
    assert math.isclose(sum(facts["2026_ytd_segment_sales"].values()), facts["2026_ytd_revenue"])
    shares = (facts["issued_shares"] - facts["latest_published_treasury_shares"]) / 1e8
    approved_interim = facts["approved_interim_dps"] * shares
    ascash = facts["group_cash_equivalents"]
    spendable_deposits = rules["opening_deposit_estimate"]
    debt = sum(facts["group_financing_debt"].values()) + facts["h1_external_member_deposits"]
    gross_liquidity = ascash + spendable_deposits
    opening_net_financing_liquidity = gross_liquidity - debt
    reserve = rules["parent_cash_floor"] + path["additional_parent_reserve"]
    buyback_paid = facts["published_buyback_cash"]
    starting_parent_buffer = max(0, facts["parent_cash_equivalents"] - buyback_paid - reserve)
    assert approved_interim <= starting_parent_buffer, "期初母公司保留的可调度现金需覆盖已批准中期股息"
    parent_buffer = starting_parent_buffer
    legal_profit = facts["parent_undistributed_profit"]
    sales = {product: year_to_date + rules["2026q4_sales_estimate"][product]
             for product, year_to_date in facts["2026_ytd_segment_sales"].items()}
    prior_profit = facts["2026_ytd_ordinary_profit"] + rules["2026q4_reported_profit_estimate"]
    schedule = []
    for index, annual in enumerate(path["annual"]):
        next_sales = {
            "liquid": sales["liquid"] * math.prod(1 + annual[key] for key in ("liquid_volume", "liquid_price", "liquid_mix")),
            "powder": sales["powder"] * math.prod(1 + annual[key] for key in ("powder_volume", "powder_price_mix")),
            "cold": sales["cold"] * (1 + annual["cold_growth"]),
            "other": sales["other"] * (1 + annual["other_growth"]),
        }
        annual = annual | {"debt": annual["debt"] + facts["h1_external_member_deposits"]}
        if index == 0:
            annual["exceptional_cash"] += facts["old_unpaid_dividends"]
        row = operating_year(next_sales, sum(sales.values()), debt, annual, rules)
        annual_buyback = max(0, rules["approved_buyback_budget"] - buyback_paid) if index == 0 else 0
        approved_cash = approved_interim if index == 0 else 0
        liquidity = parent_buffer + row["upstreamable_cash"] - annual_buyback
        # 预测税后利润中可由母法定报表当年确认及留存的部分。
        legal_new_profit = max(0, row["ordinary_profit"] * annual["upstream"])
        legal_profit += legal_new_profit
        policy_floor = shares * facts["planned_minimum_dps"] if index < 2 and path["policy_funds_available"] else 0
        dividend_target = max(prior_profit * annual["payout"], policy_floor)
        dividend = available_dividend(dividend_target, approved_cash, liquidity, legal_profit)
        legal_profit -= dividend
        cash_retained = liquidity - dividend
        assert cash_retained >= -1e-9 and legal_profit >= -1e-9
        # 超过母公司经常可调度预算的留存用于偿债储备和运营，终值只计未来分配。
        parent_buffer = min(cash_retained, annual["carry_limit"])
        reserve_allocation = cash_retained - parent_buffer
        assert math.isclose(
            dividend + annual_buyback + parent_buffer + reserve_allocation,
            liquidity + annual_buyback,
        )
        row.update(
            year=2027 + index, debt=annual["debt"], applied_payout_target=dividend_target,
            approved_interim_cash=approved_cash, ordinary_distribution=dividend,
            dps=dividend / shares, parent_legal_profit_close=legal_profit,
            parent_cash_buffer_close=parent_buffer, parent_cash_after_approved_buyback=liquidity,
            cash_to_other_reserves=reserve_allocation, buyback_cash=annual_buyback,
        )
        schedule.append(row)
        sales, debt, prior_profit = next_sales, annual["debt"], row["ordinary_profit"]

    terminal_growth = path["terminal_growth"]
    terminal_rules = path["annual"][-1] | path["terminal"]
    terminal_rules["debt"] += facts["h1_external_member_deposits"]
    terminal_profit = operating_year(
        {key: value * (1 + terminal_growth) for key, value in sales.items()}, sum(sales.values()),
        debt, terminal_rules, rules,
    )
    terminal_cash = available_dividend(
        prior_profit * terminal_rules["payout"], 0, terminal_profit["upstreamable_cash"],
        prior_profit * terminal_rules["upstream"],
    )
    assert path["discount"] > terminal_growth
    dps = [row["dps"] for row in schedule]
    assert terminal_cash > 0
    terminal_dps = terminal_cash / shares
    terminal = terminal_dps / (path["discount"] - terminal_growth)
    fair = present_value(dps, terminal, path["discount"])
    return {
        "shares_billion": shares / 10, "initial_cash_deposits_less_financing": opening_net_financing_liquidity,
        "initial_parent_liquidity_buffer": starting_parent_buffer,
        "five_year_distributions": dps, "discount_rate": path["discount"], "terminal_growth": terminal_growth,
        "terminal_cash_per_share_y6": terminal_dps, "year_5_terminal_per_share": terminal,
        "terminal_pv_share": terminal / (1 + path["discount"])**5 / fair,
        "fair_value": fair, "years": schedule, "terminal_operating_cash": terminal_profit["common_cash"],
        "terminal_distribution_coverage": terminal_profit["upstreamable_cash"] / terminal_cash,
    }


def calculate(data):
    paths = {key: run_path(data, value) for key, value in data["scenarios"].items()}
    base = paths["base_low"], paths["base_high"]
    assert base[0]["five_year_distributions"] == base[1]["five_year_distributions"]
    assert base[0]["years"] == base[1]["years"]
    assert all(path["shares_billion"] == base[0]["shares_billion"] for path in paths.values())
    values = {key: round(path["fair_value"], 2) for key, path in paths.items()}
    order = [values[key] for key in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert 0 <= order[0] and order == sorted(order)
    series = base[0]["five_year_distributions"]
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": data["information_cutoff"],
        "base_case_distributions_per_share": [round(value, 6) for value in series],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {"low": round(base[0]["year_5_terminal_per_share"], 6), "high": round(base[1]["year_5_terminal_per_share"], 6)},
        },
    }
    aux = {}
    for label, multiple, path in zip(("low", "high"), data["model"]["terminal_earnings_multiples"], base):
        earnings = path["years"][-1]["ordinary_profit"] / (path["shares_billion"] * 10)
        aux[label] = round(present_value(series, earnings * multiple, path["discount_rate"]), 2)
    sensitivities = {}
    for label, change in data["sensitivities"].items():
        case = data["scenarios"]["base_low"].copy()
        scenario_steps = []
        for row in case["annual"]:
            row = row.copy()
            if "liquid_gross_margin_delta" in change:
                row["gross_margin"] = row["gross_margin"] | {"liquid": row["gross_margin"]["liquid"] + change["liquid_gross_margin_delta"]}
            for key in ("liquid_price", "raw_milk", "borrow_rate", "inventory_loss", "upstream", "replacement_capex_ratio"):
                row[key] += change.get(key, 0)
            scenario_steps.append(row)
        case["annual"] = scenario_steps
        sensitivities[label] = round(run_path(data, case)["fair_value"] - base[0]["fair_value"], 2)
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"},
        "return_model": return_model,
        "scenarios": {"currency": "CNY", **values, "horizon_note": data["horizon_note"]},
        "valuation_note": data["valuation_note"], "return_model_note": data["return_model_note"],
        "normalized_pe_cross_check": aux, "base_low_sensitivity_cny_per_share": sensitivities,
        "path_details": paths,
    }


def verify():
    assert present_value([0.0, 0.0, 0.0, 0.0, 11.0], 0.0, 0.0) == 11.0
    assert math.isclose(present_value([10.0], 100.0, 0.1), 100.0)
    assert available_dividend(8.0, 2.0, 6.0, 12.0) == 6.0
    assert available_dividend(8.0, 2.0, 12.0, 4.0) == 4.0
    example = {
        "gross_margin": {"liquid": 0.35}, "raw_milk": 3.11, "expense_ratio": .2,
        "inventory_loss": 0, "liquid_price": 0, "deposit_balance": 10, "deposit_rate": .03, "debt": 8,
        "borrow_rate": .04, "tax": .2, "minority_profit": 0, "upstream": .9,
        "replacement_capex_ratio": .04, "expansion_per_sales": .2,
        "working_capital_per_sales": .1, "working_capital_extra": 1, "exceptional_cash": .5,
    }
    row = operating_year({"liquid": 100}, 90, 8, example, {
        "liquid_milk_cost_share": .22, "raw_milk_anchor": 3.11, "depreciation_ratio": .04,
    })
    assert math.isclose(row["ordinary_profit"], (35 - 20 + .3 - .32) * .8)
    assert math.isclose(row["upstreamable_cash"], ((35 - 20 + .3 - .32) * .8 - 2 - 2 - .5) * .9)


if __name__ == "__main__":
    directory = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=directory / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=directory / "2026-Q3-output.json")
    args = parser.parse_args()
    verify()
    facts = json.loads(args.input.read_text())
    output = calculate(facts)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
