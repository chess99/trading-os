#!/usr/bin/env python3
"""伟明环保条件估值与母公司支付能力。直接运行后在输入同目录重写简明输出。"""

import json
from pathlib import Path


def pv(xs, r):
    return sum(x / (1 + r) ** (i + 1) for i, x in enumerate(xs))


def legal(retained, reserve, capital, profit):
    add = min(
        max(0.0, capital * 0.5 - reserve), max(0.0, profit + min(retained, 0.0)) * 0.1
    )
    return retained + profit - add, reserve + add, add


def preference(due_open, minimum, distributable, mode):
    due = due_open + minimum
    paid = (
        min(distributable, max(0.3 * distributable, due)) if distributable > 0 else 0.0
    )
    shortfall = max(0.0, due - paid)
    topup = shortfall if mode == "sponsor_topup" else 0.0
    return dict(
        accrued=minimum,
        project_paid=paid,
        sponsor_paid=topup,
        arrears=shortfall - topup,
        B_dividend=distributable - paid,
    )


def project(p):
    cost = p["foreign_cost"] * p["foreign_overrun"]
    borrowing = p["foreign_cost"] * 0.7
    original_equity = p["foreign_cost"] * 0.3
    # Original equity is a financing budget. No original party undertakes automatic extra calls.
    overrun = max(0.0, cost - p["foreign_cost"])
    a_paidin = original_equity * 0.3
    debt = cash = retained = reserve = arrears = 0.0
    rows = []
    flows = []
    for y in range(1, 37):
        opening = cash
        cap = cost / 2 if y <= 2 else 0.0
        loan = borrowing / 2 if y <= 2 else 0.0
        original_call = original_equity / 2 if y <= 2 else 0.0
        extra_cap = overrun / 2 if y <= 2 else 0.0
        listed_original = original_call * 0.553
        other_original = original_call * 0.447
        listed_extra = extra_cap * (
            0.553 if p["extra_funding"] == "pro_rata_confirmed" else 1.0
        )
        other_extra = extra_cap - listed_extra
        debt += loan
        active = p["foreign_start"] <= y < p["foreign_start"] + 30
        revenue = (
            3000
            * 365
            * p["foreign_util"]
            * p["foreign_kwh"]
            * 0.2
            * (24.14 / 3.5)
            / 1e8
            if active
            else 0.0
        )
        costs = (
            3000 * 365 * p["foreign_util"] * p["foreign_toncost"] / 1e8 + 0.15
            if active
            else 0.0
        )
        da = cost / 30 if active else 0.0
        interest = debt * p["foreign_rate"]
        pretax = revenue - costs - da - interest
        tax = max(0.0, pretax + min(retained, 0.0)) * 0.22
        profit = pretax - tax
        retained += profit
        add = min(max(0.0, original_equity * 0.2 - reserve), max(0.0, retained) * 0.1)
        retained -= add
        reserve += add
        principal = min(debt, borrowing / 15) if active else 0.0
        debt -= principal
        maintenance = 0.35 if active else 0.0
        closing = y == p["foreign_start"] + 30
        closure = 0.1 if closing else 0.0
        cash += (
            profit
            + da
            - maintenance
            - principal
            + loan
            + original_call
            + extra_cap
            - cap
            - closure
        )
        support = max(0.0, -cash)
        cash += support
        listed_support = support * (
            0.553 if p["extra_funding"] == "pro_rata_confirmed" else 1.0
        )
        other_support = support - listed_support
        total_div = max(0.0, min(cash, retained)) if active else 0.0
        # The trigger is an explicit contract interpretation condition, never inferred from first actual cash.
        minimum = (
            a_paidin * 0.05
            if p["preference_start"] <= y < p["foreign_start"] + 30
            else 0.0
        )
        pref = preference(arrears, minimum, total_div, p["preference_mode"])
        arrears = pref["arrears"]
        cash -= total_div
        retained -= total_div
        listed_pref_topup = pref[
            "sponsor_paid"
        ]  # separate sponsor obligation, not fake legal project profit
        liquidation = cash if closing else 0.0
        liquidation_A = liquidation_B = settlement = 0.0
        if closing:
            senior = min(liquidation, arrears)
            arrears -= senior
            residue = liquidation - senior
            liquidation_A = senior + residue * 0.3
            liquidation_B = residue * 0.7
            cash -= liquidation
            if p["closure_pref_settlement"]:
                settlement = arrears
                arrears = 0.0
        common = (
            0.79 * (pref["B_dividend"] + liquidation_B)
            - listed_original
            - listed_extra
            - listed_support
            - listed_pref_topup
            - settlement
        )
        assert (
            abs(
                cash
                - (
                    opening
                    + profit
                    + da
                    - maintenance
                    - principal
                    + loan
                    + original_call
                    + extra_cap
                    - cap
                    - closure
                    + support
                    - total_div
                    - liquidation
                )
            )
            < 1e-8
        )
        assert abs((listed_original + other_original) - original_call) < 1e-9
        assert abs(listed_support + other_support - support) < 1e-9
        rows.append(
            dict(
                year=y,
                revenue=revenue,
                pretax=pretax,
                tax=tax,
                profit=profit,
                capex=cap,
                new_debt=loan,
                original_equity=original_call,
                extra_capital=extra_cap,
                listed_original=listed_original,
                other_original=other_original,
                listed_extra=listed_extra,
                other_extra=other_extra,
                interest=interest,
                principal=principal,
                debt=debt,
                maintenance=maintenance,
                closure=closure,
                support=support,
                listed_support=listed_support,
                other_support=other_support,
                dividend=total_div,
                A_minimum_accrued=minimum,
                A_project_paid=pref["project_paid"],
                A_sponsor_paid=listed_pref_topup,
                A_arrears=arrears,
                B_dividend=pref["B_dividend"],
                A_paidin_basis=a_paidin,
                retained=retained,
                reserve=reserve,
                cash=cash,
                liquidation=liquidation,
                liquidation_A=liquidation_A,
                liquidation_B=liquidation_B,
                A_closure_sponsor_settlement=settlement,
                common=common,
            )
        )
        flows.append(common)
    unresolved = arrears > 1e-9
    return dict(
        rows=rows,
        flows=flows,
        pv=pv(flows, 0.12) if not unresolved else None,
        terminal=pv(flows[5:], 0.12) if not unresolved else None,
        unresolved_rights=unresolved,
        unpaid_A_claim=arrears,
        funding_condition=p["extra_funding"],
        preference_condition=p["preference_mode"],
        listed_extra_obligations=sum(
            x["listed_extra"]
            + x["listed_support"]
            + x["A_sponsor_paid"]
            + x["A_closure_sponsor_settlement"]
            for x in rows
        ),
        uncommitted_other_extra=sum(
            x["other_extra"] + x["other_support"] for x in rows
        ),
    )


