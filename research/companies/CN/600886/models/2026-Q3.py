#!/usr/bin/env python3
"""国投电力普通股分配模型。金额以人民币十亿元计，电量以十亿千瓦时计。"""

import argparse
import copy
import json
from pathlib import Path

INPUT_PATH = Path(__file__).with_name("2026-Q3-input.json")
DATA = json.loads(INPUT_PATH.read_text(encoding="utf-8"))
SHARES = DATA["share_count_billion"]
POOLS = DATA["pools"]
PROJECTS = DATA["projects"]
CASES = DATA["cases"]
FIRST_YEAR = DATA["valuation_start_year"]
LAST_YEAR = DATA["payments_end_year"]
YEAR_FIVE = FIRST_YEAR + 4
BATANG = DATA["overseas_budget"]["batang"]
INCH = DATA["overseas_budget"]["inch_cape"]


def near(a, b, tol=1e-7):
    assert abs(a - b) < tol, (a, b)


def law(re, reserve, capital, profit, rate=0.1, cap=0.5):
    """Loss first, 10% of current profit remaining after prior losses, until 50% capital."""
    earned = max(0.0, profit + min(0.0, re))
    addition = min(max(0.0, capital * cap - reserve), earned * rate)
    return re + profit - addition, reserve + addition, addition


def payment(
    s, profit, ocf, capex, equity, draw, repay, desired, collection, old_collection=1.0
):
    """One actual production payment chain; old payable paid without changing current profit."""
    b = copy.deepcopy(s)
    s["capital"] += equity
    s["re"], s["reserve"], transfer = law(
        s["re"],
        s["reserve"],
        s["capital"],
        profit,
        s.get("reserve_rate", 0.1),
        s.get("reserve_cap", 0.5),
    )
    pre = s["cash"] + ocf - capex + equity + draw - repay
    assert pre >= s["floor"] + s.get("payable", 0.0) - 1e-7, (
        "unfunded old payable/minimum",
        pre,
        s,
    )
    # First honor old declared obligations; declaration already reduced prior RE.
    oldpaid = min(s.get("payable", 0.0) * old_collection, max(0.0, pre - s["floor"]))
    pre -= oldpaid
    s["payable"] = s.get("payable", 0.0) - oldpaid
    declared = min(
        max(0.0, s["re"]), max(0.0, desired), max(0.0, pre - s["floor"] - s["payable"])
    )
    paid = declared * collection
    s["re"] -= declared
    s["payable"] += declared - paid
    s["cash"] = pre - paid
    s["debt"] += draw - repay
    near(s["cash"], b["cash"] + ocf - capex + equity + draw - repay - oldpaid - paid)
    near(s["re"] + s["reserve"], b["re"] + b["reserve"] + profit - declared)
    assert s["cash"] >= -1e-7 and s["debt"] >= -1e-7
    return dict(
        profit=profit,
        ocf=ocf,
        capex=capex,
        equity_in=equity,
        new_debt=draw,
        principal_paid=repay,
        reserve_transfer=transfer,
        declared=declared,
        current_cash_paid=paid,
        old_cash_paid=oldpaid,
        capital_close=s["capital"],
        capital_surplus_close=s.get("capital_surplus", 0.0),
        minimum_operating_cash=s["floor"],
        cash_open=b["cash"],
        cash_close=s["cash"],
        debt_close=s["debt"],
        re_close=s["re"],
        reserve_close=s["reserve"],
        payable_close=s["payable"],
    )


def liquidation(s, sale, asset_book, exit_cost):
    old = copy.deepcopy(s)
    s["floor"] = 0.0
    other = s.get("other_net_assets", 0.0)
    other_sale = max(0.0, other) * 0.8
    other_liability = max(0.0, -other)
    gross = sale + other_sale
    equity = max(
        0.0, s["debt"] + s["payable"] + other_liability + exit_cost - s["cash"] - gross
    )
    profit = gross - asset_book - max(0.0, other) - exit_cost
    r = payment(
        s,
        profit,
        gross - exit_cost - other_liability,
        0.0,
        equity,
        0.0,
        s["debt"],
        0.0,
        1.0,
    )
    remaining = max(0.0, s["cash"])
    # Final liquidation is an equity cancellation, not an expense or normal dividend.
    equity_before_cancel = (
        s["capital"] + s["reserve"] + s["re"] + s.get("capital_surplus", 0.0)
    )
    near(equity_before_cancel, remaining)
    s.update(
        cash=0.0,
        asset=0.0,
        other_net_assets=0.0,
        capital=0.0,
        reserve=0.0,
        re=0.0,
        capital_surplus=0.0,
        closed=True,
    )
    r.update(
        capital_return=remaining,
        cash_close=0.0,
        sale_proceeds=gross,
        exit_cost=exit_cost,
        old_nonfinancial_liability_paid=other_liability,
        other_asset_recovery=other_sale,
        book_asset_disposed=asset_book + max(0.0, other),
        equity_cancelled=equity_before_cancel,
        capital_close=0.0,
        reserve_close=0.0,
        re_close=0.0,
        closed=True,
    )
    near(
        remaining,
        old["cash"]
        + gross
        - exit_cost
        - other_liability
        + equity
        - old["debt"]
        - old["payable"],
    )
    return r


def financing(need, mode, issue_price=1.0, capacity=30.0):
    assert need >= 0
    if mode == "debt":
        assert need <= capacity + 1e-8
        return need, 0.0, 0.0
    if mode == "equity":
        assert issue_price > 0
        return 0.0, need, need / issue_price
    assert need == 0
    return 0.0, 0.0, 0.0


