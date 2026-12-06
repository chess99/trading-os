"""中控技术普通股现金估值。金额为亿元人民币，股数为亿股。

运行 python3 2026-Q3.py 重新生成同目录 output。使用 --trace 输出十年轨迹。
"""
import argparse
import json
import math
from pathlib import Path


def discounted(distributions, cost_of_equity, terminal_equity=0.0):
    end_year = len(distributions)
    return (
        math.fsum(cash / (1 + cost_of_equity) ** year for year, cash in enumerate(distributions, 1))
        + terminal_equity / (1 + cost_of_equity) ** end_year
    )


def opening_balance(data):
    after_quarter_cash_paid = data["repurchase_cash_after_q3"] + data["past_cash_dividend"]
    quarter_end_liquid = data["q3_cash_equivalents"] + data["q3_current_investments"]
    group_liquid = quarter_end_liquid - after_quarter_cash_paid
    group_q3_net_use = data["h1_cash_equivalents"] + data["h1_current_investments"] - quarter_end_liquid
    parent_liquid = (
        data["h1_parent_cash"] + data["h1_parent_investments"] - data["h1_parent_cash_haircut"]
        - group_q3_net_use - after_quarter_cash_paid
    )
    legally_available = (
        data["h1_parent_legal_retained_earnings"] - data["q3_parent_legal_retained_haircut"]
        - data["past_cash_dividend"]
    )
    assert math.isclose(data["parent_statutory_earnings_reserve"], 0.5 * data["issued_shares"])
    assert data["gdr_parent_designated_cash_budget"] < parent_liquid <= group_liquid
    assert data["gdr_group_designated_cash_budget"] < group_liquid
    return {
        "group_liquid": group_liquid,
        "parent_liquid": parent_liquid,
        "restricted_group": data["gdr_group_designated_cash_budget"],
        "restricted_parent": data["gdr_parent_designated_cash_budget"],
        "parent_retained": legally_available,
        "debt": data["bank_and_lease_debt"],
        "working_capital": math.fsum(data["q3_net_trade_assets_components"]),
        "minority_interest": data["minority_interest"],
        "long_financial_investments": math.fsum(data["q3_long_financial_assets_components"]),
        "shares": data["issued_shares"] - data["treasury_shares"],
    }


