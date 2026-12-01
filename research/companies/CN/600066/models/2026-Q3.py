"""在本目录执行 python 2026-Q3.py，读取同周期输入并重建简明结果。金额单位为十亿元。"""

import json
from math import isclose
from pathlib import Path


def close(left, right):
    return isclose(left, right, rel_tol=1e-9, abs_tol=1e-9)


def discounted_dividends(distributions, rate):
    """年末股息折现。第五年末价值只包含第六年及以后真正付出的股息。"""
    pv_first = sum(cash / (1 + rate) ** t for t, cash in enumerate(distributions[:5], 1))
    terminal = sum(cash / (1 + rate) ** t for t, cash in enumerate(distributions[5:], 1))
    pv_terminal = terminal / (1 + rate) ** 5
    return pv_first + pv_terminal, terminal, pv_terminal


def opening_bridge(data, path):
    facts, assumptions = data["facts"], data["common_assumptions"]
    q3, h1 = facts["q3"], facts["h1"]
    debt = sum(q3[k] for k in ("bank_debt", "current_long_debt", "lease", "long_payable"))
    liquid = (q3["cash"] + q3["trading"] + q3["debt_investments"]
              + assumptions["current_financial_budget"] + assumptions["long_deposit_budget"]
              - assumptions["derivative_excluded_budget"])
    fund = facts["fund_commitment"]
    paid = assumptions["fund_paid_within_reported_financial_assets"]
    assert 0 <= paid <= fund
    cash = (liquid - debt - q3["minority_equity"] - assumptions["group_cash_buffer"]
            - path["additional_buffer"] - (fund - paid))
    parent = h1["parent_cash"] + h1["parent_trading"] - assumptions["parent_cash_buffer"]
    # 仲裁向香港宇通索赔。母公司仅在子公司自由现金不足时补足；支持损失单列母公司利润。
    settlement = h1["claim_eur"] * h1["reference_cny_per_eur"] * path["claim_fraction"]
    guarantee_loss = facts["guarantee_balance_oct"] * path["guarantee_loss_fraction"]
    subsidiary = cash - parent
    support = max(0, settlement + guarantee_loss - subsidiary,
                  settlement * path.get("parent_claim_funding_fraction", 0))
    fraction = path["financial_recovery"]
    securities = q3["equity_instruments"] + q3["long_financial"] - paid
    parent_securities = h1["parent_equity_instruments"] + h1["parent_long_financial"]
    assert 0 <= parent_securities <= securities
    return {
        "liquid": liquid, "debt": debt, "available_cash_before_loss": cash,
        "parent_cash": parent - support, "subsidiary_cash": subsidiary + support - settlement - guarantee_loss,
        "parent_impairment": support, "subsidiary_loss": settlement + guarantee_loss,
        "parent_asset_recovery": parent_securities * fraction + h1["parent_associates"],
        "subsidiary_asset_recovery": (securities - parent_securities) * fraction + q3["associates"] - h1["parent_associates"],
        "parent_haircut": parent_securities * (1 - fraction),
        "subsidiary_haircut": (securities - parent_securities) * (1 - fraction),
        "fund_recovery": fund * path["fund_recovery"],
        "fund_haircut": fund * (1 - path["fund_recovery"])
    }


def operating_path(data, path):
    facts, budget = data["facts"], data["common_assumptions"]
    q3 = facts["q3"]
    revenue = facts["fy25_revenue"] + q3["revenue_9m"] - q3["revenue_9m_prior"]
    observed_margin = 1 - q3["cost_9m"] / q3["revenue_9m"]
    costs = sum(budget["normalized_expense_ratios"].values())
    profits, capital, revenues = [], [], []
    for growth, adjustment, investment in zip(path["revenue_growth"], path["gross_margin_adjustments"], path["net_capital"], strict=True):
        revenue *= 1 + growth
        margin = (observed_margin + adjustment - costs) * (1 - budget["tax_rate"]) - budget["operating_minority_ratio"]
        revenues.append(revenue)
        profits.append(revenue * margin)
        capital.append(investment)
    for year in range(6, budget["projection_years"] + 1):
        early = year <= 10
        growth = path["transition_growth"][year - 6] if early else path["terminal_growth"]
        roic = path["transition_roic"] if early else path["terminal_roic"]
        incremental_profit = profits[-1] * growth
        # 当年投入与同一期间的新增利润配对。结构损伤可使经济磨损高于账面折旧。
        capital.append(incremental_profit / roic + path.get("terminal_extra_cost", 0))
        profits.append(profits[-1] + incremental_profit)
    return revenues, profits, capital


