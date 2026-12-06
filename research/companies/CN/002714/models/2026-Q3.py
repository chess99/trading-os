"""牧原股份周期成本曲线、普通股现金预算与重置成本复算。金额为人民币亿元。"""
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


HERE = Path(__file__).resolve().parent
ORDER = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


def pv(distributions, terminal, rate):
    discounted_cash = sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1))
    return discounted_cash + terminal / (1 + rate) ** len(distributions)


def operating_cash(year, finance_in_cost, d_and_a_share, tax_rate):
    # 商品猪销量为百万头，出栏重为公斤，换算成亿公斤。
    volume = year["heads_m"] * year["kg_per_head"] / 100
    margin = (year["price"] - year["fully_loaded_cost"] + finance_in_cost) * volume
    ebit = margin + year["processing_ebit"] - year["other_operating_cost"]
    depreciation = year["fully_loaded_cost"] * d_and_a_share * volume + year["processing_depreciation"]
    taxes = max(0, ebit) * tax_rate + year["fixed_cash_tax"]
    free_cash = ebit - taxes + depreciation - year["maintenance"] - year["growth_capex"] - year["working_capital_increase"]
    return volume, ebit, depreciation, taxes, free_cash


def initial_balances(reported, funding):
    q3_gross = sum(reported["funded_debt"].values())
    debt = q3_gross - reported["november_scp_principal"]
    cash = (reported["cash_equivalents"] + funding["eligible_financial_assets"]
            - reported["november_scp_principal_and_interest"]
            - funding["post_q3_h_buyback_cash"] - funding["q4_other_outflow_budget"])
    years_maturity = (reported["funded_debt"]["short_term_loans"]
                      + reported["funded_debt"]["current_portion"]
                      + reported["funded_debt"]["estimated_short_notes"]
                      - reported["november_scp_principal"])
    issued = reported["nov_a_issued"] + reported["h_issued"]
    shares = issued - reported["a_repurchase_shares"] - reported["dec_h_inventory_shares"] + funding["awards_reissue_allowance"]
    return debt, cash, years_maturity, shares


def reorganization_value(recovery, year, rows, reserve, other_claims, share_units, rate):
    # 按出现资金缺口的年份估算可回收财产，经营债务和处置费先于融资及普通股分配。
    # 已计入日常现金账的理财和运营现金仅按当期实际剩余增加。
    state = rows[year - 1]
    outstanding_funding_gap = max(0, -state["cash"])
    recovered_assets = sum(book * fraction for book, fraction in recovery["assets"].values())
    net_proceeds = (recovered_assets + max(0, state["cash"])
                    - recovery["operating_liabilities"] - recovery["restructuring_cost"])
    senior_finance = state["debt"] + outstanding_funding_gap + other_claims
    common_proceeds = max(0, net_proceeds - senior_finance)
    return {
        "year": year, "operating_cash_reserve_shortfall": max(0, reserve - state["cash"]),
        "unfunded_cash_deficit": outstanding_funding_gap, "asset_proceeds": recovered_assets,
        "operating_liabilities": recovery["operating_liabilities"],
        "restructuring_cost": recovery["restructuring_cost"], "net_proceeds": net_proceeds,
        "financial_debt": state["debt"], "other_senior_claims": other_claims, "senior_finance_total": senior_finance,
        "common_proceeds": common_proceeds, "present_value_per_share": common_proceeds / share_units / (1 + rate) ** year,
    }