def run_years(start, plan):
    prior = start
    prior_ordinary_profit = 0.0
    rows = []
    for index, legacy_sales in enumerate(plan["legacy_sales"]):
        ai_sales = plan["ai_sales"][index]
        revenue = legacy_sales + ai_sales
        gross = legacy_sales * plan["legacy_margin"][index] + ai_sales * plan["ai_margin"][index]
        sga = revenue * plan["sales_admin_rate"][index]
        earnings_before_interest = (
            gross - sga - plan["rnd"][index]
            - revenue * (plan["credit_loss_rate"] + plan["sales_tax_rate"] - plan["operating_other_cash_rate"])
        )
        working_capital = revenue * plan["working_capital_rate"][index]
        working_capital_use = working_capital - prior["working_capital"]
        capex = revenue * plan["capex_rate"]
        depreciation = revenue * plan["depreciation_rate"]
        interest = prior["debt"] * plan["cash_interest_rate"]
        tax = max(0.0, earnings_before_interest - interest) * plan["income_tax_rate"]
        ordinary_operating_profit = earnings_before_interest - interest - tax - plan["minority_annual_cash"]
        operating_cash_before_debt = ordinary_operating_profit + depreciation - capex - working_capital_use

        affiliate_support = plan["asset_and_working_capital_net_cash"][index]
        future_fund_call = plan["cash_use_for_investment_calls"][index]
        available_before_debt = prior["group_liquid"] + operating_cash_before_debt - affiliate_support - future_fund_call
        group_draw = plan["gdr_group_draw"][index]
        parent_draw = plan["gdr_parent_draw"][index]
        assert parent_draw <= group_draw <= plan["rnd"][index]
        restricted_group = max(0.0, prior["restricted_group"] - group_draw)
        restricted_parent = max(0.0, prior["restricted_parent"] - parent_draw)
        subsidiary_payable_cash = max(0.0, operating_cash_before_debt) * (1 - plan["parent_cash_capture"])
        subsidiary_current_profit = max(0.0, ordinary_operating_profit) * (1 - plan["parent_profit_share"])
        upstream = min(subsidiary_payable_cash, subsidiary_current_profit) * plan["upstream_share_of_subsidiary_surplus"]
        parent_operating_cash = (
            min(0.0, operating_cash_before_debt)
            + max(0.0, operating_cash_before_debt) * plan["parent_cash_capture"] + upstream
        )
        parent_predebt = prior["parent_liquid"] + parent_operating_cash - affiliate_support - future_fund_call
        # 资金为母公司借入并在集团口径同账。借款先补足各口径最低现金。
        financing_required = max(
            plan["minimum_group_cash"] + restricted_group - available_before_debt,
            plan["minimum_parent_cash"] + restricted_parent - parent_predebt,
        )
        debt = min(plan["refinancing_limit"], max(plan["debt_target"][index], prior["debt"] + financing_required))
        debt_movement = debt - prior["debt"]
        group_before_payout = available_before_debt + debt_movement
        parent_before_payout = parent_predebt + debt_movement
        legal_parent_profit = ordinary_operating_profit * plan["parent_profit_share"] + upstream
        legal_before_payout = prior["parent_retained"] + legal_parent_profit
        group_room = group_before_payout - plan["minimum_group_cash"] - restricted_group
        parent_room = parent_before_payout - plan["minimum_parent_cash"] - restricted_parent
        if index == 0:
            payout_budget = plan["y1_unpaid_fy26_dividend"]
        else:
            payout_budget = max(0.0, prior_ordinary_profit) * plan["new_dividend_ratio"][index - 1]

        payout = max(0.0, min(payout_budget, group_room, parent_room, legal_before_payout))
        group_liquid = group_before_payout - payout
        parent_liquid = parent_before_payout - payout
        parent_retained = legal_before_payout - payout
        assert parent_liquid <= group_liquid + 1e-9
        assert math.isclose(
            group_liquid - prior["group_liquid"],
            operating_cash_before_debt - affiliate_support - future_fund_call + debt_movement - payout,
            abs_tol=1e-9,
        )
        assert math.isclose(
            parent_liquid - prior["parent_liquid"],
            parent_operating_cash - affiliate_support - future_fund_call + debt_movement - payout,
            abs_tol=1e-9,
        )
        assert math.isclose(parent_retained - prior["parent_retained"], legal_parent_profit - payout, abs_tol=1e-9)
        last = {
            "year": index + 1,
            "legacy_sales": legacy_sales,
            "ai_sales": ai_sales,
            "revenue": revenue,
            "gross": gross,
            "gross_margin": gross / revenue,
            "rnd": plan["rnd"][index],
            "sga": sga,
            "ebit": earnings_before_interest,
            "interest": interest,
            "tax": tax,
            "ordinary_operating_profit": ordinary_operating_profit,
            "estimated_reported_net_profit": (
                ordinary_operating_profit + plan["reporting_nonoperating_income"]
            ),
            "working_capital": working_capital,
            "working_capital_use": working_capital_use,
            "capex": capex,
            "depreciation": depreciation,
            "operating_cash_before_debt": operating_cash_before_debt,
            "affiliate_support": affiliate_support,
            "fund_call": future_fund_call,
            "group_liquid": group_liquid,
            "parent_liquid": parent_liquid,
            "restricted_group": restricted_group,
            "restricted_parent": restricted_parent,
            "debt": debt,
            "upstream": upstream,
            "parent_retained": parent_retained,
            "unfunded_cash_floor": max(0.0, -group_room, -parent_room),
            "payout": payout,
        }
        rows.append(last)
        prior = last
        prior_ordinary_profit = ordinary_operating_profit
    return rows


