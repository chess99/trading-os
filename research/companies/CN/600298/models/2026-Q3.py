#!/usr/bin/env python3
"""安琪酵母普通股现金折现，逐年校验母公司及合并现金和权益。"""

import argparse
import json
from pathlib import Path

PARAMS = json.loads(Path(__file__).with_name("2026-Q3-input.json").read_text())
ASOF = PARAMS["as_of"]
ENT = PARAMS["entities"]
SCENARIOS = PARAMS["scenarios"]
GROWTH_CAPITAL = PARAMS["growth_capital_routing"]
PROJECTS = PARAMS["project_cash"]
PROJECT_EARNINGS = PARAMS["project_operating"]
OPENING = PARAMS["opening_balance_sheet"]
FUNDING = PARAMS["financing"]

assert abs(sum(z[3] for z in ENT) - 1) < 1e-9
assert abs(sum(z[4] for z in ENT) - 1) < 1e-9
assert abs(sum(GROWTH_CAPITAL.values()) - 1) < 1e-12
assert all(sum(row[3]) <= row[2] + 1e-12 for row in PROJECTS)


def entity_operations(method, y, op, sc):
    project = {}
    planned_project_profit = 0.0
    by_entity = {n: 0.0 for n, *_ in ENT}
    for tag, start, volume, price, margin, revenue_b, margin_b in PROJECT_EARNINGS:
        age = y - start - sc.get("project_delay", 0)
        utilization = 0.0 if age < 0 else sc.get("ramp", PARAMS["project_ramp"])[min(age, 2)]
        # After mature capacity is absorbed, recurring expansion is funded by general growth capex.
        expansion = 1.02 ** max(0, y - 5)
        mature = volume * price * margin if method == "tonnes" else revenue_b * margin_b
        amount = mature * utilization * expansion * sc.get("project_margin", 1)
        if y <= sc.get("years", 0):
            amount *= 1 - sc.get("shock", 0)
        planned_age = y - start
        planned_use = 0.0 if planned_age < 0 else PARAMS["project_ramp"][min(planned_age, 2)]
        planned = mature * planned_use * expansion
        if y <= sc.get("years", 0):
            planned *= 1 - sc.get("shock", 0)
        planned_project_profit += planned
        project[tag] = amount
        payer = next(q[1] for q in PROJECTS if q[0] == tag)
        by_entity[payer] += amount
    remaining = op["ebit"] - planned_project_profit
    op["demand_budget_ebit"] = op["ebit"]
    op["planned_project_ebit"] = planned_project_profit
    op["project_execution_shortfall"] = planned_project_profit - sum(project.values())
    op["ebit"] = remaining + sum(project.values())
    weights = {row[0]: row[3] for row in ENT}
    if method == "geography":
        # Geography model's legacy exposure shifts with actual domestic/foreign budget growth.
        for n in weights:
            weights[n] *= (
                op["foreign"] / 7.75
                if n in ("Egypt", "Russia", "Indonesia", "Algeria", "HongKong")
                else op["domestic"] / 10.75
            )
        scale = sum(weights.values())
        weights = {n: v / scale for n, v in weights.items()}
    ebit = {n: remaining * weights[n] + by_entity[n] for n in weights}
    # Holding company has administration, not duplicated relocated manufacturing earnings.
    admin = 0.002 * (op["revenue"] / 19.25)
    ebit["Yili"] -= admin
    ebit["Kokdala"] += admin
    if sc.get("kokdala_adverse"):
        shift = ebit["Kokdala"] + 0.10
        ebit["Kokdala"] = -0.10
        ebit["Other_CN"] += shift
    assert abs(sum(ebit.values()) - op["ebit"]) < 1e-8
    return ebit, project, remaining


def claim_allowance(face, operating_cash_capacity, loss_years, policy, window=10):
    # Economic recoverability screen, not a legal/accounting certification or tax deduction.
    if policy == "none":
        return 0.0
    if policy == "full":
        return face
    if loss_years < 3:
        return 0.0
    annuity = sum(1 / 1.09**j for j in range(1, window + 1))
    return max(0.0, face - max(0.0, operating_cash_capacity) * annuity)


def consolidated_profit(operating_and_deposit_income, external_interest, tax_cash):
    # Includes actual foreign remittance taxes once; no intragroup dividends or principal.
    return operating_and_deposit_income - external_interest - tax_cash


def re_step(re, res, profit, capital, cn=True):
    # Positive profit first cures negative retained earnings; reserve only on remaining eligible
    # profit.
    cure = min(max(-re, 0), max(profit, 0))
    eligible = max(0, profit - cure)
    transfer = min(eligible * 0.1, max(0, capital * 0.5 - res)) if cn else 0.0
    return re + profit - transfer, res + transfer, transfer


def pay(cash, retained, floor, target):
    amount = min(target, max(0, retained), max(0, cash - floor))
    return amount, cash - amount, retained - amount


def elapsed_years(year):
    return year - 2026


