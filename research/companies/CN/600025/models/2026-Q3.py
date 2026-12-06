#!/usr/bin/env python3
"""华能水电 2026-Q3。项目经营、母公司现金和普通股价值使用同一时序。

金额为十亿元，电量为十亿千瓦时，股本为十亿股。使用 Python 标准库。
运行本文件生成同目录的 2026-Q3-output.json。
"""

import copy
import json
import math
from pathlib import Path

MODEL_PATH = Path(__file__).resolve()
INPUT = json.loads(MODEL_PATH.with_name("2026-Q3-input.json").read_text(encoding="utf-8"))
F = INPUT["financials"]
S = F["shares"]
D = sum(F["financial_debt_line_items"])
PD = F["parent_debt"]
PERP = F["perpetual_principal"]
PF = INPUT["projects"]
SC = INPUT["scenarios"]
ACQ = INPUT["acquisition"]
OPS = INPUT["operating_assumptions"]
END = INPUT["last_forecast_year"]
FIRST = INPUT["first_forecast_year"]
CRED = INPUT["capital_payables_budget"]
REGISTER = {
    "upper": 3.0,
    "changdu": 4.8,
    "guxue": 5.6,
    "target": ACQ["registered_capital_source"],
    "ND": 0.1,
}
PRES = F["parent_surplus_reserve_total"] - 0.016 - 0.00353267441


def reserve(profit, retained, statutory, registered, paid=None):
    return min(0.1 * max(0.0, profit + min(0.0, retained)), max(0.0, 0.5 * registered - statutory))


def capital_action(cash, shares, registered, paid, amount, price, kind):
    """Real share/cash/registered-capital linkage; no forecast corporate action assumed."""
    n = amount / price
    if kind == "issue":
        return cash + amount, shares + n, registered + n, paid + n
    if kind == "reduction":
        if n > shares + 1e-10 or amount > cash + 1e-10:
            raise ValueError("capital reduction infeasible")
        fraction = n / shares if shares else 0.0
        return cash - amount, shares - n, registered * (1 - fraction), paid * (1 - fraction)
    raise ValueError(kind)


def realized_capital(cash, removed_basis, tax=0.0, fee=0.0, ownership=1.0):
    """Recipient cash and investment disposal gain are separate; external costs once."""
    return ownership * (cash - tax - fee), ownership * (cash - tax - fee - removed_basis)


def fund(cash, flow, wanted, buffer, debt, limit):
    avail = cash + flow - buffer
    if avail < -limit - 1e-8:
        raise ValueError(f"zero-distribution funding gap {-avail:.6f} > credit {limit:.6f}")
    d = min(max(0, wanted), max(0, avail + limit))
    borrow = max(0, d - avail)
    repay = min(debt, max(0, avail - d))
    end = cash + flow - d + borrow - repay
    assert abs(end - (cash + flow - d + borrow - repay)) < 1e-8 and end >= buffer - 1e-8
    return d, borrow - repay, end


def legal_step(
    state, profit, cashflow, registered, payout=1.0, buffer=0.0, old_receipt=0.0, declaration=0.0
):
    """One real domestic entity; old receivable collection is cash only."""
    openingcash = state["cash"]
    openingretained = state["retained"]
    openingreserve = state["reserve"]
    income = profit + declaration
    take = reserve(income, state["retained"], state["reserve"], registered)
    retained = state["retained"] + income - take
    cash = state["cash"] + cashflow + old_receipt
    support = max(0, buffer - cash)
    cash += support
    div = min(max(0, retained), max(0, cash - buffer) * payout)
    state.update(retained=retained - div, reserve=state["reserve"] + take, cash=cash - div)
    assert abs(state["cash"] - (openingcash + cashflow + old_receipt + support - div)) < 1e-8
    assert (
        abs(
            state["retained"] + state["reserve"] - (openingretained + openingreserve + income - div)
        )
        < 1e-8
    )
    return dict(profit=income, appropriation=take, declared=div, support=support, **state)


def economic_step(state, profit, flow, payout=0.3, buffer=0.0):
    """Non-entity budget: no legal reserve or registered capital is invented.
    The initial profit-based limit converges to a 1.5-year cash buffer.
    Unpaid cash remains an identified financial asset; earning 1.5% where material.
    """
    state["profit_budget"] += profit
    cash = state["cash"] + flow
    support = max(0, buffer - cash)
    cash += support
    cushion = min(0.15 * max(0, state["profit_budget"]), 1.5 * max(0, profit))
    room = max(0, state["profit_budget"] - cushion - state["declared_total"])
    wanted = max(0, profit * payout)
    if payout >= 0.8:
        wanted += max(0, cash - buffer) * 0.2
    paid = min(room, max(0, cash - buffer), wanted)
    state["declared_total"] += paid
    state["cash"] = cash - paid
    return dict(
        profit_budget=state["profit_budget"],
        declared=paid,
        support=support,
        cash=state["cash"],
        ceiling_room=room,
    )


def pooled_tax_saving(taxable_items, rate):
    """Only departments/branches of ONE taxpayer at the same rate, no cross-company loss offset."""
    return sum(max(0.0, v) * rate for v in taxable_items) - max(0.0, sum(taxable_items)) * rate


def depreciation_fraction(age, years, first_fraction):
    if age < 0:
        return 0.0
    if age == 0:
        return first_fraction
    if age < years:
        return 1.0
    if age == years:
        return 1 - first_fraction
    return 0.0


def engineering(f, c, i, first=None, end=END):
    first = first or c["first"][i]
    renew = f.get("solar") or f.get("wind")
    life = 25 if renew else (end - first + 1)
    cost = (
        f.get("engineering", f["dynamic"] * (1 - c["finance_share"]))
        * c["cost"]
        * (c.get("solar_cost_factor", 1.0) if f.get("solar") else 1.0)
    )
    sunk = f["cip"] - f["old_interest"] + f.get("q3_engineering_paid", 0)
    remain = max(0, cost - sunk)
    debt = capint = 0.0
    rows = []
    for y in range(2027, end + 1):
        operating = y >= first and y < first + life
        ramp = f.get("first_ramp", 0.5) if y == first else (1.0 if operating else 0.0)
        cap = (
            remain / (first - 2027)
            if y < first
            else (remain if first <= 2027 and y == 2027 else 0.0)
        )
        vol = (
            c["gen"][i]
            * c["water"]
            * ramp
            * (
                0.997 ** max(0, y - first)
                if f.get("wind")
                else (0.995 ** max(0, y - first) if f.get("solar") else 1.0)
            )
        )
        if not renew:
            vol *= c.get("hydro_retention", 1.0) ** max(0, y - first - 20)
        rev = vol * 0.992 * c["price"][i] / 1.13
        op = f["gw"] * (0.08 if f.get("wind") else (0.05 if f.get("solar") else 0.20)) * ramp
        maint = f["gw"] * (0.05 if f.get("wind") else (0.035 if f.get("solar") else 0.12)) * ramp
        # Incremental major-refurbishment reserve, real cash reinvestment not trapped legal capital.
        if not renew:
            maint += 0.004 * cost * ramp
        build_interest = c["loan"] * (debt + 0.35 * cap) / (1 - 0.35 * c["loan"]) if cap else 0.0
        # Same-year completion and revenue: allocate the forecast year's total finance cost once.
        capitalized = build_interest * (1 - ramp if operating else 1.0)
        operating_interest = build_interest - capitalized if cap else debt * c["loan"]
        draw = OPS["new_project_debt_share"] * (cap + capitalized)
        equity = cap + capitalized - draw
        debt += draw
        capint += capitalized
        df = (
            depreciation_fraction(y - first, 20 if renew else 45, f.get("first_ramp", 0.5))
            if operating
            else 0.0
        )
        replacement_da = (
            (f["gw"] * 0.12 + 0.004 * cost) * ramp
            if not renew and operating and y - first >= 45
            else 0.0
        )
        da = (cost + f["old_interest"] + capint) / (20 if renew else 45) * df + replacement_da
        ordinary_rate = (
            (0.09 if y <= 2027 else 0.15 if y <= 2030 else 0.25) if f.get("target_tax") else 0.25
        )
        taxrate = (
            (0.0 if y < first + 3 else 0.125 if y < first + 6 else ordinary_rate)
            if (f.get("tax_holiday") or c.get("new_project_holiday", False))
            else ordinary_rate
        )
        pretax = rev - op - da - operating_interest
        tax = max(0, pretax) * taxrate
        profit = pretax - tax
        available = profit + da - maint
        equity += max(0, -available)
        available = max(0, available)
        repay = min(debt, 0.7 * available)
        debt -= repay
        netcash = available - repay
        uda = (cost + f["old_interest"]) / (20 if renew else 45) * df + replacement_da
        fcff = rev - op - max(0, rev - op - uda) * taxrate - maint - cap
        interest = capitalized + operating_interest
        assert abs(rev - op - tax - cap - maint - interest + draw + equity - repay - netcash) < 1e-8
        rows.append(
            dict(
                year=y,
                taxrate=taxrate,
                pretax=pretax,
                unlevered_taxable=rev - op - uda,
                unlevered_da=uda,
                revenue=rev,
                operating=op,
                tax=tax,
                da=da,
                profit=profit,
                engineering=cap,
                maintenance=maint,
                interest=interest,
                capitalized_interest=capitalized,
                borrowing=draw,
                repayment=repay,
                debt=debt,
                equity_call=equity,
                economic_cash=netcash,
                fcff=fcff,
                tax_shield=max(0, rev - op - uda) * taxrate - tax,
            )
        )
    tail = 0 if renew else rows[-1]["fcff"] / c["rate"]
    return dict(
        first=first, engineering_cost=cost, remaining=remain, tail_enterprise=tail, rows=rows
    )