def initial(c):
    subs = {}
    for name, p in POOLS.items():
        subs[name] = {
            k: p[k]
            for k in ["cash", "debt", "capital", "asset", "reserve", "re", "floor"]
        }
        subs[name]["payable"] = p["oldpay"]
        subs[name]["other_net_assets"] = (
            p["capital"]
            + p["reserve"]
            + p["re"]
            + p["debt"]
            + p["oldpay"]
            - p["cash"]
            - p["asset"]
        )
        if c.get("reserve_zero"):
            subs[name]["capital_surplus"] = subs[name]["reserve"] + subs[name]["re"]
            subs[name]["reserve"] = 0.0
            subs[name]["re"] = 0.0
    h1 = DATA["h1_facts"]
    q3 = DATA["q3_facts"]
    opening = DATA["opening_budgets"]
    estimated_yalong_cash = (
        h1["yalong_dividend_ar"] * opening["estimated_yalong_settled_fraction_after_h1"]
    )
    parent_cash = (
        h1["parent_cash"] - h1["parent_dividends_payable"] + estimated_yalong_cash
    )
    parent_debt = (
        h1["parent_short_term_maturities"]
        + h1["parent_long_borrowings"]
        + h1["parent_bonds"]
    )
    ppp_owner = BATANG["project_owner"] * BATANG["intermediate_owner"]
    restricted_budget = (q3["monetary_funds"] - q3["cash_equivalents"]) * c.get(
        "restricted_recovery", opening["restricted_recovery_fraction"]
    )
    return dict(
        subs=subs,
        parent=dict(
            cash=parent_cash,
            debt=parent_debt,
            capital=SHARES,
            reserve=h1["parent_surplus_reserve"],
            re=h1["parent_retained_earnings"],
            floor=1.0,
            payable=0.0,
        ),
        shares=SHARES,
        earmarked=opening["earmarked"],
        restricted=restricted_budget,
        perpetual_balance=q3["perpetual"],
        ppp_parent_basis=BATANG["initial_capital"] * ppp_owner,
        ppp=dict(
            capital_surplus=0.7,
            other_net_assets=0.0,
            reserve_rate=0.1,
            reserve_cap=0.2,
            receivable=BATANG["initial_receivable"],
            cash=BATANG["project_cash"],
            debt=BATANG["initial_debt"],
            capital=BATANG["initial_capital"],
            reserve=0.0,
            re=0.0,
            floor=0.15,
            payable=0.0,
        ),
        project_costs_paid={p["name"]: p["prior"] for p in PROJECTS},
        loans=0.320142394,
        old_other_loan=0.187660108,
        loan_accrual=0.0,
        investments=10.047435093,
        uk_equity_basis=1.454240439,
        uk_equity_legal_cost=1.454240439,
        uk_parent_cost=1.962042941,
        cost_basis=58.658336003,
        thermal_parent_basis=8.0,
        previous_common_profit=opening["previous_common_profit"],
        ar=h1["parent_dividend_ar"] - estimated_yalong_cash,
        ukhold=dict(
            reserve_rate=0.0,
            reserve_cap=0.0,
            cash=0.0,
            debt=0.0,
            capital=1.962042941,
            reserve=0.0,
            re=0.0,
            floor=0.0,
            payable=0.0,
        ),
    )


def project_year(p, year, c, method, paid_capex):
    index = year - FIRST_YEAR
    delay = c["delay"]
    j = index - delay
    spend = p["spend"][j] * c["overrun"] if 0 <= j < len(p["spend"]) else 0.0
    cod = p["cod"] + delay
    full_cost = paid_capex[p["name"]] + sum(p["spend"][max(0, j) :]) * c["overrun"]
    paid_capex[p["name"]] += spend
    # Gradual first output then full-year capacity; not one jump from build to recovered capital.
    ramp = (
        0
        if year < cod - 1
        else (0.35 if year == cod - 1 else 0.85 if year == cod else 1.0)
    )
    # Full replacement starts 15y after commissioning; g=0. All prices/costs in constant
    # nominal CNY.
    maturity = min(1.0, max(0.0, year - cod) / 15)
    da = full_cost / p["life"] * ramp * (1 + (c["maint"] - 1) * maturity)
    maintenance = da * (0.35 + 0.65 * maturity)
    if p["kind"] == "pump":
        # Revenue floor NOT asserted tariff: operating NOPAT 4.5% total capital, separate
        # capacity remuneration budget.
        rev = p["total"] * (0.045 / (1 - 0.2) + 1 / p["life"] + 0.015) * ramp
        opex = p["total"] * 0.015 * ramp
    else:
        q = p["q"] * ramp * (c["water"] if p["kind"] == "hydro" else 1.0)
        pr = (
            p["price"]
            * c["price"]
            * (c["renewprice"] if p["kind"] == "renew" else 1.0)
            * c.get("newprice", 1.0)
        )
        rev = q * pr
        opex = q * p["cost"] * (c["coal"] if p["kind"] == "thermal" else 1.0)
        opex += p["total"] * 0.004 * ramp
    if method == "capital":
        # Independent engineering-capital return anchor; not calculated from volume-price output.
        returns = {"hydro": 0.048, "pump": 0.043, "renew": 0.055, "thermal": 0.05}
        ebit = p["total"] * returns[p["kind"]] * ramp / (1 - 0.2)
        rev = opex + da + ebit
    else:
        ebit = rev - opex - da
    return dict(
        name=p["name"],
        spend=spend,
        full_cost=full_cost,
        ramp=ramp,
        revenue=rev,
        opex=opex,
        da=da,
        maintenance=maintenance,
        ebit=ebit,
        inner_owner=p["owner"],
    )