def terminal_value(rows, start, plan, terminal):
    if any(row["unfunded_cash_floor"] > 1e-9 for row in rows):
        raise ValueError("经营资金缺口超过可续贷规模，无法建立有资金支持的终值")
    year_ten = rows[-1]
    rate = terminal["cost_of_equity"]
    growth = terminal["growth"]
    assert rate > growth
    excess_group = max(0.0, year_ten["group_liquid"] - year_ten["restricted_group"] - plan["minimum_group_cash"])
    group_after_ancillary = max(0.0, excess_group - terminal["future_obligation"] - start["minority_interest"])
    parent_room = max(0.0, year_ten["parent_liquid"] - year_ten["restricted_parent"] - plan["minimum_parent_cash"])
    repay_debt = min(year_ten["debt"], group_after_ancillary, parent_room)
    debt_continuing = year_ten["debt"] - repay_debt
    group_equity_after_debt = group_after_ancillary - repay_debt
    parent_cash_after_debt = parent_room - repay_debt
    conditional_capital_distribution = terminal["cash_recovery"] * (
        min(parent_cash_after_debt, year_ten["parent_retained"], group_equity_after_debt)
        + 0.35 * max(0.0, group_equity_after_debt - parent_cash_after_debt)
    )
    investment_proceeds = start["long_financial_investments"] * terminal["financial_asset_recovery"]
    investment_proceeds += math.fsum(row["fund_call"] for row in rows) * terminal["financial_asset_recovery"]
    capital_present_at_y10 = (
        conditional_capital_distribution + investment_proceeds
    ) / (1 + rate) ** terminal["cash_release_wait"]

    # 稳态按同一业务盈利、营运资本和产能继续，增长不得吞下已计入释放的资本。
    ebit11 = year_ten["ebit"] * (1 + growth)
    ebt11 = ebit11 - debt_continuing * plan["cash_interest_rate"]
    ordinary11 = ebt11 - max(0.0, ebt11) * plan["income_tax_rate"] - plan["minority_annual_cash"]
    net_capex11 = (year_ten["capex"] - year_ten["depreciation"]) * (1 + growth)
    extra_working_capital11 = year_ten["working_capital"] * growth
    common_cash11 = max(0.0, ordinary11 - net_capex11 - extra_working_capital11)
    accessible_parent_cash11 = common_cash11 * (
        plan["parent_cash_capture"]
        + (1 - plan["parent_cash_capture"]) * plan["upstream_share_of_subsidiary_surplus"]
    )
    sustainable_payout11 = max(0.0, min(ordinary11 * terminal["steady_payout"], common_cash11, accessible_parent_cash11))
    recurring_equity_y10 = sustainable_payout11 / (rate - growth)

    shares = start["shares"]
    terminal_equity_y5 = discounted(
        [row["payout"] / shares for row in rows[5:]],
        rate,
        (recurring_equity_y10 + capital_present_at_y10) / shares,
    )
    distributions = [row["payout"] / shares for row in rows[:5]]
    value = discounted(distributions, rate, terminal_equity_y5)
    assert math.isclose(
        value, discounted([row["payout"] / shares for row in rows], rate, (recurring_equity_y10 + capital_present_at_y10) / shares)
    )
    return {
        "value": value,
        "cost_of_equity": rate,
        "year_5_terminal_per_share": terminal_equity_y5,
        "year_5_terminal_pv_weight": terminal_equity_y5 / (1 + rate) ** 5 / value,
        "year_10_recurring_equity": recurring_equity_y10,
        "year_10_capital_equity": capital_present_at_y10,
        "year_10_debt_repaid_for_terminal": repay_debt,
        "year_10_before_haircut_cash_recovery": group_equity_after_debt,
        "long_financial_investment_recovery": investment_proceeds,
        "conditional_capital_distribution": conditional_capital_distribution,
        "year_11_net_reinvestment": net_capex11 + extra_working_capital11,
        "year_11_distributable_cash": sustainable_payout11,
        "distributions_per_share": distributions,
    }


def independent_product_value(start, config, common_plan):
    outcomes = []
    for idx, margins in enumerate(config["product_margins"]):
        product_gross = math.fsum(sales * fraction for sales, fraction in zip(config["product_sales"], margins))
        operating_profit = product_gross - config["operating_cost_after_cash_other_income"][idx]
        retained_cash = config["cash_retention_reinvestment"][idx]
        common_cash = (
            operating_profit * (1 - config["tax_rates"][idx]) - retained_cash - common_plan["minority_annual_cash"]
        )
        known_cash_left = max(
            0.0,
            start["group_liquid"] - start["restricted_group"] - common_plan["minimum_group_cash"] - start["debt"]
            - config["additional_operating_obligation"][idx] - start["minority_interest"],
        )
        sellable_financial_assets = (
            known_cash_left * config["liquid_assets_recovery"][idx]
            + start["long_financial_investments"] * config["investment_recovery"][idx]
        )
        assets_pv = sellable_financial_assets / (1 + config["discount_rate"][idx]) ** config["delay_years"][idx]
        value = (common_cash * config["normalized_multiple"][idx] + assets_pv) / start["shares"]
        outcomes.append(
            {"value": value, "gross_profit": product_gross, "operating_profit": operating_profit,
             "normalized_cash": common_cash, "assets_pv": assets_pv, "cash_multiple": config["normalized_multiple"][idx]}
        )
    return outcomes