def run(p, F, high=False):
    overseas = project(p)
    cash = F["cash"] + F["financial"] - 2.5
    parent = F["parent_cash"] + p["parent_cash_shift"]
    ar = F["parent_ar"]
    retained = F["parent_retained"]
    reserve = F["parent_reserve"]
    internal = F["internal_receivable"]
    nci = F["nci"]
    debt = F["debt"]
    taxloss = 0.0
    rows = []
    divs = []
    authorized = p["internal_authorized"]
    payable_capacity = p["internal_payable_capacity"]
    bond_book = F["bond_book"]
    for i in range(5):
        y = i + 1
        opening = cash
        popening = parent
        oldar = ar
        dn = (p["dom_revenue"][i] - p["dom_cost"][i] - 6 - 2.9) * 0.8
        dc = dn + 6 - p["dom_maint"][i] - p["dom_growth"][i] - p["dom_wc"][i]
        en = (p["eq_revenue"][i] * p["eq_margin"] - 1.5) * 0.8
        ec = en + 0.3 - 0.35 - p["eq_growth"][i] - p["eq_wc"][i]
        mp = p["mat_revenue"][i] * p["mat_margin"][i] - 0.65
        mt = max(0.0, mp + taxloss) * 0.05
        taxloss = min(0.0, taxloss + mp)
        mn = mp - mt
        mc = mn + 1.3 - p["mat_maint"][i] - p["mat_growth"][i] - p["mat_wc"][i]
        nprofit = 0.9717257385 + 0.37 * (mn + 0.11)
        npay = max(0.0, nprofit) * 0.3
        nci += nprofit - npay
        new = p["refinance"] if y == 2 else 0.0
        redemption = F["bond_face"] * 1.1 if y == 2 else 0.0
        bond_accretion = (F["bond_face"] * 1.1 - F["bond_book"]) * (
            [0.4, 0.6][i] if i < 2 else 0.0
        )
        bond_open = bond_book
        bond_book += bond_accretion
        debt += bond_accretion
        if y == 2:
            debt += new - bond_book
            bond_book = 0.0
        coupon = F["bond_face"] * 0.018 if y == 1 else 0.0
        interest = (
            3
            + p["immediate_new_bank_debt"] * p["bridge_interest"]
            + (0.042 * p["refinance"] if y >= 3 else 0)
            + coupon
        ) * 0.8
        fi = opening * 0.015
        assoc = [0, 0.1, 0.2, 0.3, 0.3][i]
        over = overseas["flows"][i]
        settle = [0.5, 0.5, 0, 0, 0][i]
        fcff = dc + ec + mc
        flow = fcff - interest - npay + fi + assoc + over - settle - p["guarantee"][i]
        cash += flow + new - redemption
        declared = (
            [10.5, 10.5, 11, 11.5, 12][i]
            * p["upstream"]
            * max(0.0, min(1.25, fcff / 14))
        )
        receipt = oldar + 0.95 * declared
        ar = 0.05 * declared
        pi = (
            0.25
            + (coupon if y <= 2 else 0.042 * p["refinance"])
            + p["immediate_new_bank_debt"] * p["bridge_interest"]
        )
        pp = declared + 0.2 - pi - p["impair"][i] - bond_accretion
        retained, reserve, addition = legal(retained, reserve, p["registered"], pp)
        parent += (
            receipt + 0.2 - pi + over + new - redemption - settle - p["guarantee"][i]
        )
        collect = (
            min(
                max(0.0, 0.5 - parent),
                max(0.0, cash - parent - 3),
                internal,
                authorized,
                payable_capacity,
            )
            if parent < 0.5
            else 0.0
        )
        parent += collect
        internal -= collect
        authorized -= collect
        payable_capacity -= collect
        if parent < -1e-9 or cash < -1e-9:
            return dict(
                status="payment_failure",
                failure=dict(
                    year=y,
                    parent_required_payment_shortfall=max(0.0, -parent),
                    group_required_payment_shortfall=max(0.0, -cash),
                    internal_book_remaining=internal,
                    authorized_remaining=authorized,
                    debtor_payable_capacity_remaining=payable_capacity,
                    conditional_principal_collected=collect,
                    unpaid_obligations="no negative cash financing permitted; debt discharge and planned spending not certified",
                ),
                value=None,
                terminal_per_share=None,
                auxiliary=None,
                dividends=divs + [None] * (5 - len(divs)),
                rows=rows,
                overseas=overseas,
                material_tail=[],
                terminal=None,
                aux_bridge=None,
                conditional_collections=sum(x["conditional_collection"] for x in rows)
                + collect,
                stopped_before_normal_distribution=True,
            )
        paid = max(
            0.0,
            min(
                [0.3, 0.3, 0.4, 0.45, 0.5][i] * F["shares"],
                parent - 0.5,
                cash - 3,
                retained,
            ),
        )
        parent -= paid
        cash -= paid
        retained -= paid
        assert abs(cash - (opening + flow + new - redemption - paid)) < 1e-8
        assert (
            abs(
                parent
                - (
                    popening
                    + receipt
                    + 0.2
                    - pi
                    + over
                    + new
                    - redemption
                    - settle
                    - p["guarantee"][i]
                    + collect
                    - paid
                )
            )
            < 1e-8
        )
        assert (
            abs(ar - (oldar + declared - receipt)) < 1e-8
            and paid <= retained + paid + 1e-8
        )
        divs.append(paid / F["shares"])
        rows.append(
            dict(
                year=y,
                dom_nopat=dn,
                dom_fcff=dc,
                eq_nopat=en,
                eq_fcff=ec,
                mat_nopat=mn,
                mat_fcff=mc,
                fcff=fcff,
                nci_profit=nprofit,
                nci_paid=npay,
                nci=nci,
                interest=interest,
                financial_income=fi,
                associate=assoc,
                overseas=over,
                settlement=settle,
                guarantee=p["guarantee"][i],
                new_debt=new,
                redemption=redemption,
                debt=debt,
                bond_book=bond_book,
                bond_opening=bond_open,
                bond_financing_accretion=bond_accretion,
                cash=cash,
                declared=declared,
                received=receipt,
                parent_ar=ar,
                parent_profit=pp,
                parent_reserve=reserve,
                parent_reserve_add=addition,
                parent_retained=retained,
                parent_cash=parent,
                conditional_collection=collect,
                internal_receivable=internal,
                dividend=paid,
                dividend_per_share=divs[-1],
                feasible=cash >= 0 and parent >= 0,
            )
        )
    if overseas["unresolved_rights"]:
        return dict(
            status="unresolved_senior_rights",
            value=None,
            terminal_per_share=None,
            auxiliary=None,
            dividends=divs,
            rows=rows,
            overseas=overseas,
            material_tail=[],
            terminal=None,
            aux_bridge=None,
            conditional_collections=sum(x["conditional_collection"] for x in rows),
        )
    w = 0.075 if high else 0.085
    k = 0.10 if high else 0.11
    life = (19 if high else 15) + p["life_shift"]
    decay = 0.995 if high else 0.99
    maintenance_bump = p["dom_maint"][-1] - 3.4
    d = (
        (
            (41 if high else 39) * p["dom_tail_scale"]
            - (10 if high else 10.3)
            - p["dom_tail_cost"]
            - 6
            - 3
        )
        * 0.8
        + 6
        - (3.4 if high else 3.7)
        - maintenance_bump
        - 0.4
    )
    dv = pv([d * decay**i for i in range(life)], w)
    release = (p["runoff_wc"] + 2.5 + F["restricted"]) / (1 + w) ** life
    ec = ((20 if high else 18) * 0.32 - 1.5) * 0.8 - 0.45
    ec *= p["eq_tail_scale"]
    ev = ec / (0.09 if high else 0.105)
    mc = (((18 if high else 15) * (0.11 if high else 0.09) - 0.65) * 0.78 - 0.5) * p[
        "mat_tail_scale"
    ]
    mrows = []
    mr = 0.11 if high else 0.125
    if p["material_runoff"]:
        pre = p["mat_revenue"][-1] * p["mat_margin"][-1] - 0.65
        mc = (
            pre
            - max(0.0, pre) * 0.22
            + 1.3
            - p["mat_maint"][-1]
            - p["mat_growth"][-1]
            - p["mat_wc"][-1]
        )
        for j in range(1, p["support_years"] + 2):
            op = mc if j <= p["support_years"] else 0.0
            close = p["closure"] if j == p["support_years"] + 1 else 0.0
            net = op - close
            mrows.append(
                dict(
                    year=5 + j,
                    operating=op,
                    closure=close,
                    net=net,
                    group_support=max(0.0, -net),
                    minority_contribution=0.0,
                    closing_cash=net + max(0.0, -net),
                )
            )
        mv = pv([x["net"] for x in mrows], mr)
    else:
        mv = mc / mr
    av = max(0.0, F["associate"] * (1.15 if high else 0.85) * p["assoc_scale"] - 0.9)
    nv = nci * p["nci_scale"]
    sale = F["other_assets"] * (1 if high else 0.8)
    terminal = (
        dv + release + ev + mv + overseas["terminal"] + av + sale + cash - debt - nv
    )
    tv = terminal / F["shares"]
    value = pv(divs, k) + tv / (1 + k) ** 5
    # Same economic obligations, normalized finite asset method at valuation date.
    dt = pv([d * decay**i for i in range(life + 5)], w) + (
        p["runoff_wc"] + 2.5 + F["restricted"]
    ) / (1 + w) ** (life + 5)
    mt = pv([mc] * 5, w) + mv / (1 + w) ** 5 if mrows else mv
    investments = [
        p["dom_growth"][i]
        + p["dom_wc"][i]
        + p["eq_growth"][i]
        + p["eq_wc"][i]
        + p["mat_growth"][i]
        + p["mat_wc"][i]
        for i in range(5)
    ]
    extra = pv([investments[i] + [0.5, 0.5, 0, 0, 0][i] for i in range(5)], w)
    ramp = pv([d + ec + mc - rows[i]["fcff"] - investments[i] for i in range(5)], w)
    guarantee = pv(p["guarantee"], w)
    premium = (F["bond_face"] * 1.1 - F["bond_book"]) / (1 + w) ** 2
    auxiliary = (
        dt
        + ev
        + mt
        + overseas["pv"]
        + F["associate"] * (1.15 if high else 0.85) * p["assoc_scale"]
        + sale
        + F["cash"]
        + F["financial"]
        - 2.5
        - F["debt"]
        - F["nci"] * p["nci_scale"]
        - extra
        - ramp
        - guarantee
        - premium
    ) / F["shares"]
    return dict(
        status="conditional_5y_feasible",
        value=value,
        terminal_per_share=tv,
        dividends=divs,
        terminal_share=tv / (1 + k) ** 5 / value,
        auxiliary=auxiliary,
        rows=rows,
        overseas=overseas,
        material_tail=mrows,
        conditional_collections=sum(x["conditional_collection"] for x in rows),
        terminal=dict(
            domestic=dv,
            runoff=release,
            equipment=ev,
            materials=mv,
            overseas=overseas["terminal"],
            associate=av,
            other_assets=sale,
            cash=cash,
            debt=-debt,
            nci=-nv,
            total=terminal,
            dom_cash=d,
            eq_cash=ec,
            mat_cash=mc,
            life=life,
            wacc=w,
            cost_equity=k,
            permanent_maintenance_bump=maintenance_bump,
        ),
        aux_bridge=dict(
            domestic=dt,
            equipment=ev,
            materials=mt,
            overseas=overseas["pv"],
            growth_wc_settlement=extra,
            ramp=ramp,
            guarantee=guarantee,
            redemption_premium=premium,
        ),
    )