def downstream_revenue(c, year):
    if year < OPS["downstream_increment_year"] + c.get("basin_delay", 0):
        return 0.0
    return (
        OPS["downstream_increment_delivered_kwh"] * OPS["downstream_increment_tariff"] * c["water"]
    )


def mature(c, year):
    age = year - 2027
    infl = 1.005**age
    w = c.get("mature_water", [1] * 5)[min(age, 4)]
    pf = c.get("mature_price", 1)
    cf = c.get("mature_cost", 1)
    runoff = max(0, min(1, (24 - age) / 10)) if age >= 15 else 1.0
    hydro_kwh = (
        OPS["existing_hydro_delivered_kwh"] * w * c.get("hydro_retention", 1.0) ** max(0, age - 20)
    )
    # Existing domestic and overseas hydro. Overseas concession runoff is tracked separately.
    hydro_kwh -= (1 - runoff) * 6.5 * w
    hydro_tariff = OPS["existing_hydro_tariff"] * pf
    renew_kwh = OPS["existing_wind_solar_delivered_kwh"] * runoff
    rev = (
        hydro_kwh * hydro_tariff
        + renew_kwh * OPS["existing_wind_solar_tariff"] * pf
        + OPS["other_revenue"] * pf
    ) * infl
    rev += downstream_revenue(c, year)
    cost = 6.2 * infl * cf
    transition = max(0.0, min(1.0, (age - 19) / 20))
    da = (7.5 * (1 - transition) + (c.get("maintenance", 4.0) + 0.4) * transition) * infl
    tax = 0.15 if year <= 2030 else 0.25
    maint = c.get("maintenance", 4.0) * infl + (8 * infl if (age + 1) % 20 == 0 else 0)
    fcff = (
        (rev - cost - da) * (1 - tax) + da - maint if rev - cost - da >= 0 else rev - cost - maint
    )
    return dict(
        year=year,
        revenue=rev,
        cost=cost,
        da=da,
        maintenance=maint,
        taxrate=tax,
        fcff=fcff,
        ebit=rev - cost - da,
    )


