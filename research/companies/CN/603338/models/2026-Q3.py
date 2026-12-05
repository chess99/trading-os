"""浙江鼎力普通股现金分配及终值。金额为人民币百万元，股数为百万股。"""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path

ARRAY_KEYS = (
    "growth", "gross_margin", "operating_cost_ratio", "nwc_revenue_ratio",
    "da_ex_rou", "maintenance_capex", "expansion_capex", "dividends_per_share",
)


def validate_inputs(data: dict) -> None:
    def finite_tree(value):
        if type(value) in (int, float):
            assert math.isfinite(value), "Non-finite numeric input"
        elif isinstance(value, dict):
            for child in value.values():
                finite_tree(child)
        elif isinstance(value, list):
            for child in value:
                finite_tree(child)
    def number(value, low=0.0, high=None):
        assert type(value) in (int, float) and math.isfinite(value)
        assert value >= low
        assert high is None or value <= high
    finite_tree(data)
    assert data["symbol"] == "CN:603338"
    assert data["report_period"] == "2026-Q3"
    assert data["amount_unit"] == "CNY_million"
    assert data["share_unit"] == "million_shares"
    assert data["rate_unit"] == "decimal"
    assert 500 < data["shares"] < 510
    assert 0 < data["common_ownership_proxy"] <= 1
    number(data["shares"], 500, 510)
    number(data["common_ownership_proxy"], 0.000001, 1)
    assert set(data["scenarios"]) == {"structural_pressure", "base", "strong_execution", "cyclical_weak"}
    number(data["discount_rate"], 0.001, 0.5)
    number(data["cash_yield_pretax"], 0, 0.20)

    number(data["terminal_da_revenue_ratio"], 0.001, 0.20)
    for value in data["historical"].values():
        number(value)
    for key, value in data["anchor"].items():
        if key == "balance_date":
            continue
        if isinstance(value, dict):
            for amount in value.values():
                number(amount)
        else:
            number(value)
    for key, value in data["parent"].items():
        if key != "balance_date":
            number(value)
        if key.endswith("fraction"):
            number(value, 0, 1.5)
    number(data["parent"]["further_statutory_transfer_rate"], 0, 1)
    for scenario in data["scenarios"].values():
        for key in ARRAY_KEYS:
            value = scenario[key]
            assert isinstance(value, list) and len(value) == 5, key
            assert all(type(x) in (int, float) and math.isfinite(x) for x in value), key
        assert all(-0.25 < x < 0.30 for x in scenario["growth"])
        assert all(0 < x < 0.60 for x in scenario["gross_margin"])
        assert all(0 < x < 0.25 for x in scenario["operating_cost_ratio"])
        assert all(0.25 < x < 0.80 for x in scenario["nwc_revenue_ratio"])
        assert all(x >= 0 for key in ARRAY_KEYS[4:] for x in scenario[key])
        assert data["discount_rate"] > scenario["terminal_growth"] >= 0
        assert 0 < scenario["terminal_incremental_roic"] < 0.50
        number(scenario["transition_start_incremental_roic"], 0.001, 0.50)
        number(scenario["terminal_incremental_roic"], 0.001, 0.50)
        number(scenario["terminal_growth"], 0, 0.10)
        assert all(x > 0 for x in scenario["da_ex_rou"])
        for key in ("tax_rate", "terminal_tax_rate", "terminal_ebit_margin", "terminal_nwc_ratio", "epv_ebit_margin"):
            number(scenario[key], 0, 0.99)
        number(scenario["additional_historical_net_loss"])
        number(scenario["parent_settlement_delay"])
        number(scenario["terminal_maintenance_multiple"], 1, 2)


