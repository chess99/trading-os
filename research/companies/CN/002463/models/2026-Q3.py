"""沪电股份普通股估值，除每股数据为元、股数为亿股外，金额均为人民币亿元。

运行 python 2026-Q3.py 原地更新简明结果。仅依赖同目录输入及标准库。
"""

import json
from math import isclose
from pathlib import Path


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def shareholder_value(dividends, terminal_equity_per_share, cost_of_equity):
    return present_value(dividends[:-1] + [dividends[-1] + terminal_equity_per_share],
                         cost_of_equity)


def project_operations(revenues, margins, capex, depreciation, initial_nwc, nwc_ratio, tax):
    nwc = initial_nwc
    rows = []
    assert len(revenues) == len(margins) == len(capex) == len(depreciation)
    for revenue, margin, investment, da in zip(revenues, margins, capex, depreciation):
        end_nwc = revenue * nwc_ratio
        ebit = revenue * margin
        nopat = ebit * (1 - tax)
        change_nwc = end_nwc - nwc
        fcff = nopat + da - investment - change_nwc
        rows.append(dict(revenue=revenue, ebit=ebit, nopat=nopat, capex=investment,
                         depreciation=da, nwc=end_nwc, change_nwc=change_nwc, fcff=fcff))
        nwc = end_nwc
    return rows


def advance_financing(operations, dividends, scenario, bridge, shares, data):
    cash = bridge["liquid_funds"]
    debt = bridge["gross_debt"]
    tax = data["tax_rate"]
    parent = data["parent_payment_proxy"]
    parent_cash = parent["assumed_starting_cash"]
    parent_retained_profit = parent["starting_retained_profit"]
    rows = []
    assert len(operations) == len(dividends)
    for index, (period, dividend) in enumerate(zip(operations, dividends)):
        interest = debt * scenario["debt_cost"] * (1 - tax)
        liquidity_floor = period["revenue"] * data["minimum_cash_ratio"]
        # 优先滚续或归还到期借款，再评价派息是否超出现金与融资能力。
        buyback = scenario["uncompleted_buyback_budget"] if index == 0 else 0
        available = cash + period["fcff"] - interest - buyback
        # 母公司资金预算不计未知子公司股利和未承诺的母公司新增融资。
        parent_profit = period["nopat"] * parent["operating_nopat_share"] - interest * parent["interest_share"]
        parent_retained_profit += parent_profit
        parent_cash += (parent_profit + period["depreciation"] * parent["depreciation_share"]
                        - period["capex"] * parent["capex_share"]
                        - period["change_nwc"] * parent["change_nwc_share"] - buyback)
        parent_cap = max(0, min(parent_retained_profit, parent_cash - parent["minimum_cash"]))
        desired_dividend = shares * dividend
        debt_limit = period["revenue"] * scenario["debt_limit_to_revenue"]
        dividend_cash = min(desired_dividend, parent_cap,
                            max(0, available + debt_limit - debt - liquidity_floor))
        parent_cash -= dividend_cash
        parent_retained_profit -= dividend_cash
        after_dividend = available - dividend_cash
        repay = min(debt, max(0, after_dividend - liquidity_floor))
        draw = max(0, liquidity_floor - after_dividend)
        end_debt = debt - repay + draw
        end_cash = after_dividend - repay + draw
        assert end_debt <= debt_limit + 1e-9, "经营与偿付已超出融资边界"
        assert isclose(end_cash - end_debt,
                       available - dividend_cash - debt, abs_tol=1e-9)
        rows.append(dict(interest_after_tax=interest, dividend_cash=dividend_cash,
                         distribution_per_share=dividend_cash / shares, cash=end_cash,
                         debt=end_debt, liquidity_floor=liquidity_floor, parent_cash=parent_cash,
                         profit_common=period["nopat"] - interest))
        cash, debt = end_cash, end_debt
    return rows