def initial():
    s = {}
    for n, _o, _t, _p, k, loan, cap in ENT:
        s[n] = dict(
            cash=(
                OPENING["parent_cash_equivalents"]
                if n == "parent"
                else (OPENING["group_cash_equivalents"] - OPENING["parent_cash_equivalents"])
                * k
                / 0.88
            ),
            restricted=(
                OPENING["parent_restricted_or_other_cash"]
                if n == "parent"
                else (
                    OPENING["group_restricted_or_other_cash"]
                    - OPENING["parent_restricted_or_other_cash"]
                )
                * k
                / 0.88
            ),
            debt=(
                OPENING["parent_face_debt_and_leases"]
                if n == "parent"
                else (
                    OPENING["group_face_debt_and_leases"] - OPENING["parent_face_debt_and_leases"]
                )
                * k
                / 0.88
            ),
            internal=loan,
            receivable=0.0,
            re=(OPENING["parent_retained_earnings"] if n == "parent" else 0.0),
            reserve=(OPENING["parent_statutory_reserve"] if n == "parent" else 0.0),
            capital=cap,
            opening_unallocated_equity=(0 if n == "parent" else 4.48596976055 * k / 0.88),
            book=(1.608 if n == "parent" else 10.905 * k / 0.88),
            wc=(0.6 if n == "parent" else 4.8 * k / 0.88),
            inv_cost=(4.72380714178 if n == "parent" else 0.0),
        )
    s["parent"]["receivable"] = OPENING["parent_old_dividend_receivable"]
    s["parent"]["internal_asset"] = sum(
        s[n]["internal"] for n in s if n not in ("parent", "Kokdala")
    )
    s["Yili"]["internal_asset"] = s["Kokdala"]["internal"]
    s["Yili"]["inv_cost"] = 0.25
    for n in s:
        s[n]["claim_allowance"] = 0.0
        s[n]["loss_streak"] = 0
    s["Finance"]["net_lease_investment"] = OPENING["finance_lease_q3_net_investment"]
    s["Finance"]["unearned_income_budget"] = (
        OPENING["finance_lease_q3_net_investment"]
        * OPENING["finance_lease_h1_unearned_interest"]
        / OPENING["finance_lease_h1_net_investment"]
    )
    s["parent"]["cb_face"] = 0.0
    s["parent"]["cb_restricted"] = 0.0
    s["HongKong"]["inv_cost"] = 0.1001428504
    s["parent"]["investments"] = OPENING["external_financial_investments_assumed_disposable"]
    s["parent"]["acquisition_payable"] = OPENING["acquisition_payable"]
    return s


def operating(method, y, previous, sc):
    gseq = PARAMS["base_growth"]
    growth = max(0.005, (gseq[min(y - 1, 9)] + sc.get("growthadd", 0) - sc.get("growthcut", 0)))
    if y > 10:
        growth = sc.get("terminal_growth", 0.02)
    if method == "tonnes":
        vol = (PARAMS["volumes_million_tonnes"] if previous is None else previous["volume"]) * (
            1 + growth
        )
        price = (PARAMS["price_thousand_rmb"] if previous is None else previous["price"]) * (
            1 + PARAMS["post17_price_growth"] if y <= 10 else 1.0
        )
        unitcost = price * PARAMS["baseline_cost"][y > 5]
        unitexpense = price * PARAMS["baseline_expense"][y > 5]
        other = (PARAMS["non_yeast_revenue"] if previous is None else previous["other"]) * (
            1.045 if y <= 5 else 1.02
        )
        # other business intentionally grows only 2%, not all sales treated as high-margin yeast
        revenue = vol * price + other
        ebit = vol * (price - unitcost - unitexpense) + other * 0.017
        out = dict(volume=vol, price=price, other=other, revenue=revenue, ebit=ebit)
    else:
        domestic = (PARAMS["domestic_revenue"] if previous is None else previous["domestic"]) * (
            1 + max(0.01, 0.045 + sc.get("growthadd", 0) - sc.get("growthcut", 0))
            if y <= 5
            else 1.02
        )
        foreign = (PARAMS["foreign_revenue"] if previous is None else previous["foreign"]) * (
            1 + max(0.01, 0.09 + sc.get("growthadd", 0) - sc.get("growthcut", 0))
            if y <= 5
            else (1.045 if y <= 10 else 1.02)
        )
        ebit = domestic * (0.071 if y <= 5 else 0.07) + foreign * (0.182 if y <= 5 else 0.174)
        out = dict(domestic=domestic, foreign=foreign, revenue=domestic + foreign, ebit=ebit)
    if y <= sc.get("years", 0):
        out["ebit"] *= 1 - sc.get("shock", 0)
    out["growth"] = growth
    return out