def opening_bridge(data: dict, scenario: dict) -> dict:
    anchor = data["anchor"]
    history = data["historical"]
    revenue = history["revenue_fy2025"] + history["revenue_9m2026"] - history["revenue_9m2025"]
    current_bank = (anchor["current_noncurrent_liabilities"]
                    - anchor["current_lease_proxy"] - anchor["current_warranty_proxy"])
    assert current_bank >= 0
    bank_debt = anchor["short_bank_debt"] + anchor["long_bank_debt"] + current_bank
    financial_assets = sum(anchor["financial_assets"].values())
    operating_assets = sum(anchor["operating_assets"].values()) + anchor["operating_cash"]
    operating_liabilities = (sum(anchor["operating_liabilities"].values())
                             - anchor["capex_payable_proxy_included_in_future_capex"]
                             + anchor["current_warranty_proxy"] + anchor["noncurrent_warranty"])
    nwc = operating_assets - operating_liabilities
    pre_loss_nfa = (financial_assets - bank_debt - anchor["operating_cash"]
                    - anchor["tax_payables_excluded_from_nwc"])
    group_nfa = pre_loss_nfa - scenario["additional_historical_net_loss"]
    factor = data["common_ownership_proxy"]
    # Existing customer credit that will not be collected reduces opening recoverable
    # operating capital once; the next closing balance is already net of normal loss.
    credit = anchor["operating_assets"]
    receivables = sum(credit[key] for key in ("trade_receivables", "current_long_receivables", "long_receivables"))
    opening_credit_loss = scenario["opening_credit_loss_fraction"] * receivables
    nwc -= opening_credit_loss
    return {
        "opening_credit_loss": opening_credit_loss,
        "revenue_ltm": revenue,
        "financial_assets": financial_assets,
        "bank_debt": bank_debt,
        "current_bank_debt_proxy": current_bank,
        "nwc": nwc,
        "nwc_revenue_ratio": nwc / revenue,
        "pre_additional_loss_group_nfa": pre_loss_nfa,
        "group_nfa": group_nfa,
        "common_nfa": group_nfa * factor,
        "common_bank_debt": bank_debt * factor,
        "ownership_factor": factor,
    }


def interpolate(start: float, end: float, weight: float) -> float:
    return start + (end - start) * weight


def capital_plan(data: dict, reference: dict) -> dict:
    """Normal capacity budget; never recomputed from a cash-collection/margin shock.

    Reference ROIC constrains a normal capital plan only. A replacement floor
    protects productive assets. Actual NWC and actual profitability are separate.
    """
    opening = opening_bridge(data, reference)
    revenue = opening["revenue_ltm"]
    for growth in reference["growth"]:
        revenue *= 1 + growth
    y5_revenue = revenue
    nwc = revenue * reference["nwc_revenue_ratio"][-1]
    y5_margin = reference["gross_margin"][-1] - reference["operating_cost_ratio"][-1]
    initial_maintenance_multiple = max(1.0, reference["maintenance_capex"][-1] / reference["da_ex_rou"][-1])
    result = {}
    for year in range(6, 12):
        weight = min((year - 5) / 5, 1.0)
        roic_weight = min((year - 6) / 4, 1.0)
        growth = interpolate(reference["growth"][-1], reference["terminal_growth"], weight)
        margin = interpolate(y5_margin, reference["terminal_ebit_margin"], weight)
        tax = interpolate(reference["tax_rate"], reference["terminal_tax_rate"], weight)
        ratio = interpolate(reference["nwc_revenue_ratio"][-1], reference["terminal_nwc_ratio"], weight)
        roic = interpolate(reference["transition_start_incremental_roic"], reference["terminal_incremental_roic"], roic_weight)
        revenue *= 1 + growth
        nopat = revenue * margin * (1 - tax)
        next_nwc = revenue * ratio
        depreciation = revenue * interpolate(reference["da_ex_rou"][-1] / y5_revenue, data["terminal_da_revenue_ratio"], weight)
        normal_total_reinvestment = nopat * growth / roic
        unconstrained_capex = depreciation + normal_total_reinvestment - (next_nwc - nwc)
        maintenance_multiple = interpolate(initial_maintenance_multiple, reference["terminal_maintenance_multiple"], weight)
        maintenance_floor = depreciation * maintenance_multiple
        cash_capex = max(unconstrained_capex, maintenance_floor)
        result[year] = {"cash_capex": cash_capex, "maintenance_floor": maintenance_floor,
                        "unconstrained_capex": unconstrained_capex,
                        "maintenance_floor_binding": unconstrained_capex < maintenance_floor,
                        "reference_normal_nwc": next_nwc, "reference_roic": roic}
        nwc = next_nwc
    return result