def projection(path, reported, funding, other_claims, common_budget, *, convert=False, recovery=None):
    debt, cash, near_maturity, shares = initial_balances(reported, funding)
    convert_face = reported["convertible_face"]
    if convert:
        # 反事实为期初一次全转换。同步去债并加股，普通股只承担一侧。
        debt -= convert_face
        near_maturity -= convert_face
        shares += convert_face * 100_000_000 / reported["conversion_price"]
    share_units = shares / 100_000_000
    convertible_due = 0 if convert else convert_face
    reserve = path["minimum_cash"]
    debt_floor = path["target_debt_floor"]
    parent_profit_room = funding["parent_available_profit_budget"]
    distributions, rows = [], []
    for index, year in enumerate(path["years"]):
        volume, ebit, depreciation, taxes, unlevered_cash = operating_cash(
            year, funding["finance_embedded_per_kg"], funding["depreciation_fraction_of_cost"], funding["cash_tax_on_positive_ebit"])
        opening_debt, opening_cash = debt, cash
        if index == 0:
            maturity = near_maturity
            rollover = path["rollover_first_year"] * (maturity - convertible_due) + path["convert_replacement_first_year"] * convertible_due
            redeem_premium = convertible_due * (reported["convert_maturity_factor"] - 1)
            # 最后一息已在 107% 赎回款之内，按可转债以外期初债计息。
            interest_base = opening_debt - convertible_due + 0.5 * path["convert_replacement_first_year"] * convertible_due
        else:
            maturity = opening_debt * path["maturing_fraction_later"]
            rollover = maturity * path["rollover_later"]
            redeem_premium = 0
            interest_base = opening_debt
        interest = interest_base * path["funding_rate"]
        base_cash = opening_cash + unlevered_cash - interest - maturity - redeem_premium + rollover
        bridge = min(path["incremental_credit_cap"], max(0, reserve - base_cash) / (1 - path["funding_rate"] / 2))
        bridge_interest = bridge * path["funding_rate"] / 2
        debt = opening_debt - maturity + rollover + bridge
        cash = base_cash + bridge - bridge_interest
        requested = common_budget[index]
        # 由母公司未分配利润预算与实际可支付现金共同约束。新增桥接款期间停付。
        parent_profit_room += max(0, ebit - taxes - interest - bridge_interest) * funding["profit_upstream_rate"]
        room = max(0, parent_profit_room)
        dividend = min(requested, room, max(0, cash - reserve)) if bridge == 0 else 0
        parent_profit_room -= dividend
        cash -= dividend
        optional_paydown = min(max(0, cash - reserve), max(0, debt - debt_floor)) * path["cash_sweep"]
        cash -= optional_paydown
        debt -= optional_paydown
        assert isclose(cash, opening_cash + unlevered_cash - interest - bridge_interest
                       - maturity - redeem_premium + rollover + bridge - dividend - optional_paydown, abs_tol=1e-8)
        assert isclose(debt, opening_debt - maturity + rollover + bridge - optional_paydown, abs_tol=1e-8)
        distributions.append(dividend / share_units)
        rows.append({
            "saleable_kg_100m": volume, "ebit": ebit, "depreciation": depreciation, "cash_taxes": taxes,
            "unlevered_free_cash": unlevered_cash, "cash_interest": interest + bridge_interest,
            "maturity": maturity, "rolled": rollover, "convert_redeem_premium": redeem_premium,
            "incremental_bridge": bridge, "dividend": dividend, "optional_paydown": optional_paydown,
            "cash": cash, "debt": debt, "cash_reserve_shortfall": max(0, reserve - cash),
        })
    terminal = path["terminal"]
    _, terminal_ebit, terminal_dep, terminal_tax, next_year_cash = operating_cash(
        terminal, funding["finance_embedded_per_kg"], funding["depreciation_fraction_of_cost"], funding["cash_tax_on_positive_ebit"])
    cap_rate = path["terminal_wacc"] - path["terminal_growth"]
    assert cap_rate > 0
    terminal_ev = max(0, next_year_cash / cap_rate)
    bridge_value = cash - reserve - debt - other_claims
    terminal_equity = max(0, terminal_ev + bridge_value)
    terminal_per_share = terminal_equity / share_units
    valuation = pv(distributions, terminal_per_share, path["cost_of_equity"])
    breached_year = next((year for year, row in enumerate(rows, 1) if row["cash"] < 0), None)
    recovery_check = {}
    if breached_year is not None:
        assert recovery is not None, "资金不足的路径须有资产回收与清偿次序"
        recovery_check = {name: reorganization_value(assumptions, breached_year, rows, reserve,
                                                      other_claims, share_units, path["cost_of_equity"])
                          for name, assumptions in recovery.items()}
        before_failure = distributions[:breached_year - 1]
        valuation = sum(cash / (1 + path["cost_of_equity"]) ** year
                        for year, cash in enumerate(before_failure, 1))
        valuation += recovery_check["stress"]["present_value_per_share"]
    return {
        "pv": valuation, "reorganization": recovery_check,
        "terminal_equity_per_share": terminal_per_share,
        "distributions_per_share": distributions,
        "share_units_100m": share_units,
        "terminal_fcff": next_year_cash, "terminal_ebit": terminal_ebit,
        "terminal_depreciation": terminal_dep, "terminal_cash_tax": terminal_tax,
        "terminal_ev": terminal_ev, "terminal_bridge": bridge_value,
        "terminal_pv_weight": terminal_per_share / (1 + path["cost_of_equity"]) ** 5
        / max(1e-15, pv(distributions, terminal_per_share, path["cost_of_equity"])),
        "years": rows,
    }