def owner_path(data, path):
    facts, budget = data["facts"], data["common_assumptions"]
    shares = facts["q3"]["shares"]
    bridge = opening_bridge(data, path)
    parent, source = bridge["parent_cash"], bridge["subsidiary_cash"]
    assert min(parent, source) >= -1e-9
    parent_legal = facts["h1"]["parent_retained"] - bridge["parent_impairment"]
    surplus_reserve = facts["h1"]["parent_reserve"]
    source_earned = -bridge["subsidiary_loss"]
    revenues, profits, capital = operating_path(data, path)
    share = path["parent_operating_share"]
    dividends, first_five = [], []
    for year, (profit, invested) in enumerate(zip(profits, capital, strict=True), 1):
        initial_cash = parent + source
        parent_interest = parent * budget["liquid_yield"]
        source_interest = source * budget["liquid_yield"]
        parent_recovery = source_recovery = parent_loss = source_loss = 0.0
        if year == budget["asset_sale_year"]:
            parent_recovery = bridge["parent_asset_recovery"]
            source_recovery = bridge["subsidiary_asset_recovery"]
            parent_loss = bridge["parent_haircut"]
            source_loss = bridge["subsidiary_haircut"]
        if year == budget["fund_recovery_year"]:
            source_recovery += bridge["fund_recovery"]
            source_loss += bridge["fund_haircut"]
        source_profit = profit * (1 - share) + source_interest - source_loss
        source_earned += source_profit
        # 集合只描述有归属的资金来源，不假设境外法人已有可派利润。
        upstream_budget = path["source_payout"] * max(0, source_profit) + path["source_release"] * source
        source += (profit - invested) * (1 - share) + source_interest + source_recovery
        upstream = max(0, min(upstream_budget, source, source_earned))
        if year <= path["upstream_block_years"]:
            upstream = 0
        source -= upstream
        source_earned -= upstream
        mother_profit = profit * share + parent_interest + upstream - parent_loss
        available_profit = max(0, min(mother_profit, parent_legal + mother_profit))
        mandatory = min(available_profit * 0.10, max(0, shares * 0.50 - surplus_reserve))
        continuing = available_profit * budget["parent_voluntary_reserve_rate"] if year <= budget["voluntary_reserve_until"] else 0
        reserve = max(mandatory, continuing)
        surplus_reserve += reserve
        parent_legal += mother_profit - reserve
        parent += (profit - invested) * share + parent_interest + upstream + parent_recovery
        requested = profit * path["target_payout"] if year <= 5 else parent
        paid = max(0, min(requested, parent, parent_legal))
        parent_legal -= paid
        parent -= paid
        assert min(parent, source) >= -1e-9
        assert close(parent + source, initial_cash + profit - invested + parent_interest + source_interest
                     + parent_recovery + source_recovery - paid)
        dividends.append(paid / shares)
        if year <= 5:
            first_five.append({"revenue": revenues[year - 1], "operating_profit": profit, "net_capital": invested,
                               "upstream": upstream, "parent_cash": parent, "source_cash": source,
                               "legal_retained": parent_legal, "dps": paid / shares})
    present, terminal, pv_terminal = discounted_dividends(dividends, path["discount_rate"])
    return {"value": present, "terminal": terminal, "terminal_share": pv_terminal / present,
            "first_five": first_five, "opening": bridge}


def operating_multiple(r, near_growth, years, g, near_roic, steady_roic):
    """正常化第1年经营利润的资本化倍数；独立估算经营资产加可回收非经营资产。"""
    multiple = sum((1 + near_growth) ** t * (1 - near_growth / near_roic) / (1 + r) ** (t + 1)
                   for t in range(years))
    year_after = (1 + near_growth) ** (years - 1) * (1 + g)
    return multiple + year_after * (1 - g / steady_roic) / (r - g) / (1 + r) ** years


