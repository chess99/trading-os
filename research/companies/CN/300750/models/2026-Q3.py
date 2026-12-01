"""宁德时代普通股模型。运行 python 2026-Q3.py，标准输出为本期简明结果。"""
import json
from math import isclose
from pathlib import Path


def allocate_statutory_reserve(retained, reserve, registered, profit):
    eligible = max(0, profit + min(0, retained))
    addition = min(eligible * .10, max(0, registered * .50 - reserve))
    return retained + profit - addition, reserve + addition, addition


def liquidate_investment(cost, recovery, fee_rate, tax_rate=.25):
    proceeds = cost * recovery
    fees = proceeds * fee_rate
    gain = proceeds - fees - cost
    tax = max(0, gain) * tax_rate
    return proceeds - fees - tax, gain - tax, fees, tax


def opening_bridge(facts, policy):
    debt = sum(facts["q3_" + key] for key in (
        "short_debt", "current_maturities", "long_debt", "bonds", "leases"
    ))
    liquid = (facts["q3_cash_equivalents"] + facts["q3_trading_assets"]
              + facts["q3_derivative_assets"] - facts["q3_derivative_debt"]
              - debt - facts["q3_long_payable"] - policy["operating_cash_reserve"])
    ordinary_fraction = facts["q3_parent_equity"] / facts["q3_total_equity"]
    investment_cost = facts["q3_other_equity"] + facts["q3_other_financial_assets"]
    net_proceeds, _, _, _ = liquidate_investment(investment_cost, policy["portfolio_recovery"],
                                                  policy["additional_sale_fee_rate"])
    investment_value = net_proceeds * ordinary_fraction
    paid_after_period = sum(
        trade["shares"] * trade["average_cny"] / 1e9 for trade in facts["actual_repurchases"]
        if trade["date"] > facts["period_end"]
    )
    pending = sum(trade["shares"] for trade in facts["actual_repurchases"])
    accrued_cost = sum(trade["shares"] * trade["average_cny"] / 1e9 for trade in facts["actual_repurchases"])
    registered = facts["registered_a"] + facts["registered_h"]
    current_eligible = registered - pending - facts["employee_treasury"]
    fully_diluted = current_eligible + facts["employee_treasury"] + sum(facts["outstanding_options"])
    assert fully_diluted == registered - pending + sum(facts["outstanding_options"])
    # 期后成交由上市母公司付款。员工库存按可重新归属处理，不预认受让款。
    cash = liquid * ordinary_fraction
    return dict(parent=cash * policy["parent_cash_share"] - paid_after_period,
                subsidiaries=cash * (1 - policy["parent_cash_share"]),
                portfolio=investment_value, gross_debt=debt, eligible=current_eligible,
                diluted=fully_diluted, pending=pending, paid_after_period=paid_after_period,
                accrued_cost=accrued_cost, conditional_repurchase=max(0, facts["repurchase_minimum"] - accrued_cost))


def operating_path(path):
    for i, volume in enumerate(path["volume_gwh"]):
        profit = volume * path["profit_cny_per_wh"][i] + path["other_profit_bn"][i]
        plant = volume * path["net_plant_cny_per_wh"][i]
        working = volume * path["working_capital_cny_per_wh"][i]
        net_investment = plant + working + path["additional_capital_bn"][i]
        yield profit, net_investment


def five_years(facts, policy, opening, path):
    parent, subs = opening["parent"], opening["subsidiaries"]
    capital = facts["h1_parent_retained"] - facts["h1_dividend_budget"]
    registered = (facts["registered_a"] + facts["registered_h"]) / 1e9
    reserve = facts["h1_parent_reserve"]
    fraction, cash_yield = policy["parent_operating_share"], policy["net_cash_yield"]
    shares = opening["diluted"] / 1e9
    cashflows, earnings, investments = [], [], []
    for year, (profit, net_investment) in enumerate(operating_path(path), 1):
        old_parent, old_subs = parent, subs
        financing_income = (parent + subs) * cash_yield
        free = profit - net_investment
        # 母子按经济归属分配净投入。子公司仅汇当期可付利润与现金的交集。
        remittance = min(max(0, free * (1-fraction)), profit * (1-fraction),
                         max(0, subs * (1+cash_yield) + free * (1-fraction))) * path["remit_fraction"]
        parent_profit = profit * fraction + remittance + parent * cash_yield
        capital, reserve, statutory = allocate_statutory_reserve(capital, reserve, registered, parent_profit)
        parent = parent * (1+cash_yield) + free * fraction + remittance
        subs = subs * (1+cash_yield) + free * (1-fraction) - remittance
        # 已批准方案的下限差额占用生效期内的母公司资金。未知价格之下采用
        # 公允价值成交的中性约定，未来股数和本金等值互抵，不预认任何增厚。
        earmark = opening["conditional_repurchase"] if year == 1 else 0
        paid = min(profit * path["payout"], max(0, capital), max(0, parent - earmark))
        parent -= paid
        capital -= paid
        assert min(parent, subs, capital) >= -1e-9
        assert isclose(parent + subs + paid, old_parent + old_subs + financing_income + free, abs_tol=1e-8)
        cashflows.append(paid / shares)
        earnings.append(profit)
        investments.append(net_investment)
    return cashflows, earnings, investments, parent, subs


def future_operating_value(earnings, path):
    """在第五年末计价。第六至十年显性增长后，稳态每一元增长均留存相应资本。"""
    rate, steady = path["discount_rate"], path["perpetual_growth"]
    growth = path["transition_growth"]
    value = 0
    for t, (change, returns) in enumerate(zip(growth, path["transition_incremental_return"], strict=True), 1):
        earnings *= 1 + change
        next_growth = growth[t] if t < len(growth) else steady
        value += earnings * (1 - next_growth / returns) / (1+rate)**t
    earnings *= 1 + steady
    normal_fcf = earnings * (1 - steady/path["stable_incremental_return"])
    return value + normal_fcf / (rate-steady) / (1+rate)**len(growth)