def bond_event(facts, starting, params):
    """回售期内停止转股。转股只在申报期结束后用于不同票面的条件路径。"""
    put = params["put_fraction"]
    convert = params["conversion_fraction"]
    assert 0 <= put <= 1 and 0 <= convert <= 1 - put + 1e-12
    face = facts["bond_face_cny"] / 1e8
    cash_due = face * put * facts["put_per_100"] / 100
    equity_delivered = face * convert / facts["conversion_price"]
    inventory = facts["treasury"] / 1e8
    inventory_used = min(inventory, equity_delivered)
    shares_created = equity_delivered - inventory_used
    issued = facts["issued"] / 1e8 + shares_created
    treasury_left = inventory - inventory_used
    shares = issued - treasury_left
    draw = params["immediate_new_bank_debt"]
    parent_after = starting["parent_cash"] + draw - cash_due
    group_after = starting["cash"] + draw - cash_due
    residual = max(0.0, 1 - put - convert)
    book_removed = starting["bond_book"] * (put + convert)
    # 回售损失扣法定利润，账面利得和转股均不增加可分配利润。
    adjusted = dict(
        starting,
        shares=shares,
        cash=group_after,
        parent_cash=parent_after,
        bond_face=face * residual,
        parent_retained=starting["parent_retained"]
        - max(0.0, cash_due - starting["bond_book"] * put),
        bond_book=starting["bond_book"] * residual,
        debt=starting["debt"] - book_removed + draw,
    )
    assert abs(shares - starting["shares"] - equity_delivered) < 1e-8
    assert (
        abs(
            face
            - (
                cash_due * 100 / facts["put_per_100"]
                + face * convert
                + adjusted["bond_face"]
            )
        )
        < 1e-8
    )
    assert (
        abs((group_after - starting["cash"]) - (parent_after - starting["parent_cash"]))
        < 1e-8
    )
    return adjusted, dict(
        put_cash=cash_due,
        new_bridge_debt=draw,
        remaining_face=face * residual,
        treasury_delivered=inventory_used,
        new_shares=shares_created,
        economic_shares=shares,
        parent_cash_after=parent_after,
        group_cash_after=group_after,
        parent_gap=max(0.0, -parent_after),
        group_gap=max(0.0, -group_after),
    )


