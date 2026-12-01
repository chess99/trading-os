"""五粮液普通股模型。python 2026-Q3.py [输入JSON]；简明结果写到标准输出。"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path


def present_value(payments, rate, terminal=0):
    return sum(cash / (1 + rate) ** t for t, cash in enumerate(payments, 1)) + terminal / (1 + rate) ** len(payments)


def opening(facts, common):
    # 从最后实报中剔除回购专户。未执行部分仅按议案最低预算模拟一次。
    remaining = facts["buyback_floor"] - facts["oct_cost"]
    eligible = facts["issued"] - facts["oct_treasury"]
    price = common["buyback_remaining_execution_price"]
    assert 0 < price <= facts["buyback_price_limit"] and remaining > 0
    projected_shares = eligible - remaining / price
    parent_cash = (facts["parent_h1_cce"] - facts["old_final_dividend"]
                   - (facts["oct_cost"] - facts["h1_cost"]) - common["parent_gap_buffer"] - remaining)
    # 全负债及少数权益按账面先留足；这个上限和母公司现金取小，不叠加扣款。
    group_cap = (facts["group_q3_cce"] - facts["oct_increment_cost"] - remaining
                 - facts["group_q3_liabilities"] - facts["group_q3_nci"] - common["group_liquidity_buffer"])
    # 注销溢价通常首先冲减股本溢价。这里连已购部分也预留全额，作保守的利润容量约束。
    legal = facts["parent_h1_undistributed"] - facts["buyback_floor"]
    return dict(eligible=eligible, shares=projected_shares, remaining=remaining,
                cash=min(parent_cash, group_cap), legal=legal, parent_cash=parent_cash, group_cap=group_cap)


def ordinary_bridge(parent_cash, legal_room, retained_sub_cash, profit, reinvestment,
                    legacy_drag, sweep, interest_yield, target):
    """经营利润已扣少数股东；上划增加母公司现金和单体利润各一次。"""
    owner_fcf = profit - reinvestment - legacy_drag
    available = retained_sub_cash + owner_fcf
    # 经营缺口由合并经营缓冲承担前需先由本模型资金偿付。
    upstream = max(available, 0) * sweep
    deficit = max(-available, 0)
    sub_end = max(available, 0) - upstream
    interest = parent_cash * interest_yield
    legal_before = legal_room + upstream + interest
    cash_before = parent_cash + upstream + interest - deficit
    assert cash_before >= 0 and legal_before >= 0
    paid = min(target, legal_before, cash_before)
    cash_end, legal_end = cash_before - paid, legal_before - paid
    assert math.isclose(parent_cash + retained_sub_cash + owner_fcf + interest,
                        cash_end + sub_end + paid, abs_tol=1e-7)
    return cash_end, legal_end, sub_end, paid


def run(facts, common, p, rate, *, freeze_years=0):
    start = opening(facts, common)
    shares = start["shares"]
    cash, legal, sub = start["cash"], start["legal"], 0.0
    previous_sales = common["forecast_2026_sales"]
    previous_profit = previous_sales * p["margin"][0]
    payments, earnings, investments, balances = [], [], [], []
    for t in range(10):
        if t < 5:
            sales = p["sales"][t]
            profit = sales * p["margin"][t]
            investment = p["net_fixed"][t] + max(sales - previous_sales, 0) * p["wc_per_increment"]
            drag = p["legacy_drag"][t]
        else:
            sales = previous_sales * (1 + p["transition_growth"])
            margin = p["margin"][-1] + (p["mature_margin"] - p["margin"][-1]) * (t - 4) / 5
            profit = sales * margin
            investment = max(profit - previous_profit, 0) / p["roic"]
            drag = 0
        # 第一年先容纳2026所属年度计划，之后回归由经营与上划支持的分配。
        target = common["y1_distribution"] if t == 0 else profit * p["distribution"]
        if t >= 5:
            target += 0.15 * min(legal, cash)
        cash, legal, sub, paid = ordinary_bridge(cash, legal, sub, profit, investment, drag,
                                                0 if t < freeze_years else p["sweep"],
                                                common["parent_cash_after_tax_yield"], target)
        per_share = paid / shares
        if t == 0:
            first_part = paid * common["y1_fraction_before_buyback_completion"]
            per_share = first_part / start["eligible"] + (paid - first_part) / shares
        payments.append(per_share)
        earnings.append(profit)
        investments.append(investment)
        balances.append((cash, legal, sub))
        previous_sales, previous_profit = sales, profit
    g = p["g"]
    steady_fcf = earnings[-1] * (1 + g) * (1 - g / p["roic"]) * p["terminal_transmission"]
    # 留存现金单独按可上划部分折价及等候期估值；无本金再加同一期间收益。
    residual = (min(cash, legal) + p["cash_residual_claim"] * sub) / (1 + rate) ** common["terminal_release_delay_years"]
    terminal10 = (steady_fcf / (rate - g) + residual) / shares
    terminal5 = present_value(payments[5:], rate, terminal10)
    value = present_value(payments[:5], rate, terminal5)
    cash5, legal5, sub5 = balances[4]
    pending5 = (min(cash5, legal5) + p["cash_residual_claim"] * sub5) / (1 + rate) ** common["terminal_release_delay_years"]
    cross = [present_value(payments[:5], rate, (m * earnings[4] + pending5) / shares)
             for m in p["aux_multiple"]]
    assert math.isclose(value, present_value(payments, rate, terminal10))
    return dict(value=value, dividends=payments[:5], terminal5=terminal5, terminal_pv_share=terminal5/(1+rate)**5/value,
                operating_profit_1_5=[earnings[0],earnings[4]], incremental_capital_2_5=sum(investments[1:5]),
                parent_cash_parent_legal_sub_cash_y5=list(balances[4]), auxiliary=cross)


def model(data):
    f, c, paths = data["facts"], data["common_forecasts"], data["paths"]
    assert abs(present_value([10, 10], .1, 100) - 100) < 1e-10
    # 新增经营现金8，子留2、母收6，连初始10共实付16，法定利润约束也须守恒。
    assert ordinary_bridge(10, 12, 0, 10, 2, 0, .75, 0, 20) == (0, 2, 2, 16)
    assert ordinary_bridge(10, 2, 0, 0, 0, 0, .75, 0, 10) == (8, 0, 0, 2)
    assert f["annual_dividend_floor_2026"] == max(c["forecast_2026_net_income"] * f["dividend_floor_profit_fraction"], c["y1_distribution"])
    assert all(sum(p["legacy_drag"]) <= f["q3_other_current_liabilities"] for p in paths.values())
    lo, hi = [run(f, c, paths["base"], r) for r in paths["base"]["k"]]
    studies = {name: run(f, c, paths[name], paths[name]["k"]) for name in ("structural_bear","cyclical_bear","bull")}
    def v(result):
        return round(result["value"], 2)
    anchors = dict(structural_bear=v(studies["structural_bear"]), cyclical_bear=v(studies["cyclical_bear"]),
                   base_low=v(lo), base_high=v(hi), bull=v(studies["bull"]))
    assert list(anchors.values()) == sorted(anchors.values()) and lo["dividends"] == hi["dividends"]
    central_rate = sum(paths["base"]["k"]) / 2
    central = run(f, c, paths["base"], central_rate)
    lower_sales = {**paths["base"], "sales": [s-60 for s in paths["base"]["sales"]]}
    larger_projects = {**paths["base"], "net_fixed": [x+10 for x in paths["base"]["net_fixed"]]}
    sensitivities = {
        "conditional_midpoint_at_common_rate": v(central),
        "recurrent_sales_60_lower": v(run(f, c, lower_sales, central_rate)),
        "extra_net_build_50": v(run(f, c, larger_projects, central_rate)),
        "sweeps_frozen_first_4y": v(run(f, c, paths["base"], central_rate, freeze_years=4)),
        "purchase_at_plan_limit": v(run(f, {**c, "buyback_remaining_execution_price":f["buyback_price_limit"]},
                                         paths["base"], central_rate)),
    }
    return dict(symbol=data["symbol"], report_period=data["report_period"], information_cutoff=data["as_of"],
                value_range=None, return_model=None,
                valuation_note="监管商品新增、转销、退款和新订单现金缺少可辨认的滚动依据，温和修复只作为条件路径。",
                return_model_note="2026年度分红有存量支持，后续普通股经常收益及子公司实际到账仍无正式基准。",
                scenarios={**anchors, "base_low": None, "base_high": None, "currency":"CNY",
                           "horizon_note":"均为十年经营路径及其延续折现至资料时点的条件价值。监管商品转销和新订单尚难分离，温和修复实验不作为核心区间。"},
                conditional_anchors=anchors, conditional_recovery_model=dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                                  model_as_of=data["as_of"], base_case_distributions_per_share=[round(x,4) for x in lo["dividends"]],
                                  base_case_terminal_equity_value_range_per_share={"year_5":{"low":round(lo["terminal5"],4),"high":round(hi["terminal5"],4)}}),
                sensitivities=sensitivities,
                opening={k:round(x,4) for k,x in opening(f,c).items()},
                auxiliary_base_range=[round(lo["auxiliary"][0],2), round(hi["auxiliary"][1],2)],
                terminal_pv_shares=[round(lo["terminal_pv_share"],4),round(hi["terminal_pv_share"],4)],
                base_profit_y1_y5=lo["operating_profit_1_5"], base_net_investment_y2_y5=lo["incremental_capital_2_5"],
                scenario_paths={k:{"dividends":[round(x,3) for x in s['dividends']], "terminal5":round(s['terminal5'],2)}
                                for k,s in studies.items()})


if __name__ == "__main__":
    src = Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(model(json.loads(src.read_text())), ensure_ascii=False, indent=2))
