"""迈瑞医疗普通股估值。运行 python 2026-Q3.py 生成同目录简明结果。"""

from __future__ import annotations

import json
from math import isclose
from pathlib import Path


HERE = Path(__file__).resolve().parent


def present(amounts, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(amounts, 1))


def terminal_cash_value(profit, growth, capital_return, discount):
    """第十年末，按下一年经营利润扣除维持稳态增长所需资本。"""
    assert 0 <= growth < min(discount, capital_return)
    return profit * (1 + growth) * (1 - growth / capital_return) / (discount - growth)


def allocate(profit, owner_cash, accessible, legal_pool, policy, access):
    """同一期的股息须同时满足普通股利润政策、母公司现金和法定余额。"""
    accessible += owner_cash * access
    legal_pool += profit * access
    dividend = max(0, min(policy * profit, accessible, legal_pool))
    return dividend, accessible - dividend, legal_pool - dividend


def start(facts, rules):
    # FY25 + 9M26 − 9M25。上年同期地区数据使用本期披露的同比倒推，误差来自舍入。
    regions = [facts[k + "_2025"] + facts[k + "_9m26"] - facts[k + "_9m26"] / (1 + facts[k + "_yoy"])
               for k in ("cn", "int")]
    paid = facts["diluted_shares"] * (facts["second_dividend_per_share"] + facts["third_dividend_per_share"])
    reserve = facts["parent_six_month_operating_payments"] * rules["parent_reserve_months"] / 6
    # 以H1母公司实有资金为下限估计；不补估Q3单体资金流。覆盖集团披露的全部受限款是保守扣减。
    accessible = facts["parent_cash_h1"] - paid - reserve - facts["h1_group_restricted_cash"] - facts["huitai_october_payment"]
    return regions, accessible, facts["parent_legal_profit_h1"] - paid