def project_summary(project_model):
    return {
        "initial_and_additional_listed_payments": sum(
            r["listed_original"]
            + r["listed_extra"]
            + r["listed_support"]
            + r["A_sponsor_paid"]
            + r["A_closure_sponsor_settlement"]
            for r in project_model["rows"]
        ),
        "project_net_cash_to_listed_first_five": project_model["flows"][:5],
        "unpaid_A_at_closure": project_model["unpaid_A_claim"],
        "lifetime_conditional_pv": project_model["pv"],
    }


def summarize_calc(calc):
    result = {
        "status": calc["status"],
        "dividends_per_share": calc["dividends"],
        "year5_terminal_per_share": calc["terminal_per_share"],
        "conditional_present_per_share": calc["value"],
        "terminal_pv_fraction": calc.get("terminal_share"),
        "auxiliary_present_per_share": calc["auxiliary"],
        "terminal_parts": calc["terminal"],
        "offshore": project_summary(calc["overseas"]),
    }
    if "failure" in calc:
        result["failure"] = calc["failure"]
    result["group_cash_after_distribution"] = [r["cash"] for r in calc["rows"]]
    result["parent_cash_after_distribution"] = [r["parent_cash"] for r in calc["rows"]]
    result["material_net_operating_cash"] = [r["mat_fcff"] for r in calc["rows"]]
    return result


