"""中国神华普通股估值，人民币十亿元。python 2026-Q3.py 在输入旁写出结果。"""
import argparse
import json
from math import isclose
from pathlib import Path

DIR = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def present_value(flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(flows, 1))


def starting_position(facts, placing=True):
    f = facts
    group = f["q3_cash"] - f["h1_restricted"] - f["q3_declared_payable"] - f["restoration_gap_budget"]
    parent = f["h1_parent_cash"] - f["h1_parent_restricted"] - f["fy_final_dividend"] - f["h1_dividend"]
    debt = sum(f[key] for key in ("q3_short_debt", "q3_long_debt", "current_debt_estimate", "lease_estimate", "factoring_estimate"))
    proceeds = float(placing) * f["placing_hkd_net"] * f["cny_per_hkd"]
    shares = f["a_shares"] + f["h_shares"] + float(placing) * f["placing_shares"]
    gas = f["gas_purchase"] + (f["gas_total_budget"] - f["gas_spent_mar"]) * f["gas_new_fraction"]
    parent_cash = parent + proceeds * (1 - f["debt_use"]) - gas
    parent_debt = f["parent_debt_estimate"] - proceeds * f["debt_use"]
    assert isclose(parent_cash + group - parent - parent_debt - (debt - f["parent_debt_estimate"]), group - debt + proceeds - gas)
    assert f["h1_parent_statutory_reserve"] >= shares / 2
    return dict(parent_cash=parent_cash, sub_cash=group - parent, parent_debt=parent_debt,
                sub_debt=debt - f["parent_debt_estimate"], shares=shares, new_equity=proceeds,
                available_book=f["q3_common_book"] + proceeds, gas_reserve=gas,
                retained=f["h1_parent_retained"] - f["h1_dividend"])


def dividend_payment(cash, minimum, retained, requested):
    amount = min(max(cash - minimum, 0), max(retained, 0), max(requested, 0))
    return cash - amount, retained - amount, amount


def profit_anchor(f, b):
    delivered = 1000 * f["q3_own_revenue"] / f["q3_own_mt"]
    normalized = sum(volume * price for volume, price in zip(f["q3_coal_volumes"], b["normal_prices"])) / f["q3_own_mt"]
    recent_ebit = (f["q3_pretax"] + f["q3_finance_expense"] - f["q3_investment_income"]) * 4 / 3
    normal_ebit = recent_ebit + (normalized - delivered) * b["external_own_bn_t"] * (1 - b["marginal_resource_tax"])
    return normal_ebit, delivered, normalized


