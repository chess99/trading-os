"""Shengyi Technology common equity forecast, monetary amounts in CNY 100m.

Run with Python 3.10+ from any directory: `python path/to/2026-Q3.py`.
The sibling input and output are defaults, with optional input and output paths.
"""

import argparse
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


PERIOD = Path(__file__).with_suffix("")
RETURN_NOTE = (
    "两端同用第1—5年每股税前现金1.45、1.60、1.80、2.05、2.30元，"
    "第一年含已批准的0.60元。分别以10.8%和9.8%折现各自第五年普通股终值；"
    "终值含第6—10年经营现金、稳态续值及各主体留存净现金，"
    "已按生益电子可交换债及其独立现金边界处理，采用24.40亿股完全稀释口径。"
)


def discounted_owner_value(dividends, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(dividends, 1)) + (
        terminal / (1 + rate) ** len(dividends)
    )


def exchange_terms(raw):
    prior_exchange = raw["parent_exchange_custody_initial"] - raw["pcb_held_in_custody"]
    face = raw["parent_exchange_issue_face"] - prior_exchange * raw["parent_exchange_reference_price"]
    shares = face / raw["parent_exchange_reference_price"]
    assert 0 < shares < raw["pcb_held_in_custody"]
    current_stake = (raw["pcb_held_directly"] + raw["pcb_held_in_custody"]) / raw["pcb_registered_shares"]
    return face, shares, current_stake


def open_accounts(raw, repay_exchange):
    face, exchange_shares, current_stake = exchange_terms(raw)
    pcb_pool = raw["pcb_cash_eq"] + raw["pcb_trading_assets"]
    materials_pool = raw["group_cash_eq"] + raw["group_trading_assets"] - pcb_pool
    pcb_cash = pcb_pool - raw["pcb_min_operating_cash"] - raw["pcb_post_close_buyback"]
    materials_cash = materials_pool - raw["materials_min_operating_cash"] - raw["group_post_close_buyback"]
    assert isclose(materials_pool + pcb_pool, raw["group_cash_eq"] + raw["group_trading_assets"])
    materials_debt = raw["group_nonbond_debt"] - raw["pcb_debt"]
    pcb_weight = current_stake
    exchange_tax = 0.0
    if repay_exchange:
        # Ring-fence the face principal from opening cash so it cannot fund dividends.
        materials_cash -= face
    else:
        pcb_weight -= exchange_shares / raw["pcb_registered_shares"]
        exchange_tax = (face - exchange_shares * raw["pcb_exchange_stock_tax_basis"]) * raw["pcb_exchange_tax_rate"]
        materials_cash -= exchange_tax
    parent_pool = raw["parent_cash_eq"] + raw["parent_trading_assets"] - raw["group_post_close_buyback"]
    parent_available = parent_pool - raw["parent_nonbond_debt"] - raw["parent_min_accessible_cash"]
    parent_available -= face if repay_exchange else exchange_tax
    shares = raw["parent_registered_shares"] + raw["parent_net_incremental_incentive_reserve"]
    return {
        "materials_cash": materials_cash, "pcb_cash": pcb_cash,
        "materials_debt": materials_debt, "pcb_debt": raw["pcb_debt"],
        "parent_payable_cash": min(parent_available, materials_cash),
        "legal_profit": raw["parent_existing_legal_distributable"],
        "pcb_economic_stake": pcb_weight, "shares": shares, "exchange_tax_budget": exchange_tax,
    }


def operation(line, index, prior_nwc, debt):
    if "ccl_sale_area_million_sqm" in line:
        area = line["ccl_sale_area_million_sqm"][index]
        bundled_index = line["ccl_bundle_revenue_index"][index]
        revenue = area * bundled_index / 100 + line["other_revenue"][index]
    else:
        revenue = line["revenue"][index]
    nopat = revenue * line["margin"][index]
    depreciation = line["da"][index]
    capex = line["capex"][index]
    nwc = revenue * line["nwc_pct"][index]
    operating_cash = nopat + depreciation - capex - (nwc - prior_nwc)
    interest = debt * line["interest"] * 0.85
    return {
        "revenue": revenue, "nopat": nopat, "capex": capex, "depreciation": depreciation,
        "nwc": nwc, "operating_cash": operating_cash, "after_tax_interest": interest,
        "cash_after_interest": operating_cash - interest,
    }


