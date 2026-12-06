#!/usr/bin/env python3
"""东方电缆普通股现金模型。标准库即可运行。

python 2026-Q3.py 重算周期结果；--output 指定其他输出路径；
--full-output 可把逐年轨迹写入工作目录。单位见同名输入文件。
"""

import argparse
import copy
import json
from pathlib import Path

ZERO_MARGIN_SHIFT = (0, 0, 0)


def near(a, b):
    assert abs(a - b) < 2e-7 * max(1, abs(a), abs(b)), (a, b)


def legal(re, res, cap, profit, rate=0.1, ceiling=0.5):
    # Profit first repairs accumulated losses; reserve only on remainder; cap at 50% capital.
    taxable_for_reserve = max(0, profit + min(0, re))
    transfer = min(max(0, ceiling * cap - res), rate * taxable_for_reserve)
    return re + profit - transfer, res + transfer, transfer


def initial(q):
    s = {k: q[k] for k in ["shares", "investment", "loan"]}
    s.update(
        cash_p=q["cash_p"],
        cash_s=q["cash_s"],
        debt_p=q["debt_p"],
        debt_s=q["debt_s"],
        re_p=q["p_re"],
        reserve_p=q["p_reserve"],
        capital_p=q["p_capital"],
        re_s=q["s_re"],
        reserve_s=q["s_reserve"],
        capital_s=q["s_capital"],
        ppe_p=q["ppe_p"],
        ppe_s=q["ppe_s"],
        other_p=q["other_p"],
        other_s=q["other_s"],
        wc_s=q["wc_s"],
        div_rec=0.0,
        div_pay=0.0,
    )
    pe = q["group_equity"] - q["s_equity"] * q["sub_ownership"] + q["investment"]
    s["wc_p"] = (
        pe + q["debt_p"] - q["cash_p"] - q["investment"] - q["loan"] - q["ppe_p"] - q["other_p"]
    )
    s["other_equity_p"] = pe - s["re_p"] - s["reserve_p"] - s["capital_p"]
    se = s["cash_s"] + s["wc_s"] + s["ppe_s"] + s["other_s"] - s["debt_s"] - s["loan"]
    s["treasury_remaining"] = q["treasury"]
    s["treasury_cost"] = q["treasury_cost"]
    s["capital_premium_p"] = q["parent_premium"]
    s["other_equity_residual_p"] = s["other_equity_p"] - s["capital_premium_p"] + s["treasury_cost"]
    s["other_equity_s"] = se - s["re_s"] - s["reserve_s"] - s["capital_s"]
    return s


def equity(s, sub=False):
    t = "s" if sub else "p"
    return s["re_" + t] + s["reserve_" + t] + s["capital_" + t] + s["other_equity_" + t]


def check(s):
    near(
        s["other_equity_p"],
        s["capital_premium_p"] - s["treasury_cost"] + s["other_equity_residual_p"],
    )
    near(
        s["cash_p"]
        + s["wc_p"]
        + s["ppe_p"]
        + s["other_p"]
        + s["investment"]
        + s["loan"]
        + s["div_rec"]
        - s["debt_p"],
        equity(s),
    )
    near(
        s["cash_s"]
        + s["wc_s"]
        + s["ppe_s"]
        + s["other_s"]
        - s["debt_s"]
        - s["loan"]
        - s["div_pay"],
        equity(s, True),
    )
    assert (
        min(
            s["cash_p"],
            s["cash_s"],
            s["debt_p"],
            s["debt_s"],
            s["loan"],
            s["div_rec"],
            s["div_pay"],
        )
        > -1e-8
    )