def holder_value(dividends: list[float], terminal: float, rate: float) -> float:
    years = len(dividends)
    return (sum(cash / (1 + rate) ** year for year, cash in enumerate(dividends, start=1))
            + terminal / (1 + rate) ** years)


def project(data: dict, scenario: dict, discount_rate: float | None = None,
            capital_reference: dict | None = None) -> dict:
    rate = data["discount_rate"] if discount_rate is None else discount_rate
    assert rate > scenario["terminal_growth"]
    opening = opening_bridge(data, scenario)
    reference = scenario if capital_reference is None else capital_reference
    fixed_capital_plan = capital_plan(data, reference)
    revenue, nwc = opening["revenue_ltm"], opening["nwc"]
    rows = []
    for index in range(5):
        revenue *= 1 + scenario["growth"][index]
        margin = scenario["gross_margin"][index] - scenario["operating_cost_ratio"][index]
        tax = scenario["tax_rate"]
        nopat = revenue * margin * (1 - tax)
        closing_nwc = revenue * scenario["nwc_revenue_ratio"][index]
        change_nwc = closing_nwc - nwc
        depreciation = scenario["da_ex_rou"][index]
        capex = scenario["maintenance_capex"][index] + scenario["expansion_capex"][index]
        net_reinvestment = capex - depreciation + change_nwc
        fcff = nopat - net_reinvestment
        rows.append({
            "year": index + 1, "revenue": revenue,
            "growth": scenario["growth"][index], "ebit_margin": margin,
            "tax_rate": tax, "nopat": nopat, "da_ex_rou": depreciation,
            "cash_capex": capex, "nwc": closing_nwc, "change_nwc": change_nwc,
            "net_reinvestment": net_reinvestment, "fcff": fcff,
            "dividend_per_share": scenario["dividends_per_share"][index],
        })
        nwc = closing_nwc
    y5 = rows[-1]
    for year in range(6, 12):
        weight = min((year - 5) / 5, 1.0)
        roic_weight = min((year - 6) / 4, 1.0)
        growth = interpolate(y5["growth"], scenario["terminal_growth"], weight)
        margin = interpolate(y5["ebit_margin"], scenario["terminal_ebit_margin"], weight)
        tax = interpolate(scenario["tax_rate"], scenario["terminal_tax_rate"], weight)
        nwc_ratio = interpolate(scenario["nwc_revenue_ratio"][-1], scenario["terminal_nwc_ratio"], weight)
        roic = interpolate(scenario["transition_start_incremental_roic"],
                           scenario["terminal_incremental_roic"], roic_weight)
        revenue *= 1 + growth
        nopat = revenue * margin * (1 - tax)
        closing_nwc = revenue * nwc_ratio
        change_nwc = closing_nwc - nwc
        depreciation_ratio = interpolate(y5["da_ex_rou"] / y5["revenue"],
                                         data["terminal_da_revenue_ratio"], weight)
        depreciation = depreciation_ratio * revenue
        capex = fixed_capital_plan[year]["cash_capex"]
        net_reinvestment = capex - depreciation + change_nwc
        assert capex >= 0, "Transition implies negative cash capex; reconsider economics"
        rows.append({
            "year": year, "revenue": revenue, "growth": growth,
            "ebit_margin": margin, "tax_rate": tax, "nopat": nopat,
            "da_ex_rou": depreciation, "cash_capex": capex,
            "nwc": closing_nwc, "change_nwc": change_nwc,
            "net_reinvestment": net_reinvestment,
            "reference_incremental_roic": roic,
            "growth_equivalent_capital_return": nopat * growth / net_reinvestment if net_reinvestment > 0 else None,
            "fixed_capital_plan": fixed_capital_plan[year],
            "fcff": nopat - net_reinvestment,
        })
        nwc = closing_nwc
    terminal_value_y10 = rows[10]["fcff"] / (rate - scenario["terminal_growth"])
    enterprise_value = sum(row["fcff"] / (1 + rate) ** row["year"] for row in rows[:10])
    enterprise_value += terminal_value_y10 / (1 + rate) ** 10
    enterprise_value_y5 = sum(row["fcff"] / (1 + rate) ** (row["year"] - 5) for row in rows[5:10])
    enterprise_value_y5 += terminal_value_y10 / (1 + rate) ** 5
    factor = opening["ownership_factor"]
    common_nfa = opening["common_nfa"]
    parent = data["parent"]
    parent_cash = (parent["cash"] - data["anchor"]["tax_payables_excluded_from_nwc"]
                   - scenario["additional_historical_net_loss"] - scenario["parent_settlement_delay"])
    parent_re = (parent["retained_earnings"] - scenario["additional_historical_net_loss"]
                 - opening["opening_credit_loss"])
    initial_parent_cash = parent_cash
    minimum_parent_cash = parent_cash
    minimum_parent_re = parent_re
    funding_feasible = True
    funding_gap = 0.0
    for row in rows[:5]:
        opening_nfa = common_nfa
        interest_earning_assets = common_nfa + opening["common_bank_debt"]
        if interest_earning_assets < 0:
            funding_feasible = False
            funding_gap = max(funding_gap, -interest_earning_assets)
            break
        net_financial_return = (
            interest_earning_assets * data["cash_yield_pretax"]
            - opening["common_bank_debt"] * scenario["bank_interest_pretax"]
        ) * (1 - row["tax_rate"])
        common_dividend = row["dividend_per_share"] * data["shares"]
        common_fcff = row["fcff"] * factor
        common_nfa += common_fcff + net_financial_return - common_dividend
        closing_financial_assets = common_nfa + opening["common_bank_debt"]
        if closing_financial_assets < 0:
            funding_feasible = False
            funding_gap = max(funding_gap, -closing_financial_assets)
        parent_cash_before_dividend = (
            parent_cash + row["nopat"] * parent["nopat_fraction"]
            + row["da_ex_rou"] * parent["da_fraction"]
            - row["cash_capex"] * parent["capex_fraction"]
            - row["change_nwc"] * parent["working_capital_fraction"]
            + net_financial_return * parent["financial_return_fraction"]
        )
        parent_net_profit = (row["nopat"] * parent["nopat_fraction"]
                            + net_financial_return * parent["financial_return_fraction"])
        parent_statutory_transfer = max(parent_net_profit, 0) * parent["further_statutory_transfer_rate"]
        parent_re += parent_net_profit - parent_statutory_transfer - common_dividend
        parent_cash = parent_cash_before_dividend - common_dividend
        minimum_parent_cash = min(minimum_parent_cash, parent_cash)
        minimum_parent_re = min(minimum_parent_re, parent_re)
        common_profit = row["nopat"] * factor + net_financial_return
        row.update({
            "common_fcff": common_fcff, "common_profit": common_profit,
            "common_dividend": common_dividend,
            "dividend_payout_ratio": common_dividend / common_profit,
            "opening_common_nfa": opening_nfa, "common_nfa": common_nfa,
            "net_financial_return": net_financial_return,
            "parent_cash_before_dividend": parent_cash_before_dividend,
            "parent_cash_budget": parent_cash, "parent_net_profit_budget": parent_net_profit,
            "parent_retained_earnings_budget": parent_re,
            "parent_statutory_transfer": parent_statutory_transfer,
            "closing_interest_earning_assets": closing_financial_assets,
            "cash_conservation_residual": common_nfa - opening_nfa - common_fcff
                                          - net_financial_return + common_dividend,
        })
        if not funding_feasible:
            break
    equity_value = enterprise_value * factor + opening["common_nfa"]
    terminal_equity_y5 = enterprise_value_y5 * factor + common_nfa
    price_y5 = terminal_equity_y5 / data["shares"]
    holder_pv = holder_value([row["dividend_per_share"] for row in rows[:5]], price_y5, rate)
    distribution_feasible = (funding_feasible and minimum_parent_cash >= parent["minimum_cash"]
                             and minimum_parent_re >= 0 and len([x for x in rows[:5] if "common_nfa" in x]) == 5)
    valuation_usable = distribution_feasible and equity_value > 0 and terminal_equity_y5 > 0
    epv_nopat = opening["revenue_ltm"] * scenario["epv_ebit_margin"] * (1 - scenario["tax_rate"])
    epv_operating_value = (epv_nopat - 50.0) / rate
    epv_per_share = (epv_operating_value * factor + opening["common_nfa"]) / data["shares"]
    q3_revenue = data["historical"]["revenue_9m2026"] - data["historical"]["revenue_h12026"]
    q3_cogs = data["historical"]["cogs_9m2026"] - data["historical"]["cogs_h12026"]
    return {
        "label": scenario["label"], "discount_rate": rate, "opening": opening,
        "rows": rows, "enterprise_value": enterprise_value,
        "equity_value": equity_value, "value_per_share": equity_value / data["shares"],
        "enterprise_value_y5": enterprise_value_y5, "terminal_value_y10": terminal_value_y10,
        "terminal_equity_y5": terminal_equity_y5 if distribution_feasible else None,
        "terminal_price_y5": price_y5 if distribution_feasible else None,
        "common_nfa_y5": common_nfa if funding_feasible else None,
        "holder_cash_flow_pv_per_share": holder_pv if distribution_feasible else None,
        "retention_time_cost_per_share": equity_value / data["shares"] - holder_pv if distribution_feasible else None,
        "valuation_usable": valuation_usable, "distribution_feasible": distribution_feasible,
        "funding_feasible": funding_feasible, "funding_gap": funding_gap,
        "epv_per_share": epv_per_share, "epv_nopat": epv_nopat,
        "q3_gross_margin": 1 - q3_cogs / q3_revenue,
        "parent_initial_available_cash_budget": initial_parent_cash,
        "minimum_parent_cash_budget": minimum_parent_cash,
        "minimum_parent_re_budget": minimum_parent_re,
        "parent_cash_feasible": minimum_parent_cash >= parent["minimum_cash"],
        "parent_re_feasible": minimum_parent_re >= 0,
        "terminal_pv_fraction_of_operating_value": terminal_value_y10 / (1 + rate) ** 10 / enterprise_value,
    }