def fund_deficit(cash, debt, financing_ceiling):
    funding = max(-cash, 0)
    if debt + funding > financing_ceiling:
        raise ValueError("The operating plan exceeds the modeled financing ceiling")
    return cash + funding, debt + funding


def operating_terminal(nopat, transition, roi, mature_growth, rate):
    assert rate > mature_growth and roi > mature_growth
    transition_value = 0.0
    for year, growth in enumerate(transition, 1):
        assert 0 <= growth <= roi
        increase = nopat * growth
        nopat += increase
        transition_value += (nopat - increase / roi) / (1 + rate) ** year
    mature_cash = nopat * (1 + mature_growth) * (1 - mature_growth / roi)
    perpetuity_value = mature_cash / (rate - mature_growth) / (1 + rate) ** len(transition)
    return transition_value + perpetuity_value, perpetuity_value


def previous_operating_terminal(revenue, nopat, nwc_pct, final_margin, prior, rate):
    """Follow the old capacity-growth fade and net investment as a share of sales."""
    transition_value = 0.0
    initial_margin = nopat / revenue
    for year in range(1, 11):
        growth = max(prior["steady_growth"], 0.05 - (year - 1) * 0.006)
        increase = revenue * growth
        revenue += increase
        margin = initial_margin + (final_margin - initial_margin) * year / 10
        operating_cash = revenue * (margin - prior["recurring_net_fixed_rate"]) - nwc_pct * increase
        transition_value += operating_cash / (1 + rate) ** year
    growth = prior["steady_growth"]
    mature_cash = revenue * (1 + growth) * (final_margin - prior["recurring_net_fixed_rate"])
    mature_cash -= nwc_pct * revenue * growth
    perpetuity_value = mature_cash / (rate - growth) / (1 + rate) ** 10
    return transition_value + perpetuity_value, perpetuity_value


def replay_previous_input(template, prior, endpoint):
    case = deepcopy(template)
    shift = prior["ebit_margin_shifts"][endpoint]
    case["discount"] = prior["discounts"][endpoint]
    materials, pcb = case["materials"], case["pcb"]
    area = [prior["materials_initial_area"]]
    pcb_revenue = [prior["pcb_initial_revenue"]]
    price_growth = prior["price_mix_growth"]
    for material_growth, pcb_growth in zip(prior["material_volume_growth"], prior["pcb_volume_growth"]):
        area.append(area[-1] * (1 + material_growth))
        pcb_revenue.append(pcb_revenue[-1] * (1 + pcb_growth) * (1 + price_growth))
    materials["ccl_sale_area_million_sqm"] = area
    materials["ccl_bundle_revenue_index"] = [prior["materials_initial_index"] * (1 + price_growth) ** y for y in range(5)]
    materials["other_revenue"] = [prior["materials_initial_other"] * (1 + price_growth) ** y for y in range(5)]
    pcb["revenue"] = pcb_revenue
    for line, prefix in ((materials, "materials"), (pcb, "pcb")):
        start, end = prior[prefix + "_prior_ebit_start"], prior[prefix + "_prior_ebit_end"]
        line["margin"] = [(start + shift + (end - start) * y / 14) * 0.85 for y in range(5)]
        line["capex"] = prior[prefix + "_first_five_capex"]
        line["nwc_pct"] = [prior[prefix + "_nwc_pct"]] * 5
        line["interest"] = 0.035
    return case