def target(c, end=END):
    tc = copy.deepcopy(c)
    tc.update(
        first=[
            2027 + c.get("acq_delay", 0),
            2028 + c.get("acq_delay", 0),
            c.get("target_n_first", 2027) + c.get("acq_delay", 0),
        ],
        gen=[2.7, 0.26, 0.338],
        price=[v * c.get("target_tariff", 1.0) for v in [0.35, 0.34, 0.34]],
    )
    fs = {
        "X": dict(
            dynamic=18.617, cip=3.91921463674, old_interest=0.11426267834, gw=0.6, target_tax=True
        ),
        "W2": dict(
            dynamic=0.810,
            engineering=0.810 * 0.95,
            cip=0.01261966514,
            old_interest=0,
            gw=0.1,
            wind=True,
            first_ramp=1.0,
            target_tax=True,
        ),
        "N": dict(
            dynamic=0.5331218,
            engineering=0.5331218 * 0.95,
            cip=0.33226816921,
            old_interest=0.00358063057,
            gw=0.13,
            wind=True,
            tax_holiday=True,
            first_ramp=(0.5 if tc["first"][2] >= FIRST else 1.0),
        ),
    }
    ps = {n: engineering(f, tc, i, end=end) for i, (n, f) in enumerate(fs.items())}
    st = dict(retained=-1.56786683744, reserve=0.0, cash=0.9 * ACQ["cash"])
    nd = dict(retained=0.0, reserve=0.0, cash=0.0)
    sub = dict(profit_budget=0.0, declared_total=0.0, cash=0.1 * ACQ["cash"])
    debt = ACQ["old_debt"]
    recv = 0
    ndpay = subpay = 0.0
    ndbasis = 0.05179
    ndclosed = False
    target_registered = REGISTER["target"]
    rows = []
    for t, y in enumerate(range(2027, end + 1)):
        vat_recovery = (
            c.get("vat_scale", 1.0) * (0.36794333648 + 0.02426980978) / c.get("vat_years", 4)
            if t < c.get("vat_years", 4)
            else 0.0
        )
        infl = 1.005**t
        factor = 0.7 + (0.3 * 0.995**t if t < 25 else 0.0)
        w = c.get("mature_water", [1] * 5)[min(t, 4)]
        pf = c.get("mature_price", 1)
        rev = 1.15 * factor * infl * w * pf * c.get("target_tariff", 1.0)
        op = 0.28 * factor * infl
        da = (
            (
                0.4 * (1 - max(0.0, min(1.0, (t - 19) / 20)))
                + 0.14 * max(0.0, min(1.0, (t - 19) / 20))
            )
            * factor
            * infl
        )
        maint = 0.14 * factor * infl
        interest = debt * (0.016 if t < 3 else c["loan"])
        pretax = rev - op - da - interest
        profit = pretax - max(0, pretax) * (0.09 if y == 2027 else 0.15 if y <= 2030 else 0.25)
        pr = {n: p["rows"][t] for n, p in ps.items()}
        tr = 0.09 if y <= 2027 else 0.15 if y <= 2030 else 0.25
        taxable_branches = [n for n in ("X", "W2") if abs(pr[n]["taxrate"] - tr) < 1e-12]
        target_tax_saving = pooled_tax_saving(
            [0.9 * pretax] + [pr[n]["pretax"] for n in taxable_branches], tr
        )
        target_unlev_tax_saving = pooled_tax_saving(
            [0.9 * (rev - op - da)] + [pr[n]["unlevered_taxable"] for n in taxable_branches], tr
        )
        nd["cash"] -= ndpay
        sub["cash"] -= subpay
        ns = legal_step(
            nd, pr["N"]["profit"], pr["N"]["economic_cash"] - pr["N"]["equity_call"], 0.1
        )
        bs = economic_step(sub, 0.1 * profit, 0.1 * (profit + da - maint), 0.3 if t < 9 else 0.8)
        ndbasis += ns["support"]
        liquidation_cash = liquidation_gain = liquidation_tax = 0.0
        if y >= ps["N"]["first"] + 25 + c.get("capital_return_delay", 0) and not ndclosed:
            # Returns known/forecast paid investment first; excess taxed conservatively once.
            liquidation_tax = max(0, nd["cash"] - ndbasis) * 0.25
            liquidation_cash = max(0, nd["cash"])
            # HNYL pays tax on proceeds above its actual investment basis.
            _, liquidation_gain = realized_capital(liquidation_cash, ndbasis, tax=liquidation_tax)
            if liquidation_cash > 0:
                capital_action(
                    liquidation_cash,
                    0.1,
                    0.1,
                    min(0.1, ndbasis),
                    liquidation_cash,
                    liquidation_cash / 0.1,
                    "reduction",
                )
            nd.update(cash=0.0, retained=0.0, reserve=0.0)
            ndclosed = True
        declared = ns["declared"] + bs["declared"]
        received = recv + c.get("receipt", 0.8) * declared
        recv = (1 - c.get("receipt", 0.8)) * declared
        ndpay = (1 - c.get("receipt", 0.8)) * ns["declared"]
        subpay = (1 - c.get("receipt", 0.8)) * bs["declared"]
        nd["cash"] += ndpay
        sub["cash"] += subpay
        oldpay = ACQ["old_capital_payable"] / 2 if t < 2 else 0
        grant = c.get("target_grant", 0.0) if t == 0 else 0.0
        flow = (
            target_tax_saving
            + vat_recovery
            + grant
            + liquidation_cash
            - liquidation_tax
            + 0.9 * (profit + da - maint)
            + received
            + sum(pr[n]["economic_cash"] - pr[n]["equity_call"] for n in ("X", "W2"))
            - ns["support"]
            - bs["support"]
            - oldpay
        )
        repay = min(debt, max(0, st["cash"] + flow - 0.1) * 0.7)
        debt -= repay
        lr = legal_step(
            st,
            target_tax_saving
            + 0.9 * profit
            + sum(pr[n]["profit"] for n in ("X", "W2"))
            + liquidation_gain,
            flow - repay,
            target_registered,
            declaration=declared,
            buffer=0.1,
        )
        capital_return = 0.0
        reduction_fraction = 0.0
        if (
            y >= 2053 + c.get("capital_return_delay", 0)
            and debt < 1e-8
            and sum(x["debt"] for x in pr.values()) < 1e-8
        ):
            capital_return = min(max(0, st["cash"] - 0.1) * 0.2, max(0, target_registered - 1.0))
            reduction_fraction = capital_return / target_registered if target_registered else 0.0
            if capital_return:
                _, _, target_registered, _ = capital_action(
                    st["cash"],
                    target_registered,
                    target_registered,
                    target_registered,
                    capital_return,
                    1.0,
                    "reduction",
                )
                st["cash"] -= capital_return
        rows.append(
            dict(
                year=y,
                target_branch_cash_tax_saving=target_tax_saving,
                target_branch_unlevered_tax_saving=target_unlev_tax_saving,
                profit=target_tax_saving
                + profit
                + sum(v["profit"] for v in pr.values())
                - liquidation_tax,
                ND_liquidation_cash=liquidation_cash,
                ND_liquidation_tax=liquidation_tax,
                ND_liquidation_taxpayer="HNYL_recipient_conservative_gain_tax_budget",
                ND_upstream_net_cash=liquidation_cash - liquidation_tax,
                ND_liquidation_gain=liquidation_gain,
                ND_investment_basis=ndbasis,
                ND_closed=ndclosed,
                depreciation=da + sum(v["da"] for v in pr.values()),
                vat_recovery=vat_recovery,
                capital_cash=maint
                + oldpay
                + sum(
                    v["engineering"] + v["capitalized_interest"] + v["maintenance"]
                    for v in pr.values()
                )
                - grant
                - vat_recovery,
                statutory_profit=lr["profit"],
                registered=target_registered,
                capital_return=capital_return,
                capital_reduction_fraction=reduction_fraction,
                reserve=st["reserve"],
                retained=st["retained"],
                cash=st["cash"] + sub["cash"] + nd["cash"],
                general_debt=debt,
                cash_interest=interest + sum(row["interest"] for row in pr.values()),
                capitalized_interest=sum(row["capitalized_interest"] for row in pr.values()),
                engineering_cash=sum(row["engineering"] for row in pr.values()),
                project_debt=sum(x["debt"] for x in pr.values()),
                dividend=lr["declared"],
                support=lr["support"],
                receivable=recv,
                ND=dict(
                    ns,
                    ending_cash=nd["cash"],
                    ending_registered=0.0 if ndclosed else 0.1,
                    ending_shares=0.0 if ndclosed else 0.1,
                ),
                subsidiary_budget=bs,
                fcff=target_unlev_tax_saving
                + rev
                - op
                - max(0, rev - op - da) * (0.09 if y == 2027 else 0.15 if y <= 2030 else 0.25)
                - maint
                - oldpay
                + grant
                + vat_recovery
                - liquidation_tax,
                tax_shield=target_tax_saving
                - target_unlev_tax_saving
                + max(0, rev - op - da) * (0.09 if y == 2027 else 0.15 if y <= 2030 else 0.25)
                - (pretax - profit),
            )
        )
    tail = rows[-1]["fcff"] / c["rate"]
    return dict(rows=rows, projects=ps, tail_enterprise=tail)


NCI_BASE = INPUT["minority"]


def minority_step(states, c, year):
    age = year - 2027
    infl = 1.005**age
    w = c.get("mature_water", [1] * 5)[min(age, 4)]
    pf = c.get("mature_price", 1)
    cf = c.get("mature_cost", 1)
    factor = max(0.0, (w * pf - 0.3 * cf) / 0.7) * c.get("nci_cash_multiplier", 1.0)
    runoff = max(0.0, min(1.0, (24 - age) / 10)) if age >= 15 else 1.0
    rows = {}
    for name, base in NCI_BASE.items():
        foreign = name in ("云南联合电力", "桑河二级水电")
        opening = states[name]
        profit = (
            base
            * infl
            * factor
            * (runoff if foreign else c.get("hydro_retention", 1.0) ** max(0, age - 20))
        )
        # Normal profit proxies cash entitlement after sustaining capital.
        # Cash not paid remains owned by those outside holders; no statutory reserve is invented.
        release = (
            c.get("nci_release_rate", 0.2) if year >= c.get("nci_release_start", 2036) else 0.0
        )
        payment = c.get("nci_payout", 0.5) * profit + opening * release
        if foreign and runoff == 0:
            payment += opening * (1 - release)
        closing = opening + profit - payment
        states[name] = closing
        rows[name] = {
            "opening_restricted_cash": opening,
            "economic_profit_cash_budget": profit,
            "gross_cash_payment": payment,
            "closing_restricted_cash": closing,
            "foreign_budget": foreign,
        }
    return rows