def run(method="tonnes", scenario="base", years=180, full=False):
    sc = SCENARIOS[scenario]
    st = initial()
    rows = []
    prev = None
    shares = OPENING["issued_shares"]
    funding_remaining = {p[0]: p[4] for p in PROJECTS}
    wc_funding_remaining = FUNDING["cb_working_capital"]
    hk_basis = sc.get("hk_basis", 0.1001428504)
    st["HongKong"]["inv_cost"] = hk_basis
    # Q4 bridge, observed starting cash / debts remain actual; budget is separately identified.
    bridge = PARAMS["q4_bridge"]
    assert (
        abs(
            bridge["net_cash"]
            - (bridge["operating_cash"] - bridge["capex"] - bridge["interest"] - bridge["dividend"])
        )
        < 1e-10
    )
    for n, _o, _t, p, k, _loan, _cap in ENT:
        st[n]["cash"] += bridge["net_cash"] * k
        st[n]["book"] += (bridge["capex"] - bridge["depreciation"]) * k
        st[n]["re"] += bridge["net_profit"] * max(p, 0) / 1.018
        st[n]["wc"] -= bridge["working_capital_release"] * k
    # Old receivable declaration already in parent RE; subsidiary payable exists separately.
    pending_old = OPENING["parent_old_dividend_receivable"]
    equity = OPENING["group_equity"] + bridge["net_profit"]
    common_equity = OPENING["parent_equity_attributable"] + bridge["common_profit"]
    for y in range(1, years + 1):
        op = operating(method, y, prev, sc)
        rev = op["revenue"]
        priorrev = PARAMS["opening_total_revenue"] if prev is None else prev["revenue"]
        # explicit remaining project cash, not total announced budgets; replacements persist
        # afterward
        project_cash = {
            name: (flow[y - 1] * sc.get("capital", 1) if y <= 5 else 0.0)
            for name, entity, total, flow, fund in PROJECTS
        }
        general_growth = (
            PARAMS["baseline_growth_capital"][y - 1] if y <= 5 else max(0, rev - priorrev) * 0.66
        ) * sc.get("capital", 1)
        entity_ebit, project_ebit, legacy_ebit = entity_operations(method, y, op, sc)
        allocation = (
            GROWTH_CAPITAL
            if y <= 5
            else {
                n: max(0.0, v) / sum(max(0.0, a) for a in entity_ebit.values())
                for n, v in entity_ebit.items()
            }
        )
        entity_growth = {n: general_growth * allocation.get(n, 0.0) for n, *_ in ENT}
        for name, entity, _total, _flow, _fund in PROJECTS:
            entity_growth[entity] += project_cash[name]
        growthcap = sum(entity_growth.values())
        dep = 0.98 * (rev / 19.25) ** 0.72
        maint = dep * PARAMS["maintenance_to_depreciation"]
        capital_weights = {
            n: e["book"] / sum(a["book"] for a in st.values()) for n, e in st.items()
        }
        capex = maint + growthcap
        parentcap = maint * capital_weights["parent"] + entity_growth["parent"]
        parentdep = dep * capital_weights["parent"]
        wcadd = (rev - priorrev) * PARAMS["incremental_working_capital_ratio"] + (
            rev * sc.get("wc", 0) if y == 1 else -priorrev * sc.get("wc", 0) if y == 4 else 0
        )
        spread = sc.get("interest_spread", 0) if y <= sc.get("spread_years", 999) else 0
        groupopen = sum(v["cash"] for v in st.values())
        sum(v["debt"] for v in st.values())
        ledger = []
        externalflow = 0
        group_profit = 0
        minority_profit = 0
        minority = 0
        employee = 0
        taxsum = 0
        interestpaid = 0
        cash_parent = 0
        failure = None
        parent = st["parent"]
        pstart = parent.copy()
        cb_open = parent["cb_face"]
        cb_reserve_open = parent["cb_restricted"]
        cb_issued = FUNDING["cb_face"] if sc.get("cb") and y == 1 else 0.0
        cb_fee = cb_issued * FUNDING["cb_fees"]
        cb_conversion = 0.0
        cb_newshares = 0.0
        cb_redemption = 0.0
        cb_premium = 0.0
        parent["cb_face"] += cb_issued
        parent["cb_restricted"] += cb_issued
        project_fund_draw = {name: 0.0 for name, entity, total, flow, fund in PROJECTS}
        cb_eligible_growth_cash = sum(
            project_cash[name] for name, entity, total, flow, fund in PROJECTS if fund > 0
        )
        if sc.get("cb"):
            for name, _entity, _total, _flow, _fund in PROJECTS:
                draw = min(project_cash[name], funding_remaining[name])
                funding_remaining[name] -= draw
                project_fund_draw[name] = draw
        cb_eligible_wc = (
            min(wc_funding_remaining, FUNDING["cb_working_capital"])
            if sc.get("cb") and y == 1
            else 0.0
        )
        wc_funding_remaining -= cb_eligible_wc
        cb_release = sum(project_fund_draw.values()) + cb_eligible_wc
        assert cb_release <= parent["cb_restricted"] + 1e-9
        parent["cb_restricted"] -= cb_release
        cb_reserve_flow = cb_release - cb_issued
        if sc.get("convert_price") and y == 3:
            cb_conversion = parent["cb_face"]
            cb_newshares = cb_conversion / sc["convert_price"]
            shares += cb_newshares
            parent["capital"] += cb_newshares
            parent["cb_face"] = 0.0
        if parent["cb_face"] and (y == 6 or y == sc.get("cb_put", -1)):
            cb_redemption = parent["cb_face"]
            cb_premium = cb_redemption * FUNDING["cb_redemption_premium"] if y == 6 else 0.0
        if cb_redemption:
            cb_reserve_flow += parent["cb_restricted"]
            cb_release += parent["cb_restricted"]
            parent["cb_restricted"] = 0.0
        cb_coupon = parent["cb_face"] * FUNDING["cb_coupons"][min(y - 1, 5)]
        parent["cb_face"] -= cb_redemption
        externalflow += cb_issued - cb_redemption
        parent["cash"] += cb_issued - cb_redemption + cb_reserve_flow
        # Existing financial loan asset is run off with interest on remaining face, no repeat
        # principal income.
        finopen = st["Finance"]["net_lease_investment"]
        unearned_open = st["Finance"]["unearned_income_budget"]
        fininterest = min(unearned_open, finopen * 0.035)
        st["Finance"]["unearned_income_budget"] -= fininterest
        finance_years = sc.get("finance_years", 5)
        finrepay = (
            min(finopen, OPENING["finance_lease_q3_net_investment"] / finance_years)
            if y <= finance_years
            else 0.0
        )
        finloss = finrepay * sc.get("creditloss", 0)
        st["Finance"]["net_lease_investment"] -= finrepay
        invsale = parent["investments"] if y == 5 else 0.0
        parent["investments"] -= invsale
        acquisition = (
            min(parent["acquisition_payable"], OPENING["acquisition_payable"] / 2)
            if y <= 2
            else 0.0
        )
        parent["acquisition_payable"] -= acquisition
        buyback = OPENING["cancellation_cash"] if y == 1 else 0.0
        if y == 1:
            shares -= OPENING["pending_restricted_cancellations"]
        total_internal_interest = 0
        total_repay = 0
        new_loans = 0
        div_declarations = 0
        oldcash = 0
        tax_withholding = 0
        capital_receipt = 0.0
        parent_exit_loss = 0.0
        intermediate_exit_tax = 0.0
        direct_exit_gain = 0.0
        hkdiv = 0.0
        hkcapital = 0.0
        hkgain = 0.0
        hktax = 0.0
        routed_income = {n: 0.0 for n, *_ in ENT}
        routed_interest = {n: 0.0 for n, *_ in ENT}
        routed_principal = {n: 0.0 for n, *_ in ENT}
        routed_advance = {n: 0.0 for n, *_ in ENT}
        claim_impairment = {n: 0.0 for n, *_ in ENT}
        allowance_target = {n: 0.0 for n, *_ in ENT}
        # Annual claims and operating cash are evaluated separately for every legal
        # entity/budget pool.
        for n, o, rate, _p, k, _loan, _cap in ENT:
            if n == "parent":
                continue
            e = st[n]
            before = e.copy()
            ebit = (
                entity_ebit[n]
                if n != "Finance"
                else fininterest - finloss - (0.005 if y == finance_years else 0.0)
            )
            intin = e["internal"] * 0.03
            intex = e["debt"] * ((0.035 if n in ("Russia", "Indonesia") else 0.028) + spread)
            deposit = (e["cash"] + e["restricted"]) * 0.012
            pretax = ebit - intin - intex + deposit + routed_interest[n]
            rate = sc.get("yili_tax", rate) if n == "Yili" else rate
            if n == "Kokdala":
                rate = 0.075 if y == 1 else sc.get("kok_tax", 0.15)
            if n == "Niubao" and y <= 3:
                rate = sc.get("niubao_tax", rate)
            taxable = max(0, pretax)
            tax = taxable * rate
            profit = pretax - tax
            profit += routed_income[n]
            impairment = allowance_target[n] - e["claim_allowance"]
            e["claim_allowance"] = allowance_target[n]
            claim_impairment[n] = impairment
            profit -= impairment
            if n == "HongKong":
                profit += hkdiv + hkgain
                # Unassigned historical NOL is never transferred into another taxpayer.
            e["re"], e["reserve"], reserve = re_step(
                e["re"],
                e["reserve"],
                profit,
                e["capital"],
                n not in ("Egypt", "Russia", "Indonesia", "HongKong", "Algeria"),
            )
            owncap = maint * capital_weights[n] + entity_growth[n]
            owndep = dep * capital_weights[n]
            ownwc = wcadd * k
            old_employee = (
                OPENING["egypt_legacy_employee_payable"] if n == "Egypt" and y == 1 else 0.0
            )
            e["cash"] += (
                profit
                + impairment
                + routed_principal[n]
                - routed_advance[n]
                + owndep
                - owncap
                - ownwc
                - old_employee
                + (finrepay if n == "Finance" else 0.0)
                + (hkcapital - hkgain if n == "HongKong" else 0.0)
            )
            e["book"] += owncap - owndep
            e["wc"] += ownwc
            floor = 0.35 * k / 0.88 * (rev / 19.25)
            # current-interest payment already deducted in profit, not paid twice
            if n == "Kokdala":
                routed_interest["Yili"] += intin
            else:
                total_internal_interest += intin
            # Existing dividend payable from Q3 is settled first without recognizing new parent
            # profit.
            settleold = min(pending_old, max(0, e["cash"] - floor)) if n == "Other_CN" else 0.0
            if settleold:
                e["cash"] -= settleold
                pending_old -= settleold
                oldcash += settleold
            # ordinary cash pooling: repay no more than cash available or outstanding legal face
            repay = min(e["internal"], max(0, e["cash"] - floor) * (1 if n == "Finance" else 0.35))
            e["cash"] -= repay
            e["internal"] -= repay
            if n == "Kokdala":
                routed_principal["Yili"] += repay
                st["Yili"]["internal_asset"] -= repay
            else:
                total_repay += repay
            # Cash shortfall is funded by parent internal advances; actual group debt tracked below.
            advance = max(0, floor - e["cash"])
            e["cash"] += advance
            e["internal"] += advance
            if n == "Kokdala":
                routed_advance["Yili"] += advance
                st["Yili"]["internal_asset"] += advance
            else:
                new_loans += advance
            capacity_cash = (
                ebit
                - intex
                - tax
                + deposit
                + routed_income[n]
                + routed_interest[n]
                + owndep
                - owncap
                - ownwc
                - e["debt"] / sc.get("recovery_years", 10)
                - routed_advance[n]
            )
            e["loss_streak"] = e["loss_streak"] + 1 if profit + impairment < 0 else 0
            creditor = "Yili" if n == "Kokdala" else "parent"
            allowance_target[creditor] += claim_allowance(
                e["internal"],
                capacity_cash,
                e["loss_streak"],
                sc.get("allowance", "recoverability"),
                sc.get("recovery_years", 10),
            )
            if sc.get("support_stop") and e["loss_streak"] >= 3 and advance > 1e-9:
                failure = (
                    "internal support withdrawn: retain all claims and capital; no continuation"
                )
            # declare only available current-law budget RE; no fabricated opening reserve
            # distribution.
            distributable = max(0, min(e["re"], e["cash"] - floor))
            payout = distributable * (0.65 if y <= 5 else 0.95)
            if (
                sc.get("delay")
                and n in ("Egypt", "Russia", "Indonesia", "Algeria")
                and y <= sc["delay"]
            ):
                payout = 0.0
            emp = payout * 0.10 if n == "Egypt" else 0.0
            dividend = payout - emp
            e["cash"] -= payout
            e["re"] -= payout
            parentdecl = dividend * o
            noncontrol = dividend * (1 - o)
            if n == "Finance":
                parentdecl = dividend * 2 / 3
                hkdiv = dividend / 3 * (1 - sc.get("hk_div_tax", 0.05))
                hktax += dividend / 3 * sc.get("hk_div_tax", 0.05)
            route_tax = 0.0
            route_target = None
            if n == "Niubao":
                route_target = "Nutritech"
            if n == "Kokdala":
                route_target = "Yili"
            if n == "Algeria" and not sc.get("algeria_direct"):
                route_target = "Egypt"
            if route_target:
                route_tax = parentdecl * (0.05 if n == "Algeria" else 0.0)
                routed_income[route_target] += parentdecl - route_tax
                parentdecl = 0.0
            # foreign tax budget represents gross remittance friction / residual CN tax, not
            # treaty certification
            wht = parentdecl * (0.05 if n in ("Egypt", "Russia", "Indonesia", "Algeria") else 0.0)
            cash_parent += parentdecl - wht
            div_declarations += parentdecl
            tax_withholding += wht
            group_profit += (
                profit
                + impairment
                - routed_income[n]
                - route_tax
                - (hkdiv + hkgain + hktax if n == "HongKong" else 0.0)
            )
            taxsum += route_tax
            taxsum += hktax if n == "HongKong" else 0.0
            minority_profit += profit * (1 - o)
            taxsum += tax
            interestpaid += intex
            employee += emp
            minority += noncontrol
            employee += old_employee
            capret = 0.0
            if n == "Finance" and y == finance_years and (e["internal"] > 1e-8 or e["debt"] > 1e-8):
                failure = "lease exit insolvent; creditor claims and investment retained"
            if n == "Finance" and y == finance_years and not failure:
                capret = max(0, e["cash"])
                e["cash"] -= capret
                e["re"] = 0.0
                e["reserve"] = 0.0
                direct_exit_gain = capret * 2 / 3 - 0.2002857008
                exit_cross_tax = max(0, capret / 3 - hk_basis) * sc.get("hk_exit_tax", 0.10)
                hkcapital = capret / 3 - exit_cross_tax
                hkgain = hkcapital - hk_basis
                hktax += exit_cross_tax
                st["HongKong"]["inv_cost"] = 0.0
                capital_receipt = capret * 2 / 3
                parent_exit_loss = direct_exit_gain
                parent["inv_cost"] -= 0.2002857008
                e["capital"] = 0.0
            residual = e["cash"] - (
                before["cash"]
                + profit
                + impairment
                + routed_principal[n]
                - routed_advance[n]
                + owndep
                - owncap
                - ownwc
                - old_employee
                - settleold
                - repay
                + advance
                - payout
                + (finrepay if n == "Finance" else 0.0)
                + (hkcapital - hkgain if n == "HongKong" else 0.0)
                - capret
            )
            assert abs(residual) < 1e-8 and e["cash"] >= -1e-10 and e["re"] >= -1e6
            assert abs(e["internal"] - (before["internal"] - repay + advance)) < 1e-8
            ledger.append(
                dict(
                    creditor=creditor,
                    claim_allowance_charge=impairment,
                    claim_recovery_cash_capacity=capacity_cash,
                    incoming_internal_interest=routed_interest[n],
                    incoming_internal_repayment=routed_principal[n],
                    outgoing_internal_advance=routed_advance[n],
                    incoming_sub_dividend=routed_income[n],
                    intermediate_withholding=route_tax,
                    dividend_recipient=route_target or "parent",
                    name=n,
                    ownership=o,
                    opening=before,
                    ebit=ebit,
                    internal_interest=intin,
                    external_interest=intex,
                    deposit_interest=deposit,
                    tax=tax,
                    net_profit=profit,
                    reserve_transfer=reserve,
                    depreciation=owndep,
                    capex=owncap,
                    working_capital_change=ownwc,
                    old_dividend_settlement=settleold,
                    internal_repayment=repay,
                    internal_advance=advance,
                    incoming_finance_dividend=(hkdiv if n == "HongKong" else 0.0),
                    incoming_finance_exit_cash=(hkcapital if n == "HongKong" else 0.0),
                    incoming_finance_exit_profit=(hkgain if n == "HongKong" else 0.0),
                    incoming_finance_transfer_tax=(hktax if n == "HongKong" else 0.0),
                    capital_return=capret,
                    net_lease_cash_recovery=(finrepay if n == "Finance" else 0.0),
                    declared_dividend=dividend,
                    employee_distribution=emp,
                    old_employee_payment=old_employee,
                    minority_cash=noncontrol,
                    withholding=wht,
                    closing=e.copy(),
                    cash_residual=residual,
                )
            )
        # Parent standalone: internal principal receipts do not affect profits or lawful RE.
        parent["internal_asset"] += new_loans - total_repay
        assert (
            abs(
                parent["internal_asset"]
                - sum(v["internal"] for n, v in st.items() if n not in ("parent", "Kokdala"))
            )
            < 1e-7
        )
        parent["receivable"] -= oldcash
        interest = (
            parent["debt"] * ((0.025 if y <= 4 else 0.035) + spread)
            + cb_coupon
            + cb_premium
            + cb_fee
        )
        deposit = (max(0, parent["cash"]) + parent["restricted"] + parent["cb_restricted"]) * 0.012
        pretax = entity_ebit["parent"] + total_internal_interest - interest + deposit
        tax = max(0, pretax) * 0.15 + max(0, direct_exit_gain) * 0.15
        parent_impairment = allowance_target["parent"] - parent["claim_allowance"]
        parent["claim_allowance"] = allowance_target["parent"]
        ownprofit = pretax - tax + parent_exit_loss - parent_impairment
        profit = ownprofit + div_declarations - tax_withholding
        parent["re"], parent["reserve"], rsv = re_step(
            parent["re"], parent["reserve"], profit, parent["capital"]
        )
        parent["cash"] += (
            ownprofit
            + parent_impairment
            + parentdep
            - parentcap
            - wcadd * 0.12
            + cash_parent
            + oldcash
            + total_repay
            - new_loans
            + capital_receipt
            - parent_exit_loss
            + invsale
            - acquisition
            - buyback
        )
        parent["book"] += parentcap - parentdep
        parent["wc"] += wcadd * 0.12
        # Group interest/tax metrics remove internal transfers; dividends aren't group profit.
        group_profit += (
            ownprofit
            + parent_impairment
            - parent_exit_loss
            - intermediate_exit_tax
            - tax_withholding
        )
        taxsum += tax + tax_withholding + intermediate_exit_tax
        interestpaid += interest
        independently_summed_tax = (
            sum(
                z["tax"]
                + z["withholding"]
                + z["incoming_finance_transfer_tax"]
                + z["intermediate_withholding"]
                for z in ledger
            )
            + tax
        )
        assert abs(taxsum - independently_summed_tax) < 1e-8
        income_before_external = (
            sum(z["ebit"] + z["deposit_interest"] for z in ledger) + entity_ebit["parent"] + deposit
        )
        tested_profit = consolidated_profit(
            income_before_external, interestpaid, independently_summed_tax
        )
        assert abs(group_profit - tested_profit) < 1e-7, (y, group_profit, tested_profit)
        floor = 0.65 * (rev / 19.25)
        if sc.get("no_refi"):
            due = min(parent["debt"], 3.2 if y == 1 else (1 if y in (4, 5) else 0.5))
            parent["cash"] -= due
            parent["debt"] -= due
            externalflow -= due
        # Conditional financing: cash never becomes a value-generating negative balance.
        need = max(0, floor - parent["cash"])
        capacity = max(
            0,
            PARAMS["credit_facility_limit_ebitda"] * (op["ebit"] + dep)
            - sum(v["debt"] for v in st.values())
            - parent["cb_face"],
        )
        if need > capacity + 1e-9 or (
            (sc.get("no_refi") or y >= sc.get("funding_cutoff_year", 9999)) and need > 1e-9
        ):
            failure = "financing unavailable; continuation rejected"
        elif not failure:
            parent["cash"] += need
            parent["debt"] += need
            externalflow += need
        if failure:
            rows.append(
                dict(
                    shares=shares,
                    cb_issued=cb_issued,
                    cb_converted=cb_conversion,
                    lease_unearned_remaining=st["Finance"]["unearned_income_budget"],
                    year=2026 + y,
                    operating=op,
                    failure=failure,
                    cash_shortfall=need,
                    borrowing_capacity=capacity,
                    entities=ledger,
                    parent_state=parent.copy(),
                )
            )
            return dict(
                method=method,
                scenario=scenario,
                feasible=False,
                years_requested=years,
                states=rows,
                value=None,
            )
        # In expansion years ordinary payout 30% of common earnings constrained by parent's cash+RE.
        target = max(
            0,
            (
                group_profit
                - minority_profit
                - employee
                + (OPENING["egypt_legacy_employee_payable"] if y == 1 else 0.0)
            )
            * (PARAMS["payout_before_maturity"] if y <= 5 else 0.65),
        )
        if y > 5:
            target = max(target, max(0, parent["cash"] - floor) * 0.9)
        if sc.get("policy_funding") and y <= 2:
            # Conditional policy case: fund only the cash gap to pay 30%, with debt capacity.
            borrowing = max(0, min(target, parent["re"]) - max(0, parent["cash"] - floor))
            borrowing = min(borrowing, max(0, capacity - need))
            parent["cash"] += borrowing
            parent["debt"] += borrowing
            externalflow += borrowing
        dividend, parent["cash"], parent["re"] = pay(parent["cash"], parent["re"], floor, target)
        # residual cash retires debt, neither a distribution nor an operating expense
        retirement = min(parent["debt"], max(0, parent["cash"] - floor) * 0.35)
        parent["cash"] -= retirement
        parent["debt"] -= retirement
        externalflow -= retirement
        # internal claims present at opening are not added to equity a second time
        pexpect = (
            pstart["cash"]
            + ownprofit
            + parent_impairment
            + parentdep
            - parentcap
            - wcadd * 0.12
            + cash_parent
            + oldcash
            + total_repay
            - new_loans
            + capital_receipt
            - parent_exit_loss
            + invsale
            - acquisition
            - buyback
            + externalflow
            + cb_reserve_flow
            - dividend
        )
        assert abs(parent["cash"] - pexpect) < 1e-7
        # consolidated cash excludes intercompany interest/principal/dividends; employee &
        # minority are external
        gclose = sum(v["cash"] for v in st.values())
        expected = (
            groupopen
            + group_profit
            + dep
            - capex
            - wcadd
            + finrepay
            + invsale
            - acquisition
            - buyback
            - employee
            - minority
            + externalflow
            + cb_reserve_flow
            - dividend
            - oldcash
        )
        # old subsidiary payable -> parent receivable is purely internal: oldcash cancels, so
        # restore it
        expected += oldcash
        assert abs(gclose - expected) < 1e-7, (y, gclose, expected)
        equity_open = equity
        common_open = common_equity
        equity += (
            cb_conversion
            + group_profit
            - employee
            - minority
            - dividend
            - buyback
            + (OPENING["egypt_legacy_employee_payable"] if y == 1 else 0.0)
        )
        common_equity += (
            cb_conversion
            + group_profit
            - minority_profit
            - employee
            - dividend
            - buyback
            + (OPENING["egypt_legacy_employee_payable"] if y == 1 else 0.0)
        )
        nci_open = equity_open - common_open
        nci_close = equity - common_equity
        assert abs(nci_close - (nci_open + minority_profit - minority)) < 1e-7
        assert (
            abs(
                equity
                - (
                    equity_open
                    + cb_conversion
                    + tested_profit
                    - employee
                    - minority
                    - dividend
                    - buyback
                    + (OPENING["egypt_legacy_employee_payable"] if y == 1 else 0.0)
                )
            )
            < 1e-7
        )
        assert (
            abs(
                common_equity
                - (
                    common_open
                    + cb_conversion
                    + tested_profit
                    - minority_profit
                    - employee
                    - dividend
                    - buyback
                    + (OPENING["egypt_legacy_employee_payable"] if y == 1 else 0.0)
                )
            )
            < 1e-7
        )
        assert (
            abs(parent["cb_face"] - (cb_open + cb_issued - cb_conversion - cb_redemption)) < 1e-10
        )
        assert abs(parent["cb_restricted"] - (cb_reserve_open + cb_issued - cb_release)) < 1e-10
        row = dict(
            entity_operating_profit=entity_ebit,
            project_operating_profit=project_ebit,
            legacy_operating_profit=legacy_ebit,
            capital_allocation=capital_weights,
            parent_claim_allowance_charge=parent_impairment,
            internal_claim_allowance_total=sum(v["claim_allowance"] for v in st.values()),
            growth_cash_by_entity=entity_growth,
            project_cash=project_cash,
            project_fund_draw=project_fund_draw,
            remaining_project_funding_cap=dict(funding_remaining),
            general_growth_cash=general_growth,
            convertible=dict(
                opening_face=cb_open,
                issued=cb_issued,
                issuance_fee=cb_fee,
                coupon_cash=cb_coupon,
                redemption=cb_redemption,
                redemption_premium=cb_premium,
                converted=cb_conversion,
                new_shares=cb_newshares,
                closing_face=parent["cb_face"],
                opening_restricted=cb_reserve_open,
                eligible_growth_cash=cb_eligible_growth_cash,
                eligible_wc_cash=cb_eligible_wc,
                eligible_project_and_wc_release=cb_release,
                closing_restricted=parent["cb_restricted"],
            ),
            lease_unearned_open=unearned_open,
            lease_unearned_close=st["Finance"]["unearned_income_budget"],
            nci_equity_open=nci_open,
            nci_equity_close=nci_close,
            tax_accrued=independently_summed_tax,
            tax_cash_paid=taxsum,
            tax_opening_payable=0.0,
            tax_closing_payable=0.0,
            tax_cash_identity_residual=taxsum - independently_summed_tax,
            equity_open=equity_open,
            equity_close=equity,
            common_equity_open=common_open,
            common_equity_close=common_equity,
            minority_profit=minority_profit,
            year=2026 + y,
            t=elapsed_years(2026 + y),
            operating=op,
            group_profit=group_profit,
            capex=capex,
            depreciation=dep,
            growth_capex=growthcap,
            working_capital_change=wcadd,
            group_open_cash=groupopen,
            group_close_cash=gclose,
            group_debt=sum(v["debt"] for v in st.values()) + parent["cb_face"],
            external_financing_net=externalflow,
            group_taxes=taxsum,
            external_interest=interestpaid,
            employee_cash=employee,
            minority_cash=minority,
            net_lease_investment_open=finopen,
            financial_interest=fininterest,
            financial_repayment=finrepay,
            financial_loss=finloss,
            investment_sale=invsale,
            acquisition_payment=acquisition,
            buyback=buyback,
            shares=shares,
            dividend=dividend,
            dividend_per_share=dividend / shares,
            entities=ledger,
            parent=dict(
                opening=pstart,
                own_profit=ownprofit,
                dividend_income=div_declarations,
                dividend_cash=cash_parent,
                old_dividend_cash=oldcash,
                internal_principal_receipts=total_repay,
                internal_new_loans=new_loans,
                capital_return=capital_receipt,
                investment_exit_profit=parent_exit_loss,
                intermediate_exit_tax=intermediate_exit_tax,
                direct_exit_gain=direct_exit_gain,
                reserve_transfer=rsv,
                profit=profit,
                closing=parent.copy(),
            ),
            cash_residual=gclose - expected,
        )
        if not full:
            row = {
                name: row[name]
                for name in (
                    "year",
                    "t",
                    "operating",
                    "convertible",
                    "group_profit",
                    "capex",
                    "depreciation",
                    "growth_capex",
                    "working_capital_change",
                    "group_close_cash",
                    "group_debt",
                    "external_financing_net",
                    "group_taxes",
                    "external_interest",
                    "employee_cash",
                    "minority_cash",
                    "minority_profit",
                    "nci_equity_close",
                    "shares",
                    "dividend",
                    "dividend_per_share",
                )
            } | {
                "parent": {
                    key: row["parent"][key]
                    for key in (
                        "dividend_cash",
                        "internal_principal_receipts",
                        "internal_new_loans",
                        "closing",
                    )
                }
            }
        rows.append(row)
        prev = op
    return dict(
        method=method,
        scenario=scenario,
        feasible=True,
        years_requested=years,
        bridge=bridge,
        states=rows,
    )