def operations(y, prev, q, sc, method):
    rev = q["revenue"][min(y, 5) - 1][:]
    if y > 5:
        rev = prev["revenues"][:]
        g = (
            q["growth_after5"]
            * sc.get("growth_factor", 1)
            * max(0, (q["steady_year"] - y) / (q["steady_year"] - 5))
        )
        rev = [v * (1 + g) for v in rev]
    else:
        rev = [v * sc.get("sales_factor", 1) for v in rev]
    temporary = y <= sc.get("delay_years", 0)
    if temporary and y <= 5:
        rev = [v * sc.get("sales_factor_first", 1) for v in rev]
    temporary_shift = (
        sc.get("margin_shift_first", ZERO_MARGIN_SHIFT) if temporary else ZERO_MARGIN_SHIFT
    )
    permanent_shift = sc.get("margin_shift", ZERO_MARGIN_SHIFT)
    long_shift = sc.get("long_margin_shift", ZERO_MARGIN_SHIFT)
    fade = min(1, max(0, (y - q["fade_start"]) / (q["steady_year"] - q["fade_start"])))
    margins = [
        base + adjustment + short_term + (long_term - maturity) * fade
        for base, adjustment, short_term, long_term, maturity in zip(
            q["margin"], permanent_shift, temporary_shift, long_shift, q["margin_fade"], strict=True
        )
    ]
    if y <= len(q["sea_margin_ramp"]):
        margins[1] += q["sea_margin_ramp"][y - 1]
    gross = sum(revenue * margin for revenue, margin in zip(rev, margins, strict=True))
    expenses = sum(rev) * q["expense"]
    ebit = gross - expenses
    wc_ramp = q["wc_ramp"][y - 1] if y <= len(q["wc_ramp"]) else 0
    wc = sum(rev) * (
        q["wc_ratio"]
        + wc_ramp
        + sc.get("wc_add", 0)
        + (sc.get("wc_add_first", 0) if temporary else 0)
    )
    growth = 0
    if y <= len(q["growth_capex"]):
        growth = (
            q["growth_capex"][y - 1] * sc.get("growth_factor", 1) * sc.get("capex_multiplier", 1)
        )
        if temporary:
            growth *= sc.get("capex_multiplier_first", 1)
    ppe = prev["ppe"] + growth
    if method == "capital_return":
        # Build earnings from invested operating capital and its return.
        old = prev["capital"]
        g = q["aux_growth"][y - 1] if y <= 5 else 0.025 * max(0, (20 - y) / 15)
        capital = old * (1 + g)
        roic = (
            q["aux_roic"][min(y, 5) - 1]
            if y <= 5
            else q["aux_roic"][-1]
            + (q["aux_steady_roic"] - q["aux_roic"][-1]) * min(1, (y - 5) / 15)
        )
        nopat = old * roic
        ebit = nopat / (1 - q["tax"])
        wc = capital * 0.53
        ppe = capital * 0.47 - q["other_p"] - q["other_s"]
        growth = ppe - prev["ppe"]
        rev = [capital / 0.60 * 0.43, capital / 0.60 * 0.45, capital / 0.60 * 0.12]
        expenses = sum(rev) * q["expense"]
        gross = ebit + expenses
    sub_share = q["sub_profit_share"][min(y, len(q["sub_profit_share"])) - 1]
    return {
        "year": y,
        "revenues": rev,
        "gross_profit": gross,
        "margins": margins if method == "sales_margin" else None,
        "operating_cost": expenses,
        "ebit": ebit,
        "nopat": ebit * (1 - q["tax"]),
        "wc": wc,
        "ppe": ppe,
        "growth_capex": growth,
        "capital": wc + ppe + q["other_p"] + q["other_s"],
        "sub_profit_share": sub_share,
        "method": method,
    }