def tail_value(last, scenario, tax):
    revenue = last["revenue"]
    nwc = last["nwc"]
    tail = []
    assert len(scenario["tail_growth"]) == len(scenario["tail_margins"]) == len(
        scenario["tail_incremental_fixed_turnover"])
    for growth, margin, turnover in zip(scenario["tail_growth"], scenario["tail_margins"],
                                        scenario["tail_incremental_fixed_turnover"]):
        next_revenue = revenue * (1 + growth)
        next_nwc = next_revenue * scenario["nwc_ratio"]
        nopat = next_revenue * margin * (1 - tax)
        # 维持资本开支等于折旧。新增固定资本以新增营收/周转率计算。
        net_fixed_investment = (next_revenue - revenue) / turnover
        free_cash = nopat - net_fixed_investment - (next_nwc - nwc)
        tail.append(free_cash)
        revenue, nwc = next_revenue, next_nwc
    growth = scenario["perpetual_growth"]
    margin = scenario["tail_margins"][-1]
    sustainable_nopat = revenue * (1 + growth) * margin * (1 - tax)
    perpetual_reinvestment = growth / scenario["perpetual_incremental_roic"]
    rate = scenario["tail_wacc"]
    assert 0 < growth < rate and 0 < perpetual_reinvestment < 1
    enterprise = present_value(tail, rate)
    perpetuity_pv = sustainable_nopat * (1 - perpetual_reinvestment) / (rate - growth)
    perpetuity_pv /= (1 + rate) ** len(tail)
    return enterprise + perpetuity_pv, perpetuity_pv


def value_case(scenario, data, bridge):
    shares = bridge["fully_diluted_shares"]
    tax = data["tax_rate"]
    prior = data["year_2026_estimates"]
    revenue = [sum(year) for year in scenario["revenue_segments"]]
    operations = project_operations(revenue, scenario["ebit_margins"], scenario["capex"],
                                    scenario["depreciation"], bridge["operating_nwc"],
                                    scenario["nwc_ratio"], tax)
    financing = advance_financing(operations, scenario["dividends"], scenario, bridge, shares, data)
    distributions = [row["distribution_per_share"] for row in financing]
    y5_financing = financing[-1]
    y5_net_bridge = (y5_financing["cash"] - y5_financing["liquidity_floor"]
                     - y5_financing["debt"] + bridge["non_operating_investments"]
                     - bridge["minority_equity"])
    enterprise_y5, perpetuity_pv_y5 = tail_value(operations[-1], scenario, tax)
    y5_per_share = round((enterprise_y5 + y5_net_bridge) / shares, 4)
    # 方法二以无息经营权正常化的税后利润为基数，债务与多余资产只在权益桥中出现一次。
    normalized_operating_profit = revenue[-1] * scenario["tail_margins"][-1] * (1 - tax)
    multiple_y5 = (normalized_operating_profit * scenario["normalized_nopat_multiple"]
                   + y5_net_bridge) / shares
    coe = scenario["cost_of_equity"]
    value = shareholder_value(distributions, y5_per_share, coe)
    second = shareholder_value(distributions, multiple_y5, coe)
    final_nopat = operations[-1]["nopat"]
    y1_nopat = operations[0]["nopat"]
    # 同期配对。Y1 末到 Y5 末新增资本，配 Y1 到 Y5 的 NOPAT 增量。
    fixed_addition = sum(row["capex"] - row["depreciation"] for row in operations[1:])
    working_addition = operations[-1]["nwc"] - operations[0]["nwc"]
    incremental_roic = (final_nopat - y1_nopat) / (fixed_addition + working_addition)
    return dict(value=round(value, 2), y5_per_share=y5_per_share, second_value=round(second, 2),
                second_y5_per_share=round(multiple_y5, 4),
                distributions=[round(x, 6) for x in distributions],
                cost_of_equity=coe, tail_wacc=scenario["tail_wacc"],
                y5_equity_pv_share=y5_per_share / (1 + coe)**5 / value,
                perpetuity_pv_y0_share=perpetuity_pv_y5 / shares / (1 + coe)**5 / value,
                revenue=revenue, ebit_margins=scenario["ebit_margins"],
                common_profit=[round(row["profit_common"], 2) for row in financing],
                capex=scenario["capex"], depreciation=scenario["depreciation"],
                fcff=[round(row["fcff"], 2) for row in operations],
                ending_nwc=[round(row["nwc"], 2) for row in operations],
                ending_debt=[round(row["debt"], 2) for row in financing],
                ending_parent_cash=[round(row["parent_cash"], 2) for row in financing],
                terminal_equity_bridge=round(y5_net_bridge, 2),
                incremental_roic_y1_to_y5=round(incremental_roic, 4),
                y1_y5_net_capital_delta=round(fixed_addition + working_addition, 2),
                prior_year_revenue=prior["revenue"])