def run_case(raw, case, repay_exchange=False, previous=None):
    opening = open_accounts(raw, repay_exchange)
    pcb_weight = opening["pcb_economic_stake"]
    shares = opening["shares"]
    materials_cash, pcb_cash = opening["materials_cash"], opening["pcb_cash"]
    materials_debt, pcb_debt = opening["materials_debt"], opening["pcb_debt"]
    available, legal_profit = opening["parent_payable_cash"], opening["legal_profit"]
    materials_nwc, pcb_nwc = raw["materials_opening_nwc"], raw["pcb_opening_nwc"]
    schedule = []
    for year, dividend in enumerate(case["dividends"]):
        materials = operation(case["materials"], year, materials_nwc, materials_debt)
        pcb = operation(case["pcb"], year, pcb_nwc, pcb_debt)
        materials_nwc, pcb_nwc = materials["nwc"], pcb["nwc"]
        materials_flow, pcb_flow = materials["cash_after_interest"], pcb["cash_after_interest"]
        pcb_paid = min(max(pcb_flow, 0) * case["pcb_payout_ratio"], max(pcb_cash + pcb_flow, 0))
        parent_from_pcb = pcb_paid * pcb_weight
        prior_net_cash = materials_cash - materials_debt + pcb_weight * (pcb_cash - pcb_debt)
        pcb_cash, pcb_debt = fund_deficit(pcb_cash + pcb_flow - pcb_paid, pcb_debt, raw["pcb_financing_limit"])
        materials_cash, materials_debt = fund_deficit(
            materials_cash + materials_flow + parent_from_pcb, materials_debt, raw["materials_financing_limit"],
        )
        upstream_materials = materials_flow * case["upstream_ratio"] if materials_flow >= 0 else materials_flow
        available = max(0, min(materials_cash, available + upstream_materials + parent_from_pcb))
        legal_profit += 0.5 * max(materials["nopat"] - materials["after_tax_interest"], 0) + parent_from_pcb
        planned_payment = shares * dividend
        paid = min(planned_payment, available, legal_profit)
        if year == 0:
            assert paid >= raw["approved_first_period_dividend_per_share"] * shares
        materials_cash -= paid
        available -= paid
        legal_profit -= paid
        owner_net_cash = materials_cash - materials_debt + pcb_weight * (pcb_cash - pcb_debt)
        assert isclose(owner_net_cash, prior_net_cash + materials_flow + pcb_weight * pcb_flow - paid, abs_tol=1e-8)
        schedule.append({
            "materials": materials, "pcb": pcb, "pcb_distributed": pcb_paid,
            "pcb_upstream_parent": parent_from_pcb, "owner_distributed": paid,
            "distribution_per_share": paid / shares, "parent_accessible_after_payment": available,
            "parent_legal_profit_after_payment": legal_profit,
            "materials_cash": materials_cash, "materials_debt": materials_debt,
            "pcb_cash": pcb_cash, "pcb_debt": pcb_debt, "owner_net_cash": owner_net_cash,
        })

    final = schedule[-1]
    rate, growth = case["discount"], case["terminal_growth"]
    def project_terminal(line):
        final_operating = final[line]
        if previous is None:
            return operating_terminal(
                final_operating["nopat"], case[line]["transition_growth"],
                case[line + "_terminal_iroic"], growth, rate,
            )
        prior, endpoint = previous
        prior_margin = (prior[line + "_prior_ebit_end"] + prior["ebit_margin_shifts"][endpoint]) * 0.85
        return previous_operating_terminal(
            final_operating["revenue"], final_operating["nopat"],
            case[line]["nwc_pct"][-1], prior_margin, prior, rate,
        )

    materials_ev, materials_perpetuity = project_terminal("materials")
    pcb_ev, pcb_perpetuity = project_terminal("pcb")
    secondary_ev = final["materials"]["nopat"] * case["materials_exit_multiple"]
    secondary_ev += pcb_weight * final["pcb"]["nopat"] * case["pcb_exit_multiple"]
    terminal = (materials_ev + pcb_weight * pcb_ev + final["owner_net_cash"]) / shares
    secondary_terminal = (secondary_ev + final["owner_net_cash"]) / shares
    dividends = [row["distribution_per_share"] for row in schedule]
    present = discounted_owner_value(dividends, terminal, rate)
    first, last = schedule[0], schedule[-1]
    incremental_investment = sum(
        row[line]["capex"] - row[line]["depreciation"]
        for row in schedule[1:] for line in ("materials", "pcb")
    ) + (last["materials"]["nwc"] + last["pcb"]["nwc"] - first["materials"]["nwc"] - first["pcb"]["nwc"])
    incremental_profit = sum(last[line]["nopat"] - first[line]["nopat"] for line in ("materials", "pcb"))
    return {
        "opening": opening, "schedule": schedule, "discount": rate, "present": present,
        "terminal": terminal, "secondary_present": discounted_owner_value(dividends, secondary_terminal, rate),
        "secondary_terminal": secondary_terminal,
        "terminal_pv_share": terminal / (1 + rate) ** 5 / present,
        "post_y10_perpetuity_pv_share": (materials_perpetuity + pcb_weight * pcb_perpetuity) / shares / (1 + rate) ** 5 / present,
        "incremental_capital_y1_y5": incremental_investment,
        "incremental_nopat_y1_y5": incremental_profit,
    }


def compact(result):
    keys = ("discount", "present", "terminal", "secondary_present", "secondary_terminal", "terminal_pv_share",
            "post_y10_perpetuity_pv_share", "incremental_capital_y1_y5", "incremental_nopat_y1_y5")
    brief = {key: round(result[key], 7) for key in keys}
    brief["schedule"] = result["schedule"]
    return brief