def annual(state, year, c, method="operating"):
    t = year - (FIRST_YEAR - 1)
    records = {}
    parent_in = 0.0
    parent_declare = 0.0
    parent_inject = 0.0
    common_income = 0.0
    nci_profit = 0.0
    projs = [
        project_year(p, year, c, method, state["project_costs_paid"]) for p in PROJECTS
    ]
    # UK project equity/loan commitments not included in consolidated plant capex. Net
    # extra cash modeled separately below.
    for name, p0 in POOLS.items():
        p = dict(p0)
        if name != "Yalong":
            p["owner"] += c.get("pool_owner_delta", 0.0)
        s = state["subs"][name]
        olddebt = s["debt"]
        if s.get("closed"):
            r = payment(s, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
            r.update(
                asset_close=0.0,
                economic_owner=p["owner"],
                extra_equity=0.0,
                parent_receipt=0.0,
                minority_cash=0.0,
                closed=True,
            )
            records[name] = r
            continue
        if name == "Thermal" and year == c.get("exit_thermal"):
            r = liquidation(s, s["asset"] * 0.65, s["asset"], 2.0)
            parent_receipt = (r["capital_return"] + r["old_cash_paid"]) * p["owner"]
            parent_in += parent_receipt
            parent_inject += r["equity_in"] * p["owner"]
            legal_gain = (
                r["capital_return"] * p["owner"]
                - state["thermal_parent_basis"]
                - r["equity_in"] * p["owner"]
            )
            parent_declare += legal_gain
            common_income += r["profit"] * p["owner"]
            nci_profit += r["profit"] * (1 - p["owner"])
            state["thermal_parent_basis"] = 0.0
            r.update(
                parent_legal_disposal_gain=legal_gain,
                asset_close=0.0,
                economic_owner=p["owner"],
                extra_equity=r["equity_in"],
                parent_receipt=parent_receipt,
                minority_cash=(r["capital_return"] + r["old_cash_paid"])
                * (1 - p["owner"]),
            )
            records[name] = r
            continue
        cyc = c.get("cycle") and t <= 3
        w = c["water"] * (
            c["cycle_water"]
            if cyc and name == "Yalong"
            else c["cycle_other_water"] if cyc and name == "OtherHydro" else 1.0
        )
        q = p["q"] * (w if name in ["Yalong", "OtherHydro"] else 1.0)
        if c.get("structural") and name == "Thermal":
            q *= max(0.70, 1 - 0.03 * t)
        price = (
            p["price"] * c["price"] * (c["renewprice"] if name == "Renewable" else 1.0)
        )
        revenue = q * price
        if name == "Thermal":
            revenue *= c.get("thermal_price", 1.0) * (
                c["cycle_thermal_price"] if cyc else 1.0
            )
        if name == "Yalong":
            revenue = (
                86.7 * w * (p["price"] + c.get("yalong_price", 0.0)) * c["price"]
                + 1.0 * 0.366 * c["price"] * c["renewprice"]
                + 1.8 * 0.282 * c["price"] * c["renewprice"]
            )
        if name == "Renewable":
            revenue = (6.0 * 0.385 + 7.8 * 0.323) * c["price"] * c["renewprice"]
        variable = p["variable"] * (
            c["coal"] * (c["cycle_coal"] if cyc else 1.0) if name == "Thermal" else 1.0
        )
        cost = q * variable + p["fixed"]
        if name == "Yalong":
            cost = 86.7 * w * 0.035 + 2.8 * 0.04 + p["fixed"]
        da = p["da"] * (1 + (c["maint"] - 1) * min(t, 15) / 15)
        # Tax holidays at Lianghekou/Yangfanggou lapse: pooled Yalong normal cash tax 18%
        # versus 2026 lower rate.
        interest = olddebt * (0.025 + c["spread"])
        # Independent capital method uses observed equity return and opening debt interest
        # to infer unlevered earnings.
        ebit = revenue - cost - da
        if method == "capital":
            ebit = p["book"] * p["roe"] / (1 - p["tax"]) + p["debt"] * 0.025
            ebit *= (
                w * c["price"]
                if name in ["Yalong", "OtherHydro"]
                else c["renewprice"] if name == "Renewable" else 1.0
            )
        group = [
            x
            for x in projs
            if next(z["pool"] for z in PROJECTS if z["name"] == x["name"]) == name
        ]
        spend = sum(x["spend"] * x["inner_owner"] for x in group)
        ebit += sum(x["ebit"] * x["inner_owner"] for x in group)
        da += sum(x["da"] * x["inner_owner"] for x in group)
        # Construction debt draw (70%); equity contribution 30%. Yagen2 minority funded by
        # CATL separately.
        draw = sum(
            x["spend"] * x["inner_owner"] * (0.8 if x["name"] == "Yagen2" else 0.7)
            for x in group
        )
        injection = (
            (
                DATA["opening_budgets"]["parent_yalong_injection_pool"][t - 1]
                if t <= 5
                else 0.0
            )
            if name == "Yalong"
            else 0.3 * spend
        )
        # Existing net debt retirement of 2.5% initial debt each year; gross rollover
        # separate, not full early repayment.
        repayment = min(s["debt"], p["debt"] * 0.025 + max(0.0, t - 8) * 0.025)
        tax_rate = p["tax"] if year <= 2030 else 0.25
        tax = max(0.0, ebit - interest) * tax_rate
        profit = ebit - interest - tax
        # Inner minority losses/receipts not blindly multiplied: project 90% already removed above.
        maint = (p["da"] * (1 + (c["maint"] - 1) * min(t, 15) / 15)) * (
            0.6 + 0.4 * min(t, 15) / 15
        ) + sum(x["maintenance"] * x["inner_owner"] for x in group)
        wc = 0.08 * (revenue - p["q"] * p["price"]) if t == 1 else 0.0
        restricted_release = (
            state["restricted"] / (8 - t)
            if name == "Renewable" and 3 <= t <= 7
            else 0.0
        )
        if name == "Renewable":
            state["restricted"] -= restricted_release
        ocf = profit + da - wc + restricted_release
        capex = maint + spend
        # Funding follows cash deficits only after committed project funding; extra parent
        # capital, not free cash.
        extra = max(
            0.0,
            s["floor"]
            + s["payable"]
            - (s["cash"] + ocf - capex + injection + draw - repayment),
        )
        injection += extra
        # Desire is 75% early, then 95% after projects mature; constrained by law and cash.
        desired = max(0.0, profit) * (0.75 if spend > 0 else 0.95)
        # Gradual distribution of excess cash, always limited by legal RE, never a magic
        # year-5 release.
        desired += 0.5 * max(0.0, s["cash"] - s["floor"] - s["payable"])
        collection = (
            CASES["base"]["collect"] if c.get("cycle") and t > 3 else c["collect"]
        )
        r = payment(
            s, profit, ocf, capex, injection, draw, repayment, desired, collection
        )
        s["asset"] += capex - da
        s["other_net_assets"] += wc - restricted_release
        # Continuing operations retain paid capital and reserves; no forecast capital reduction.
        capital_return = 0.0
        r.update(
            revenue=revenue,
            operating_cash_cost=cost,
            depreciation=da,
            interest=interest,
            tax=tax,
            maintenance=maint,
            growth_capex=spend,
            wc_change=wc,
            restricted_release=restricted_release,
            other_net_assets_close=s["other_net_assets"],
            asset_close=s["asset"],
            economic_owner=p["owner"],
            extra_equity=extra,
            parent_receipt=(
                r["current_cash_paid"] + r["old_cash_paid"] + capital_return
            )
            * p["owner"],
            minority_cash=(r["current_cash_paid"] + r["old_cash_paid"])
            * (1 - p["owner"]),
            gross_debt_rollover=olddebt * 0.2,
        )
        records[name] = r
        state["cost_basis"] -= capital_return * p["owner"]
        if name == "Thermal":
            state["thermal_parent_basis"] += (injection - capital_return) * p["owner"]
        parent_in += r["parent_receipt"]
        parent_declare += r["declared"] * p["owner"]
        parent_inject += injection * p["owner"]
        common_income += profit * p["owner"]
        nci_profit += profit * (1 - p["owner"])
    # Batang: amortizing PPP concession, no terminal perpetuity/principal add-on. Economic
    # share 93.33%*75%.
    s = state["ppp"]
    ppp_owner = BATANG["project_owner"] * BATANG["intermediate_owner"]
    rec0 = s["receivable"]
    debt0 = s["debt"]
    elapsed_ppp = year - BATANG["first_full_cash_year"] - c.get("ppp_delay", 0)
    term = BATANG["operate_years"]
    addition = BATANG["future_completion"] if t == 1 else 0.0
    receivable_target = BATANG["initial_receivable"] + BATANG["future_completion"]
    principal = min(rec0, receivable_target / term) if 0 <= elapsed_ppp < term else 0.0
    accrued = rec0 * BATANG["financial_rate"] if elapsed_ppp < term else 0.0
    income_tax = 0.0 if elapsed_ppp < 15 else (0.11 if elapsed_ppp < 17 else 0.22)
    interest = debt0 * (0.045 + c["spread"])
    debtpay = (
        min(
            debt0,
            (BATANG["initial_debt"] + 0.7 * BATANG["future_completion"])
            / BATANG["debt_service_years"],
        )
        if elapsed_ppp >= 0
        else 0.0
    )
    draw = addition * 0.7
    equity = addition * 0.3
    realized_accrual = (
        accrued * c.get("ppp_collection", 1.0) if elapsed_ppp >= 0 else 0.0
    )
    # Finance revenue before service is not assumed collected. The omitted income is
    # excluded from distributable profit.
    profit = realized_accrual - interest
    tax = max(0.0, profit) * income_tax
    profit -= tax
    ocf = profit + principal
    extra = max(
        0.0,
        s["floor"]
        + s["payable"]
        - (s["cash"] + ocf - addition + draw + equity - debtpay),
    )
    equity += extra
    state["ppp_parent_basis"] += equity * ppp_owner
    if elapsed_ppp == term + 1:
        # Finite project liquidates after contractual operating term and handover; no
        # expense truncation.
        r = liquidation(
            s, 0.0, s["receivable"], c.get("ppp_exit_cost", BATANG["exit_cost"])
        )
        profit = r["profit"]
        equity = r["equity_in"]
        state["ppp_parent_basis"] += equity * ppp_owner
        capital_return = r["capital_return"]
        legal_gain = capital_return * ppp_owner - state["ppp_parent_basis"]
        parent_declare += legal_gain
        state["ppp_parent_basis"] = 0.0
        r["parent_legal_disposal_gain"] = legal_gain
    else:
        r = payment(
            s,
            profit,
            ocf,
            addition,
            equity,
            draw,
            debtpay,
            max(0.0, profit + principal - debtpay),
            c["collect"],
        )
        capital_return = 0.0
    s["receivable"] += addition - principal
    r.update(
        receivable_open=rec0,
        receivable_close=s["receivable"],
        principal_collected=principal,
        finance_income=accrued,
        interest=interest,
        tax=tax,
        economic_owner=ppp_owner,
        minority_cash=(r["current_cash_paid"] + r["old_cash_paid"] + capital_return)
        * (1 - ppp_owner),
    )
    parent_in += (
        r["current_cash_paid"] + r["old_cash_paid"] + capital_return
    ) * ppp_owner
    parent_declare += r["declared"] * ppp_owner
    parent_inject += equity * ppp_owner
    common_income += profit * ppp_owner
    nci_profit += profit * (1 - ppp_owner)
    records["BatangPPP"] = r
    # Associates excluding ICOHL: cash retention earns 4%, and surplus is gradually paid out.
    assoc_profit = (
        0.65 * (0.8 if c.get("structural") else 1.0)
        + max(0.0, state["investments"] - 10.047435093) * 0.04
    )
    assoc_cash = assoc_profit * (0.75 if t <= 10 else 0.95 if t <= 20 else 1.0)
    state["investments"] += assoc_profit - assoc_cash
    # ICOHL loan: 364.613m GBP cap at budget 9 CNY/GBP, separate from old ICOL balance.
    # New drawing 2027/28 is 90% cap, remainder available but not assumed drawn. Historical
    # old ICOL loan is separate.
    uk_equity = (
        INCH["parent_equity_calls_per_year"] * c.get("fx", 1.0) if t <= 2 else 0.0
    )
    uk_loan = (
        (
            INCH["facility_gbp_bn"]
            * INCH["gbp_cny_budget"]
            * INCH["utilization"]
            / 2
            * c.get("fx", 1.0)
        )
        if t <= 2
        else 0.0
    )
    newloan0 = state.get("uk_new_loan_balance", 0.0)
    contract_interest = newloan0 * INCH["rate"]
    # Cash interest begins after operation/debt service: 60% of contractual cash, 40% accrues.
    loan_interest = (
        contract_interest
        * (0.4 if c.get("structural") else INCH["base_interest_cash_share"])
        if t >= 4 and year <= INCH["loan_end_year"]
        else 0.0
    )
    state["loan_accrual"] += (
        (contract_interest - loan_interest) * 0.8
        if year <= INCH["loan_end_year"]
        else 0.0
    )
    loan_repay = 0.0
    loan_loss = 0.0
    if year == INCH["loan_end_year"]:
        recovery = 0.5 if c.get("structural") else INCH["base_principal_recovery"]
        loan_repay = newloan0 * recovery
        loan_loss = newloan0 - loan_repay + state["loan_accrual"]
        state["loan_accrual"] = 0.0
        state["uk_new_loan_balance"] = 0.0
    else:
        state["uk_new_loan_balance"] = newloan0 + uk_loan
    old_loan_receipt = state["loans"] * 0.7 if t == 10 else 0.0
    old_loan_loss = state["loans"] * 0.3 if t == 10 else 0.0
    if t == 10:
        state["loans"] = 0.0
    # Existing Lestari loan separately amortizes over 5 years, no repeated recognition of principal.
    other_loan_receipt = (
        min(state["old_other_loan"], 0.187660108 / 5) if t <= 5 else 0.0
    )
    state["old_other_loan"] -= other_loan_receipt
    # UK equity budget: after lender service at project level, modest 0.12bn attributable
    # distributable earnings.
    # No contract interest or principal counted in this equity earning stream.
    uk_profit = (
        max(0.0, min(1.0, (t - 2) / 3))
        * INCH["steady_parent_equity_profit"]
        * c.get("fx", 1.0)
        * (0.5 if c.get("structural") else 1.0)
        if year <= 2057
        else 0.0
    )
    uk_dividend = uk_profit * 0.6
    state["uk_equity_basis"] += uk_equity + uk_profit - uk_dividend
    state["uk_equity_legal_cost"] += uk_equity
    state["uk_parent_cost"] += uk_equity + uk_loan
    # Controlled exit at lease/equipment renewal horizon; independent sale/recovery with
    # old liabilities netted.
    uk_exit_cash = 0.0
    uk_exit_gain = 0.0
    uk_realized_exit_gain = 0.0
    if year == 2058:
        # 设备及租约残余收益扣除银行、租约结算、拆除和人员费用。
        uk_exit_cash = (
            (1.5 - 0.2 - 0.35 - 0.15)
            * c.get("uk_exit_factor", 1.0)
            * c.get("fx", 1.0)
            * (0.5 if c.get("structural") else 1.0)
        )
        uk_exit_gain = uk_exit_cash - state["uk_equity_basis"]
        state["uk_equity_basis"] = 0.0
        uk_realized_exit_gain = uk_exit_cash - state["uk_equity_legal_cost"]
        state["uk_equity_legal_cost"] = 0.0
    # Loan cash taxed at 20%; accrued contract income recognized then losses reverse it,
    # cash never double counted.
    net_cash_interest = loan_interest * 0.8
    new_loan_accrued_net = (
        contract_interest * 0.8 if year <= INCH["loan_end_year"] else 0.0
    )
    uk_hold_profit = (
        uk_profit + new_loan_accrued_net - loan_loss - old_loan_loss + uk_exit_gain
    )
    uk_hold_cash = (
        uk_dividend
        + net_cash_interest
        + loan_repay
        + old_loan_receipt
        + other_loan_receipt
        + uk_exit_cash
    )
    us = state["ukhold"]
    uk_realized_profit = (
        uk_dividend
        + net_cash_interest
        - (newloan0 - loan_repay if year == INCH["loan_end_year"] else 0.0)
        - old_loan_loss
        + uk_realized_exit_gain
    )
    ur = payment(
        us,
        uk_realized_profit,
        uk_hold_cash,
        uk_equity + uk_loan,
        uk_equity + uk_loan,
        0.0,
        0.0,
        uk_hold_cash,
        0.9,
    )
    # Repaid loan principal is an asset realization, not profit.
    # No invented UK capital reduction; residual cash is constrained by realized RE.
    uk_capital_return = 0.0
    if year == c.get("uk_winddown", 2059):
        # Conditional wind-down of this finite asset ring, not shutdown of the entire UK platform.
        ur = liquidation(us, 0.0, 0.0, 0.05)
        uk_capital_return = ur["capital_return"]
        uk_hold_profit -= 0.05
        parent_declare += uk_capital_return - state["uk_parent_cost"] - ur["equity_in"]
        state["uk_parent_cost"] = 0.0
        parent_inject += ur["equity_in"]
    ur.update(
        capital_return=uk_capital_return,
        cash_close=us["cash"],
        loan_assets=state["uk_new_loan_balance"]
        + state["loans"]
        + state["old_other_loan"],
        interest_receivable=state["loan_accrual"],
        equity_basis=state["uk_equity_basis"],
        equity_legal_cost=state["uk_equity_legal_cost"],
        parent_holding_cost=state["uk_parent_cost"],
    )
    records["UKHolding"] = ur
    parent_in += (
        assoc_cash + ur["current_cash_paid"] + ur["old_cash_paid"] + uk_capital_return
    )
    parent_declare += assoc_cash + ur["declared"]
    common_income += assoc_profit + uk_hold_profit
    # Parent interest and perpetual coupons deducted exactly once. Perpetual principal
    # refinancing, not common-equity asset.
    p = state["parent"]
    interest = p["debt"] * (0.028 + c["spread"])
    coupon = state["perpetual_balance"] * (0.026 + c["spread"])
    perpetual_redemption = (
        state["perpetual_balance"] if year == c.get("perpetual_redeem") else 0.0
    )
    if perpetual_redemption:
        state["perpetual_balance"] = 0.0
    overhead = 0.24
    pp = parent_declare - overhead - interest - coupon
    common_income -= overhead + interest + coupon
    mandatory = parent_inject + uk_equity + uk_loan + perpetual_redemption
    state["earmarked"] = max(
        0.0, state["earmarked"] - records["Yalong"]["equity_in"] * 0.52
    )
    # Dedicated issue proceeds remain in the cash floor until actually applied to Yalong capital.
    p["floor"] = 1.0 + state["earmarked"]
    amort = min(p["debt"], 0.20 if t <= 10 else 0.40)
    netcash = parent_in - overhead - interest - coupon
    need = max(0.0, p["floor"] - (p["cash"] + netcash - mandatory - amort))
    draw, issue, added_shares = financing(
        need, "debt", capacity=max(0.0, 30.0 - p["debt"] + amort)
    )
    assert issue == 0 and added_shares == 0
    # Financing is an explicit facility budget, not guaranteed state backing.
    if p["debt"] + draw - amort > 30.0:
        raise ValueError(("parent facility exceeded", year, p["debt"] + draw - amort))
    desired = max(0.0, state["previous_common_profit"]) * (
        0.55 if mandatory > 0 else 0.95
    )
    desired += 0.5 * max(0.0, p["cash"] - p["floor"])
    if draw > 1e-9:
        desired = 0.0  # don't borrow to pay common dividends
    pr = payment(p, pp, netcash, mandatory, 0.0, draw, amort, desired, 1.0)
    # cash parent investment purchases are capitalized, not parent P&L; dividends
    # classified by declaration.
    prior_ar = state["ar"]
    new_ar = (
        prior_ar
        + sum(records[n]["declared"] * records[n]["economic_owner"] for n in POOLS)
        - sum(
            (records[n]["current_cash_paid"] + records[n]["old_cash_paid"])
            * records[n]["economic_owner"]
            for n in POOLS
        )
    )
    state["ar"] = new_ar
    pr.update(
        upstream_cash=parent_in,
        subsidiary_declarations=parent_declare,
        equity_to_subs=parent_inject,
        uk_equity=uk_equity,
        uk_new_loan=uk_loan,
        loan_principal_collected=loan_repay,
        uk_contract_interest=contract_interest,
        uk_cash_interest=loan_interest,
        uk_loan_loss=loan_loss,
        uk_old_loan_recovery=old_loan_receipt,
        uk_equity_profit=uk_profit,
        uk_equity_dividend=uk_dividend,
        uk_exit_cash=uk_exit_cash,
        uk_exit_gain=uk_exit_gain,
        earmarked_remaining=state["earmarked"],
        interest=interest,
        perpetual_coupon=coupon,
        perpetual_principal=state["perpetual_balance"],
        perpetual_redemption=perpetual_redemption,
        perpetual_gross_refinance=(
            state["perpetual_balance"] if t in [1, 3] or t > 3 and t % 5 == 3 else 0.0
        ),
        overhead=overhead,
        ordinary_profit=common_income,
        minority_profit=nci_profit,
        dividend_per_share=pr["current_cash_paid"] / state["shares"],
        shares=state["shares"],
        dividend_ar_open=prior_ar,
        dividend_ar_close=new_ar,
    )
    state["previous_common_profit"] = common_income
    # Ring-fenced pool accounting closes: retained reserves are backed by actual modeled net assets.
    for pool_state in state["subs"].values():
        near(
            pool_state["capital"]
            + pool_state["reserve"]
            + pool_state["re"]
            + pool_state.get("capital_surplus", 0.0),
            pool_state["cash"]
            + pool_state["asset"]
            + pool_state["other_net_assets"]
            - pool_state["debt"]
            - pool_state["payable"],
        )
    # Shares unchanged in all live cases: authorized no new issue assumption; deficit
    # financed by bounded facility.
    for z in records.values():
        near(
            z["cash_close"],
            z["cash_open"]
            + z["ocf"]
            - z["capex"]
            + z["equity_in"]
            + z["new_debt"]
            - z["principal_paid"]
            - z["current_cash_paid"]
            - z["old_cash_paid"]
            - z.get("capital_return", 0.0),
        )
    return dict(year=year, subsidiaries=records, projects=projs, parent=pr)


def simulate(c, method="operating", state=None, start=FIRST_YEAR, end=LAST_YEAR):
    s = initial(c) if state is None else copy.deepcopy(state)
    out = []
    state5 = None
    for yr in range(start, end + 1):
        row = annual(s, yr, c, method)
        out.append(row)
        if yr == YEAR_FIVE:
            state5 = copy.deepcopy(s)
    return out, s, state5


def value(rows, rate, origin=FIRST_YEAR - 1):
    return sum(
        r["parent"]["dividend_per_share"] / (1 + rate) ** (r["year"] - origin)
        for r in rows
    )


def fixtures():
    out = {}
    # negative prior RE is made good before statutory appropriation.
    near(law(-4.0, 0.0, 10.0, 3.0)[0], -1.0)
    near(law(-4.0, 0.0, 10.0, 3.0)[1], 0.0)
    near(law(-4.0, 0.0, 10.0, 6.0)[0], 1.8)
    near(law(-4.0, 0.0, 10.0, 6.0)[1], 0.2)
    near(law(0.0, 4.9, 10.0, 4.0)[1], 5.0)
    s = dict(
        cash=10.0, debt=2.0, capital=10.0, reserve=0.0, re=-4.0, floor=1.0, payable=3.0
    )
    a = payment(s, 6.0, 6.0, 2.0, 0.0, 0.0, 1.0, 9.0, 0.5)
    near(a["declared"], 1.8)
    near(a["current_cash_paid"], 0.9)
    near(a["old_cash_paid"], 3.0)
    near(s["cash"], 9.1)
    out["loss_first_old_payable"] = a
    # Equity financing changes capital/reserve threshold and contributes cash, not earnings.
    s = dict(
        cash=1.0, debt=0.0, capital=2.0, reserve=1.0, re=0.0, floor=1.0, payable=0.0
    )
    a = payment(s, 2.0, 2.0, 4.0, 4.0, 0.0, 0.0, 2.0, 1.0)
    near(a["reserve_transfer"], 0.2)
    near(a["declared"], 1.8)
    near(s["capital"], 6.0)
    out["capital_contribution"] = a
    # Explicit share issuance fixture through a separate primitive: no buyback or dividend
    # on same financing deficit.
    cash, shares = 1.0, 2.0
    draw, raised, added = financing(3.0, "equity", 1.5)
    ss = dict(
        cash=cash, debt=0.0, capital=2.0, reserve=1.0, re=0.0, floor=1.0, payable=0.0
    )
    rr = payment(ss, 0.0, 0.0, 0.0, raised, draw, 0.0, 0.0, 1.0)
    shares += added
    near(ss["cash"], 4.0)
    near(shares, 4.0)
    near(raised / shares, 0.75)
    near(draw, 0.0)
    out["dilution_fixture"] = dict(payment=rr, shares=shares)
    ss = dict(
        cash=2.0,
        debt=5.0,
        capital=5.0,
        reserve=0.0,
        re=1.0,
        floor=0.0,
        payable=1.0,
        asset=10.0,
    )
    ll = liquidation(ss, 7.0, 10.0, 1.0)
    near(ll["capital_return"], 2.0)
    near(ll["profit"], -4.0)
    near(ll["equity_in"], 0.0)
    out["liquidation_fixture"] = ll
    ss = dict(
        cash=0.1,
        debt=2.0,
        capital=1.0,
        reserve=0.2,
        re=-3.6,
        floor=0.0,
        payable=0.5,
        asset=0.0,
        other_net_assets=0.0,
    )
    ll = liquidation(ss, 0.0, 0.0, 1.0)
    near(ll["equity_in"], 3.4)
    near(ll["profit"], -1.0)
    near(ll["capital_return"], 0.0)
    out["cash_deficient_exit"] = ll
    returned = out["liquidation_fixture"]["capital_return"]
    near(returned, 2.0)
    near(returned * 0.699975 + returned * (1 - 0.699975), returned)
    out["minority_principal_return"] = dict(
        total=returned, ordinary=returned * 0.699975, minority=returned * (1 - 0.699975)
    )
    # Inner economic ownership 90% x52%, minority 10% +90%x48% =53.2%.
    near(0.9 * 0.52, 0.468)
    near(0.1 + 0.9 * 0.48, 0.532)
    out["ownership_fixture"] = dict(common=0.468, minority=0.532)
    near(law(0.0, 0.0, 10.0, 2.0, 0.0, 0.0)[0], 2.0)
    near(law(0.0, 1.9, 10.0, 2.0, 0.1, 0.2)[1], 2.0)
    out["jurisdiction_fixture"] = dict(UK_no_CN_reserve=True, Indonesia_cap=0.2)
    return out


def current_value(rows, terminal, rate):
    """Discount common distributions and the ex-distribution terminal once."""
    return value(rows, rate) + terminal / (1 + rate) ** len(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=INPUT_PATH.with_name("2026-Q3-output.json")
    )
    args = parser.parse_args()
    fixtures()
    q3 = DATA["q3_facts"]
    h1 = DATA["h1_facts"]
    nci = h1["yalong_nci_pct"]
    actuals = {
        "q3_ordinary_book": q3["parent_equity"] - q3["perpetual"],
        "q3_cfo_minus_paid_capex": q3["cfo"] - q3["capex"],
        "h1_yalong_ordinary_attribution": h1["yalong_nci_profit"] * (1 - nci) / nci,
        "h1_yalong_profit_attribution_denominator": h1["yalong_nci_profit"] / nci,
        "h1_yalong_equity_attribution_denominator": h1["yalong_nci_equity"] / nci,
        "h1_yalong_parent_dividend_declared": h1["yalong_nci_declared_dividend"]
        * (1 - nci)
        / nci,
        "h1_yalong_parent_dividend_receipt_estimate": h1["yalong_nci_declared_dividend"]
        * (1 - nci)
        / nci
        - h1["yalong_dividend_ar"],
    }
    near(POOLS["Yalong"]["owner"] + nci, 1)
    for project in PROJECTS:
        near(project["prior"] + sum(project["spend"]), project["total"])
    near(
        POOLS["Yalong"]["oldpay"] * POOLS["Yalong"]["owner"],
        h1["yalong_dividend_ar"]
        * (1 - DATA["opening_budgets"]["estimated_yalong_settled_fraction_after_h1"]),
    )
    near(
        actuals["h1_yalong_parent_dividend_receipt_estimate"]
        + h1["yalong_dividend_ar"],
        actuals["h1_yalong_parent_dividend_declared"],
    )
    near(
        current_value(
            [{"year": FIRST_YEAR, "parent": {"dividend_per_share": 1.0}}], 10.0, 0.1
        ),
        10.0,
    )
    base, _, base_five = simulate(CASES["base"])
    common_cash = base[:5]
    endpoints = {}
    for name in ["core_low", "core_high"]:
        scenario = CASES[name]
        tail, _, _ = simulate(scenario, state=base_five, start=YEAR_FIVE + 1)
        near(tail[0]["parent"]["cash_open"], base_five["parent"]["cash"])
        for pool in POOLS:
            near(
                tail[0]["subsidiaries"][pool]["cash_open"],
                base_five["subs"][pool]["cash"],
            )
        terminal = value(tail, scenario["rate"], YEAR_FIVE)
        current = current_value(common_cash, terminal, scenario["rate"])
        endpoints[name] = {
            "rate": scenario["rate"],
            "terminal_5": terminal,
            "current_value": current,
            "terminal_pv_share": (current - value(common_cash, scenario["rate"]))
            / current,
        }
    lo, hi = [
        round(endpoints[name]["current_value"], 2) for name in ["core_low", "core_high"]
    ]
    base_rate = CASES["base"]["rate"]
    standalone = round(value(base, base_rate), 2)
    stress = {}
    for name, case in CASES.items():
        if name in ("base", "core_low", "core_high"):
            continue
        rows, _, _ = simulate(case)
        stress[name] = value(rows, case["rate"])
    scenarios = {
        "currency": "CNY",
        "structural_bear": round(stress["structural"], 2),
        "cyclical_bear": round(stress["cyclical"], 2),
        "base_low": lo,
        "base_high": hi,
        "bull": round(stress["optimistic"], 2),
        "horizon_note": DATA["horizon_note"],
    }
    assert (
        0
        <= scenarios["structural_bear"]
        <= scenarios["cyclical_bear"]
        <= lo
        <= hi
        <= scenarios["bull"]
    ), scenarios
    assert lo <= standalone <= hi, (lo, standalone, hi)
    proof, _, _ = simulate(CASES["base"], method="capital")
    crosscheck = value(proof, base_rate)
    turnover = DATA["trading_sample"]["daily_turnover"]
    assert len(turnover) == len({row["date"] for row in turnover}) == 20
    average_turnover_cny = sum(row["value"] for row in turnover) * 10000 / len(turnover)
    result = {
        "symbol": DATA["symbol"],
        "report_period": DATA["report_period"],
        "information_cutoff": DATA["information_cutoff"],
        "value_range": {"low": lo, "high": hi, "currency": "CNY"},
        "valuation_note": (
            f"普通股实收现金折现为主，核心每股{lo:.2f}—{hi:.2f}元，"
            f"完整基准为{standalone:.2f}元。按独立的资产资本收益率推导经营利润"
            f"并沿同一分配约束交叉检验得{crosscheck:.2f}元。"
            "工程余款、少数股东和境外现金回收均在年度现金内处理。"
        ),
        "scenarios": scenarios,
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": DATA["information_cutoff"],
            "base_case_distributions_per_share": [
                r["parent"]["dividend_per_share"] for r in common_cash
            ],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {
                    "low": endpoints["core_low"]["terminal_5"],
                    "high": endpoints["core_high"]["terminal_5"],
                }
            },
        },
        "return_model_note": DATA["return_model_note"],
        "model_audit": {
            "model_units": DATA["units"],
            "diluted_shares_billion": SHARES,
            "key_actuals": actuals,
            "core_endpoints": endpoints,
            "base_value_per_share": standalone,
            "capital_return_crosscheck_per_share": crosscheck,
            "base_terminal_pv_share": 1
            - value(common_cash, base_rate) / value(base, base_rate),
            "base_annual": [
                {
                    "year": row["year"],
                    "ordinary_profit": row["parent"]["ordinary_profit"],
                    "parent_receipts": row["parent"]["upstream_cash"],
                    "parent_net_legal_income": row["parent"]["profit"],
                    "parent_common_distribution": row["parent"]["current_cash_paid"],
                    "parent_shareholder_calls": row["parent"]["capex"],
                    "parent_yalong_receipts": row["subsidiaries"]["Yalong"][
                        "parent_receipt"
                    ],
                    "yalong_external_minority_dividends": row["subsidiaries"]["Yalong"][
                        "minority_cash"
                    ],
                    "parent_cash_close": row["parent"]["cash_close"],
                    "parent_debt_close": row["parent"]["debt_close"],
                    "capital_expenditure": sum(
                        sub["capex"]
                        for name, sub in row["subsidiaries"].items()
                        if name != "UKHolding"
                    ),
                    "project_named_growth_capex": sum(
                        sub.get("growth_capex", 0)
                        for sub in row["subsidiaries"].values()
                    ),
                }
                for row in common_cash
            ],
            "construction_remaining_by_project": {
                p["name"]: sum(p["spend"]) for p in PROJECTS
            },
            "construction_remaining_after_year_5": {
                p["name"]: p["total"] - base_five["project_costs_paid"][p["name"]]
                for p in PROJECTS
                if p["total"] - base_five["project_costs_paid"][p["name"]] > 1e-6
            },
            "sensitivity_per_share": stress,
            "turnover_20d": {
                "start": turnover[-1]["date"],
                "end": turnover[0]["date"],
                "average_cny": average_turnover_cny,
            },
        },
    }
    assert all(
        x >= 0 for x in result["return_model"]["base_case_distributions_per_share"]
    )
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