def step(s, op, q, sc):
    s = copy.deepcopy(s)
    before = copy.deepcopy(s)
    y = op["year"]
    own = q["sub_ownership"]
    grant_expense = q["grant_expense"][y - 1] if y <= len(q["grant_expense"]) else 0
    treasury_cost_transferred = 0
    if y == q["grant_year"]:
        s["shares"] += s["treasury_remaining"]
        s["treasury_remaining"] = 0
        treasury_cost_transferred = s["treasury_cost"]
        s["treasury_cost"] = 0
        s["capital_premium_p"] -= treasury_cost_transferred
    s["other_equity_p"] += grant_expense
    s["capital_premium_p"] += grant_expense
    # Previously declared dividends settle, no second investment income.
    receipt = s["div_rec"]
    nci_old = s["div_pay"] - receipt
    s["cash_s"] -= s["div_pay"]
    s["cash_p"] += receipt
    s["div_rec"] = s["div_pay"] = 0
    # Fixed known equity commitment; no recurring capital return.
    contribution = q["contribution"][y - 1] if y <= len(q["contribution"]) else 0
    s["cash_p"] -= contribution
    s["investment"] += contribution
    s["cash_s"] += contribution
    s["capital_s"] += contribution
    # Capitalize the uncalled external investment without budgeting new earnings.
    commitment = q["external_commitment"][y - 1] if y <= len(q["external_commitment"]) else 0
    s["cash_p"] -= commitment
    s["other_p"] += commitment
    dep_p = before["ppe_p"] * q["depr_rate"]
    dep_s = before["ppe_s"] * q["depr_rate"]
    # Subsidiaries fund most new factory assets. The parent carries most working capital.
    target_ppe_s = q["ppe_s"] + 0.55 * (op["ppe"] - q["ppe_p"] - q["ppe_s"])
    target_ppe_p = op["ppe"] - target_ppe_s
    target_wc_s = op["wc"] * 0.17
    target_wc_p = op["wc"] - target_wc_s
    capex_p = target_ppe_p - before["ppe_p"] + dep_p
    capex_s = target_ppe_s - before["ppe_s"] + dep_s
    # Maintenance replaces depreciation. Target changes capture separately budgeted net investment.
    interest_loan = before["loan"] * q["loan_rate"]
    ip = before["debt_p"] * q["debt_rate"]
    isub = before["debt_s"] * q["debt_rate"]
    yieldp = before["cash_p"] * q["cash_rate"]
    yields = before["cash_s"] * q["cash_rate"]
    pre_s = op["ebit"] * op["sub_profit_share"] - isub - interest_loan + yields
    pre_p = op["ebit"] * (1 - op["sub_profit_share"]) - ip + interest_loan + yieldp
    tax_s = max(0, pre_s) * q["tax"]
    tax_p = max(0, pre_p) * q["tax"]
    profit_s = pre_s - tax_s
    own_profit_p = pre_p - tax_p - grant_expense
    cfp = own_profit_p + grant_expense + dep_p - capex_p - (target_wc_p - before["wc_p"])
    cfs = profit_s + dep_s - capex_s - (target_wc_s - before["wc_s"])
    s["cash_p"] += cfp
    s["cash_s"] += cfs
    s.update(ppe_p=target_ppe_p, ppe_s=target_ppe_s, wc_p=target_wc_p, wc_s=target_wc_s)
    buffer_p = 0.085 * sum(op["revenues"])
    buffer_s = 0.012 * sum(op["revenues"])
    # Subsidiary funding is a loan; no fictitious consolidated external receipt.
    advance = max(0, buffer_s - s["cash_s"])
    s["cash_s"] += advance
    s["cash_p"] -= advance
    s["loan"] += advance
    repay_loan = min(s["loan"], max(0, s["cash_s"] - buffer_s))
    s["cash_s"] -= repay_loan
    s["cash_p"] += repay_loan
    s["loan"] -= repay_loan
    ds = min(s["debt_s"], max(0, s["cash_s"] - buffer_s))
    s["cash_s"] -= ds
    s["debt_s"] -= ds
    s["re_s"], s["reserve_s"], reserve_s = legal(
        s["re_s"],
        s["reserve_s"],
        q["s_registered_capital"],
        profit_s,
        q["sub_reserve_rate"],
        q["sub_reserve_cap"],
    )
    decl = (
        0
        if y <= sc.get("no_upstream", 0)
        else min(max(0, s["re_s"]), max(0, s["cash_s"] - buffer_s))
    )
    s["re_s"] -= decl
    s["div_pay"] = 0.5 * decl
    s["div_rec"] = 0.5 * decl * own
    s["cash_s"] -= 0.5 * decl
    s["cash_p"] += 0.5 * decl * own
    invest_income = decl * own
    profit_p = own_profit_p + invest_income
    s["re_p"], s["reserve_p"], reserve_p = legal(
        s["re_p"], s["reserve_p"], s["capital_p"], profit_p
    )
    # Meet scheduled maturities and the operating buffer before any common payout.
    maturities = q["parent_maturities"]
    if y <= len(maturities):
        due = min(s["debt_p"], maturities[y - 1])
    else:
        due = min(s["debt_p"], max(0, s["cash_p"] - buffer_p))
    need = max(0, buffer_p + due - s["cash_p"])
    new_debt = min(need, max(0, q["max_debt"] - s["debt_p"] + due))
    s["cash_p"] += new_debt
    s["debt_p"] += new_debt
    issue = max(0, buffer_p + due - s["cash_p"])
    newshares = issue / q["issue_price"]
    s["cash_p"] += issue
    s["shares"] += newshares
    s["capital_p"] += newshares
    s["other_equity_p"] += issue - newshares
    s["capital_premium_p"] += issue - newshares
    dp = due
    s["cash_p"] -= dp
    s["debt_p"] -= dp
    payout = q["payout"][min(y, len(q["payout"])) - 1]
    release = max(0, s["cash_p"] - buffer_p) * min(1, max(0, (y - 5) / 8))
    desired = max(max(0, profit_p) * payout, release)
    dividend = min(desired, max(0, s["re_p"]), max(0, s["cash_p"] - buffer_p))
    s["cash_p"] -= dividend
    s["re_p"] -= dividend
    check(s)
    nci = nci_old + 0.5 * decl * (1 - own)
    group_profit = own_profit_p + profit_s
    near(
        s["cash_p"] + s["cash_s"],
        before["cash_p"]
        + before["cash_s"]
        + cfp
        + cfs
        - commitment
        - ds
        - dp
        + new_debt
        + issue
        - dividend
        - nci,
    )
    # Internal distributions and capital transfers cancel in consolidated common equity.
    old_group = equity(before) + own * equity(before, True) - before["investment"]
    new_group = equity(s) + own * equity(s, True) - s["investment"]
    near(
        new_group,
        old_group
        + own_profit_p
        + own * profit_s
        + grant_expense
        - dividend
        + issue
        - contribution * (1 - own),
    )
    return s, dict(
        op,
        opening=before,
        closing=copy.deepcopy(s),
        parent_own_profit=own_profit_p,
        sub_profit=profit_s,
        group_profit=group_profit,
        grant_expense=grant_expense,
        treasury_credit=treasury_cost_transferred,
        capital_premium_transfer_debit=treasury_cost_transferred,
        parent_total_profit=profit_p,
        parent_investment_income=invest_income,
        dividend_receipt_prior=receipt,
        sub_declared=decl,
        sub_paid_current=0.5 * decl,
        parent_dividend=dividend,
        holder_dps=dividend / s["shares"],
        nci_cash=nci,
        capex_p=capex_p,
        capex_s=capex_s,
        depreciation=dep_p + dep_s,
        parent_tax=tax_p,
        sub_tax=tax_s,
        parent_interest=ip,
        sub_interest=isub,
        intercompany_interest=interest_loan,
        parent_operating_cash=own_profit_p + grant_expense + dep_p - (target_wc_p - before["wc_p"]),
        sub_operating_cash=profit_s + dep_s - (target_wc_s - before["wc_s"]),
        parent_reserve_transfer=reserve_p,
        sub_reserve_transfer=reserve_s,
        loan_advance=advance,
        loan_repaid=repay_loan,
        sub_debt_repaid=ds,
        parent_debt_repaid=dp,
        equity_contribution=contribution,
        external_commitment=commitment,
        new_debt=new_debt,
        equity_issue_cash=issue,
        new_shares=newshares,
        buffer_p=buffer_p,
        buffer_s=buffer_s,
    )


