"""德业股份普通股持有人模型。运行 python 2026-Q3.py，输出 JSON；单位为亿元/亿股。"""

import json
import sys
from copy import deepcopy
from math import isclose
from pathlib import Path
from statistics import mean, median


def present_value(cash, rate):
    return sum(value / (1 + rate) ** year for year, value in enumerate(cash, 1))


def holder_value(distributions, terminal, rate):
    end_cash = [*distributions[:-1], distributions[-1] + terminal]
    return present_value(end_cash, rate)


def rollover_cash(open_cash, free_cash, distributed, cash_yield):
    return open_cash * (1 + cash_yield) + free_cash - distributed


def opening_bridge(data):
    finance = data["opening_finance"]
    shares = data["shares"]
    diluted = shares["issued"] + shares["remaining_options"]
    currently_outstanding = shares["issued"] - shares["treasury_for_staff"]
    assert isclose(
        diluted, currently_outstanding + shares["treasury_for_staff"] + shares["remaining_options"]
    )
    option_proceeds = shares["remaining_options"] * shares["strike"]
    total_financial = sum(finance["eligible_financial_assets"].values())
    deductions = sum(finance["deductions"].values())
    return (
        diluted,
        total_financial - deductions + option_proceeds,
        {
            "gross_eligible_financial_assets": total_financial,
            "current_outstanding_shares": currently_outstanding,
            "fully_diluted_shares": diluted,
            "option_proceeds": option_proceeds,
            "deductions": finance["deductions"],
        },
    )


def working_capital(revenue, cost, days, p):
    receivables = revenue * days[0] / 365
    inventory = cost * days[1] / 365
    supplier_credit = cost * days[2] / 365
    collateral = supplier_credit * p["note_share"] * p["collateral_fraction"]
    deposits = revenue * p["customer_deposit"]
    operating_cash = revenue * p["operating_cash"]
    return receivables + inventory - supplier_credit + collateral - deposits + operating_cash


def build_operations(data, p):
    products = data["products"]
    sales = {key: info["sales"] for key, info in products.items()}
    prior_sales = sum(sales.values())
    working = data["opening_operating_capital"]
    last_wc = sum(working.values())
    previous_profit = data["normalized_y0_profit"]
    rows = []
    for year in range(1, 12):
        # Y6—Y10用五步将末年销量、售价及毛利引向成熟状态。Y11首个成熟年度。
        fade = min(1, max(0, (year - 5) / 5))
        phase = min(year, 5) - 1
        product_rows = {}
        for key, info in products.items():
            volume = p["volumes"][key][phase]
            net_price = p["price_change"][key]
            growth = (1 + volume) * (1 + net_price) - 1
            blended_growth = growth * (1 - fade) + p["terminal_growth"] * fade
            group = info["margin_group"]
            gross_margin = (
                p["margin"][group][0] * (1 - min(year, 5) / 5)
                + p["margin"][group][1] * min(year, 5) / 5
            )
            if year == 1:
                gross_margin += p["first_year_margin_penalty"].get(group, 0)
            margin = gross_margin * (1 - fade) + p["terminal_margin"][group] * fade
            sales[key] *= 1 + blended_growth
            product_rows[key] = {"revenue": sales[key], "gross_profit": sales[key] * margin}
        revenue = sum(sales.values())
        gross = sum(row["gross_profit"] for row in product_rows.values())
        operating_fees = revenue * p["cash_cost_ratio"]
        after_tax_profit = (gross - operating_fees) * (1 - p["tax"]) - revenue * data[
            "minority_profit_allowance"
        ]
        # 折旧已进入毛利和费用，维护替换高于折旧的部分另外扣除。
        depreciation = revenue * data["depreciation_ratio"]
        maintenance = depreciation + revenue * p["maintenance_over_depreciation"]
        project = p["remaining_project_cash"][phase] if year <= 5 else 0
        required_growth_capex = max(revenue - prior_sales, 0) / p["capital_turnover"]
        committed_floor = max(project, required_growth_capex)
        # 项目及新增同一批产能只扣较高者。成熟年的设备支出按增量资本回报反推出。
        days = p["wc_days"][0] if year <= 2 else p["wc_days"][1]
        wc = working_capital(revenue, revenue - gross, days, p)
        wc_change = wc - last_wc
        terminal_growth_capex = max(
            0, (after_tax_profit - previous_profit) / p["terminal_incremental_return"] - wc_change
        )
        growth_capex = committed_floor * (1 - fade) + terminal_growth_capex * fade
        fcf = after_tax_profit + depreciation - maintenance - growth_capex - wc_change
        rows.append(
            {
                "year": year,
                "revenue": revenue,
                "gross_margin": gross / revenue,
                "operating_equity_profit": after_tax_profit,
                "depreciation": depreciation,
                "maintenance_capex": maintenance,
                "project_floor": project,
                "growth_capex": growth_capex,
                "working_capital": wc,
                "working_capital_delta": wc_change,
                "ordinary_operating_cash": fcf,
                "product": product_rows,
            }
        )
        prior_sales, last_wc, previous_profit = revenue, wc, after_tax_profit
    return rows