def discounted_value(rows, rate, origin_year=None):
    """按V1接口的年度周期折现至估值日或第五年末。"""
    return sum(
        row["dividend_per_share"]
        / (1 + rate) ** (row["t"] if origin_year is None else row["t"] - elapsed_years(origin_year))
        for row in rows
    )


def result_at(case, rate):
    if not case["feasible"]:
        return None
    rows = case["states"]
    present = discounted_value(rows, rate)
    y5 = discounted_value(rows[5:], rate, 2031)
    assert (
        abs(present - discounted_value(rows[:5], rate) - y5 / (1 + rate) ** rows[4]["t"]) < 0.0001
    )
    return {
        "rate": rate,
        "value": present,
        "year5_value": y5,
        "terminal_pv_share": y5 / (1 + rate) ** rows[4]["t"] / present,
    }


def summarize(case, rate):
    rows = case["states"]
    first_five = rows[:5] if case["feasible"] else [row for row in rows if "dividend" in row][:5]
    summaries = []
    for row in first_five:
        summaries.append(
            {
                "year": row["year"],
                "revenue": row["operating"]["revenue"],
                "ebit": row["operating"]["ebit"],
                "common_profit_before_distributions": row["group_profit"]
                - row["minority_profit"]
                - row["employee_cash"]
                + (OPENING["egypt_legacy_employee_payable"] if row["year"] == 2027 else 0),
                "cash_capex": row["capex"],
                "growth_cash": row["growth_capex"],
                "incremental_working_capital": row["working_capital_change"],
                "depreciation": row["depreciation"],
                "group_debt": row["group_debt"],
                "group_unrestricted_cash": row["group_close_cash"],
                "external_financing_net": row["external_financing_net"],
                "cash_interest_and_fees": row["external_interest"],
                "cash_tax": row["group_taxes"],
                "minority_cash": row["minority_cash"],
                "employee_cash": row["employee_cash"],
                "nci_equity": row["nci_equity_close"],
                "parent_dividend_cash": row["parent"]["dividend_cash"],
                "parent_internal_net_repayment": row["parent"]["internal_principal_receipts"]
                - row["parent"]["internal_new_loans"],
                "parent_retained_earnings": row["parent"]["closing"]["re"],
                "share_count": row["shares"],
                "dividend": row["dividend"],
                "dividend_per_share": row["dividend_per_share"],
            }
        )
    output = {"equity_dcf": result_at(case, rate), "first_five": summaries}
    if case["feasible"]:
        output["first_five_convertible"] = (
            [{"year": row["year"], **row["convertible"]} for row in first_five]
            if case["scenario"].startswith("cb_")
            else []
        )
    if not case["feasible"]:
        output["funding_failure"] = {
            k: rows[-1][k] for k in ("year", "failure", "cash_shortfall", "borrowing_capacity")
        }
    return output


