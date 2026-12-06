"""万华化学 2026-Q3。除每股数值外，金额为人民币十亿元。"""

import json
from copy import deepcopy
from decimal import Decimal, ROUND_DOWN
from math import isclose
from pathlib import Path


HERE = Path(__file__).resolve().parent
SEGMENTS = ("polyurethane", "petrochemicals", "fine_materials")
BASE_CASES = ("base_low", "base_high")
CASE_NAMES = ("structural_bear", "cyclical_bear", *BASE_CASES, "bull")


def present_value(distributions, terminal, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal / (1 + rate) ** len(distributions)
    )


def amount_per_share(amount, shares_bn):
    return amount / shares_bn


def initial_bridge(facts, assumptions):
    gross_debt = sum(facts["group_financial_liabilities_bn"].values()) + (
        assumptions["commercial_paper_proxy_bn"] + assumptions["financing_trade_bills_proxy_bn"]
    )
    assert 0 <= assumptions["financing_trade_bills_proxy_bn"] <= facts["group_trade_bills_bn"]
    cash = facts["group_cash_equivalents_bn"]
    financing_claims = (
        gross_debt + assumptions["opening_project_payables_proxy_bn"]
    )
    operating_cash = assumptions["group_minimum_operating_cash_bn"]
    assert 0 < operating_cash < cash <= facts["group_monetary_assets_bn"]
    assert isclose(facts["common_book_bn"] + facts["minority_book_bn"], facts["group_book_bn"])
    return {
        "gross_financial_debt_and_leases_bn": gross_debt,
        "engineering_payable_proxy_bn": assumptions["opening_project_payables_proxy_bn"],
        "cash_equivalents_bn": cash,
        "minimum_operating_cash_bn": operating_cash,
        "excess_cash_bn": cash - operating_cash,
        "net_financing_claims_bn": financing_claims - cash + operating_cash,
        "opening_common_book_bn": facts["common_book_bn"],
    }


def forecast(case, facts, assumptions, bridge, distributions=None):
    shares_bn = facts["shares"] / 1e9
    net_debt = bridge["net_financing_claims_bn"]
    engineering_payables = bridge["engineering_payable_proxy_bn"]
    book = bridge["opening_common_book_bn"]
    parent_cash = facts["parent_cash_equivalents_bn"]
    parent_legal_profit = facts["parent_undistributed_profit_bn"]
    capital = assumptions["opening_operating_capital_bn"]
    rows = []

    for index, flow in enumerate(case["annual"]):
        sales = dict(zip(SEGMENTS, flow["series_sales_bn"], strict=True))
        margins = dict(zip(SEGMENTS, flow["series_gross_margins"], strict=True))
        net_other_sales = flow["other_less_eliminations_bn"]
        revenue = sum(sales.values()) + net_other_sales
        gross = sum(sales[key] * margins[key] for key in SEGMENTS) + flow["other_gross_bn"]
        ebit = gross - revenue * flow["operating_cost_ratio"]
        nopat = ebit * (1 - case["tax_rate"])
        # 新形成的资产全额计入预算。已入账工程欠款进入期初债务桥。
        reinvestment = (
            flow["maintenance_capex_bn"] + flow["growth_capex_bn"] + flow["working_capital_increase_bn"]
            - flow["da_bn"]
        )
        fcff = nopat - reinvestment
        # 经营现金对应营运资本。此处只按另列经营现金后净金融债估算净融资成本。
        interest = max(0, net_debt - engineering_payables) * case["cash_financing_rate"]
        after_tax_interest = interest * (1 - case["tax_rate"])
        group_profit = nopat - after_tax_interest + flow["affiliate_earnings_bn"]
        minority_profit = max(group_profit, 0) * flow["minority_profit_share"]
        minority_cash = minority_profit * case["minority_payout"]
        common_profit = group_profit - minority_profit
        cash_before_ordinary_distribution = (
            fcff - after_tax_interest + flow["affiliate_cash_bn"] - minority_cash
        )
        parent_cash_budget = (
            parent_cash + flow["parent_own_net_cash_bn"] + flow["parent_affiliate_cash_bn"]
        )
        parent_legal_profit += flow["parent_legal_earnings_bn"]
        parent_capacity = min(
            max(0, parent_cash_budget - assumptions["parent_minimum_cash_bn"]),
            max(0, parent_legal_profit),
        )
        engineering_payment = min(engineering_payables, assumptions["engineering_payments_bn"][index])
        group_capacity = max(
            0, cash_before_ordinary_distribution - max(engineering_payment, flow["debt_reduction_floor_bn"])
        )
        payout_capacity = min(parent_capacity, group_capacity)
        planned = flow["planned_distribution_per_share"] * shares_bn
        dividend = min(planned, payout_capacity) if distributions is None else distributions[index] * shares_bn
        assert 0 <= dividend <= payout_capacity + 1e-9
        new_debt = net_debt - cash_before_ordinary_distribution + dividend
        new_book = book + common_profit - dividend
        assert isclose(net_debt - new_debt, cash_before_ordinary_distribution - dividend)
        assert isclose(new_book - book, common_profit - dividend)
        capital += reinvestment
        engineering_payables -= engineering_payment
        parent_cash = parent_cash_budget - dividend
        parent_legal_profit -= dividend
        rows.append({
            "revenue_bn": revenue,
            "gross_bn": gross,
            "ebit_bn": ebit,
            "nopat_bn": nopat,
            "fcff_bn": fcff,
            "maintenance_capex_bn": flow["maintenance_capex_bn"],
            "growth_capex_bn": flow["growth_capex_bn"],
            "working_capital_increase_bn": flow["working_capital_increase_bn"],
            "economic_reinvestment_bn": reinvestment,
            "invested_capital_bn": capital,
            "net_financing_cost_after_tax_bn": after_tax_interest,
            "minority_profit_bn": minority_profit,
            "minority_payout_bn": minority_cash,
            "common_profit_bn": common_profit,
            "distribution_bn": dividend,
            "distribution_per_share": amount_per_share(dividend, shares_bn),
            "end_net_financing_claims_bn": new_debt,
            "end_unpaid_engineering_bn": engineering_payables,
            "end_common_book_bn": new_book,
            "parent_cash_after_distribution_bn": parent_cash,
            "parent_undistributed_profit_bn": parent_legal_profit,
        })
        net_debt, book = new_debt, new_book

    return rows