def case(data, params):
    facts = data["facts"]
    adjusted, bridge = bond_event(facts, data["starting_bridge"], params)
    params = dict(
        params, registered=bridge["new_shares"] + data["starting_bridge"]["registered"]
    )
    if bridge["parent_gap"] or bridge["group_gap"]:
        offshore = project(params)
        return dict(
            status="payment_source_missing_at_put",
            bond_event=bridge,
            offshore=project_summary(offshore),
            low=None,
            high=None,
        )
    low = summarize_calc(run(params, adjusted, False))
    high = summarize_calc(run(params, adjusted, True))
    assert low["status"] == high["status"]
    return dict(status=low["status"], bond_event=bridge, low=low, high=high)


VAL_NOTE = "存量焚烧收费权可按有限年限估算，集团普通股还承担材料投入与印尼项目优先分配、建设和运营支持责任。回售已进入申报，母公司当日可调资金和实际申报额尚待核实，项目支持上限与支付顺序也未充分披露。两法条件试算共享这些约束，本期保留空值。"
RET_NOTE = "12月到期的回售先于以后年度上划及分配。母公司可用现金、已签融资、海外优先权及其他股东追加出资责任的缺口跨越五年分红与终值，不提供正式持有人模型。转股和回售在相应票面上互斥，不将回购库存视为净注销。"
HORIZON = "从截止日起先检验12月10日回售付款，以后五年逐年核对母公司与集团现金，国内收费按剩余年限、印尼合同按30年模拟。四组试算共同依赖尚未披露的资金和合同条件，均未形成可独立采用的每股锚。"