def replacement_value(path, forecast, replacement, normalized_return):
    # 以维持可售产能所需的新置设备和营运资本为基数，正常化回报折算经济溢价。
    capital = (path["terminal"]["heads_m"] * replacement["replacement_rmb_per_head_capacity"] / 100
               + replacement["processing_and_other_fixed_capital"] + replacement["net_working_capital"])
    nopat = capital * normalized_return
    # 取平坦的长期增长率并计提相同增长所需资本。更新重置成本时反映折旧与维护的差。
    sustaining_adjustment = forecast["terminal_depreciation"] - path["terminal"]["maintenance"]
    economic_profit = nopat - capital * replacement["capital_charge"] + sustaining_adjustment
    discount_spread = replacement["capital_charge"] - replacement["growth"]
    economic_cash = nopat + sustaining_adjustment - capital * replacement["growth"]
    ev = max(0, capital + economic_profit / discount_spread)
    equity = max(0, ev + forecast["terminal_bridge"]) / forecast["share_units_100m"]
    return {
        "economic_value": pv(forecast["distributions_per_share"], equity, path["cost_of_equity"]),
        "terminal_replacement_capital": capital, "terminal_normalized_return": normalized_return,
        "terminal_economic_cash": economic_cash, "terminal_equity_per_share": equity,
    }


def round_tree(item):
    if isinstance(item, dict):
        return {key: round_tree(value) for key, value in item.items()}
    if isinstance(item, list):
        return [round_tree(value) for value in item]
    return round(item, 6) if isinstance(item, float) else item


def calculate(data):
    funding = data["funding_assumptions"]
    reported = data["reported_equity_bridge"]
    other_claims = sum(funding["other_senior_claims"].values())
    paths = data["paths"]
    results = {
        name: projection(paths[name], reported, funding, other_claims,
                         paths[name].get("dividend_budget", data["common_base_dividend_budget"]),
                         recovery=data["structural_recovery"] if name == "structural_bear" else None)
        for name in ORDER
    }
    low, high = results["base_low"], results["base_high"]
    distributions = [round(item, 8) for item in low["distributions_per_share"]]
    assert low["distributions_per_share"] == high["distributions_per_share"]
    assert paths["base_low"]["cost_of_equity"] == paths["base_high"]["cost_of_equity"]
    endpoint_terminal = {edge: round(results[f"base_{edge}"]["terminal_equity_per_share"], 8) for edge in ("low", "high")}
    rate = paths["base_low"]["cost_of_equity"]
    anchors = {name: round(results[name]["pv"], 2) for name in ORDER}
    assert 0 <= anchors["structural_bear"] <= anchors["cyclical_bear"] <= anchors["base_low"] <= anchors["base_high"] <= anchors["bull"]
    for edge in ("low", "high"):
        assert round(pv(distributions, endpoint_terminal[edge], rate), 2) == anchors[f"base_{edge}"]
    assert len({result["share_units_100m"] for result in results.values()}) == 1
    sensitivity = {}
    for name, delta in (("long_run_price_minus_0_30", -0.30), ("long_run_price_plus_0_30", 0.30)):
        changed = deepcopy(paths["base_low"])
        changed["terminal"]["price"] += delta
        sensitivity[name] = projection(changed, reported, funding, other_claims, data["common_base_dividend_budget"])["pv"]
    for name, edge in (("full_conversion_base_low", "base_low"), ("full_conversion_base_high", "base_high")):
        sensitivity[name] = projection(paths[edge], reported, funding, other_claims, data["common_base_dividend_budget"], convert=True)["pv"]
    replacement = {
        name: replacement_value(paths[name], results[name], data["replacement_check"],
                                data["replacement_check"]["normalized_return"][name])
        for name in ("base_low", "base_high")
    }
    strained = deepcopy(paths["base_low"])
    strained["rollover_first_year"] -= 0.08
    weaker_rollover = projection(strained, reported, funding, other_claims, data["common_base_dividend_budget"])
    sensitivity["base_low_rollover_minus_8p"] = {
        "pv": weaker_rollover["pv"], "y1_additional_financing": weaker_rollover["years"][0]["incremental_bridge"],
    }
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["cutoff"], "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": endpoint_terminal},
        },
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": data["scenario_note"]},
        "return_model_note": data["return_model_note"],
        "base_cost_of_equity": rate, "initial_balances_debt_cash_maturing_shares": initial_balances(reported, funding),
        "paths": round_tree(results), "replacement_check": round_tree(replacement), "sensitivities": round_tree(sensitivity),
    }


def validate_hand_calculation():
    year = {"heads_m": 10, "kg_per_head": 100, "price": 12, "fully_loaded_cost": 10,
            "processing_ebit": 0, "other_operating_cost": 0, "processing_depreciation": 0,
            "fixed_cash_tax": 0, "maintenance": 10, "growth_capex": 2, "working_capital_increase": 1}
    assert operating_cash(year, 0, 0.1, 0) == (10, 20, 10, 0, 17)
    assert isclose(pv([1, 0], 121, 0.1), 100 + 1 / 1.1)


if __name__ == "__main__":
    validate_hand_calculation()
    inputs = json.loads((HERE / "2026-Q3-input.json").read_text())
    result = calculate(inputs)
    (HERE / "2026-Q3-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