def run(name="central", overrides=None, end=END):
    c = copy.deepcopy(SC[name])
    c.update(overrides or {})
    projects = {n: engineering(f, c, i, end=end) for i, (n, f) in enumerate(PF.items())}
    ta = target(c, end) if c.get("acquire", True) else None
    ncistates = {
        n: c.get("nci_opening_cash", OPS["minority_opening_cash"]) * v / 0.8
        for n, v in NCI_BASE.items()
    }
    pdebt = PD
    sdebt = D - PD
    pcash = F["parent_cce"]
    scash = F["cash_equivalents"] - pcash
    retained = F["parent_retained"]
    stat = c.get("parent_reserve", PRES)
    receivable = F["parent_old_dividend_receivable"]
    est = {
        n: dict(
            retained=(-0.15 if n == "upper" else 0.0) + c.get("entity_opening_loss", 0),
            reserve=0.0,
            cash=0.0,
        )
        for n in ("upper", "changdu", "guxue")
    }
    pvbudget = dict(profit_budget=0.0, declared_total=0.0, cash=0.0)
    maturebudget = dict(profit_budget=0.0, declared_total=0.0, cash=scash)
    target_investment_basis = ACQ["price"] if c.get("acquire", True) else 0.0
    capital_recovery_basis = {"newenergy": 10.01558753253, "sichuan": 5.81029529217}
    capital_recovery_registered = {"newenergy": 8.04587, "sichuan": 1.4698}
    upreceivable = 0.0
    newreceivable = 0.0
    payables = {n: 0.0 for n in ("changdu", "guxue", "upper", "pv")}
    rows = []
    upper_pct = c.get("upper_share", 0)
    raised = False
    for t, y in enumerate(range(2027, end + 1)):
        mr = mature(c, y)
        infl = 1.005**t
        tax = mr["taxrate"]
        # Q3 estimated VAT credit: latest gross lines less H1 identified non-VAT items.
        vat_total = (0.60770786908 - 0.00091764444 + 3.10183439590 - 0.04253369575) * c.get(
            "vat_scale", 1.0
        )
        vat_recovery = vat_total / c.get("vat_years", 4) if t < c.get("vat_years", 4) else 0.0
        vat_parent = (
            min(0.2 * c.get("vat_scale", 1.0), vat_total) / c.get("vat_years", 4)
            if t < c.get("vat_years", 4)
            else 0.0
        )
        vat_sub = vat_recovery - vat_parent
        vat_nci = vat_sub * c.get("vat_nci", 0.1)
        w = c.get("mature_water", [1] * 5)[min(t, 4)]
        pf = c.get("mature_price", 1)
        cf = c.get("mature_cost", 1)
        # Direct parent and mature subsidiaries reconcile to the same group operating unit.
        parent_da = mr["da"] * (5.3 / 7.5)
        parent_ebit = (
            (19.3 * w * pf * c.get("hydro_retention", 1.0) ** max(0, t - 20) - 4.9 * cf) * infl
            + downstream_revenue(c, y)
            - parent_da
        )
        ppretax = parent_ebit - pdebt * c["loan"]
        pp = ppretax - max(0, ppretax) * tax
        spre = mr["ebit"] - parent_ebit - sdebt * c["loan"]
        sp = spre - max(0, spre) * tax
        ncidetail = minority_step(ncistates, c, y)
        nciprofit = sum(z["economic_profit_cash_budget"] for z in ncidetail.values())
        ncipaid = sum(z["gross_cash_payment"] for z in ncidetail.values()) + vat_nci
        nci_cash = sum(ncistates.values())
        pr = {n: p["rows"][t] for n, p in projects.items()}
        direct_taxable = [n for n in ("GS", "GLB") if abs(pr[n]["taxrate"] - tax) < 1e-12]
        direct_tax_saving = pooled_tax_saving(
            [ppretax] + [pr[n]["pretax"] for n in direct_taxable], tax
        )
        direct_unlevered_saving = pooled_tax_saving(
            [parent_ebit] + [pr[n]["unlevered_taxable"] for n in direct_taxable], tax
        )
        pp += direct_tax_saving
        upper_taxable = [n for n in ("RM", "BDuo") if abs(pr[n]["taxrate"] - 0.25) < 1e-12]
        upper_tax_saving = pooled_tax_saving([pr[n]["pretax"] for n in upper_taxable], 0.25)
        upper_unlevered_saving = pooled_tax_saving(
            [pr[n]["unlevered_taxable"] for n in upper_taxable], 0.25
        )
        oldpayables = copy.deepcopy(payables)
        for en in ("changdu", "guxue", "upper"):
            est[en]["cash"] -= payables[en]
        pvbudget["cash"] -= payables["pv"]
        cd = legal_step(
            est["changdu"],
            pr["BDa"]["profit"],
            pr["BDa"]["economic_cash"] - pr["BDa"]["equity_call"],
            4.8,
            payout=c.get("new_payout", 0.9),
        )
        gx = legal_step(
            est["guxue"],
            pr["GX"]["profit"],
            pr["GX"]["economic_cash"] - pr["GX"]["equity_call"],
            5.6,
            payout=c.get("new_payout", 0.9),
        )
        for en, rr in [("changdu", cd), ("guxue", gx)]:
            payables[en] = (1 - c.get("receipt", 0.8)) * rr["declared"]
            est[en]["cash"] += payables[en]
        updecl = 0.89 * (cd["declared"] + gx["declared"])
        upreceived = upreceivable + c.get("receipt", 0.8) * updecl
        upreceivable = (1 - c.get("receipt", 0.8)) * updecl
        upflow = (
            upper_tax_saving
            + sum(pr[n]["economic_cash"] - pr[n]["equity_call"] for n in ("RM", "BDuo"))
            + upreceived
            - 0.89 * (cd["support"] + gx["support"])
        )
        # The optional 35% raise uses negotiated contributions.
        raise_cash = 0.0
        if upper_pct and t == c.get("raise_year", 0):
            raise_cash = c.get("raise_cash", 3.0 * 0.35 / 0.65)
            est["upper"]["cash"] += raise_cash
            raised = True
        currentpct = upper_pct if raised else 0.0
        registered = 3 / (1 - currentpct) if raised else 3.0
        up = legal_step(
            est["upper"],
            upper_tax_saving + sum(pr[n]["profit"] for n in ("RM", "BDuo")),
            upflow,
            registered,
            payout=c.get("new_payout", 0.9),
            declaration=updecl,
        )
        # PV_completion groups renewable projects held by different entities.
        pv_pct = c.get("pv_external_share", 0.0)
        pv = economic_step(
            pvbudget,
            pr["PV_completion"]["profit"],
            pr["PV_completion"]["economic_cash"] - pr["PV_completion"]["equity_call"],
            0.5 if t < 9 else 0.8,
        )
        # Post-retirement capital recovery: real domestic entities, not a PV legal reserve pool.
        # Conditional pro-rata nominal reduction budget, after debt-free funding and retirement.
        # Future support increases actual parent investment-cost budget, not registered capital.
        totalreg = sum(capital_recovery_registered.values())
        for en in capital_recovery_basis:
            capital_recovery_basis[en] += (
                (1 - pv_pct) * pv["support"] * capital_recovery_registered[en] / totalreg
                if totalreg
                else 0.0
            )
        recovery = {n: 0.0 for n in capital_recovery_basis}
        recovery_cost = 0.0
        pv_external_recovery = 0.0
        if (
            y >= projects["PV_completion"]["first"] + 30 + c.get("capital_return_delay", 0)
            and pr["PV_completion"]["debt"] < 1e-8
        ):
            grossamount = min(
                pvbudget["cash"] * 0.2,
                sum(capital_recovery_registered.values()) / max(1e-9, 1 - pv_pct),
                sum(capital_recovery_basis.values()) / max(1e-9, 1 - pv_pct),
            )
            amount = grossamount * (1 - pv_pct)
            pv_external_recovery = grossamount * pv_pct
            totalreg = sum(capital_recovery_registered.values())
            for en in recovery:
                a = amount * capital_recovery_registered[en] / totalreg if totalreg else 0.0
                a = min(a, capital_recovery_registered[en])
                recovery[en] = a
                cost_removed = (
                    capital_recovery_basis[en] * a / capital_recovery_registered[en]
                    if capital_recovery_registered[en]
                    else 0.0
                )
                recovery_cost += cost_removed
                # Nominal capital/share reduction at par; parent listed shares unchanged.
                _, _, reg, _ = capital_action(
                    a,
                    capital_recovery_registered[en],
                    capital_recovery_registered[en],
                    capital_recovery_registered[en],
                    a,
                    1.0,
                    "reduction",
                )
                capital_recovery_registered[en] = reg
                capital_recovery_basis[en] -= cost_removed
            pvbudget["cash"] -= sum(recovery.values()) + pv_external_recovery
        capital_recovery = sum(recovery.values())
        capital_recovery_gain = realized_capital(capital_recovery, recovery_cost)[1]
        payables["upper"] = (1 - c.get("receipt", 0.8)) * up["declared"]
        est["upper"]["cash"] += payables["upper"]
        payables["pv"] = (1 - c.get("receipt", 0.8)) * pv["declared"]
        pvbudget["cash"] += payables["pv"]
        decl = (1 - currentpct) * up["declared"] + (1 - pv_pct) * pv["declared"]
        receive = newreceivable + c.get("receipt", 0.8) * decl
        newreceivable = (1 - c.get("receipt", 0.8)) * decl
        support = (1 - currentpct) * up["support"] + (1 - pv_pct) * pv["support"]
        ar = (
            ta["rows"][t]
            if ta
            else dict(
                capital_return=0,
                capital_reduction_fraction=0,
                dividend=0,
                support=0,
                profit=0,
                depreciation=0,
                capital_cash=0,
                general_debt=0,
                project_debt=0,
                cash=0,
            )
        )
        target_investment_basis += ar["support"]
        target_cost_removed = target_investment_basis * ar["capital_reduction_fraction"]
        target_investment_basis -= target_cost_removed
        target_capital_gain = realized_capital(ar["capital_return"], target_cost_removed)[1]
        payment = (
            (ACQ["first_installment"] + ACQ["completion_installment"]) if ta and t == 0 else 0.0
        )
        acqloan = 0.8 * payment
        # Subsidiary economic remittance budget, no fictitious aggregated statutory reserve.
        subprofit = sp - nciprofit
        base_declaration = max(0, c.get("mature_payout", 0.3 if t < 9 else 0.8) * subprofit) + (
            max(0, scash - 2.5 - nci_cash) * 0.2 if t >= 9 else 0
        )
        maturebudget["profit_budget"] += subprofit
        budget_cushion = min(0.15 * max(0, maturebudget["profit_budget"]), 1.5 * max(0, subprofit))
        declare = min(
            base_declaration,
            max(0, maturebudget["profit_budget"] - budget_cushion - maturebudget["declared_total"]),
        )
        received = receivable + c.get("receipt", 0.8) * declare
        receivable = (1 - c.get("receipt", 0.8)) * declare
        subsmaint = 0.3 * mr["maintenance"]
        parentmaint = 0.7 * mr["maintenance"]
        extra = (2 / 3 + CRED * c.get("old_capital_payable_scale", 1.0) / 3) if t < 3 else 0
        subflow = (
            vat_sub
            + sp
            + (mr["da"] - parent_da)
            - subsmaint
            - 0.6 * extra
            + (2 / 3 * 0.6 if t < 3 else 0)
        )
        sd, snet, scash = fund(
            scash, subflow, received + ncipaid, 2.5 + nci_cash, sdebt, c["project_credit"]
        )
        # Reject an unfunded intercompany transfer.
        if sd + 1e-8 < received + ncipaid:
            raise ValueError("subsidiary remittance budget not financeable")
        sdebt += snet
        maturebudget["declared_total"] += declare
        maturebudget["cash"] = scash
        directprofit = pr["GS"]["profit"] + pr["GLB"]["profit"]
        directflow = sum(pr[n]["economic_cash"] - pr[n]["equity_call"] for n in ("GS", "GLB"))
        cashinterest = max(0, pcash - 0.6) * 0.015
        statutory = (
            pp
            + directprofit
            + declare
            + decl
            + 0.3
            + ar["dividend"]
            + cashinterest
            + capital_recovery_gain
            + target_capital_gain
        )
        appropr = reserve(statutory, retained, stat, c.get("parent_registered", S))
        stat += appropr
        coupon = PERP * OPS["perpetual_cash_cost"]
        legal = max(0, retained + statutory - appropr - coupon)
        common = (
            pp
            + subprofit
            + directprofit
            + upper_tax_saving
            + sum(pr[n]["profit"] for n in ("RM", "BDuo", "PV_completion"))
            + 0.89 * (pr["BDa"]["profit"] + pr["GX"]["profit"])
            + 0.3
            - PERP * OPS["perpetual_cash_cost"]
            + ar["profit"]
        )
        common -= pv_pct * pr["PV_completion"]["profit"]
        common -= currentpct * (
            upper_tax_saving
            + sum(pr[n]["profit"] for n in ("RM", "BDuo"))
            + 0.89 * (pr["BDa"]["profit"] + pr["GX"]["profit"])
        )
        payout_budget = (
            0.205 * S
            if t == 0
            else max(0, rows[-1]["common_profit"] * 0.45)
            + (max(0, pcash - 0.6) * 0.2 if t >= 15 and pdebt < 5 else 0)
        )
        intended = min(payout_budget * c.get("payout_limit", 1.0), legal)
        cashinterest = max(0, pcash - 0.6) * 0.015
        flow = (
            vat_parent
            + pp
            + parent_da
            - parentmaint
            - 0.4 * extra
            - (2 / 3 * 0.6 if t < 3 else 0)
            + received
            + receive
            + directflow
            + 0.3
            - PERP * OPS["perpetual_cash_cost"]
            - support
            + ar["dividend"]
            - ar["support"]
            - payment
            + acqloan
            + cashinterest
            + capital_recovery
            + ar["capital_return"]
        )
        paid, pnet, pcash = fund(pcash, flow, intended, 0.6, pdebt, c["parent_credit"])
        mature_interest = (pdebt + sdebt - snet) * c["loan"]
        pdebt += pnet + acqloan
        retained += statutory - appropr - coupon - paid
        assert min(pdebt, sdebt, pcash, scash) >= -1e-8
        rows.append(
            dict(
                year=y,
                direct_tax_saving=direct_tax_saving,
                direct_unlevered_saving=direct_unlevered_saving,
                upper_tax_saving=upper_tax_saving,
                upper_unlevered_saving=upper_unlevered_saving,
                mature_nci_detail=ncidetail,
                mature_nci_profit=nciprofit,
                mature_nci_restricted_cash=nci_cash,
                vat_recovery=vat_recovery,
                vat_parent=vat_parent,
                vat_sub=vat_sub,
                vat_nci=vat_nci,
                common_profit=common,
                mature_profit=pp + sp,
                parent_cash_interest=cashinterest,
                mature_nci_paid=ncipaid,
                perpetual_coupon=coupon,
                parent_statutory_profit=statutory,
                parent_registered=c.get("parent_registered", S),
                parent_statutory_reserve=stat,
                parent_appropriation=appropr,
                parent_retained=retained,
                parent_cash=pcash,
                intercompany_payables=copy.deepcopy(payables),
                parent_debt=pdebt,
                parent_net_borrowing=pnet,
                parent_flow=flow,
                subsidiary_capital_recovery=capital_recovery,
                subsidiary_recovered_cost=recovery_cost,
                subsidiary_capital_recovery_gain=capital_recovery_gain,
                target_investment_basis=target_investment_basis,
                target_cost_removed=target_cost_removed,
                target_capital_gain=target_capital_gain,
                mature_cash_interest=mature_interest,
                cash_interest=mature_interest
                + sum(row["interest"] for row in pr.values())
                + ar.get("cash_interest", 0),
                capitalized_interest=sum(row["capitalized_interest"] for row in pr.values())
                + ar.get("capitalized_interest", 0),
                capital_recovery_by_entity=recovery,
                capital_recovery_registered=copy.deepcopy(capital_recovery_registered),
                capital_recovery_basis=copy.deepcopy(capital_recovery_basis),
                parent_distribution=paid,
                dps=paid / S,
                mature_sub_debt=sdebt,
                mature_sub_cash=scash,
                mature_sub_declared=declare,
                mature_sub_received=received,
                mature_budget_profit=maturebudget["profit_budget"],
                new_sub_declared=decl,
                new_sub_received=receive,
                new_sub_support=support,
                old_receivable=receivable,
                upper=dict(up, cash=est["upper"]["cash"]),
                changdu=dict(cd, cash=est["changdu"]["cash"]),
                guxue=dict(gx, cash=est["guxue"]["cash"]),
                pv_budget=dict(pv, cash=pvbudget["cash"]),
                upper_registered=registered,
                upper_external_ownership=currentpct,
                upper_raise_cash=raise_cash,
                pv_external_share=pv_pct,
                pv_external_recovery=pv_external_recovery,
                external_capital=pv_pct * pv["support"]
                + 0.11 * (cd["support"] + gx["support"])
                + currentpct * up["support"]
                + raise_cash,
                external_dividend=pv_external_recovery
                + pv_pct * (oldpayables["pv"] + c.get("receipt", 0.8) * pv["declared"])
                + 0.11
                * (
                    oldpayables["changdu"]
                    + oldpayables["guxue"]
                    + c.get("receipt", 0.8) * (cd["declared"] + gx["declared"])
                )
                + currentpct * (oldpayables["upper"] + c.get("receipt", 0.8) * up["declared"]),
                project_debt=sum(x["debt"] for x in pr.values()),
                project_cash=sum(s["cash"] for s in est.values()) + pvbudget["cash"],
                target=ar,
                acquisition_payment=payment,
                acquisition_loan=acqloan,
                engineering_cash=sum(x["engineering"] for x in pr.values()),
                project_profit=upper_tax_saving + sum(x["profit"] for x in pr.values()),
                project_da=sum(x["da"] for x in pr.values()),
                project_capital_cash=sum(
                    x["engineering"] + x["capitalized_interest"] + x["maintenance"]
                    for x in pr.values()
                ),
                legacy_capital_cash=extra,
                mature=mr,
                mature_tax_shield=direct_tax_saving
                - direct_unlevered_saving
                + max(0, mr["ebit"]) * tax
                - (max(0, ppretax) * tax + max(0, spre) * tax),
            )
        )
    # Consolidated conservation includes the acquired debt and cash balances.
    priorcash = F["cash_equivalents"]
    priordebt = D
    for rr in rows:
        totalcash = (
            rr["parent_cash"] + rr["mature_sub_cash"] + rr["project_cash"] + rr["target"]["cash"]
        )
        totaldebt = (
            rr["parent_debt"]
            + rr["mature_sub_debt"]
            + rr["project_debt"]
            + rr["target"]["general_debt"]
            + rr["target"]["project_debt"]
        )
        opening_acq = ta is not None and rr["year"] == 2027
        predicted = (
            priorcash
            + rr["vat_recovery"]
            + rr["mature_profit"]
            + rr["project_profit"]
            + rr["target"]["profit"]
            + 0.3
            + rr["parent_cash_interest"]
            - PERP * OPS["perpetual_cash_cost"]
            + rr["mature"]["da"]
            + rr["project_da"]
            + rr["target"]["depreciation"]
            - rr["mature"]["maintenance"]
            - rr["project_capital_cash"]
            - rr["target"]["capital_cash"]
            - rr["legacy_capital_cash"]
            - rr["parent_distribution"]
            - rr["mature_nci_paid"]
            - rr["external_dividend"]
            + totaldebt
            - priordebt
            + rr["external_capital"]
            - rr["acquisition_payment"]
            + (ACQ["cash"] - ACQ["old_debt"] if opening_acq else 0)
        )
        rr["consolidated_cash_check"] = predicted - totalcash
        assert abs(predicted - totalcash) < 1e-7, (name, rr["year"], predicted - totalcash)
        priorcash = totalcash
        priordebt = totaldebt
    result = dict(
        name=name, params=c, projects=projects, target=ta, rows=rows, feasible=True, end=end
    )

    result["distributions"] = [round(x["dps"], 4) for x in rows[:5]]
    result["peak_debt"] = max(
        x["parent_debt"]
        + x["mature_sub_debt"]
        + x["project_debt"]
        + x["target"]["general_debt"]
        + x["target"]["project_debt"]
        for x in rows
    )
    return result