def project(facts, rules, case):
    regions, accessible, legal = start(facts, rules)
    sales0 = sum(regions)
    shares = facts["diluted_shares"]
    acquired_share = facts["huitai_acquired_shares"] / (facts["huitai_issued_shares"] - facts["huitai_treasury_shares"])
    acquired_profit_rate = acquired_share * 2 * facts["huitai_h1_profit_group_basis"] / sales0
    locked = 0
    rows = []
    research_spend = [sales0 * rules["rd_expensed_after_tax_share_of_sales"]] * rules["economic_rd_life"]
    for i in range(5):
        before_sales = sum(regions)
        regions = [regions[0] * (1 + case["cn_growth"][i]), regions[1] * (1 + case["int_growth"][i])]
        sales = sum(regions)
        profit = sales * (case["margin"][i] + acquired_profit_rate)
        depreciation = sales * rules["dna_share_of_sales"]
        # 公司已签建设支出在总购建预算之内。延期和缩减仅适用于超出合同的预算。
        committed = facts["h1_signed_capex"] * rules["common_share_of_group_capital"]
        weights = rules["signed_capex_first_two_year_weights"]
        capex = max(sales * case["capex_rate"], committed * weights[i] if i < len(weights) else 0)
        working = max(0, sales - before_sales) * case["working_capital_per_increment"]
        working += case["inventory_or_collection_tieup"][i]
        invested = capex - depreciation + working
        legacy_payments = rules["legacy_bonus_payment_weights"]
        bonus = facts["legacy_bonus_q3"] * rules["common_share_of_group_capital"] * legacy_payments[i] if i < len(legacy_payments) else 0
        owner_cash = profit - invested - bonus
        opening = accessible + locked
        dividend, accessible, legal = allocate(profit, owner_cash, accessible, legal, case["payout"], case["parent_access"])
        locked += owner_cash * (1 - case["parent_access"])
        assert isclose(opening + owner_cash, dividend + accessible + locked, abs_tol=1e-8)
        assert min(legal, accessible, locked) >= 0
        # 仅作增量回报分析，把已经费用化的归属普通股税后研发经济资本化，三年直线摊销。
        rd_expense = sales * rules["rd_expensed_after_tax_share_of_sales"]
        rd_net_investment = rd_expense - sum(research_spend) / len(research_spend)
        research_spend = research_spend[1:] + [rd_expense]
        rows.append(dict(sales=sales, domestic=regions[0], overseas=regions[1], profit=profit, capex=capex,
                         invested=invested, economic_investment=invested + rd_net_investment,
                         economic_profit=profit + rd_net_investment, owner_cash=owner_cash,
                         dividend=dividend, accessible=accessible, locked=locked, legal=legal))
    assert sum(row["capex"] for row in rows[:2]) >= committed
    rate = case["discount"]
    dividends = [row["dividend"] / shares for row in rows]
    # 设Y5已在母公司的富余资金可按面值取用，未上划余额按额外等待年数折回Y5。
    available_cash = accessible + locked / (1 + rate) ** case["cash_release_delay"]
    # 第六年支付后取得剩余25%权益。仅增列该批权益的经济价值和对价之差。
    purchase_year = rules["diasys_maturity_year"]
    option_cash = facts["diasys_put_pv_h1"] * (1 + rules["diasys_accretion"]) ** purchase_year
    stake_value = option_cash * case["diasys_stake_recovery"]
    purchase_net_y5 = (stake_value - option_cash) / (1 + rate) ** (purchase_year - 5)
    terminals, values, tail_weights = [], [], []
    for growth in case["mature_growth"]:
        domestic, overseas = regions
        later = []
        for j in range(1, 6):
            prev_sales = domestic + overseas
            domestic *= 1 + case["cn_growth"][-1] + (growth - case["cn_growth"][-1]) * j / 5
            overseas *= 1 + case["int_growth"][-1] + (growth - case["int_growth"][-1]) * j / 5
            sales = domestic + overseas
            profit = sales * (case["margin"][-1] + acquired_profit_rate)
            # 从现有资本强度过渡到长期竞争下的增量回报；两者是同一份新增资本的替代估计。
            book_investment = sales * (case["capex_rate"] - rules["dna_share_of_sales"])
            book_investment += max(0, sales - prev_sales) * case["working_capital_per_increment"]
            mature_investment = (sales - prev_sales) * case["margin"][-1] / case["mature_return"]
            reinvestment = book_investment * (1 - j / 5) + mature_investment * j / 5
            later.append(profit - reinvestment)
        continuing = terminal_cash_value(profit, growth, case["mature_return"], rate)
        # Y6起的可分配流量等于新产生的股东自由现金，境外部分继续承担自身汇回等待。
        remittance_factor = case["parent_access"] + (1 - case["parent_access"]) / (1 + rate) ** case["cash_release_delay"]
        tail_pv5 = continuing * remittance_factor / (1 + rate) ** 5
        terminal = (available_cash + purchase_net_y5 + present(later, rate) * remittance_factor + tail_pv5) / shares
        value = present(dividends, rate) + terminal / (1 + rate) ** 5
        terminals.append(terminal)
        values.append(value)
        tail_weights.append(tail_pv5 / shares / (1 + rate) ** 5 / value)
    alternate = [present(dividends, rate) + (rows[-1]["profit"] * pe + available_cash + purchase_net_y5) / shares / (1 + rate) ** 5
                 for pe in case["pe_check"]]
    incremental = sum(r["economic_investment"] for r in rows[1:])
    profit_change = rows[-1]["economic_profit"] - rows[0]["economic_profit"]
    return dict(value=[round(x, 2) for x in values], dividend=[round(x, 4) for x in dividends],
                year5=[round(x, 4) for x in terminals], terminal_pv_share=[round(x, 3) for x in tail_weights],
                year5_pv_share=[round(t / (1 + rate) ** 5 / v, 3) for t, v in zip(terminals, values)],
                alternate=[round(x, 2) for x in alternate], year5_revenue=round(rows[-1]["sales"], 2),
                year5_domestic=round(regions[0], 2), year5_overseas=round(regions[1], 2),
                year5_owner_cash=round(rows[-1]["owner_cash"], 2), year5_cash_value=round(available_cash, 2),
                year6_option_payment=round(option_cash, 2), year6_acquired_stake_value=round(stake_value, 2),
                five_year_capex=round(sum(r["capex"] for r in rows), 2),
                y1_to_y5_incremental_capital=round(incremental, 2),
                y1_to_y5_incremental_profit=round(profit_change, 2),
                y1_to_y5_incremental_return=round(profit_change / incremental, 3) if incremental > 0 else None)