def calculate(data):
    facts = data["facts"]
    base = data["base_assumptions"]
    scenario_params = {k: {**base, **v} for k, v in data["path_overrides"].items()}
    scenarios = {k: case(data, v) for k, v in scenario_params.items()}
    starting = data["starting_bridge"]
    face = facts["bond_face_cny"] / 1e8
    max_put = face * facts["put_per_100"] / 100
    assert (
        abs(
            facts["total_guarantee"]
            - facts["subsidiary_guarantee"]
            - facts["associated_guarantee"]
        )
        < 1e-9
    )
    assert abs(pv([11, 12.1], 0.1) - 20) < 1e-9
    handfacts = {
        "bond_face_cny": 100000000,
        "put_per_100": 102,
        "issued": 100000000,
        "treasury": 10000000,
        "conversion_price": 2,
    }
    handopening = dict(
        parent_cash=0.1,
        cash=2,
        shares=0.9,
        bond_face=1,
        bond_book=1,
        debt=1.1,
        parent_retained=0.5,
    )
    sample, event = bond_event(
        handfacts,
        handopening,
        dict(put_fraction=0.25, conversion_fraction=0.5, immediate_new_bank_debt=0.2),
    )
    assert (
        abs(event["put_cash"] - 0.255) < 1e-10
        and abs(sample["parent_cash"] - 0.045) < 1e-10
    )
    assert (
        abs(event["treasury_delivered"] - 0.1) < 1e-10
        and abs(event["new_shares"] - 0.15) < 1e-10
    )
    assert (
        abs(event["remaining_face"] - 0.25) < 1e-10
        and abs(event["economic_shares"] - 1.15) < 1e-10
    )
    floor_case = preference(0.05, 0.1, 0.04, "arrears")
    assert abs(floor_case["arrears"] - 0.11) < 1e-9 and floor_case["B_dividend"] == 0
    viable = scenarios["base"]
    for name, rate in [("low", 0.11), ("high", 0.10)]:
        c = viable[name]
        if c and c["conditional_present_per_share"] is not None:
            assert (
                abs(
                    pv(c["dividends_per_share"], rate)
                    + c["year5_terminal_per_share"] / (1 + rate) ** 5
                    - c["conditional_present_per_share"]
                )
                < 1e-8
            )

    def operating_spread(cfo, capex):
        return facts[cfo] - facts[capex]

    ytd = operating_spread("group_cfo_9m", "group_capex_9m")
    h1 = operating_spread("group_cfo_h1", "group_capex_h1")
    prior = operating_spread("group_cfo_prior_9m", "group_capex_prior_9m")
    alt = case(
        data,
        dict(
            scenario_params["base"],
            put_fraction=0,
            immediate_new_bank_debt=0,
            refinance=0,
        ),
    )
    # 资金来源改变时重跑同一经营与权益函数，区分回售日缺口与五年后估值。
    weak = scenario_params["cyclical_bear"]
    covered_put = case(data, dict(weak, immediate_new_bank_debt=3.0))
    recovery = {
        "immediate_bridge": covered_put["bond_event"],
        "status": covered_put["status"],
        "next_failure": (covered_put["low"] or {}).get("failure"),
    }
    shorter = case(data, dict(scenario_params["base"], life_shift=-3))
    less_receipts = case(data, dict(scenario_params["base"], upstream=0.8))
    relevant_tests = {
        "cyclical_with_3_yi_bridge": recovery,
        "base_domestic_three_fewer_years": {
            edge: shorter[edge]["conditional_present_per_share"]
            for edge in ("low", "high")
        },
        "base_upstream20pct_less": {
            "status": less_receipts["status"],
            "failure": (less_receipts["low"] or {}).get("failure"),
            "conditional_dividends": (less_receipts["low"] or {}).get(
                "dividends_per_share"
            ),
        },
    }
    return dict(
        symbol=data["symbol"],
        report_period=data["report_period"],
        information_cutoff=data["information_cutoff"],
        value_range=None,
        return_model=None,
        scenarios=None,
        valuation_note=VAL_NOTE,
        return_model_note=RET_NOTE,
        horizon_note=HORIZON,
        conditional_paths=scenarios,
        cash_and_term_sensitivities=relevant_tests,
        historical_cash=dict(
            cfo_less_capex_9m=ytd,
            cfo_less_capex_h1=h1,
            cfo_less_capex_q3=ytd - h1,
            cfo_less_capex_prior_9m=prior,
            maximum_put=max_put,
            maximum_put_to_q3_cash=max_put / starting["cash"],
            h1_parent_proxy_coverage_fraction=starting["parent_cash"] / max_put,
        ),
        unfinanced_maturity_check={
            "status": alt["status"],
            "low": (
                alt["low"]["failure"]
                if alt["low"] and "failure" in alt["low"]
                else None
            ),
        },
        model_checks="回售、库存交付/新增、余额、优先级、两级现金及现值手算通过。",
    )


def rounded(obj):
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: rounded(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [rounded(v) for v in obj]
    return obj


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    data = json.loads((here / "2026-Q3-input.json").read_text())
    result = rounded(calculate(data))
    (here / "2026-Q3-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