def asset_apv(b, asof=2026):
    c = b["params"]
    r = c["rate"]
    end = b["end"]
    rows = b["rows"]

    def discount(sequence):
        return sum(cash / (1 + r) ** (year - asof) for year, cash in sequence if year > asof)

    maturepv = discount((x["year"], mature(c, x["year"])["fcff"]) for x in rows)
    last = rows[-1]["mature"]
    infl = 1.005 ** (end - 2027)
    normalized = last["fcff"] + (8 * infl if (end - 2026) % 20 == 0 else 0) - 0.4 * infl
    compannual = downstream_revenue(c, end) * 0.75
    tail = (normalized - compannual) / (r - 0.005) + compannual / r
    maturepv += tail / (1 + r) ** (end - asof) + discount(
        (x["year"], x["direct_unlevered_saving"]) for x in rows
    )
    projectpvs = {
        n: discount((x["year"], x["fcff"]) for x in p["rows"])
        + (0 if p["tail_enterprise"] == 0 else p["rows"][-1]["fcff"] / r) / (1 + r) ** (end - asof)
        for n, p in b["projects"].items()
    }
    # Share both full engineering obligations and operating receipts, never profit-only ownership.
    projectpvs["RM"] += discount((x["year"], x["upper_unlevered_saving"]) for x in rows)
    claim = (
        0.11 * (projectpvs["BDa"] + projectpvs["GX"])
        + c.get("pv_external_share", 0.0) * projectpvs["PV_completion"]
    )
    upperbase = (
        projectpvs["RM"] + projectpvs["BDuo"] + 0.89 * (projectpvs["BDa"] + projectpvs["GX"])
    )
    if asof > 2026:
        rr = next(x for x in rows if x["year"] == asof)
        at = {n: next(x for x in p["rows"] if x["year"] == asof) for n, p in b["projects"].items()}
        claim += c.get("pv_external_share", 0.0) * (
            -at["PV_completion"]["debt"] + rr["pv_budget"]["cash"]
        )
        claim += 0.11 * (
            -at["BDa"]["debt"] - at["GX"]["debt"] + rr["changdu"]["cash"] + rr["guxue"]["cash"]
        )
        upperbase += (
            -at["RM"]["debt"]
            - at["BDuo"]["debt"]
            + 0.89
            * (-at["BDa"]["debt"] - at["GX"]["debt"] + rr["changdu"]["cash"] + rr["guxue"]["cash"])
            + rr["upper"]["cash"]
        )
    upperclaim = c.get("upper_share", 0) * upperbase
    raisepv = c.get("upper_share", 0) and (
        (1 - c["upper_share"])
        * c.get("raise_cash", 3 * 0.35 / 0.65)
        / (1 + r) ** (2027 + c.get("raise_year", 0) - asof)
        if asof < 2027 + c.get("raise_year", 0)
        else 0.0
    )
    comp = 0.0  # Downstream benefit already enters mature operating revenue, cash and tax.
    legacycap = discount((y, 2 / 3) for y in (2027, 2028, 2029))
    if asof == FIRST - 1:
        debt = D
        cash = F["cash_equivalents"]
        credit = CRED * c.get("old_capital_payable_scale", 1.0)
        nci = 0.0
    else:
        row = next(x for x in rows if x["year"] == asof)
        debt = row["parent_debt"] + row["mature_sub_debt"] + row["project_debt"]
        cash = row["parent_cash"] + row["mature_sub_cash"] + row["project_cash"]
        credit = 0
        nci = 0.0
    nci = discount((x["year"], x["mature_nci_paid"] - x["vat_nci"]) for x in rows)
    nlast = rows[-1]
    g = 1.005 * c.get("hydro_retention", 1.0) - 1
    balance = nlast["mature_nci_restricted_cash"]
    annual = nlast["mature_nci_profit"]
    # 50% next-year profit paid immediately; retained half released geometrically at 20%.
    rel = c.get("nci_release_rate", 0.2)
    pay = c.get("nci_payout", 0.5)
    nci_tail = balance * rel / (r + rel) + annual * (1 + g) / (r - g) * (
        pay + (1 - pay) * rel / (r + rel)
    )
    nci += nci_tail / (1 + r) ** (end - asof)
    acq = 0
    if b["target"]:
        t = b["target"]
        acq = discount((x["year"], x["fcff"]) for x in t["rows"]) + (t["rows"][-1]["fcff"] / r) / (
            1 + r
        ) ** (end - asof)
        acq += sum(
            discount((x["year"], x["fcff"]) for x in p["rows"])
            + (0 if p["tail_enterprise"] == 0 else p["rows"][-1]["fcff"] / r)
            / (1 + r) ** (end - asof)
            for p in t["projects"].values()
        )
        if asof == 2026:
            acq += ACQ["cash"] - 0.1 - ACQ["old_debt"] - ACQ["price"] / (1 + r)
        else:
            ar = next(x for x in t["rows"] if x["year"] == asof)
            acq += ar["cash"] - 0.1 - ar["general_debt"] - ar["project_debt"]
    # APV: rate denotes unlevered operating cost; finite actual cash-tax shields only.
    # Discount finite modeled cash tax savings at the unlevered rate.
    tax_shield_mature = discount((x["year"], x["mature_tax_shield"]) for x in rows)
    tax_shield_projects = {
        n: discount((x["year"], x["tax_shield"]) for x in p["rows"])
        for n, p in b["projects"].items()
    }
    tax_shield_projects["RM"] += discount(
        (x["year"], x["upper_tax_saving"] - x["upper_unlevered_saving"]) for x in rows
    )
    tax_shield_target = 0.0
    if b["target"]:
        tax_shield_target = discount(
            (x["year"], x["tax_shield"]) for x in b["target"]["rows"]
        ) + sum(
            discount((x["year"], x["tax_shield"]) for x in p["rows"])
            for p in b["target"]["projects"].values()
        )
    shield_claim = c.get("pv_external_share", 0.0) * tax_shield_projects["PV_completion"] + 0.11 * (
        tax_shield_projects["BDa"] + tax_shield_projects["GX"]
    )
    shield_upper = c.get("upper_share", 0) * (
        tax_shield_projects["RM"]
        + tax_shield_projects["BDuo"]
        + 0.89 * (tax_shield_projects["BDa"] + tax_shield_projects["GX"])
    )
    shield = (
        tax_shield_mature
        + sum(tax_shield_projects.values())
        + tax_shield_target
        - shield_claim
        - shield_upper
    )
    fiscal_pv = discount((x["year"], x["vat_recovery"] - x["vat_nci"]) for x in rows)
    eq = (
        fiscal_pv
        + shield
        + maturepv
        + sum(projectpvs.values())
        - claim
        - upperclaim
        + raisepv
        + comp
        - legacycap
        - debt
        - PERP
        - nci
        - credit
        + cash
        - 2.0296755
        + F["financial_investments"]
        + acq
    )
    return dict(
        per_share=eq / S,
        equity=eq,
        fiscal_asset_recovery_pv=fiscal_pv,
        tax_shield=shield,
        tax_shield_mature=tax_shield_mature,
        tax_shield_projects=tax_shield_projects,
        tax_shield_target=tax_shield_target,
        tax_shield_minority=shield_claim + shield_upper,
        mature_ev=maturepv,
        projects=projectpvs,
        project_sum=sum(projectpvs.values()),
        project_minority_claim=claim,
        upper_claim=upperclaim,
        raise_value=raisepv,
        compensation=comp,
        legacy_completion=legacycap,
        debt=debt,
        perpetual=PERP,
        nci=nci,
        nci_tail_pv=nci_tail / (1 + r) ** (end - asof),
        capital_payables=credit,
        cash=cash,
        necessary_cash=2.0296755,
        financial_assets=F["financial_investments"],
        acquisition_increment=acq,
        terminal_mature_pv=tail / (1 + r) ** (end - asof),
    )