def hand_checks():
    hand = re_step(-2, 0.1, 3, 10)
    assert all(abs(a - b) < 1e-12 for a, b in zip(hand, (0.9, 0.2, 0.1), strict=True))
    assert pay(13, 0.9, 5, 10) == (0.9, 12.1, 0.0)
    assert abs(discounted_value([{"dividend_per_share": 11, "t": 1}], 0.1) - 10) < 1e-12
    initial_state = initial()
    for field, name in [
        ("cash", "group_cash_equivalents"),
        ("restricted", "group_restricted_or_other_cash"),
        ("debt", "group_face_debt_and_leases"),
    ]:
        assert abs(sum(row[field] for row in initial_state.values()) - OPENING[name]) < 1e-10


def calculation(full=False):
    hand_checks()
    primary = {key: run("tonnes", key, full=full) for key in SCENARIOS}
    base = primary["base"]
    rates = (PARAMS["base_discount_high"], PARAMS["base_discount_low"])
    neutral = sum(rates) / 2
    low, high = [result_at(base, rate) for rate in rates]
    base_long = run("tonnes", "base", years=240)
    convergence = abs(result_at(base_long, rates[1])["value"] - high["value"])
    assert convergence < 0.001, convergence
    regional = run("geography", "base", full=full)
    base_y5 = base["states"][4]
    # Cross-check capitalized operating earnings around the mature stage, with the same
    # fifth-year group cash, debt, minority entitlement, and funding requirement.
    y5_ebit = base_y5["operating"]["ebit"]
    operating_cash_floor = base_y5["operating"]["revenue"] / 19.25
    available_net_debt = base_y5["group_debt"] - max(
        0, base_y5["group_close_cash"] - operating_cash_floor
    )
    nci = base_y5["nci_equity_close"]
    exit_values = [
        discounted_value(base["states"][:5], neutral)
        + (y5_ebit * multiple - available_net_debt - nci)
        / base_y5["shares"]
        / (1 + neutral) ** base_y5["t"]
        for multiple in PARAMS["exit_ebit_multiple"]
    ]
    scenario_values = {
        "structural_bear": round(result_at(primary["structural_bear"], 0.105)["value"], 2),
        "cyclical_bear": round(result_at(primary["cyclical_bear"], 0.095)["value"], 2),
        "base_low": round(low["value"], 2),
        "base_high": round(high["value"], 2),
        "bull": round(result_at(primary["bull"], 0.085)["value"], 2),
    }
    numbers = list(scenario_values.values())
    assert numbers == sorted(numbers) and numbers[0] >= 0, numbers
    output = {
        "schema": "trading_os_research_result_v1",
        "symbol": PARAMS["symbol"],
        "report_period": PARAMS["report_period"],
        "information_cutoff": ASOF,
        "value_range": {
            "currency": "CNY",
            "low": scenario_values["base_low"],
            "high": scenario_values["base_high"],
        },
        "scenarios": dict(currency="CNY", **scenario_values, horizon_note=PARAMS["horizon_note"]),
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": ASOF,
            "base_case_distributions_per_share": [
                round(row["dividend_per_share"], 2) for row in base["states"][:5]
            ],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {
                    "low": round(low["year5_value"], 2),
                    "high": round(high["year5_value"], 2),
                }
            },
        },
        "valuation_note": PARAMS["valuation_note"],
        "return_model_note": PARAMS["return_model_note"],
        "core_endpoint_checks": {"low": low, "high": high, "tail_extension_change": convergence},
        "regional_dcf": [result_at(regional, key) for key in rates],
        "exit_cross_check": {
            "current_low_high": exit_values,
            "year5_ebit": y5_ebit,
            "year5_net_debt": available_net_debt,
            "year5_minority_book_proxy": nci,
        },
        "path_diagnostics": {
            key: summarize(
                case,
                {"structural_bear": 0.105, "cyclical_bear": 0.095, "bull": 0.085}.get(key, neutral),
            )
            for key, case in primary.items()
        },
    }
    return output, primary if full else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--full-output", type=Path, help="仅审计时另存完整路径")
    args = parser.parse_args()
    output, traces = calculation(bool(args.full_output))
    encoded = json.dumps(output, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(encoded)
    else:
        print(encoded, end="")
    if args.full_output:
        args.full_output.write_text(json.dumps(traces, ensure_ascii=False, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