def cash_path(f, b, scenario, placing=True):
    s = scenario
    start = starting_position(f, placing)
    pc, sc = start["parent_cash"], start["sub_cash"]
    pd, sd = start["parent_debt"], start["sub_debt"]
    retained = start["retained"]
    sub_capacity = 0
    mineral = f["q3_long_payable"] + f["h1_current_long_payable"] - f["h1_deferred_non_cash"] + f["mineral_advances"]
    annual_mineral = mineral / 5
    owned = 1 - b["minority_sub_rate"]
    cap_parent = b["parent_capex_share"]
    ebit, _, _ = profit_anchor(f, b)
    rows = []
    for year in range(1, s["life"] + 1):
        scale = min(1, max(0, (s["life"] - year) / 15))
        cycle_on = s["when"] != "first_three" or year <= 3
        stress_on = cycle_on and (s["when"] != "from_three" or year >= 3)
        delta = s["coal_delta"] * b["external_own_bn_t"] * (1 - b["marginal_resource_tax"]) + s["other_ebit_delta"]
        efficiency = 1 + b["annual_efficiency"] * min(year - 1, 5)
        erosion = max(0, 1 - s["annual_erosion"] * max(0, year - 5))
        operating = (ebit * efficiency + delta * stress_on) * scale * erosion
        base_capex = b["cash_capex_first_three"] if year <= 3 else b["cash_capex_four_and_five"] if year <= 5 else b["cash_capex_mature"]
        shift = s["early_capex_delta"] if year <= 5 else s["late_capex_delta"]
        capex = (base_capex + shift * cycle_on) * scale
        spread = s["interest_spread"] * cycle_on
        pbt = operating * b["parent_ebit_share"] - pd * (b["parent_interest"] + spread) + pc * b["cash_yield"]
        sbt = operating * (1 - b["parent_ebit_share"]) - sd * (b["sub_interest"] + spread) + sc * b["cash_yield"]
        sub_tax = b["sub_tax_initial"] if year <= 4 else (b["sub_tax_initial"] + b["sub_tax_mature"]) / 2 if year == 5 else b["sub_tax_mature"]
        pni = pbt - max(pbt, 0) * b["parent_tax"]
        sni = sbt - max(sbt, 0) * sub_tax
        mine = min(annual_mineral, mineral) if year <= 5 else 0
        mineral -= mine
        wc = b["working_capital_early"] if year <= 5 else 0
        pfcf = pni + b["parent_depreciation"] * scale - capex * cap_parent - mine * b["parent_mineral_share"] - wc * b["parent_working_share"]
        sfcf = sni + b["sub_depreciation"] * scale - capex * (1 - cap_parent) - mine * (1 - b["parent_mineral_share"]) - wc * (1 - b["parent_working_share"])
        years_to_sale = b["investee_sale_year"] - year
        invest_cash = b["investee_cash_yield"] if years_to_sale >= 0 else 0
        invest_profit = b["equity_investment_income"] if years_to_sale >= 0 else 0
        proceeds = b["exit_equity_assets"] if years_to_sale == 0 else 0
        loss = proceeds - b["equity_asset_book_estimate"] if years_to_sale == 0 else 0
        starting_net = pc + sc - pd - sd
        pc += pfcf + invest_cash + proceeds
        sc += sfcf
        pfloor = b["parent_cash_floor"] * scale + b["exit_cost"] * min(1, max(0, (year - s["life"] + 10) / 5))
        sfloor = b["sub_cash_floor"] * scale
        pborrow, sborrow = max(0, pfloor - pc), max(0, sfloor - sc)
        pc += pborrow
        pd += pborrow
        sc += sborrow
        sd += sborrow
        assert pd <= b["parent_credit_limit"] and sd <= b["sub_credit_limit"]
        prepay = pd / max(1, s["life"] - year) if year > s["life"] - 15 else 0
        srepay = sd / max(1, s["life"] - year) if year > s["life"] - 15 else 0
        sub_capacity += sni
        regular = max(0, min(sni * s["upstream"], sub_capacity, sc - sfloor - srepay))
        sc -= regular
        sub_capacity -= regular
        received = regular * owned * (1 - b["upstream_friction"])
        pc += received
        retained += pni + invest_cash + received + loss
        common = pni + sni * owned + invest_profit + loss
        pc, retained, dividend = dividend_payment(pc, pfloor + prepay, retained, common * b["nominal_dividend_target"])
        prep = min(pd, max(0, pc - pfloor))
        srep = min(sd, max(0, sc - sfloor))
        pc -= prep
        pd -= prep
        sc -= srep
        sd -= srep
        extra = 0
        if sd <= 1e-8 and (year % s["sweep_interval"] == 0 or year == s["life"]):
            extra = max(0, min(sc - sfloor, sub_capacity))
            sc -= extra
            sub_capacity -= extra
            transfer = extra * owned * (1 - b["upstream_friction"])
            pc += transfer
            retained += transfer
        if pd <= 1e-8:
            pc, retained, special = dividend_payment(pc, pfloor, retained, pc)
            dividend += special
        outside = (regular + extra) * (1 - owned * (1 - b["upstream_friction"]))
        expected = starting_net + pfcf + sfcf + invest_cash + proceeds - dividend - outside
        assert isclose(pc + sc - pd - sd, expected, abs_tol=1e-7)
        if year == s["life"]:
            recovery = b["exit_asset_net_before_attribution"] * (cap_parent + (1 - cap_parent) * owned)
            liquidation = pc - pd + owned * (sc - sd) + recovery - b["exit_cost"]
            assert liquidation >= -1e-8
            dividend += max(0, liquidation)
        rows.append(dict(ebit=operating, capex=capex, common_profit=common, pfcf=pfcf, sfcf=sfcf,
                         dividend=dividend, shares=start["shares"], dps=dividend / start["shares"]))
    cash = [row["dps"] for row in rows]
    terminal = present_value(cash[5:], s["rate"])
    value = present_value(cash, s["rate"])
    assert isclose(value, present_value(cash[:5], s["rate"]) + terminal / (1 + s["rate"])**5)
    return dict(value=value, dps=cash[:5], terminal=terminal, terminal_fraction=terminal / (1 + s["rate"])**5 / value, rows=rows)


def check_operating_example(facts, budget, scenario):
    """一股、无债、无税、无资本开支；两年矿寿中首年产生1元，第二年耗尽。"""
    f = {k: 0.0 for k in facts}
    f.update(a_shares=1, h1_parent_statutory_reserve=0.5, q3_pretax=11.25,
             q3_own_mt=1, q3_own_revenue=0.02, q3_coal_volumes=[1, 0, 0])
    b = {k: 0.0 for k in budget}
    b.update(normal_prices=[20, 20, 20], parent_ebit_share=1, investee_sale_year=10)
    s = dict(scenario, rate=0.10, life=2, late_capex_delta=0)
    toy = cash_path(f, b, s)
    assert toy["dps"] == [1, 0]
    assert isclose(toy["value"], 1 / 1.10)