def build_output(data: dict) -> dict:
    validate_inputs(data)
    # 五年每股派10元、第5年末100元，10%折现下为面值100元。
    assert math.isclose(holder_value([10] * 5, 100, .10), 100.0)
    specs = data["scenarios"]
    base = specs["base"]
    endpoints = {name: dict(base, **changes) for name, changes in data["base_endpoint_overrides"].items()}
    paths = {"structural_bear": specs["structural_pressure"], "cyclical_bear": specs["cyclical_weak"],
             "base_low": endpoints["base_low"], "base": base, "base_high": endpoints["base_high"],
             "bull": specs["strong_execution"]}
    results = {name: project(data, path) for name, path in paths.items()}
    summary = {}
    for name, result in results.items():
        assert result["valuation_usable"], f"资金与母公司分配条件不足：{name}"
        rows = result["rows"][:5]
        for row in rows:
            assert abs(row["cash_conservation_residual"]) < 1e-7
        combined = result["enterprise_value_y5"] * data["common_ownership_proxy"] + result["common_nfa_y5"]
        assert math.isclose(combined, result["terminal_price_y5"] * data["shares"])
        assert math.isclose(sum(row["change_nwc"] for row in rows), rows[-1]["nwc"] - result["opening"]["nwc"])
        v = result["holder_cash_flow_pv_per_share"]
        terminal_pv = result["terminal_price_y5"] / (1 + result["discount_rate"]) ** 5
        paired_capital = sum(row["net_reinvestment"] for row in rows[1:])
        summary[name] = {
            "holder_pv": round(v, 4), "discount_rate": result["discount_rate"],
            "dividends": [r["dividend_per_share"] for r in rows],
            "year5_terminal_per_share": round(result["terminal_price_y5"], 4),
            "year5_net_financial_assets": round(result["common_nfa_y5"], 2),
            "year5_group_operating_value": round(result["enterprise_value_y5"], 2),
            "terminal_pv_share": round(terminal_pv/v, 4),
            "perpetuity_pv_share_of_operating_value": round(result["terminal_pv_fraction_of_operating_value"],4),
            "min_parent_cash": round(result["minimum_parent_cash_budget"], 2),
            "min_parent_undistributed_profits": round(result["minimum_parent_re_budget"], 2),
            "incremental_return_y1_to_y5": round((rows[-1]["nopat"] - rows[0]["nopat"]) / paired_capital,4),
            "first_five": [{k:round(row[k],2) for k in ("revenue","nopat","cash_capex","da_ex_rou",
                        "change_nwc","fcff","common_profit","common_nfa","parent_cash_budget")} for row in rows],
        }
    anchors = {k:round(results[k]["holder_cash_flow_pv_per_share"],2)
               for k in ("structural_bear","cyclical_bear","base_low","base_high","bull")}
    assert list(anchors.values()) == sorted(anchors.values())
    assert anchors["base_low"] <= summary["base"]["holder_pv"] <= anchors["base_high"]
    dividends = base["dividends_per_share"]
    assert endpoints["base_low"]["dividends_per_share"] == endpoints["base_high"]["dividends_per_share"] == dividends
    terminals = {label:round(results[key]["terminal_price_y5"],2)
                 for label,key in (("low","base_low"),("high","base_high"))}
    for label, path in (("low","base_low"),("high","base_high")):
        assert abs(holder_value(dividends,terminals[label],summary[path]["discount_rate"]) - anchors[path]) < .01
    stresses = {}
    for name,delta in (("margin_minus_2pp",-.02),("nwc_plus_5pp",.05)):
        s = copy.deepcopy(base)
        if name == "margin_minus_2pp":
            s["gross_margin"] = [x+delta for x in s["gross_margin"]]
            s["terminal_ebit_margin"] += delta
        else:
            s["nwc_revenue_ratio"] = [x+delta for x in s["nwc_revenue_ratio"]]
            s["terminal_nwc_ratio"] += delta
        stresses[name] = round(project(data,s,capital_reference=base)["holder_cash_flow_pv_per_share"],2)
    stresses["extra_historical_loss_500m"] = round(project(data,dict(base,additional_historical_net_loss=500))["holder_cash_flow_pv_per_share"],2)
    central = results["base"]
    notes = {
      "valuation_note": f"主法折现五年普通股现金分配和第5年末剩余权益。基准两端折现率均为10%，长期经营利润率17.5%至19.5%，保留客户融资与更新资本。无增长收益价值为{central['epv_per_share']:.2f}元，作为现有营业能力的对照。",
      "return_model_note": f"五个连续年度税前每股分红预算为1.25、1.35、1.50、1.65、1.80元，已付的2025年度股息不计入。第5年末权益为每股{terminals['low']:.2f}至{terminals['high']:.2f}元，包括第6年以后经营现金和扣除前五年分红的净金融资产。期初及期末沿用5.0635亿股，母公司资金与法定利润均能覆盖基准分配。",
    }
    return {"symbol":data["symbol"],"report_period":data["report_period"],
        "value_range":{"low":anchors["base_low"],"high":anchors["base_high"],"currency":"CNY"},
        "return_model":{"schema_version":1,"method":"annual_common_equity_irr_v1","currency":"CNY",
            "model_as_of":data["information_cutoff"],"base_case_distributions_per_share":dividends,
            "base_case_terminal_equity_value_range_per_share":{"year_5":terminals}},
        "scenarios":{"currency":"CNY",**anchors,"horizon_note":"均为当前人民币每股价值。结构性路径计现存客户信用损失和长期降价，周期性路径先收缩再修复，基准按六期逐步上量，乐观路径要求订单与回款同升；各路径均扣除制造及信用资本。"},
        **notes,"paths_cny_million":summary,"opening_bridge":central["opening"],
        "no_growth_earnings_power":round(central["epv_per_share"],2),"sensitivities":stresses}


if __name__ == "__main__":
    source = Path(__file__).with_name("2026-Q3-input.json")
    print(json.dumps(build_output(json.loads(source.read_text(encoding="utf-8"))),
                     indent=2, ensure_ascii=False, allow_nan=False))