def present_value(dividends, terminal, rate):
    return sum(cash/(1+rate)**t for t, cash in enumerate(dividends, 1)) + terminal/(1+rate)**len(dividends)


def evaluate(facts, policy, opening, path):
    distributions, earnings, capex, parent, subs = five_years(facts, policy, opening, path)
    rate = path["discount_rate"]
    shares = opening["diluted"] / 1e9
    cash_factor = (1+policy["net_cash_yield"])/(1+rate)
    upstream_factor = cash_factor**policy["upstream_delay_years"]
    # 第五年余款先分母子。母现金次年形成股息，子公司多等汇款期；成熟业务未来产生的
    # 子公司现金按相同汇款时差计价。金融投资按预计兑现年限折现，不与归母经营利润重复。
    cash_at_five = (parent * cash_factor + subs * cash_factor * upstream_factor
                    + opening["portfolio"] / (1+rate)**policy["terminal_portfolio_delay_years"])
    operating_factor = policy["parent_operating_share"] + (1-policy["parent_operating_share"])*upstream_factor
    operating = future_operating_value(earnings[-1], path) * operating_factor
    terminal = (cash_at_five + operating) / shares
    pv = present_value(distributions, terminal, rate)
    auxiliary = [
        present_value(distributions, (cash_at_five + multiple * earnings[-1] * operating_factor) / shares, rate)
        for multiple in policy["aux_terminal_pe"]
    ]
    return dict(value=round(pv, 2), year_5=round(terminal, 2),
                dividends=[round(d, 4) for d in distributions],
                year5_value_pv_fraction=round(terminal / (1+rate)**5 / pv, 4),
                earnings_bn=[round(v, 3) for v in earnings], investment_bn=[round(v, 3) for v in capex],
                incremental_return=round((earnings[-1]-earnings[0])/sum(capex[1:]), 4),
                auxiliary=[round(v, 2) for v in auxiliary],
                implied_operating_multiple=round(operating/operating_factor/earnings[-1], 2))


def calculate(data):
    facts, policy = data["actuals"], data["budget"]
    opening = opening_bridge(facts, policy)
    paths = data["paths"]
    values = {name: evaluate(facts, policy, opening, path) for name, path in paths.items()}
    calls = [facts["fund_commitment_usd_bn"] * facts["usd_cny"] * w for w in policy["fund_call_weights"]]
    for path in paths.values():
        assert all(fund <= budget for fund, budget in zip(calls, path["additional_capital_bn"]))
    base = values["base"]
    anchors = {key: values[key]["value"] for key in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")}
    assert list(anchors.values()) == sorted(anchors.values()) and anchors["structural_bear"] > 0
    assert values["base_low"]["dividends"] == base["dividends"] == values["base_high"]["dividends"]
    assert isclose(future_operating_value(12, dict(discount_rate=.1, perpetual_growth=0,
        transition_growth=[0]*5, transition_incremental_return=[.15]*5, stable_incremental_return=.15)), 120)
    assert isclose(present_value([5]*5, 100, .05), 100)
    holder = dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                  model_as_of=data["information_cutoff"], base_case_distributions_per_share=base["dividends"],
                  base_case_terminal_equity_value_range_per_share={"year_5": {
                      "low": values["base_low"]["year_5"], "high": values["base_high"]["year_5"]}})
    # 同一正式模型的单位盈利压力：每Wh少0.005元，后续资本、股数、折现率不变。
    pressure = {**paths["base"], "profit_cny_per_wh": [v - .005 for v in paths["base"]["profit_cny_per_wh"]]}
    stressed = evaluate(facts, policy, opening, pressure)
    return dict(symbol=data["symbol"], report_period=data["report_period"], information_cutoff=data["information_cutoff"],
        value_range=dict(low=anchors["base_low"], high=anchors["base_high"], currency="CNY"),
        valuation_note="以动力与储能销量、单位归母经营利润及新增资本推算可分配现金。基准末年出货1,660 GWh，每Wh赚0.061元；第六至十年利润增速由7%降到3%，长期增长2%—3%、权益成本9%—10%。第五年正常经营利润倍数作辅助核验。",
        return_model=holder, return_model_note="未来五个十二个月的现金股息以归母经营利润的47%为预算，支付额受母公司资金和可分配利润约束。期末扣除已分配股息，剩余现金按预计可支付时间折现，另计第六年以后扣足再投资的经营现金。A、H均按同一完全稀释普通股数计量，回购不计入持有人现金股息。",
        scenarios=dict(currency="CNY", **anchors, horizon_note="均为2026年12月1日人民币每股现值。结构性不利假设客户转单、单位利润永久降低；周期性弱假设两年延迟提货及回款，随后恢复；基准在同一经营路径上改变长期增长和权益成本；较乐观假设海外厂较快通过认证并承担更多新增投资。各路径共用起始股本、净金融权益和母公司支付规则。"),
        economic_shares=opening["eligible"], diluted_shares=opening["diluted"],
        bridge_bn={key:round(opening[key],4) for key in ("parent","subsidiaries","portfolio","gross_debt","paid_after_period","conditional_repurchase","accrued_cost")},
        fund_calls_bn=[round(v,3) for v in calls], paths=values,
        sensitivity=dict(unit_profit_minus_0_005_per_wh=stressed["value"]))


if __name__ == "__main__":
    source = Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(calculate(json.loads(source.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2, allow_nan=False))