def terminal_values(case, facts, assumptions, bridge, last):
    shares_bn = facts["shares"] / 1e9
    growth = case["terminal_growth"]
    terminal_nopat = last["nopat_bn"] * (1 + growth)
    terminal_reinvestment = terminal_nopat * growth / case["terminal_incremental_roic"]
    terminal_fcff = terminal_nopat - terminal_reinvestment
    assert case["terminal_wacc"] > growth and case["equity_discount_rate"] > growth
    enterprise = terminal_fcff / (case["terminal_wacc"] - growth)
    financing = last["end_net_financing_claims_bn"]
    after_tax_financing_cost = (
        max(0, financing - last["end_unpaid_engineering_bn"]) * case["cash_financing_rate"]
        * (1 - case["tax_rate"])
    )
    group_y6_profit = terminal_nopat - after_tax_financing_cost + case["terminal_affiliate_earnings_bn"]
    minority_y6_profit = max(group_y6_profit, 0) * case["annual"][-1]["minority_profit_share"]
    minority_value = minority_y6_profit * case["minority_terminal_multiple"]
    common_y6_profit = group_y6_profit - minority_y6_profit
    residual = enterprise - financing - minority_value + case["affiliate_terminal_value_bn"]
    common = max(0, residual)
    # 辅法由五年留存形成的普通股净资产和正常化 ROE 得出终态 PB。
    book = last["end_common_book_bn"]
    roe = common_y6_profit / book
    pb = (roe - growth) / (case["equity_discount_rate"] - growth)
    pb_common = book * pb
    assert pb_common > 0
    return {
        "terminal_nopat_bn": terminal_nopat,
        "terminal_reinvestment_bn": terminal_reinvestment,
        "terminal_fcff_bn": terminal_fcff,
        "terminal_enterprise_value_bn": enterprise,
        "terminal_group_financing_claims_bn": financing,
        "terminal_minority_y6_profit_bn": minority_y6_profit,
        "terminal_minority_equity_bn": minority_value,
        "terminal_affiliate_equity_bn": case["affiliate_terminal_value_bn"],
        "terminal_equity_before_limited_liability_bn": residual,
        "terminal_common_equity_bn": common,
        "terminal_common_per_share": amount_per_share(common, shares_bn),
        "terminal_y6_common_profit_bn": common_y6_profit,
        "terminal_roe": roe,
        "terminal_pb": pb,
        "pb_terminal_common_per_share": amount_per_share(pb_common, shares_bn),
    }


def run_case(case, facts, assumptions, bridge, distributions=None):
    rows = forecast(case, facts, assumptions, bridge, distributions)
    paid = [row["distribution_per_share"] for row in rows]
    terminal = terminal_values(case, facts, assumptions, bridge, rows[-1])
    rate = case["equity_discount_rate"]
    terminal_per_share = terminal["terminal_common_per_share"]
    primary = present_value(paid, terminal_per_share, rate)
    secondary = present_value(paid, terminal["pb_terminal_common_per_share"], rate)
    return {
        "equity_discount_rate": rate,
        "annual": rows,
        "distributions_per_share": paid,
        **terminal,
        "primary_value_per_share": primary,
        "secondary_value_per_share": secondary,
        "pv_terminal_share": present_value([0] * len(paid), terminal_per_share, rate) / primary if primary else None,
        "incremental_roic_y1_to_y5": (
            (rows[-1]["nopat_bn"] - rows[0]["nopat_bn"])
            / (rows[-1]["invested_capital_bn"] - rows[0]["invested_capital_bn"])
        ),
    }