def calculate(data):
    paths = data["paths"]
    base = paths["base"]
    outputs = {key: owner_path(data, path) for key, path in paths.items()}
    bounds = {key: owner_path(data, base | settings) for key, settings in data["base_bounds"].items()}
    low, high = bounds["low"], bounds["high"]
    value_range = {"low": round(low["value"], 2), "high": round(high["value"], 2), "currency": "CNY"}
    scenarios = {"currency": "CNY", "structural_bear": round(outputs["structural_bear"]["value"], 2),
                 "cyclical_bear": round(outputs["cyclical_bear"]["value"], 2),
                 "base_low": value_range["low"], "base_high": value_range["high"],
                 "bull": round(outputs["bull"]["value"], 2),
                 "horizon_note": "自2026年12月1日起按五个连续12个月测算，四种路径均折现为当日人民币普通股每股价值。结构受损压低长期毛利并承担赔付，周期偏弱延迟交付后修复，基准保留服务溢价并支付研发、质保与周转，乐观路径以新增资本支持海外复购。第六年起按母体现金、可分配利润和来源上划折现，第五年末终值另列。"}
    anchors = [scenarios[k] for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert anchors == sorted(anchors) and anchors[0] > 0
    dividends = [round(y["dps"], 8) for y in low["first_five"]]
    assert all(close(a["dps"], b["dps"]) for a, b in zip(low["first_five"], high["first_five"]))
    return_model = {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                    "model_as_of": data["as_of"], "base_case_distributions_per_share": dividends,
                    "base_case_terminal_equity_value_range_per_share": {"year_5": {
                        "low": round(low["terminal"], 8), "high": round(high["terminal"], 8)}}}
    cross = data["cross_check"]
    central = outputs["base"]
    bridge = central["opening"]
    nonoperating = sum(bridge[k] for k in ("available_cash_before_loss", "parent_asset_recovery",
                                            "subsidiary_asset_recovery", "fund_recovery"))
    earnings = central["first_five"][0]["operating_profit"]
    auxiliary = []
    for r, g, roic, growth, n in zip(cross["discount_rates"], cross["normal_growth"], cross["roic"],
                                      cross["near_growth"], cross["near_years"], strict=True):
        multiple = operating_multiple(r, growth, n, g, cross["near_roic"], roic)
        auxiliary.append({"multiple": round(multiple, 3), "value": round(
            (earnings * multiple + nonoperating) / data["facts"]["q3"]["shares"], 2)})
    sensitivities = {}
    for key, change in {"full_legal_claim": {"claim_fraction": 1},
                        "full_claim_parent_funded": {"claim_fraction": 1, "parent_claim_funding_fraction": 1}, "discount_plus_1pt": {"discount_rate": base["discount_rate"] + .01},
                        "gross_margin_minus_1pt": {"gross_margin_adjustments": [x-.01 for x in base["gross_margin_adjustments"]]},
                        "slow_upstream": {"source_payout": .20, "source_release": .05}}.items():
        sensitivities[key] = round(owner_path(data, base | change)["value"], 2)
    return {"symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": data["as_of"],
            "value_range": value_range, "scenarios": scenarios, "return_model": return_model,
            "valuation_note": "以经营利润扣净新增资本后、满足母公司现金与可分配利润双重上限的实际股息折现。基准前五年同一路径，端点改变折现率与永续增长。按正常化经营利润倍数加非经营资产复核。",
            "return_model_note": "五年逐年按普通股经营利润的89%拟派，并受母公司现金及法定利润限制。终值仅为第六年起可付股息在第五年末的现值。以22.1394亿股完全稀释普通股为分母，年末付现，股息税前，无净注销回购。",
            "base_value": round(central["value"], 2), "base_terminal_pv_share": [round(x["terminal_share"], 4) for x in (low, high)],
            "operating_multiple_cross_check": auxiliary, "sensitivities": sensitivities,
            "base_first_five_billion": [{k: round(v, 5) for k, v in year.items()} for year in central["first_five"]],
            "base_opening_billion": {k: round(v, 5) for k, v in bridge.items()},
            "scenario_profit_first_last_billion": {key: [round(val["first_five"][j]["operating_profit"], 4) for j in (0, 4)]
                                                    for key, val in outputs.items()}}


def hand_check(data):
    cash = [1] * 240
    present, terminal, _ = discounted_dividends(cash, .10)
    assert close(present, 10) and close(terminal, 10)
    assert close(operating_multiple(.10, 0, 5, 0, .20, .15), 10)
    # 对真实付款函数做手算：每年集团净利等于股本，无新增投资/资产、全归母体、零期初现金。
    sample = json.loads(json.dumps(data))
    q3 = sample["facts"]["q3"]
    for key in q3:
        q3[key] = 0
    q3.update(shares=1, revenue_9m=1, revenue_9m_prior=1, cost_9m=0)
    sample["facts"]["fy25_revenue"] = 1
    sample["facts"]["fund_commitment"] = 0
    for key in sample["facts"]["h1"]:
        sample["facts"]["h1"][key] = 0
    sample["facts"]["h1"]["parent_reserve"] = 1
    budget = sample["common_assumptions"]
    for k in ("tax_rate", "operating_minority_ratio", "liquid_yield", "parent_voluntary_reserve_rate",
              "parent_cash_buffer", "group_cash_buffer", "current_financial_budget", "long_deposit_budget",
              "derivative_excluded_budget"):
        budget[k] = 0
    budget["normalized_expense_ratios"] = {}
    flat = sample["paths"]["base"] | dict(revenue_growth=[0]*5, gross_margin_adjustments=[0]*5, net_capital=[0]*5,
                                          target_payout=1, parent_operating_share=1, transition_growth=[0]*5, terminal_growth=0)
    example = owner_path(sample, flat)
    assert close(example["value"], 10) and close(example["terminal"], 10)


if __name__ == "__main__":
    prefix = Path(__file__).with_suffix("")
    inputs = json.loads(prefix.with_name(prefix.name + "-input.json").read_text())
    hand_check(inputs)
    result = calculate(inputs)
    prefix.with_name(prefix.name + "-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