def opening_parameters(inputs):
    facts = inputs["reported"]
    allocation = inputs["opening_allocation_budget"]
    q = {**inputs["budget"], **allocation}
    assert facts["group_minority_equity"] == 0 and q["sub_ownership"] == 1
    q.update(
        issued=facts["issued"],
        shares=facts["issued"] - facts["treasury"],
        treasury=facts["treasury"],
        treasury_cost=facts["treasury_cost"],
        cash_p=facts["group_cash_equivalents"] - q["cash_s"],
        debt_p=sum(facts["group_debt_components"]) - q["debt_s"],
        parent_maturities=[
            max(0, sum(facts["group_debt_components"][:2]) - q["debt_s"]),
            *q["parent_later_maturity_budget"],
        ],
        group_equity=facts["group_equity"],
        investment=facts["h1_parent_sub_investment"],
        loan=facts["h1_parent_intercompany_loan"],
        p_re=facts["h1_parent_re"] + facts["q3_common_income"] - allocation["q3_sub_income_budget"],
        p_reserve=facts["h1_parent_reserve"],
        p_capital=facts["issued"],
        parent_premium=facts["h1_parent_premium"],
    )
    q["s_equity"] = q["cash_s"] + q["wc_s"] + q["ppe_s"] + q["other_s"] - q["debt_s"] - q["loan"]
    return q


def discount_cash(distributions, terminal, rate):
    return sum(
        cash / (1 + rate) ** year for year, cash in enumerate(distributions, start=1)
    ) + terminal / (1 + rate) ** len(distributions)