def project_holder(data, p, plan):
    shares, opening, _ = opening_bridge(data)
    rows = build_operations(data, p)
    parent = data["parent"]
    cash, parent_cash, legal_profit = opening, parent["opening_cash"], parent["legal_profit"]
    statutory_reserve_gap = parent["statutory_reserve_gap"]
    distributions = []
    holder_rows = []
    for row, requested in zip(rows[:5], plan, strict=True):
        profit = row["operating_equity_profit"]
        operating_cash = row["ordinary_operating_cash"]
        financing_rate = p["money_yield"] if cash >= 0 else p["bank_funding_rate"]
        pre_distribution = rollover_cash(cash, operating_cash, 0, financing_rate)
        group_capacity = max(0, pre_distribution - parent["group_reserve"])
        parent_upstream = min(max(0, profit * p["upstream_fraction"]), group_capacity)
        parent_earnings = max(0, parent_upstream - parent["annual_parent_charge"])
        reserve_transfer = min(statutory_reserve_gap, parent_earnings * 0.10)
        statutory_reserve_gap -= reserve_transfer
        legal_profit = max(0, legal_profit + parent_earnings - reserve_transfer)
        parent_cash = max(0, parent_cash + parent_upstream - parent["annual_parent_charge"])
        max_payment = max(0, min(parent_cash - parent["min_cash"], legal_profit, group_capacity))
        target = max(0, profit * p["payout_fraction"]) if requested is None else requested * shares
        paid = min(target, max_payment)
        if requested is not None:
            assert isclose(paid, target, abs_tol=1e-9), (
                row["year"],
                requested,
                max_payment / shares,
            )
        cash = rollover_cash(cash, operating_cash, paid, financing_rate)
        assert isclose(cash + paid, pre_distribution, abs_tol=1e-9)
        parent_cash -= paid
        legal_profit -= paid
        assert min(parent_cash, legal_profit) >= -1e-9
        assert cash >= -parent["available_hypothetical_credit_line"]
        distributions.append(paid / shares)
        holder_rows.append(
            {k: v for k, v in row.items() if k != "product"}
            | {
                "cash_distributed": paid,
                "common_cash_retained": cash,
                "parent_cash_post_payment": parent_cash,
                "parent_legal_profit_post_payment": legal_profit,
                "parent_payment_limit": max_payment,
                "parent_statutory_reserve_transfer": reserve_transfer,
                "upstream_to_parent": parent_upstream,
            }
        )

    rate = p["discount_rate"]
    stable_growth = p["terminal_growth"]
    assert rate > stable_growth
    pure_terminal = rows[10]["ordinary_operating_cash"] / (rate - stable_growth)
    operating_at_y5 = (
        present_value([row["ordinary_operating_cash"] for row in rows[5:10]], rate)
        + pure_terminal / (1 + rate) ** 5
    )
    terminal_per_share = (operating_at_y5 + cash) / shares
    primary = holder_value(distributions, terminal_per_share, rate)
    secondary_operating = rows[4]["operating_equity_profit"] * p["secondary_multiple"]
    secondary_terminal = (secondary_operating + cash) / shares
    result = {
        "discount_rate": rate,
        "opening_attributable_cash": opening,
        "holder_annual": holder_rows,
        "dps": distributions,
        "year5_operating_value": operating_at_y5,
        "year5_net_finance": cash,
        "year5_terminal": terminal_per_share,
        "current_primary": primary,
        "secondary_at_y5_multiple": p["secondary_multiple"],
        "current_secondary": holder_value(distributions, secondary_terminal, rate),
        "y5_total_terminal_pv_weight": terminal_per_share / (1 + rate) ** 5 / primary,
        "y10_perpetuity_pv_weight": pure_terminal / shares / (1 + rate) ** 10 / primary,
        "year1_product": rows[0]["product"],
        "year5_product": rows[4]["product"],
        "year6_10_op_equity_cash": [row["ordinary_operating_cash"] for row in rows[5:10]],
        "year11_op_equity_cash": rows[10]["ordinary_operating_cash"],
        "year11_wc_delta": rows[10]["working_capital_delta"],
    }
    first, fifth = rows[0], rows[4]
    extra_invested = sum(
        row["growth_capex"] + row["maintenance_capex"] - row["depreciation"] for row in rows[1:5]
    )
    extra_invested += fifth["working_capital"] - first["working_capital"]
    result["y1_y5_incremental_capital"] = extra_invested
    result["y1_y5_incremental_profit"] = (
        fifth["operating_equity_profit"] - first["operating_equity_profit"]
    )
    return result


