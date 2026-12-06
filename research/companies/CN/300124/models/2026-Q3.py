#!/usr/bin/env python3
"""汇川技术普通股价值。金额和股本分别以人民币十亿元、十亿股计。"""

from copy import deepcopy
import json
from math import isclose
from pathlib import Path


def pv(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def dividend_gate(target, group_cash, parent_cash, legal_profit, parent_floor):
    return max(0, min(target, group_cash, parent_cash - parent_floor, legal_profit))


def owner_opening(financial, joint_owner):
    joint_external = 1 - financial["joint_held"] / financial["joint_shares"]
    q3_liquid = sum(financial["deposits"]) - financial["restricted"]
    liquid = q3_liquid - joint_external * financial["joint_liquid"] - financial["other_minority_cash"]
    debt = sum(financial["debt"]) - joint_external * financial["joint_debt"]
    adjustment = financial["joint_held"] / financial["joint_shares"] - joint_owner
    joint_paid = (financial["joint_held"] / joint_owner - financial["joint_shares"]) * financial["joint_strike"]
    liquid += joint_owner * joint_paid - adjustment * financial["joint_liquid"]
    debt -= adjustment * financial["joint_debt"]
    working_capital = (
        sum(financial["group_current_assets"]) - sum(financial["group_operating_liabilities"])
        - (1 - joint_owner) * financial["joint_working_capital"]
    )
    post_q3_buyback = financial["buyback_total_nov"] - financial["buyback_q3"]
    liquid -= post_q3_buyback
    liquid -= joint_owner * financial["joint_buyback_confirmed"]
    senior_claim = financial["group_legacy_provision"] - (1 - joint_owner) * financial["joint_legacy_provision"]
    excess = liquid - debt - financial["operating_floor"] - senior_claim
    book_investments = sum(financial["nonop_investments"]) - financial["outside_partnership_claim"]
    assert excess > 0 and book_investments > 0 and post_q3_buyback >= 0
    return excess, working_capital, book_investments, post_q3_buyback, liquid, debt


def stock_cash(financial, case, year, assessment, inventory):
    def qualification(actual, target):
        if actual >= target:
            return 1.0
        return 0.95 if actual >= 0.9 * target else 0.0

    awards = []
    if year <= 3:
        awards.append((financial["legacy_awards"][year - 1] * case["legacy_fraction"], financial["legacy_strike"]))
    if year <= 4:
        fraction = qualification(assessment, financial["plan8_hurdles"][year - 1]) / 4
        awards.append((financial["plan8_restricted"] * fraction * case["restricted_fraction"], financial["plan8_grant"]))
        awards.append((financial["plan8_option"] * fraction * case["option_fraction"], financial["plan8_strike"]))
    transferable = max(0, inventory - financial["treasury_proposed_cancel"])
    transferred = min(transferable, sum(number for number, _ in awards))
    paid = sum(number * strike for number, strike in awards)
    return sum(number for number, _ in awards), transferred, paid


def project(financial, case):
    joint_owner = financial["joint_held"] / (financial["joint_shares"] + case["joint_issue_fraction"] * financial["joint_awards"])
    cash, working_capital, book, buyback, liquid, opening_debt = owner_opening(financial, joint_owner)
    opening_cash = cash
    parent_cash = financial["parent_cash_after_debt_h1_proxy"] - buyback
    parent_profit = financial["parent_distributable_q3"]
    statutory_reserve = financial["parent_statutory_reserve_q3"]
    revenue = financial["initial_sales"][:]
    assets = financial["initial_fixed_capital"][:]
    reserve = financial["operating_floor"]
    borrowed = 0.0
    shares = financial["registered_nov"]
    inventory = financial["treasury_nov"]
    assessed_profit = financial["initial_plan8_assessment"]
    initial_economic_capital = sum(a * w for a, w in zip(assets, (1, joint_owner, 1))) + working_capital + reserve
    years = []
    for year in range(1, 11):
        # 6–10年将增速收敛至分部成熟假设。毛利率延续第五年状态。
        position = min(year - 1, 4)
        growth = case["growth"][position]
        if year > 5:
            growth = [initial + (terminal - initial) * (year - 5) / 5
                      for initial, terminal in zip(growth, case["year10_growth"])]
        net_price = case["net_price_change"][position]
        if year > 5:
            net_price = [change * (10 - year) / 5 for change in net_price]
        last_revenue = revenue
        revenue = [previous * (1 + volume) * (1 + price)
                   for previous, volume, price in zip(last_revenue, growth, net_price)]
        owner_weights = [1.0, joint_owner, 1.0]
        attributed_revenue = sum(sales * weight for sales, weight in zip(revenue, owner_weights))
        operating_margin = [
            gross - cost for gross, cost in zip(case["gross_margin"][position], case["cash_expense"])
        ]
        ebit = [sales * margin for sales, margin in zip(revenue, operating_margin)]
        nopat = [(profit - max(profit, 0) * financial["cash_tax"]) * weight
                 for profit, weight in zip(ebit, owner_weights)]
        other_minority = financial["other_minority_annual_nopat"]
        earnings = sum(nopat) - other_minority
        depreciation = [base * financial["depreciation_rate"] for base in assets]
        completion = case["completion"][year - 1] if year <= len(case["completion"]) else [0.0, 0.0, 0.0]
        net_fixed = [
            max(sales - prior, 0.0) * investment + project_payment
            for sales, prior, investment, project_payment in zip(revenue, last_revenue, case["fixed_intensity"], completion)
        ]
        capex = [dep + growth_capex for dep, growth_capex in zip(depreciation, net_fixed)]
        owner_depreciation = sum(dep * weight for dep, weight in zip(depreciation, owner_weights))
        owner_capex = sum(capital * weight for capital, weight in zip(capex, owner_weights))
        assets = [last + addition for last, addition in zip(assets, net_fixed)]
        # 慢回款和积货以周转余额反映，信用和跌价损失以费用率反映。
        new_wc = sum(sales * weight * ratio for sales, weight, ratio in
                     zip(revenue, owner_weights, case["working_capital"][position]))
        new_reserve = max(financial["operating_floor"], attributed_revenue * case["operating_cash_ratio"])
        delta_wc = new_wc - working_capital
        delta_reserve = new_reserve - reserve
        fcfe = earnings + owner_depreciation - owner_capex - delta_wc - delta_reserve
        assert isclose(fcfe, earnings - sum(k * w for k, w in zip(net_fixed, owner_weights)) - delta_wc - delta_reserve)
        vested, treasury_transfer, issue_cash = stock_cash(financial, case, year, assessed_profit, inventory)
        shares += vested - treasury_transfer
        inventory -= treasury_transfer
        assert inventory >= 0 and shares > inventory
        # 用分部正常经营利润近似下一考核年度的剔除联合动力扣非归母。
        assessed_profit = nopat[0] + nopat[2] - other_minority - financial["assessment_adjustment"]
        retained_interest = max(cash, 0) * financial["liquid_after_tax_yield"]
        credit_interest = borrowed * case["credit_rate"]
        joint_buyback = joint_owner * (case["joint_buyback_total"] - financial["joint_buyback_confirmed"]) if year == 1 else 0.0
        assert joint_buyback >= 0
        available = cash + fcfe + retained_interest + issue_cash - credit_interest - joint_buyback
        draw = min(max(-available, 0), max(case["credit_limit"] - borrowed, 0))
        repay = min(borrowed, max(available - 0.5, 0))
        borrowed += draw - repay
        available += draw - repay

        # 上划、母体经营现金与子公司支持均属于集团既有现金的内部移动。
        parent_operating_profit = max(0.0, nopat[0] * financial["mother_share_operating_profit"])
        parent_operating_cash = parent_operating_profit * case["parent_cash_conversion"]
        upstream = max(0, nopat[0] - parent_operating_profit) * case["upstream_share"]
        support = case["parent_support"][year - 1] if year <= len(case["parent_support"]) else 0.0
        parent_available = parent_cash + parent_operating_cash + upstream + issue_cash - support
        parent_profit += parent_operating_profit + upstream
        add_reserve = min(max(shares * 0.5 - statutory_reserve, 0), max(parent_operating_profit + upstream, 0) * 0.1)
        statutory_reserve += add_reserve
        parent_profit -= add_reserve
        target = max(0, earnings * case["payout"])
        if year == 1:
            target = max(target, financial["interim_dividend"] * (financial["registered_nov"] - financial["treasury_nov"]))
        dividend = dividend_gate(target, available, parent_available, parent_profit, financial["parent_floor"])
        cash = available - dividend
        parent_cash = parent_available - dividend
        parent_profit -= dividend
        if cash < -1e-9 or parent_cash < -1e-9:
            raise ValueError(f"第{year}年出现未覆盖现金缺口")
        assert isclose(cash + dividend, available)
        assert isclose(parent_cash + dividend, parent_available)
        economic_capital = sum(k * w for k, w in zip(assets, owner_weights)) + new_wc + new_reserve
        years.append(dict(
            year=year, sales=revenue, volume_growth=growth, net_price_change=net_price,
            gross_margin=case["gross_margin"][position], owner_nopat=earnings,
            capex=owner_capex, da=owner_depreciation, delta_nwc=delta_wc, delta_floor=delta_reserve,
            fcfe=fcfe, economic_capital=economic_capital, cash=cash, borrowed=borrowed, draw=draw,
            issue_cash=issue_cash, joint_buyback_remaining_cash=joint_buyback,
            shares=shares, treasury=inventory, parent_cash=parent_cash,
            parent_profit=parent_profit, dividend=dividend, dividend_per_share=dividend / (shares - inventory),
        ))
        working_capital, reserve = new_wc, new_reserve

    rate, growth, incremental_roic = case["discount"], case["terminal_growth"], case["terminal_roic"]
    assert 0 <= growth < min(rate, incremental_roic)
    steady_nopat = years[-1]["owner_nopat"] * (1 + growth)
    steady_reinvestment = steady_nopat * growth / incremental_roic
    operating_terminal_10 = (steady_nopat - steady_reinvestment) / (rate - growth)
    realizable_investments = book * case["investment_recovery"]
    diluted_terminal_10 = years[-1]["shares"]  # 未证明尚存库存股将注销，终值采用已发行分母
    cash_claim_at_10 = years[-1]["cash"] * case["cash_realization"] - years[-1]["borrowed"]
    terminal_10 = (operating_terminal_10 + cash_claim_at_10 + realizable_investments) / diluted_terminal_10
    cash_flows = [row["dividend_per_share"] for row in years]
    terminal_5 = pv(cash_flows[5:-1] + [cash_flows[-1] + terminal_10], rate)
    value = pv(cash_flows[:4] + [cash_flows[4] + terminal_5], rate)
    assert isclose(value, pv(cash_flows[:-1] + [cash_flows[-1] + terminal_10], rate))
    capital_change = years[4]["economic_capital"] - years[0]["economic_capital"]
    paired_return = ((years[4]["owner_nopat"] - years[0]["owner_nopat"]) / capital_change if capital_change > 0 else None)
    return dict(
        value=value, discount=rate, terminal_5=terminal_5, distributions=cash_flows[:5],
        terminal_pv_share=terminal_10 / (1 + rate) ** 10 / value, opening_cash=opening_cash,
        joint_owner=joint_owner, q3_to_nov_buyback=buyback, liquid=liquid, opening_debt=opening_debt,
        book_investments=book, initial_economic_capital=initial_economic_capital, paired_return=paired_return,
        y10_operating_terminal=operating_terminal_10, y10_cash_claim=cash_claim_at_10,
        y10_financial_investments=realizable_investments, y10_reinvestment=steady_reinvestment,
        years=years,
    )


def steady_earnings_projection(model, multiple, realized_investments):
    # 正常化利润倍数不沿用主法长期增速，倍数差体现稳态研发、周转和资金需求。
    year_2 = model["years"][1]
    earnings_value = year_2["owner_nopat"] * multiple / (1 + model["discount"]) ** 2
    net_financial = model["opening_cash"] + model["book_investments"] * realized_investments
    return (earnings_value + net_financial) / model["years"][4]["shares"]


def solve(data):
    financial = data["financial"]
    base = data["cases"]["base"]
    cases = {name: project(financial, case) for name, case in data["cases"].items() if name != "base"}
    for endpoint, terms in data["base_endpoint_terms"].items():
        cases[endpoint] = project(financial, {**base, **terms})
    low, high = cases["base_low"], cases["base_high"]
    assert low["distributions"] == high["distributions"]
    names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    values = [round(cases[name]["value"], 2) for name in names]
    assert values == sorted(values) and values[0] >= 0
    output = {key: data[key] for key in ("symbol", "report_period", "valuation_note", "return_model_note")}
    output["value_range"] = dict(low=values[2], high=values[3], currency="CNY")
    output["scenarios"] = dict(zip(names, values), currency="CNY", horizon_note=data["horizon_note"])
    output["return_model"] = dict(
        schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
        model_as_of=data["information_cutoff"], base_case_distributions_per_share=low["distributions"],
        base_case_terminal_equity_value_range_per_share={"year_5": {"low": low["terminal_5"], "high": high["terminal_5"]}},
    )
    output["auxiliary"] = {
        key: steady_earnings_projection(model, data["auxiliary_multiples"][key], base["investment_recovery"])
        for key, model in (("low", low), ("high", high))
    }
    midpoint_case = {**base, **data["base_endpoint_terms"]["base_low"]}
    midpoint_case.update(discount=(low["discount"] + high["discount"]) / 2,
                         terminal_growth=sum(terms["terminal_growth"] for terms in data["base_endpoint_terms"].values()) / 2,
                         terminal_roic=sum(terms["terminal_roic"] for terms in data["base_endpoint_terms"].values()) / 2)
    midpoint = project(financial, midpoint_case)["value"]
    weaker_automation = deepcopy(midpoint_case)
    weaker_automation["gross_margin"] = [[row[0] - 0.02, row[1], row[2]] for row in base["gross_margin"]]
    slower_automotive_collection = deepcopy(midpoint_case)
    slower_automotive_collection["working_capital"] = [[row[0], row[1] + 30 / 365, row[2]] for row in base["working_capital"]]
    paused_upstream = {**midpoint_case, "upstream_share": 0.0, "cash_realization": 0.75}
    h = data["conditional_h_issue"]
    h_net_proceeds = midpoint * h["offer_fraction_of_model_value"] * h["new_shares_fraction"] * (1 - h["fees"])
    output["sensitivities"] = dict(
        base_center=midpoint, automation_permanent_2pp_gm_loss=project(financial, weaker_automation)["value"],
        auto_extra_30_days_ar=project(financial, slower_automotive_collection)["value"],
        sub_upstream_pause_and_cash_haircut=project(financial, paused_upstream)["value"],
        h_issue_proceeds_realization=(midpoint + h_net_proceeds) / (1 + h["new_shares_fraction"]),
        h_issue_half_proceeds_recoverable=(midpoint + h_net_proceeds * 0.5) / (1 + h["new_shares_fraction"]),
    )
    output["paths"] = {
        name: {**{key: value for key, value in path.items() if key != "years"},
               "years": [path["years"][year - 1] for year in (1, 2, 3, 4, 5, 10)]}
        for name, path in cases.items()
    }
    return output


def hand_check():
    # 10/1.1+121/1.1²=19.0909。测试与正式估值使用同一函数。
    assert isclose(pv([10, 121], 0.10), 10 / 1.1 + 100)
    assert dividend_gate(8, 10, 5, 6, 2) == 3


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    inputs = json.loads((here / "2026-Q3-input.json").read_text())
    hand_check()
    (here / "2026-Q3-output.json").write_text(json.dumps(solve(inputs), ensure_ascii=False, indent=2) + "\n")