def tests():
    assert reserve(10, 0, 5, 20, paid=10) == 1
    assert reserve(10, -8, 0, 20) == 0.2
    assert reserve(10, -12, 0, 20) == 0
    assert reserve(10, 0, 10, 20) == 0
    assert reserve(10, 0, 10, 22) == 1
    st = dict(cash=0.0, retained=0.0, reserve=0.0)
    v = legal_step(st, 0, 0, 20, old_receipt=4)
    assert v["profit"] == 0 and v["declared"] == 0 and v["cash"] == 4
    try:
        fund(1, -5, 0, 0, 10, 2)
    except ValueError:
        pass
    else:
        raise AssertionError("zero dividend gap concealed")
    assert capital_action(20, 10, 10, 10, 4, 2, "reduction") == (16, 8, 8, 8)
    assert capital_action(20, 10, 10, 5, 4, 2, "reduction") == (16, 8, 8, 4)
    assert capital_action(20, 10, 10, 10, 4, 2, "issue") == (24, 12, 12, 12)
    cash, gain = realized_capital(10, 12, fee=1, ownership=0.65)
    assert abs(cash - 5.85) < 1e-12 and abs(gain + 1.95) < 1e-12
    st = dict(cash=0.0, retained=0.0, reserve=0.0)
    v = legal_step(st, gain, cash, 20)
    assert v["declared"] == 0 and v["cash"] == cash and v["retained"] == gain
    assert realized_capital(10, 10) == (10, 0)
    q = copy.deepcopy(SC["central"])
    q["mature_price"] = 0
    assert abs(mature(q, 2027)["fcff"] + 10.2) < 1e-12
    return {
        "negative_ebit_no_instant_tax_refund": True,
        "principal_not_profit_cost_fee_minority": True,
        "registered_vs_paid": True,
        "loss_first": True,
        "full_reserve": True,
        "capital_conversion": True,
        "old_receivable": True,
        "zero_dividend_failure": True,
        "capital_cash_share_link": True,
    }