def sensitivities(data, base, distributions):
    results = {}
    changes = (
        "battery_gross_margin_down_2pp",
        "supplier_days_down_20",
        "capacity_turnover_at_2_2",
        "discount_rate_up_1pp",
    )
    for name in changes:
        p = deepcopy(base)
        if name == "battery_gross_margin_down_2pp":
            for product in ("household_battery", "commercial_battery"):
                p["margin"][product] = [margin - 0.02 for margin in p["margin"][product]]
                p["terminal_margin"][product] -= 0.02
        elif name == "supplier_days_down_20":
            for phase in p["wc_days"]:
                phase[2] -= 20
        elif name == "capacity_turnover_at_2_2":
            p["capital_turnover"] = 2.2
        else:
            p["discount_rate"] += 0.01
        if name == "discount_rate_up_1pp":
            modeled = project_holder(data, p, distributions)
        else:
            modeled = project_holder(data, p, [None] * 5)
        results[name] = round(modeled["current_primary"], 2)
    return results


def model(data):
    params = data["scenario_parameters"]
    unconstrained = {key: project_holder(data, p, [None] * 5) for key, p in params.items()}
    # 每年采用两个核心端点都能兑现的同一普通股现金路径。下舍到分，为母体留少量预算。
    same_distribution = [
        int(min(a, b) * 100) / 100
        for a, b in zip(
            unconstrained["base_low"]["dps"], unconstrained["base_high"]["dps"], strict=True
        )
    ]
    cases = unconstrained | {
        key: project_holder(data, params[key], same_distribution)
        for key in ("base_low", "base_high")
    }
    keys = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = {key: round(cases[key]["current_primary"], 2) for key in keys}
    assert list(anchors.values()) == sorted(anchors.values())
    assert min(anchors.values()) >= 0
    low, high = cases["base_low"], cases["base_high"]
    for endpoint in (low, high):
        assert endpoint["dps"] == same_distribution
        replay = present_value(same_distribution, endpoint["discount_rate"])
        replay += endpoint["year5_terminal"] / (1 + endpoint["discount_rate"]) ** 5
        assert isclose(replay, endpoint["current_primary"], abs_tol=1e-9)
    _, opening_cash, bridge = opening_bridge(data)
    book = data["market_liquidity"]
    turnover = [float(entry[1]) / 10000 for entry in book["daily_amount_10000_cny"]]
    assert len(turnover) == 20 and all(amount > 0 for amount in turnover)
    assert sorted(set(day for day, _ in book["daily_amount_10000_cny"])) == [
        day for day, _ in book["daily_amount_10000_cny"]
    ]
    result = {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {
            "currency": "CNY",
            "low": anchors["base_low"],
            "high": anchors["base_high"],
        },
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": data["horizon_note"]},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": same_distribution,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["year5_terminal"], "high": high["year5_terminal"]}
            },
        },
        "return_model_note": data["return_model_note"],
        "ordinary_equity_bridge": bridge | {"opening_ordinary_financial_cash": opening_cash},
        "liquidity_20_days_100m_cny": {
            "mean": mean(turnover),
            "median": median(turnover),
            "min": min(turnover),
            "max": max(turnover),
        },
        "base_low_sensitivities_per_share": sensitivities(
            data, params["base_low"], same_distribution
        ),
        "cases": cases,
    }
    return result


def self_check():
    # 现金从10滚到12，验证分红已从权益终值扣除。
    assert rollover_cash(10, 4, 3, 0.1) == 12
    # 期末每笔分配1元，第五年另收10元。10%折现时，10元永续的价值逐笔保持10。
    assert isclose(holder_value([1] * 5, 10, 0.1), 10)
    assert (
        working_capital(
            100,
            70,
            [0, 0, 0],
            dict(note_share=0, collateral_fraction=0, customer_deposit=0, operating_cash=0),
        )
        == 0
    )


if __name__ == "__main__":
    self_check()
    inputs = (
        Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("2026-Q3-input.json")
    )
    print(
        json.dumps(
            model(json.loads(inputs.read_text())), ensure_ascii=False, indent=2, allow_nan=False
        )
    )