def previous_comparison(data, cases):
    raw, prior = data["opening"], data["legacy_comparison"]
    early_cash = {
        **raw, "group_post_close_buyback": prior["opening_group_buyback_prev"],
        "pcb_post_close_buyback": prior["opening_pcb_buyback_prev"],
    }
    comparison = {}
    for endpoint, label in enumerate(("base_low", "base_high")):
        current = data["cases"][label]
        earlier = replay_previous_input(current, prior, endpoint)
        previous = (prior, endpoint)
        first = run_case(early_cash, earlier, previous=previous)
        updated_open = run_case(raw, earlier, previous=previous)
        new_mix = run_case(raw, current, previous=previous)
        comparison[label] = {
            "prior_operating_path_on_current_method_before_extra_buybacks": round(first["present"], 2),
            "prior_operating_path_on_current_opening": round(updated_open["present"], 2),
            "updated_first_five_with_legacy_transition_and_reinvestment": round(new_mix["present"], 2),
            "current_full_path": round(cases[label]["present"], 2),
        }
    return comparison


def calculate(data):
    assert isclose(discounted_owner_value([2, 2, 2, 2, 2], 20, 0.10), 20.0)
    check_term, check_gordon = operating_terminal(10, [0] * 5, 0.20, 0.0, 0.10)
    assert isclose(check_term, 100) and isclose(check_gordon, 100 / 1.1 ** 5)
    raw = data["opening"]
    cases = {name: run_case(raw, case) for name, case in data["cases"].items()}
    low, high = cases["base_low"], cases["base_high"]
    dividends = [round(row["distribution_per_share"], 2) for row in low["schedule"]]
    assert dividends == data["cases"]["base_low"]["dividends"] == data["cases"]["base_high"]["dividends"]
    assert all(isclose(a, b["distribution_per_share"], abs_tol=1e-9) for a, b in zip(dividends, high["schedule"]))
    anchors = {name: round(result["present"], 2) for name, result in cases.items()}
    assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0

    baseline = data["cases"]["base_low"]
    margin_case, working_capital_case, discount_case = (deepcopy(baseline) for _ in range(3))
    margin_case["materials"]["margin"] = [value - 0.03 for value in baseline["materials"]["margin"]]
    working_capital_case["materials"]["nwc_pct"] = [value + 0.05 for value in baseline["materials"]["nwc_pct"]]
    discount_case["discount"] += 0.01
    lower_economics = deepcopy(baseline)
    lower_economics["materials"]["ccl_bundle_revenue_index"] = [
        value * 0.85 for value in baseline["materials"]["ccl_bundle_revenue_index"]
    ]
    lower_economics["materials"]["margin"] = [value - 0.04 for value in baseline["materials"]["margin"]]
    face, exchanged, stake = exchange_terms(raw)
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["model_as_of"],
            "base_case_distributions_per_share": dividends,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": round(low["terminal"], 4), "high": round(high["terminal"], 4)},
            },
        },
        "scenarios": {
            "currency": "CNY", **anchors,
            "horizon_note": "五年普通股现金加第五年剩余权益折现。结构受损同时降低产品毛利和融资余量，周期偏弱保留认证能力，较乐观情景纳入更快放量并承担对应资本投入。",
        },
        "return_model_note": RETURN_NOTE,
        "opening_bridge": {**low["opening"], "pcb_current_economic_stake": stake,
                           "pcb_exchange_face_estimate": face, "pcb_additional_exchange_shares": exchanged},
        "scenario_results": {name: compact(result) for name, result in cases.items()},
        "previous_report_comparison_per_share": previous_comparison(data, cases),
        "base_low_sensitivities_per_share": {
            "materials_nopat_margin_minus_3pp": round(run_case(raw, margin_case)["present"], 2),
            "materials_nwc_pct_plus_5pp": round(run_case(raw, working_capital_case)["present"], 2),
            "discount_plus_1pp": round(run_case(raw, discount_case)["present"], 2),
            "materials_index_minus_15pct_and_margin_minus_4pp": round(run_case(raw, lower_economics)["present"], 2),
            "repay_pcb_exchange_bond_keep_custody": round(run_case(raw, baseline, repay_exchange=True)["present"], 2),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=PERIOD.with_name(PERIOD.name + "-input.json"))
    parser.add_argument("--output", type=Path, default=PERIOD.with_name(PERIOD.name + "-output.json"))
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