def discounted_owner_value(distributions, terminal, rate):
    """Pay distributions at each year end, plus the ex-distribution terminal."""
    years = len(distributions)
    return (
        math.fsum(
            payment / (1 + rate) ** year for year, payment in enumerate(distributions, start=1)
        )
        + terminal / (1 + rate) ** years
    )


def owner_value(case, rate):
    transition_year = INPUT["equity_transition_end"]
    exit_value = asset_apv(case, transition_year)["per_share"]
    all_distributions = [row["dps"] for row in case["rows"] if row["year"] <= transition_year]
    five_year_value = discounted_owner_value(all_distributions[5:], exit_value, rate)
    value = discounted_owner_value(all_distributions[:5], five_year_value, rate)
    direct_value = discounted_owner_value(all_distributions, exit_value, rate)
    assert math.isclose(value, direct_value, abs_tol=1e-12)
    return {
        "per_share": value,
        "discount_rate": rate,
        "year_5_ex_distribution_per_share": five_year_value,
        "years_1_to_5_distributions_per_share": all_distributions[:5],
        "year_5_terminal_share_of_current_value": five_year_value / (1 + rate) ** 5 / value,
        "transition_end_year": transition_year,
        "transition_end_equity_per_share": exit_value,
        "transition_end_value_share_of_current": (
            exit_value / (1 + rate) ** len(all_distributions) / value
        ),
        "peak_financial_debt": case["peak_debt"],
    }