def result(inputs):
    f, b = inputs["facts"], inputs["budget"]
    assert isclose(sum(f["q3_coal_volumes"]), f["q3_own_mt"])
    check_operating_example(f, b, b["scenarios"]["base_low"])
    hand = dividend_payment(15, 3, 8, 20)
    assert hand == (7, 0, 8)
    assert isclose(present_value([hand[2], 11], .10), 8/1.10 + 11/1.10**2)
    cases = {k: cash_path(f, b, s) for k, s in b["scenarios"].items()}
    low, high = cases["base_low"], cases["base_high"]
    assert low["dps"] == high["dps"]
    scenario_values = {k: round(c["value"], 2) for k, c in cases.items()}
    assert list(scenario_values.values()) == sorted(scenario_values.values())
    rates = {k: b["scenarios"]["base_" + k]["rate"] for k in ("low", "high")}
    holder = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY", "model_as_of": inputs["information_cutoff"],
        "base_case_distributions_per_share": [round(x, 6) for x in low["dps"]],
        "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": round(low["terminal"], 6), "high": round(high["terminal"], 6)}}
    }
    position = starting_position(f)
    auxiliary = {}
    for side, p in b["pb_roe"].items():
        franchise = present_value([p["roe"] - p["rate"]] * p["competitive_advantage_years"], p["rate"])
        auxiliary[side] = round(position["available_book"] / position["shares"] * (1 + franchise), 2)
    normal, recent_price, normal_price = profit_anchor(f, b)
    life_case = dict(b["scenarios"]["base_low"], rate=0.08, late_capex_delta=0)
    mid = cash_path(f, b, life_case)
    sensitivity = {
        "midpoint": mid["value"],
        "no_placing": cash_path(f, b, life_case, placing=False)["value"],
        "external_coal_minus20": cash_path(f, b, dict(life_case, coal_delta=-20))["value"],
        "maintenance_capex_plus5": cash_path(f, b, dict(life_case, late_capex_delta=5))["value"],
        "sub_remits_60pct_every_five": cash_path(f, b, dict(life_case, upstream=.60, sweep_interval=5))["value"],
        "life30": cash_path(f, b, dict(life_case, life=30))["value"]
    }
    return {
        "symbol": inputs["symbol"], "report_period": inputs["report_period"], "information_cutoff": inputs["information_cutoff"],
        "value_range": {"low": scenario_values["base_low"], "high": scenario_values["base_high"], "currency": "CNY"},
        "scenarios": {"currency": "CNY", **scenario_values,
                      "horizon_note": "各路径均按签约配售后的普通股单位，从外售煤价、网络利用、必要资本及融资和上划约束推算有限经营期的税前现金。周期路径第四年恢复，结构受损延续至退出。"},
        "valuation_note": "主方法按全周期交付成本、外售煤价和有限资源寿命预算股东现金。两端前五年经营及派息相同，第六年起维持资本分别每年480亿、440亿元，权益折现率8.5%、7.5%。辅助以期末普通股账面资本及有限年限超额ROE核对。",
        "return_model": holder,
        "return_model_note": "五年税前分配受现款、矿权及工程支出、母公司可分配留存和子公司上划约束。按已签约配售交割后的218.66434304亿股计，分别以8.5%、7.5%折现各端第六年至第四十年现金及扣债清算余额。2026年中期已宣派股息从起点剔除。",
        "ordinary_equity_inputs": position, "annual_midcycle_ebit_bn": round(normal, 4),
        "own_coal_realization": {"reported": round(recent_price, 2), "normal": round(normal_price, 2)},
        "base_first_year_common_profit_bn": round(mid["rows"][0]["common_profit"], 4),
        "base_fifth_year_common_profit_bn": round(mid["rows"][4]["common_profit"], 4),
        "terminal_pv_fractions": {k: round(cases["base_" + k]["terminal_fraction"], 4) for k in rates},
        "discount_rates": rates, "pb_roe_check": auxiliary, "sensitivity_cny": {k: round(v, 2) for k, v in sensitivity.items()}
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DIR / (PERIOD + "-output.json"))
    args = parser.parse_args()
    data = json.loads((DIR / (PERIOD + "-input.json")).read_text())
    args.output.write_text(json.dumps(result(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n")