def calculate(inputs, name="base", method="sales_margin", horizon=60):
    path = inputs["paths"][name]
    q = opening_parameters(inputs)
    q.update({key: value for key, value in path.items() if key in q})
    initial_state = initial(q)
    check(initial_state)
    near(
        equity(initial_state) + equity(initial_state, True) - initial_state["investment"],
        q["group_equity"],
    )
    near(
        initial_state["cash_p"] + initial_state["cash_s"],
        inputs["reported"]["group_cash_equivalents"],
    )
    near(
        initial_state["debt_p"] + initial_state["debt_s"],
        sum(inputs["reported"]["group_debt_components"]),
    )
    initial_ppe = initial_state["ppe_p"] + initial_state["ppe_s"]
    previous = {
        "ppe": initial_ppe,
        "capital": initial_state["wc_p"]
        + initial_state["wc_s"]
        + initial_ppe
        + q["other_p"]
        + q["other_s"],
    }
    state = initial_state
    rows = []
    for year in range(1, horizon + 1):
        applied = {} if path.get("branch_after_year5") and year <= 5 else path
        previous = operations(year, previous, q, applied, method)
        state, row = step(state, previous, q, applied)
        assert row["capex_p"] >= 0 and row["capex_s"] >= 0, (name, method, year)
        rows.append(row)
    for field, value in state.items():
        near(value, rows[-2]["closing"][field])
    near(rows[-1]["holder_dps"], rows[-2]["holder_dps"])
    rate = q["discount"]
    annual_cash = [row["holder_dps"] for row in rows]
    assert min(annual_cash) >= 0
    terminal_at_horizon = annual_cash[-1] / rate
    year_5_terminal = discount_cash(annual_cash[5:], terminal_at_horizon, rate)
    both_periods = discount_cash(annual_cash[:5], year_5_terminal, rate)
    near(both_periods, discount_cash(annual_cash, terminal_at_horizon, rate))
    return {
        "rate": rate,
        "opening_state": initial_state,
        "year_5_terminal": year_5_terminal,
        "value_per_share": both_periods,
        "post_year_5_pv_share": year_5_terminal / (1 + rate) ** 5 / both_periods,
        "annual": rows,
    }


def verify_production_special_case(inputs):
    q = opening_parameters(inputs)
    q.update(
        cash_p=1,
        cash_s=0.1,
        p_re=0,
        s_re=0,
        p_reserve=0.5,
        s_reserve=0.5,
        p_capital=1,
        s_capital=1,
        loan=0,
        investment=1,
        debt_p=0,
        debt_s=0,
        cash_rate=0,
        tax=0,
        loan_rate=0,
        contribution=[],
        external_commitment=[],
        payout=[1],
        max_debt=0,
        grant_expense=[],
        grant_year=999,
        s_registered_capital=1,
    )
    state = initial(q)
    total_wc = state["wc_p"] + state["wc_s"]
    stable_sub_wc = 0.17 * total_wc
    state["other_equity_s"] += stable_sub_wc - state["wc_s"]
    state["other_equity_p"] -= stable_sub_wc - state["wc_s"]
    state["other_equity_residual_p"] -= stable_sub_wc - state["wc_s"]
    state["wc_s"] = stable_sub_wc
    state["wc_p"] = total_wc - stable_sub_wc
    op = {
        "year": 1,
        "revenues": [1, 0, 0],
        "ebit": 1,
        "wc": total_wc,
        "ppe": state["ppe_p"] + state["ppe_s"],
        "sub_profit_share": 0,
    }
    closing, row = step(state, op, q, {})
    # One unit of parent operating profit, matched replacement capex, no balance growth.
    # Surplus subsidiary cash stays in that entity because its retained earnings are zero.
    near(row["group_profit"], 1)
    near(row["parent_dividend"], 1)
    near(closing["cash_p"] + closing["cash_s"], 1.1)
    near(row["sub_declared"], 0)
    near(row["equity_issue_cash"], 0)
    near(discount_cash([1], 20, 0.10), 21 / 1.10)
    op["ebit"] = -10
    _, stress = step(state, op, q, {})
    assert (
        stress["equity_issue_cash"] > 0
        and stress["new_shares"] > 0
        and stress["parent_dividend"] == 0
    )
    return {
        "one_unit_parent_profit": row["parent_dividend"],
        "closing_cash": 1.1,
        "pv_one_then_perpetuity": 21 / 1.10,
    }