def build_bridge(data):
    q3 = data["facts"]["q3"]
    options = data["facts"]["options"]
    assert q3["registered_shares"] + options["post_q3_registered_shares"] == data["facts"]["nov6_registered_shares"]
    share_count = (data["facts"]["nov6_registered_shares"] + options["remaining_first_window_after_nov6"]
                   + options["other_windows"]) / 1e8
    treasury_cash = data["facts"]["executed_buyback_cash"]
    # 临时库存股按未来转授/再售全额回到分母。回购支出扣除，未来转授/出售收款取零。
    options_cash = options["post_q3_registered_shares"] * options["strike_price"] / 1e8
    long_deposits = data["facts"]["h1_long_deposits_assumed_at_q3"]
    q3_nwc = (q3["receivables"] + q3["notes_receivable"] + q3["receivables_financing"]
              + q3["prepayments"] + q3["inventory"] - q3["payables"]
              - q3["notes_payable"] - q3["contract_liabilities"]
              + data["facts"]["h1_q3_engineering_payable_proxy"])
    q3_liquid = q3["cash"] + q3["current_time_deposits"] + long_deposits
    gross_debt = q3["short_debt"] + q3["long_debt"] + q3["current_noncurrent_liabilities"]
    prior = data["year_2026_estimates"]
    q4_nwc = prior["revenue"] * prior["exit_operating_nwc_ratio"]
    q4_ebit = (prior["revenue"] - q3["ytd_revenue"]) * prior["q4_ebit_margin"]
    q4_fcfe = (q4_ebit * (1 - data["tax_rate"]) + prior["q4_depreciation"]
               - prior["q4_capex"] - (q4_nwc - q3_nwc) - prior["q4_after_tax_interest"])
    elapsed_fraction = prior["q4_days_elapsed"] / prior["q4_days"]
    return dict(fully_diluted_shares=share_count,
                liquid_funds=q3_liquid - treasury_cash + options_cash + q4_fcfe * elapsed_fraction,
                gross_debt=gross_debt,
                operating_nwc=q3_nwc + (q4_nwc - q3_nwc) * elapsed_fraction,
                q3_liquid_before_post_period=q3_liquid, q3_operating_nwc=q3_nwc,
                estimated_partial_q4_fcfe=q4_fcfe * elapsed_fraction,
                non_operating_investments=q3["non_operating_equity_investments"] *
                data["non_operating_investment_recovery"],
                minority_equity=q3["minority_equity"])


def sensitivities(data, bridge, cases):
    shifts = {}
    for name in ("base_low", "base_high"):
        case = data["cases"][name]
        lower_terminal_margins = [margin - 0.02 for margin in case["tail_margins"]]
        higher_rate = value_case(dict(case, tail_wacc=case["tail_wacc"] + 0.01,
                                      cost_of_equity=case["cost_of_equity"] + 0.01), data, bridge)
        lower_margin = value_case(dict(case, tail_margins=lower_terminal_margins), data, bridge)
        shifts[name] = dict(higher_both_rates=higher_rate["value"],
                            lower_tail_margin=lower_margin["value"])
    return shifts


def verify_hand_calculation():
    assert isclose(shareholder_value([1.0] * 5, 10.0, 0.1), 10.0, abs_tol=1e-12)
    one_year = project_operations([120], [0.20], [10], [6], 20, 0.20, 0.25)
    assert isclose(one_year[0]["fcff"], 10.0, abs_tol=1e-12)


def main():
    current = Path(__file__)
    data = json.loads(current.with_name("2026-Q3-input.json").read_text())
    verify_hand_calculation()
    bridge = build_bridge(data)
    cases = {name: value_case(scenario, data, bridge)
             for name, scenario in data["cases"].items()}
    low, high = cases["base_low"], cases["base_high"]
    assert low["distributions"] == high["distributions"]
    assert low["y5_per_share"] < high["y5_per_share"]
    assert low["value"] == round(shareholder_value(low["distributions"], low["y5_per_share"],
                                                  low["cost_of_equity"]), 2)
    assert high["value"] == round(shareholder_value(low["distributions"], high["y5_per_share"],
                                                   high["cost_of_equity"]), 2)
    sequence = [case["value"] for case in cases.values()]
    assert sequence == sorted(sequence) and sequence[0] >= 0
    return_model = dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                        model_as_of=data["information_cutoff"],
                        base_case_distributions_per_share=low["distributions"],
                        base_case_terminal_equity_value_range_per_share=dict(
                            year_5=dict(low=low["y5_per_share"], high=high["y5_per_share"])))
    result = dict(symbol=data["symbol"], report_period=data["report_period"],
                  value_range=dict(low=low["value"], high=high["value"], currency="CNY"),
                  return_model=return_model,
                  scenarios=dict(currency="CNY", **{k: v["value"] for k, v in cases.items()},
                                 horizon_note=data["scenario_note"]),
                  return_model_note=data["return_model_note"], capital_bridge=bridge,
                  cases=cases, sensitivities=sensitivities(data, bridge, cases))
    current.with_name("2026-Q3-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