def annual_equity_cash(case):
    for row in case["rows"][:5]:
        acquired = row["target"]
        yield {
            "year": row["year"],
            "ordinary_paid": row["parent_distribution"],
            "listed_parent_statutory_profit": row["parent_statutory_profit"],
            "listed_parent_retained_profit": row["parent_retained"],
            "listed_parent_subsidiary_cash_received": (
                row["mature_sub_received"] + row["new_sub_received"] + acquired["dividend"]
            ),
            "listed_parent_cash": row["parent_cash"],
            "listed_parent_general_net_new_borrowing": row["parent_net_borrowing"],
            "listed_parent_deal_borrowing": row["acquisition_loan"],
            "cash_acquisition_payment": row["acquisition_payment"],
            "group_ordinary_financial_debt": (
                row["parent_debt"]
                + row["mature_sub_debt"]
                + row["project_debt"]
                + acquired["general_debt"]
                + acquired["project_debt"]
            ),
            "cash_interest": row["cash_interest"],
            "capitalized_part_of_cash_interest": row["capitalized_interest"],
            "perpetual_coupon": row["perpetual_coupon"],
            "minority_distributions": row["mature_nci_paid"] + row["external_dividend"],
            "group_gross_cash_engineering_ex_interest": (
                row["engineering_cash"] + acquired.get("engineering_cash", 0)
            ),
        }


def make_output():
    checks = tests()
    assert math.isclose(discounted_owner_value([11, 12.1], 121, 0.10), 120, abs_tol=1e-12)
    assert math.isclose(ACQ["first_installment"] + ACQ["completion_installment"], ACQ["price"])
    assert math.isclose(F["ordinary_book_equity"], F["equity_attributable_to_parent"] - PERP)
    checks["ordinary_pv_hand_calculation"] = True
    checks["opening_equity_and_acquisition_payment_bridge"] = True
    paths = {name: run(name) for name in SC}
    scenario_mapping = {
        "structural_bear": "structural",
        "cyclical_bear": "cyclical",
        "base_low": "central",
        "base_center": "central",
        "base_high": "central",
        "bull": "upside",
    }
    cases = {
        name: owner_value(paths[path], INPUT["discount_rates"][name])
        for name, path in scenario_mapping.items()
    }
    scenario_order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    scenario_values = [round(cases[name]["per_share"], 2) for name in scenario_order]
    assert 0 <= scenario_values[0] and sorted(scenario_values) == scenario_values
    central = paths["central"]
    low = cases["base_low"]
    high = cases["base_high"]
    assert (
        low["years_1_to_5_distributions_per_share"] == high["years_1_to_5_distributions_per_share"]
    )
    checks["all_years_cash_conservation"] = all(
        abs(row["consolidated_cash_check"]) < 1e-7
        for case in paths.values()
        for row in case["rows"]
    )
    assert checks["all_years_cash_conservation"]
    check_rates = INPUT["discount_rates"]
    sensitivities = {}
    variants = {
        "sustaining_capex_75": {"maintenance": 7.5, "parent_credit": 10.0},
        "mature_power_price_minus_5pct": {"mature_price": 0.95},
        "engineering_cost_plus_10pct": {"cost": 1.10, "parent_credit": 10.0},
        "no_acquisition_or_associated_financing": {"acquire": False},
        "upper_lancang_35pct_at_par": {
            "upper_share": 0.35,
            "raise_cash": REGISTER["upper"] * 0.35 / 0.65,
        },
        "lower_parent_borrowing_capacity": {"parent_credit": 5.0},
        "slow_remittance": {"receipt": 0.5, "mature_payout": 0.20, "parent_credit": 10.0},
        "exclude_group_and_target_prior_vat_recoveries": {"vat_scale": 0.0},
    }
    for name, changes in variants.items():
        try:
            scenario = run("central", changes)
        except ValueError as error:
            sensitivities[name] = {"financeable": False, "funding_gap": str(error)}
        else:
            sensitivities[name] = owner_value(scenario, check_rates["base_center"])
    alternate = asset_apv(central)
    target = central["target"]
    engineering = {
        key: {
            "first_operation_year": project["first"],
            "estimated_remaining_physical_spend": project["remaining"],
            "full_physical_cost": project["engineering_cost"],
        }
        for key, project in (central["projects"] | target["projects"]).items()
    }
    return {
        "symbol": INPUT["symbol"],
        "report_period": INPUT["report_period"],
        "information_cutoff": INPUT["information_cutoff"],
        "valuation_note": '普通股现金流折现为主，当前分资产调整现值为辅。核心两端沿用同一经营、融资和前五年分配路径，分别采用6.9%和5.9%的普通股折现率。分资产现值采用5.0%无杠杆资本成本，并核对债务、永续和少数权益。',
        "return_model_note": '2027—2031年每股税前分配预算0.1202、0.2041、0.2012、0.2050、0.2041元。2031年除息末值7.8983—9.6726元，两端分别按6.9%、5.9%连同相同现金分配折现。186.31亿完全稀释普通股；母公司可分配利润和现金到账分别受限。',
        "units": INPUT["units"],
        "value_range": {"currency": "CNY", "low": scenario_values[2], "high": scenario_values[3]},
        "scenarios": dict(zip(scenario_order, scenario_values, strict=True)) | {
            "currency": "CNY",
            "horizon_note": '结构性不利同时改变长周期发电、结算、建设、融资及派息；周期性偏弱允许来水三年恢复。基准统一五年分配路径，运行资产和余债共同决定第五年终值。',
        },
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": INPUT["information_cutoff"],
            "base_case_distributions_per_share": low["years_1_to_5_distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {
                    "low": low["year_5_ex_distribution_per_share"],
                    "high": high["year_5_ex_distribution_per_share"],
                }
            },
        },
        "scenario_cash_valuation": cases,
        "opening_equity_bridge": {
            "diluted_shares": S,
            "reported_parent_equity": F["equity_attributable_to_parent"],
            "perpetual_principal": PERP,
            "ordinary_book_equity": F["ordinary_book_equity"],
            "gross_financial_debt": D,
            "group_cash_equivalents": F["cash_equivalents"],
            "parent_cash_equivalents": F["parent_cce"],
            "minority_book_equity_diagnostic": F["nci_book"],
            "parent_unappropriated_profit": F["parent_retained"],
        },
        "base_cash_bridge": list(annual_equity_cash(central)),
        "projects": engineering,
        "asset_apv_cross_check": alternate,
        "sensitivities_at_base_center_rate": sensitivities,
        "validation": checks,
    }


if __name__ == "__main__":
    OUTPUT_PATH = MODEL_PATH.with_name("2026-Q3-output.json")
    OUTPUT_PATH.write_text(
        json.dumps(make_output(), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