def concise_year(row):
    state = row["closing"]
    return {
        "year": row["year"],
        "revenue": round(sum(row["revenues"]), 6),
        "group_profit": round(row["group_profit"], 6),
        "nopat": round(row["nopat"], 6),
        "operating_capital": round(row["capital"], 6),
        "net_working_capital": round(row["wc"], 6),
        "total_capex": round(row["capex_p"] + row["capex_s"], 6),
        "distribution_per_share": round(row["holder_dps"], 9),
        "cash_distribution": round(row["parent_dividend"], 6),
        "parent_cash": round(state["cash_p"], 6),
        "sub_cash": round(state["cash_s"], 6),
        "external_debt": round(state["debt_p"] + state["debt_s"], 6),
        "intercompany_loan": round(state["loan"], 6),
        "parent_retained_earnings": round(state["re_p"], 6),
        "shares": round(state["shares"], 9),
    }


def calculate_report(inputs):
    paths = {name: calculate(inputs, name) for name in inputs["paths"]}
    paths["auxiliary"] = calculate(inputs, method="capital_return")
    base = paths["base"]
    for name in ("base_low", "base_high"):
        assert paths[name]["annual"][:5] == base["annual"][:5]
    for name, path in paths.items():
        extended = (
            calculate(inputs, "base", "capital_return", horizon=90)
            if name == "auxiliary"
            else calculate(inputs, name, horizon=90)
        )
        near(path["value_per_share"], extended["value_per_share"])
        near(path["year_5_terminal"], extended["year_5_terminal"])
    order = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    assert 0 <= paths[order[0]]["value_per_share"]
    assert all(
        paths[left]["value_per_share"] <= paths[right]["value_per_share"]
        for left, right in zip(order[:-1], order[1:], strict=True)
    ), {name: paths[name]["value_per_share"] for name in order}
    scenarios = {name: round(paths[name]["value_per_share"], 2) for name in order}
    value_range = {"low": scenarios["base_low"], "high": scenarios["base_high"], "currency": "CNY"}
    distributions = [round(row["holder_dps"], 9) for row in base["annual"][:5]]
    terminals = {
        side: round(paths[f"base_{side}"]["year_5_terminal"], 9) for side in ("low", "high")
    }
    for side in ("low", "high"):
        rate = paths[f"base_{side}"]["rate"]
        near(
            discount_cash(distributions, terminals[side], rate),
            paths[f"base_{side}"]["value_per_share"],
        )
    base_first, base_fifth = (base["annual"][index] for index in (0, 4))
    increment = (
        (base_fifth["ebit"] - base_first["ebit"])
        * (1 - inputs["budget"]["tax"])
        / (base_fifth["capital"] - base_first["capital"])
    )
    result = {
        "schema": "trading_os_research_result_v1",
        **{
            key: inputs[key]
            for key in (
                "symbol",
                "report_period",
                "information_cutoff",
                "valuation_note",
                "return_model_note",
            )
        },
        "value_range": value_range,
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminals},
        },
        "scenarios": {"currency": "CNY", **scenarios, "horizon_note": inputs["horizon_note"]},
        "incremental_return_on_capital_year1_to_year5": round(increment, 6),
        "opening_equity_and_funding": {
            key: round(value, 9) for key, value in base["opening_state"].items()
        },
        "base_first_five_years": [concise_year(row) for row in base["annual"][:5]],
        "paths": {
            name: {
                "value_per_share": round(path["value_per_share"], 9),
                "discount_rate": path["rate"],
                "year_5_terminal": round(path["year_5_terminal"], 9),
                "post_year_5_pv_share": round(path["post_year_5_pv_share"], 6),
                "first_five_distributions": [
                    round(row["holder_dps"], 9) for row in path["annual"][:5]
                ],
                "peak_external_debt": round(
                    max(
                        row["closing"]["debt_p"] + row["closing"]["debt_s"]
                        for row in path["annual"]
                    ),
                    6,
                ),
                "funding_issued_first_five": round(
                    sum(row["equity_issue_cash"] for row in path["annual"][:5]), 6
                ),
                "steady_state": concise_year(path["annual"][-1]),
            }
            for name, path in paths.items()
        },
        "verification": verify_production_special_case(inputs),
    }
    return result, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = Path(__file__).with_name("2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=source.with_name("2026-Q3-output.json"))
    parser.add_argument("--full-output", type=Path)
    args = parser.parse_args()
    inputs = json.loads(source.read_text(encoding="utf-8"))
    result, paths = calculate_report(inputs)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    if args.full_output:
        args.full_output.write_text(
            json.dumps(paths, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )


if __name__ == "__main__":
    main()