def build(data):
    start = opening_balance(data["opening"])
    common = data["common_path"]
    plan_overrides = data["path_overrides"]
    base_rows = run_years(start, common)
    case_information = dict()
    traces = dict()
    for name, terminal in data["terminal"].items():
        plan = common | plan_overrides.get(name, {})
        rows = base_rows if name.startswith("base_") else run_years(start, plan)
        traces[name] = rows
        outcome = terminal_value(rows, start, plan, terminal)
        case_information[name] = outcome | {"yr1": rows[0], "yr5": rows[4], "yr10": rows[9]}

    low = case_information["base_low"]
    high = case_information["base_high"]
    assert low["distributions_per_share"] == high["distributions_per_share"]
    points = {label: round(case["value"], 2) for label, case in case_information.items()}
    assert 0 <= points["structural_bear"] <= points["cyclical_bear"] <= points["base_low"] <= points["base_high"] <= points["bull"]

    equity = data["opening"]
    min_recognition_strike = min(
        strike - past_dividends
        for strike, past_dividends in zip(equity["awards_initial_strike"], equity["dividends_after_each_grant"])
    )
    # 触发认款需要能够获得经济利益；全数浮出但零认款只量化股份净额的极端摊薄。
    assert max(case["year_5_terminal_per_share"] for case in case_information.values()) < min_recognition_strike
    gross_award_dilution = start["shares"] / (start["shares"] + math.fsum(equity["awards_shares"]))

    sensitivities = {}
    for label, inputs_delta in {
        "ai_gross_margin_minus_5pp": {"ai_margin": [value - 0.05 for value in common["ai_margin"]]},
        "terminal_no_capital_recovery": {},
        "working_capital_plus_3pp": {"working_capital_rate": [value + 0.03 for value in common["working_capital_rate"]]},
        "additional_affiliate_support_2_now": {
            "asset_and_working_capital_net_cash": [
                common["asset_and_working_capital_net_cash"][0] + 2,
                *common["asset_and_working_capital_net_cash"][1:],
            ]
        },
    }.items():
        new_plan = common | inputs_delta
        new_rows = run_years(start, new_plan)
        t = data["terminal"]["base_low"].copy()
        if label == "terminal_no_capital_recovery":
            t["cash_recovery"] = 0
            t["financial_asset_recovery"] = 0
        sensitivities[label] = terminal_value(new_rows, start, new_plan, t)["value"]
    sensitivities["gross_awards_no_subscription_low"] = low["value"] * gross_award_dilution
    locked_refinancing_plan = common | plan_overrides["structural_bear"] | {"refinancing_limit": start["debt"]}
    locked_refinancing_rows = run_years(start, locked_refinancing_plan)
    structural_shortfall = max(row["unfunded_cash_floor"] for row in locked_refinancing_rows)
    assert structural_shortfall > 0
    sensitivities["structural_shortfall_if_no_additional_debt"] = structural_shortfall
    return_model = {
        "schema_version": 1,
        "method": "annual_common_equity_irr_v1",
        "currency": "CNY",
        "model_as_of": data["information_cutoff"],
        "base_case_distributions_per_share": low["distributions_per_share"],
        "base_case_terminal_equity_value_range_per_share": {
            "year_5": {"low": low["year_5_terminal_per_share"], "high": high["year_5_terminal_per_share"]}
        },
    }
    summary = {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {"currency": "CNY", "low": points["base_low"], "high": points["base_high"]},
        "return_model": return_model,
        "scenarios": {
            "currency": "CNY",
            **points,
            "horizon_note": "以同一合并及母公司开账和A股股数展开。基准两端同一五年现金；结构性不利按控制份额和交付经济性永久受损；周期弱保留能力但延长回款修复；较乐观联动AI复用、公司投入和母公司现金缓冲。",
        },
        "return_model_note": data["return_model_note"],
        "opening_balance": start,
        "scenarios_summary": case_information,
        "independent_product_value": independent_product_value(start, data["cross_check"], common),
        "base_low_value_sensitivities": sensitivities,
    }
    return summary, traces


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace", type=Path, help="写出十年经营现金和母公司桥")
    args = parser.parse_args()
    script = Path(__file__)
    source = script.with_name(script.stem + "-input.json")
    output = script.with_name(script.stem + "-output.json")
    # 11元在第一年收取，第二年另有12.10元终值，按10%折现恰为20元。
    assert math.isclose(discounted([11.0, 0.0], 0.10, 12.10), 20.0)
    summary, traces = build(json.loads(source.read_text(encoding="utf-8")))
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.trace:
        args.trace.write_text(json.dumps(traces, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