def model(data):
    facts, rules = data["facts"], data["cash_rules"]
    paths = {name: project(facts, rules, case) for name, case in data["cases"].items()}
    base = paths["base"]
    low, high = base["value"]
    scenario_values = [paths["structural_bear"]["value"][0], paths["cyclical_bear"]["value"][0], low, high, paths["bull"]["value"][1]]
    assert min(scenario_values) >= 0 and sorted(scenario_values) == scenario_values
    assert isclose(terminal_cash_value(10, 0, 0.2, 0.1), 100)
    assert allocate(10, 8, 0, 20, 0.65, 0.5) == (4, 0, 21)
    sensitivity = {}
    for name, changes in {
        "margin_minus_2pp": {"margin": [v - 0.02 for v in data["cases"]["base"]["margin"]]},
        "intl_growth_minus_3pp": {"int_growth": [v - 0.03 for v in data["cases"]["base"]["int_growth"]]},
        "discount_plus_1pp": {"discount": data["cases"]["base"]["discount"] + 0.01}
    }.items():
        sensitivity[name] = project(facts, rules, {**data["cases"]["base"], **changes})["value"]
    output = {
        "symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": data["information_cutoff"],
        "value_range": {"low": low, "high": high, "currency": "CNY"},
        "valuation_note": "以境内外收入和扣除少数权益、富余利息的利润推算普通股现金，主法折现五年股息与其后经营现金，辅以第五年正常化盈利倍数。基准前五年共用经营路径，以长期增长2.2%至3.5%决定区间。",
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": base["dividend"],
                         "base_case_terminal_equity_value_range_per_share": {"year_5": dict(zip(("low", "high"), base["year5"]))}},
        "return_model_note": "股息按归属普通股经营利润的65%预算，并受母公司可动用现金和可分配利润约束。使用12.11799431亿股，第五年终值含其后经营现金与未分配余额的可回收价值，已付三次中期分红均排除在未来分配之外。",
        "scenarios": {"currency": "CNY", **dict(zip(("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"), scenario_values)),
                      "horizon_note": "四条路径均将未来普通股现金折回资料截止日。境内采购、境外复购、利润率、购建支出、周转、资金上划与资本成本随经营条件变化；基准两端共享五年分红。"},
        "capital_return_profile": {"annual_net_buyback_per_share": 0.0, "southbound_dividend_tax_rate": None,
                                  "note": "按A股普通股税前股息，过去一次库存股注销已计入期末股数，未来净注销预算为零。"},
        "decision_profile": data["decision_profile"], "paths": paths, "sensitivity": sensitivity,
        "opening": {"regional_ttm_sales": [round(v, 3) for v in start(facts, rules)[0]],
                    "parent_excess_cash": round(start(facts, rules)[1], 3),
                    "parent_distributable_earnings": round(start(facts, rules)[2], 3)}
    }
    return output


if __name__ == "__main__":
    data = json.loads((HERE / "2026-Q3-input.json").read_text(encoding="utf-8"))
    output = json.dumps(model(data), ensure_ascii=False, indent=2, allow_nan=False)
    (HERE / "2026-Q3-output.json").write_text(output + "\n", encoding="utf-8")