def sensitivities(case, facts, assumptions, bridge, distributions):
    primary_changes = {}
    for key, value in (
        ("terminal_wacc", case["terminal_wacc"] + 0.01),
        ("cash_financing_rate", case["cash_financing_rate"] + 0.01),
        ("opening_project_payables_proxy_bn", assumptions["opening_project_payables_proxy_bn"] + 5),
        ("group_minimum_operating_cash_bn", assumptions["group_minimum_operating_cash_bn"] + 5),
        ("financing_trade_bills_proxy_bn", facts["group_trade_bills_bn"]),
    ):
        changed_case = deepcopy(case)
        changed_assumptions = deepcopy(assumptions)
        if key in changed_case:
            changed_case[key] = value
        else:
            changed_assumptions[key] = value
        changed_bridge = initial_bridge(facts, changed_assumptions)
        check = run_case(changed_case, facts, changed_assumptions, changed_bridge)
        primary_changes[key] = check["primary_value_per_share"]
    stressed = deepcopy(case)
    stressed["annual"][-1]["series_gross_margins"][0] -= 0.02
    primary_changes["y5_polyurethane_gross_margin_minus_2pp"] = run_case(
        stressed, facts, assumptions, bridge
    )["primary_value_per_share"]
    base = run_case(case, facts, assumptions, bridge, distributions)["primary_value_per_share"]
    return {key: round(value - base, 2) for key, value in primary_changes.items()}


def distressed_recovery(case, result, facts, sale_proceeds):
    claims = (
        result["terminal_group_financing_claims_bn"] + result["terminal_minority_equity_bn"]
        - result["terminal_affiliate_equity_bn"]
    )
    shares_bn = facts["shares"] / 1e9
    return {
        "break_even_operating_asset_recovery_bn": claims,
        "proceeds_sensitivity": [
            {
                "net_operating_asset_sale_proceeds_before_financing_bn": proceeds,
                "ordinary_equity_recovery_bn": max(0, proceeds - claims),
                "pv_per_share": round(
                    present_value(
                        [0] * len(case["annual"]),
                        amount_per_share(max(0, proceeds - claims), shares_bn),
                        case["equity_discount_rate"],
                    ),
                    2,
                ),
            }
            for proceeds in sale_proceeds
        ],
    }


def solve(data):
    facts = data["facts"]
    assumptions = data["bridge_assumptions"]
    cases = data["cases"]
    bridge = initial_bridge(facts, assumptions)
    assert all(
        sum(row["growth_capex_bn"] for row in case["annual"])
        >= facts["h1_long_term_asset_purchase_commitments_bn"]
        for case in cases.values()
    )
    rates = {cases[name]["equity_discount_rate"] for name in BASE_CASES}
    assert len(rates) == 1
    unconstrained = [run_case(cases[name], facts, assumptions, bridge) for name in BASE_CASES]
    shared_payout = [
        round(min(a, b), 10)
        for a, b in zip(*(r["distributions_per_share"] for r in unconstrained), strict=True)
    ]
    # 公布到 4 位小数后重新用于正式计算，向下舍入保证实际支付上限。
    shared_payout = [
        float(Decimal(str(paid)).quantize(Decimal("0.0001"), rounding=ROUND_DOWN))
        for paid in shared_payout
    ]
    results = {
        name: run_case(cases[name], facts, assumptions, bridge, shared_payout if name in BASE_CASES else None)
        for name in CASE_NAMES
    }
    anchors = {}
    terminals = {}
    for name in CASE_NAMES:
        result = results[name]
        terminal = round(result["terminal_common_per_share"], 4)
        official_payout = shared_payout if name in BASE_CASES else result["distributions_per_share"]
        anchors[name] = round(present_value(official_payout, terminal, result["equity_discount_rate"]), 2)
        terminals[name] = terminal
    assert list(anchors.values()) == sorted(anchors.values())
    assert all(anchor >= 0 for anchor in anchors.values())
    assert terminals["base_low"] < terminals["base_high"]
    low, high = (anchors[name] for name in BASE_CASES)
    currency = "CNY"
    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {"low": low, "high": high, "currency": currency},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": currency,
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": shared_payout,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": terminals["base_low"], "high": terminals["base_high"]}
            },
        },
        "scenarios": {"currency": currency, **anchors, "horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"],
        "opening_bridge": bridge,
        "case_results": results,
        "base_low_sensitivity_cny_per_share": sensitivities(
            cases["base_low"], facts, assumptions, bridge, shared_payout
        ),
        "structural_recovery_sensitivity": distressed_recovery(
            cases["structural_bear"], results["structural_bear"], facts,
            assumptions["distressed_operating_asset_sale_proceeds_bn"],
        ),
    }


def self_check():
    # 10% 折现下，第一年现金 11 元及第二年现金 12.1 元各值 10 元。
    assert isclose(present_value([11, 12.1], 0, 0.1), 20)
    assert isclose(present_value([11, 0], 12.1, 0.1), 20)


if __name__ == "__main__":
    self_check()
    source = HERE / "2026-Q3-input.json"
    output = HERE / "2026-Q3-output.json"
    result = solve(json.loads(source.read_text(encoding="utf-8")))
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
