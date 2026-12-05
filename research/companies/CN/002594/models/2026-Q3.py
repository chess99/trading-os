"""比亚迪普通股年度经营与法人分配预算。运行本文件将同目录输入重算为简明结果。"""

import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / "2026-Q3-input.json").read_text(encoding="utf-8"))
FORECAST = DATA["forecast"]
SHARES = (
    DATA["facts"]["a_shares"] + DATA["facts"]["h_shares"] - DATA["facts"]["treasury_shares"]
) / 1e9


def reserve_and_distribution(retained, reserve, profit, capital, requested, cash, minimum):
    """Production legal waterfall: cover losses before reserve; never distribute principal as income."""
    cover = min(max(-retained, 0.0), max(profit, 0.0))
    transfer = min(max(capital * 0.5 - reserve, 0.0), max(profit - cover, 0.0) * 0.1)
    balance = retained + profit - transfer
    paid = min(max(balance, 0.0), max(cash - minimum, 0.0), max(requested, 0.0))
    return balance - paid, reserve + transfer, paid, transfer, cover


def opening():
    return dict(DATA["opening"])


def modeled_net_assets(s):
    return (
        s["cash"]
        + s["fixed"]
        + sum(s["working_capital"][:4])
        - sum(s["working_capital"][4:])
        + sum(
            s[k]
            for k in [
                "liquid",
                "term",
                "equity_portfolio",
                "associate",
                "loan_face",
                "restricted",
                "dta",
                "depreciation_dta",
            ]
        )
        - sum(
            s[k]
            for k in [
                "loan_allowance",
                "dtl",
                "debt",
                "perpetual_book",
                "perpetual_interest_payable",
            ]
        )
    )


def step(s, y, volumes, scenario, discount, margin):
    r = dict(year=y, opening_cash=s["cash"], opening_parent_cash=s["parent_cash"])
    v = list(volumes)
    if y > 1:
        growth = (
            FORECAST["growth_to_y5"]
            if y <= 5
            else (0.01, 0.07, 0.03, 0.025)
            if y <= 10
            else (0.005, 0.025, 0.02, 0.015)
            if y <= 20
            else (0.0,) * 4
        )
        if scenario == "structural":
            growth = (-0.025, 0.02, 0.0, 0.0) if y <= 10 else (0.0,) * 4
        if scenario == "upside" and y <= 5:
            growth = (0.025, 0.17, 0.055, 0.045)
        if scenario == "persistent" and y <= 10:
            growth = (0.0, 0.065, 0.02, 0.02)
        v = [a * (1 + b) for a, b in zip(v, growth)]
    domestic, export, other, electronics = (
        v[0] * FORECAST["auto_realization"][0],
        v[1] * FORECAST["auto_realization"][1],
        v[2],
        v[3],
    )
    revenue = domestic + export + other + electronics
    if scenario == "capital":
        revenue = (
            800
            * 1.06 ** min(y, 5)
            * 1.04 ** max(0, min(y - 5, 5))
            * 1.015 ** max(0, min(y - 10, 10))
        )
    dm, em, om, lm = FORECAST["base_margin"]
    dm += margin
    em += margin
    lm += min(y - 1, 4) * 0.0025
    if scenario == "cycle" and y <= 3:
        dm -= 0.018
        em -= 0.015
        revenue *= 0.9
    if scenario == "persistent":
        dm -= 0.008
        em -= 0.012
        lm -= 0.002
    if scenario == "structural":
        dm, em, lm = 0.005, 0.025, 0.005
    if scenario == "upside":
        dm += 0.01
        em += 0.015
    if y > 10:
        fade = min((y - 10) / 10, 1)
        dm, em = dm * (1 - fade) + 0.035 * fade, em * (1 - fade) + 0.055 * fade
        if scenario == "persistent":
            dm -= 0.005 * fade
            em -= 0.009 * fade
        if scenario == "structural":
            dm, em = 0.005, 0.02
    EBIT = (
        (domestic * dm + export * em + other * om + electronics * lm)
        * revenue
        / (domestic + export + other + electronics)
    )
    if scenario == "capital":
        EBIT = (
            s["fixed"] + max(0, sum(s["working_capital"][:4]) - sum(s["working_capital"][4:]))
        ) * (0.105 + min(y - 1, 4) * 0.003)
    dep = s["fixed"] * FORECAST["depreciation_rate"]
    taxdep = s["tax_basis"] * 0.16
    capital_ratio = FORECAST["base_production_capital_ratio"]
    if scenario in ("persistent", "structural"):
        capital_ratio = 0.55
    if scenario == "upside" and y <= 5:
        capital_ratio = 0.535
    target = revenue * capital_ratio
    investment = dep + max(-dep * 0.1, (target - s["fixed"]) * FORECAST["production_adjustment"])
    end = {key: s[key] for key in DATA["opening"]}
    end["fixed"] += investment - dep
    end["tax_basis"] += investment - taxdep
    ratios = list(FORECAST["working_capital_ratios"])
    if scenario == "persistent":
        ratios[0] = 0.22
        ratios[5] = 0.08
        ratios[6] = 0.095
    if scenario == "structural":
        ratios = [0.28, 0.11, 0.015, 0.05, 0.15, 0.04, 0.07, 0.08, 0.06, 0.035]
    if scenario == "cycle" and y <= 3:
        ratios[0:2] = [0.27, 0.10]
    end["working_capital"] = [
        a + FORECAST["working_adjustment"] * (revenue * b - a)
        for a, b in zip(s["working_capital"], ratios)
    ]
    nwc = sum(end["working_capital"][:4]) - sum(end["working_capital"][4:])
    dnwc = nwc - sum(s["working_capital"][:4]) + sum(s["working_capital"][4:])
    borrow_rate = FORECAST["rollover_rate"]
    if scenario == "structural":
        borrow_rate = 0.055
    if scenario == "persistent" or scenario == "cycle" and y <= 3:
        borrow_rate = 0.045
    interest = s["debt"] * borrow_rate
    coupon = s["perpetual"] * FORECAST["perpetual_coupon"]
    parent_fi = (
        s["parent_cash"] * 0.015
        + s["parent_liquid"] * 0.02
        + s["parent_term"] * 0.02
        + s["parent_equity_portfolio"] * 0.025
        + s["parent_associate"] * 0.035
    )
    prior_interest_settled = min(s["perpetual_interest_payable"], coupon)
    end["perpetual_interest_payable"] -= prior_interest_settled
    equity_coupon = coupon - prior_interest_settled
    perpetual_expense = equity_coupon if scenario == "perpetual_debt_classification" else 0.0
    equity_coupon -= perpetual_expense
    fi = sum(
        s[k] * yield_
        for k, yield_ in [
            ("liquid", 0.02),
            ("term", 0.02),
            ("equity_portfolio", 0.025),
            ("associate", 0.035),
            ("loan_face", 0.055),
            ("restricted", 0.02),
            ("cash", 0.015),
        ]
    )
    principal = s["loan_face"] * 0.2
    default = min(s["loan_face"] - principal, s["loan_face"] * 0.015)
    recovery = default * 0.4
    loss = default - recovery
    used_allowance = min(s["loan_allowance"], loss)
    end["loan_face"] -= principal + default
    end["loan_allowance"] -= used_allowance
    allowance_recovery = (
        end["loan_allowance"] * principal / s["loan_face"] if s["loan_face"] else 0.0
    )
    end["loan_allowance"] -= allowance_recovery
    end["writtenoff_face"] += loss
    realized_loss = loss - used_allowance - allowance_recovery
    proceeds = principal + recovery
    liquid_sale = s["liquid"] / (4 - y) if y <= 3 else 0.0
    term_sale = s["term"] if y == 3 else 0.0
    equity_sale = s["equity_portfolio"] if y == 10 else 0.0
    taxable_gain = max(s["equity_portfolio"] - 12, 0.0) if y == 10 else 0.0
    associate_sale = s["associate"] if y == 15 else 0.0
    parent_principal = 0.0
    for pk, gk, sale in [
        ("parent_liquid", "liquid", liquid_sale),
        ("parent_term", "term", term_sale),
        ("parent_equity_portfolio", "equity_portfolio", equity_sale),
        ("parent_associate", "associate", associate_sale),
    ]:
        allocated = s[pk] / s[gk] * sale if s[gk] else 0.0
        end[pk] -= allocated
        parent_principal += allocated
    for key, sale in [
        ("liquid", liquid_sale),
        ("term", term_sale),
        ("equity_portfolio", equity_sale),
        ("associate", associate_sale),
    ]:
        end[key] -= sale
    associate_addition = s["commitment"] if y == 1 else 0.0
    end["associate"] += associate_addition
    end["commitment"] -= associate_addition
    taxable = EBIT + dep - taxdep + fi - interest - 1.5 + 4 + taxable_gain - realized_loss
    coupon_tax_deduction = coupon if scenario == "perpetual_tax_deductible" else 0.0
    taxable -= coupon_tax_deduction
    parent_taxable = (
        parent_fi
        - 1.5
        - interest * 0.47
        + taxable_gain * (7.721381 / 16.255084)
        - coupon_tax_deduction
    )
    parent_tax = max(parent_taxable, 0.0) * 0.20
    sub_taxable = taxable - parent_taxable
    credit = min(s["dta"], max(sub_taxable, 0) * 0.20 * 0.25)
    end["dta"] -= credit
    cash_tax = parent_tax + max(sub_taxable, 0) * 0.20 - credit
    end["ppa"] = max(0, s["ppa"] - 2.328289 / 5)
    end["dtl"] = max(0, s["dtl"] - min(s["ppa"], 2.328289 / 5) * (0.383811 / 2.328289))
    if y == 10:
        end["dtl"] = 0.0
    end["depreciation_dta"] = max(end["tax_basis"] - (end["fixed"] - end["ppa"]), 0.0) * 0.20
    deferred = end["dtl"] - s["dtl"] - (end["depreciation_dta"] - s["depreciation_dta"])
    tax_expense = cash_tax + credit + deferred
    ni = EBIT + fi - interest - 1.5 + 4 - realized_loss - tax_expense - perpetual_expense
    fcf = (
        EBIT
        + fi
        - interest
        - 1.5
        + 4
        - cash_tax
        + dep
        - investment
        - dnwc
        + proceeds
        + liquid_sale
        + term_sale
        + equity_sale
        + associate_sale
        - associate_addition
        - coupon
    )
    end["cash"] += fcf
    nci = (electronics * lm * 0.8) * 0.3424 + ((domestic * dm + other * om) * 0.8) * 0.0012
    ncid = min(
        max(end["cash"] - revenue * FORECAST["minimum_cash_ratio"], 0.0),
        max(nci, 0.0) * (0.5 if y <= 5 else 1.0),
    )
    end["cash"] -= ncid
    end["nci_equity"] += nci - ncid
    minimum = revenue * FORECAST["minimum_cash_ratio"]
    scheduled_maturity = (
        min(end["debt"], 95.0)
        if scenario == "no_refinance" and y == 1
        else end["debt"] * (32.163067 / 115.637201)
    )
    rollover = 0.0 if scenario == "no_refinance" else scheduled_maturity
    maturity = scheduled_maturity - rollover
    end["cash"] -= maturity
    end["debt"] -= maturity
    draw = max(minimum - end["cash"], 0.0)
    r.update(
        revenue=revenue,
        ebit=EBIT,
        domestic_volume_million=v[0],
        export_volume_million=v[1],
        domestic_revenue=domestic,
        export_revenue=export,
        other_auto_revenue=other,
        electronics_revenue=electronics,
        rd_cash=revenue * 0.065,
        rd_capital=revenue * 0.008,
        depreciation=dep,
        tax_depreciation=taxdep,
        capex=investment,
        maintenance_capex=dep,
        growth_capex=investment - dep,
        nwc=nwc,
        delta_nwc=dnwc,
        interest=interest,
        perpetual_coupon=coupon,
        financial_income=fi,
        cash_tax=cash_tax,
        tax_expense=tax_expense,
        net_income=ni,
        fcf_before_common=fcf,
        nci_profit=nci,
        nci_dividend=ncid,
        financial_principal_received=proceeds,
        loan_face_default=default,
        loan_face_recovery=recovery,
        loan_loss=loss,
        loan_allowance_used=used_allowance,
        loan_allowance_released=allowance_recovery,
        legal_loan_face=end["loan_face"] + end["writtenoff_face"],
        liquid_sale=liquid_sale,
        term_sale=term_sale,
        equity_sale=equity_sale,
        equity_tax_gain=taxable_gain,
        associate_sale=associate_sale,
        associate_addition=associate_addition,
        dta_credit_used=credit,
        forced_maturity_paid=maturity,
        finance_needed=draw,
        scheduled_debt_maturity=scheduled_maturity,
        gross_debt_rollover_budget=rollover,
        gross_debt_repayment_budget=scheduled_maturity,
        parent_maturity_cash=maturity * 0.47,
        parent_financial_income=parent_fi,
        parent_financial_principal=parent_principal,
        parent_cash_tax=parent_tax,
        parent_taxable=parent_taxable,
        subsidiary_taxable=sub_taxable,
        perpetual_tax_deduction=coupon_tax_deduction,
        perpetual_equity_distribution=equity_coupon,
        perpetual_current_interest_expense=perpetual_expense,
        perpetual_prior_interest_settled=prior_interest_settled,
    )
    if end["debt"] + draw > DATA["opening"]["debt"] + FORECAST["new_financing_capacity"] + 1e-8 or (
        scenario == "no_refinance" and draw > 0
    ):
        r.update(end)
        r.update(distribution=None, pv=None, infeasible=True)
        return r, v, {"year": y, "cash_before_funding": end["cash"], "required_funding": draw}
    end["debt"] += draw
    end["cash"] += draw
    repayment = min(end["debt"], max(end["cash"] - minimum, 0.0) * 0.25) if y > 5 else 0.0
    end["debt"] -= repayment
    end["cash"] -= repayment
    redemption = min(end["perpetual"], max(end["cash"] - minimum, 0.0) * 0.20) if y > 5 else 0.0
    book_redemption = s["perpetual_book"] * redemption / s["perpetual"] if s["perpetual"] else 0.0
    capital_gap = redemption - book_redemption
    end["perpetual_book"] -= book_redemption
    end["parent_capital_reserve"] -= capital_gap
    end["perpetual"] -= redemption
    end["cash"] -= redemption
    parent_cost = 1.5 + interest * 0.47 + coupon
    end["parent_cash"] += (
        parent_fi
        - parent_tax
        + parent_principal
        + draw * 0.47
        - parent_cost
        - (repayment + maturity) * 0.47
        - redemption
    )
    sub_spare = max(end["cash"] - end["parent_cash"] - (minimum - 1.5), 0.0)
    receipt = (
        0.0
        if scenario == "receipts_delay" and y <= 5
        else min(end["old_dividend_receivable"], sub_spare * 0.12)
    )
    end["old_dividend_receivable"] -= receipt
    internal_repay = (
        0.0
        if scenario == "receipts_delay" and y <= 5
        else min(end["intercompany_face"], max(sub_spare - receipt, 0.0) * 0.15)
    )
    end["intercompany_face"] -= internal_repay
    release = (
        s["intercompany_allowance"] * internal_repay / s["intercompany_face"]
        if s["intercompany_face"]
        else 0.0
    )
    end["intercompany_allowance"] -= release
    subprofit = ni - nci + 1.5 + interest * 0.47 - parent_fi + parent_tax + perpetual_expense
    # Actual subsidiary paid-in capitals/reserves differ; 24bn capacity aggregate is an explicitly constrained budget.
    subret, subreserve, _, subaddition, subcover = reserve_and_distribution(
        s["sub_retained"], s["sub_reserve"], subprofit, 24, 0, 0, 0
    )
    upstream = min(
        max(sub_spare - receipt - internal_repay, 0.0) * 0.65,
        max(subret, 0.0) * 0.30,
        max(subprofit, 0.0)
        * (
            FORECAST["subsidiary_upstream_y1_5"]
            if y <= 5
            else FORECAST["subsidiary_upstream_y6_10"]
            if y <= 10
            else FORECAST["subsidiary_upstream_long"]
        )
        + (max(subret, 0.0) * 0.05 if y > 10 else 0.0),
    )
    if scenario == "persistent":
        upstream *= 0.65
    if scenario == "upstream_fast":
        upstream = min(
            max(sub_spare - receipt - internal_repay, 0.0) * 0.80,
            max(subret, 0.0) * 0.40,
            max(subprofit, 0.0) * (0.30 if y <= 5 else 0.70 if y <= 10 else 1.0)
            + (max(subret, 0.0) * 0.05 if y > 10 else 0.0),
        )
    end["sub_retained"] = subret - upstream
    end["sub_reserve"] = subreserve
    withholding = upstream * 0.25 * 0.05
    end["cash"] -= withholding
    pprofit = (
        upstream
        - withholding
        - 1.5
        - interest * 0.47
        + parent_fi
        - parent_tax
        + release
        - perpetual_expense
    )
    end["parent_cash"] += receipt + internal_repay + upstream - withholding
    if end["parent_cash"] < -1e-8:
        r.update(end)
        r.update(distribution=None, pv=None, infeasible=True)
        return (
            r,
            v,
            {
                "year": y,
                "parent_cash": end["parent_cash"],
                "group_cash": end["cash"],
                "reason": "parent funding gap",
            },
        )
    desired = max(ni - nci - equity_coupon, 0.0) * (
        FORECAST["parent_dividend_budget_ratio"] if y <= 5 else 0.55 if y <= 10 else 1.0
    ) + (max(end["cash"] - minimum, 0.0) * 0.10 if y > 10 else 0.0)
    desired = min(desired, max(end["cash"] - minimum, 0.0))
    pret, preserve, _, paddition, pcover = reserve_and_distribution(
        s["parent_retained"], s["parent_reserve"], pprofit, SHARES, 0, end["parent_cash"], 1.5
    )
    pret -= equity_coupon
    D = min(max(pret, 0.0), max(end["parent_cash"] - 1.5, 0.0), desired)
    pret -= D
    end["parent_retained"] = pret
    end["parent_reserve"] = preserve
    end["parent_cash"] -= D
    end["cash"] -= D
    end["group_retained"] += ni - nci - equity_coupon - D
    r.update(end)
    r.update(
        draw=draw,
        debt_repaid=repayment,
        perpetual_redeemed=redemption,
        old_dividend_received=receipt,
        intercompany_repayment=internal_repay,
        intercompany_allowance_release=release,
        sub_profit=subprofit,
        sub_reserve_added=subaddition,
        sub_loss_covered=subcover,
        new_upstream=upstream,
        withholding=withholding,
        parent_profit=pprofit,
        parent_reserve_added=paddition,
        parent_loss_covered=pcover,
        distribution=D,
        per_share=D / SHARES,
        pv=D / SHARES / (1 + discount) ** y,
        subs_cash=end["cash"] - end["parent_cash"],
        minimum_group_cash=minimum,
        foreign_capex_budget=investment * 0.20,
        domestic_and_electronics_capex_budget=investment * 0.80,
        foreign_upstream_gross=upstream * 0.25,
        domestic_upstream=upstream * 0.75,
        gross_debt_rollover_budget=rollover,
        gross_debt_repayment_budget=scheduled_maturity + repayment,
        parent_debt_cash=(maturity + repayment - draw) * 0.47,
        perpetual_book_redeemed=book_redemption,
        perpetual_capital_adjustment=capital_gap,
        short_debt_budget=end["debt"] * (32.163067 / 115.637201),
        long_debt_budget=end["debt"] * (1 - 32.163067 / 115.637201),
        modeled_net_assets=modeled_net_assets(end),
    )
    # Cash and book-net-assets are different identities, both checked every year.
    r["cash_residual"] = end["cash"] - (
        s["cash"] + fcf - ncid + draw - maturity - repayment - redemption - withholding - D
    )
    r["net_asset_residual"] = (
        modeled_net_assets(end)
        - modeled_net_assets(s)
        - (ni - D - ncid - equity_coupon - withholding - capital_gap)
    )
    assert abs(r["cash_residual"]) < 1e-7
    assert abs(r["net_asset_residual"]) < 1e-6, (y, r["net_asset_residual"])
    assert end["parent_cash"] >= -1e-8 and r["subs_cash"] >= -1e-8
    assert D <= max(s["parent_retained"] + pprofit - paddition, 0) + 1e-8
    assert D <= max(s["parent_retained"] + pprofit - paddition - equity_coupon, 0) + 1e-8
    assert abs(s["debt"] - maturity + draw - repayment - end["debt"]) < 1e-8
    assert (
        abs(
            end["parent_cash"]
            - (
                s["parent_cash"]
                + parent_fi
                - parent_tax
                + parent_principal
                + draw * 0.47
                - parent_cost
                - (repayment + maturity) * 0.47
                - redemption
                + receipt
                + internal_repay
                + upstream
                - withholding
                - D
            )
        )
        < 1e-7
    )
    for pk, gk in [
        ("parent_liquid", "liquid"),
        ("parent_term", "term"),
        ("parent_equity_portfolio", "equity_portfolio"),
        ("parent_associate", "associate"),
    ]:
        assert -1e-8 <= end[pk] <= end[gk] + 1e-8
    assert end["intercompany_face"] >= -1e-8 and end["loan_face"] >= -1e-8
    return r, v, None


def run(kind="base", rate=0.10, margin=0, years=250, opening_override=None):
    state = opening()
    state.update(opening_override or {})
    v = list(FORECAST["initial_volumes"])
    rows = []
    failure = None
    for year in range(1, years + 1):
        state, v, failure = step(state, year, v, kind, rate, margin)
        rows.append(state)
        if failure:
            break
    successful = [r for r in rows if r.get("distribution") is not None]
    value = sum(r["pv"] for r in successful) if not failure else None
    terminal = (
        sum(
            r["distribution"] / SHARES / (1 + rate) ** (r["year"] - 5)
            for r in successful
            if r["year"] > 5
        )
        if not failure
        else None
    )
    return dict(
        kind=kind,
        rate=rate,
        margin=margin,
        years=years,
        states=rows,
        failure=failure,
        value=value,
        terminal_y5=terminal,
        distributions=[r["per_share"] for r in successful[:5]],
        tail_pv_after_y5=(
            sum(r["pv"] for r in successful if r["year"] > 5) if not failure else None
        ),
        residual_pv_upper_budget=(rows[-1]["modeled_net_assets"] + rows[-1]["distribution"] / rate)
        / SHARES
        / (1 + rate) ** years
        if not failure
        else None,
    )


def issuer_result():
    """返回人民币发行人结果，H股入口可直接调用并换算每股金额。"""
    # 用正式分配函数核对弥补亏损、法储和现金上限：-2+12-1=9。
    remaining, reserve, paid, _, _ = reserve_and_distribution(-2, 0, 12, 100, 20, 20, 0)
    assert (remaining, reserve, paid) == (0, 1, 9)
    assert isclose(DATA["facts"]["q3"]["inventory"], DATA["opening"]["working_capital"][0])
    assert isclose(DATA["facts"]["q3"]["cash_equivalents"], DATA["opening"]["cash"])
    assert isclose(DATA["facts"]["h1"]["parent_retained"], DATA["opening"]["parent_retained"])
    paths = {name: run(config["kind"], config["rate"]) for name, config in DATA["paths"].items()}
    central = run()
    secondary = run("capital")
    failures = {name: path["failure"] for name, path in paths.items() if path["failure"]}
    assert not failures, failures
    scenarios = {name: round(path["value"], 2) for name, path in paths.items()}
    assert list(scenarios.values()) == sorted(scenarios.values())
    distributions = [round(a, 6) for a in central["distributions"]]
    terminal = {}
    for side in ("low", "high"):
        path = paths["base_" + side]
        rate = path["rate"]
        terminal[side] = round(path["terminal_y5"], 2)
        assert path["distributions"] == central["distributions"]
        dividends_pv = sum(d / (1 + rate) ** year for year, d in enumerate(distributions, 1))
        assert (
            abs(dividends_pv + terminal[side] / (1 + rate) ** 5 - scenarios["base_" + side]) < 0.01
        )
    fifth = central["states"][4]
    first = central["states"][0]
    assert first["capex"] >= DATA["facts"]["h1"]["capital_commitments"]
    net_growth_capital = sum(s["growth_capex"] + s["delta_nwc"] for s in central["states"][1:5])
    assert isclose(
        net_growth_capital, fifth["fixed"] + fifth["nwc"] - first["fixed"] - first["nwc"]
    )
    delta_production_capital = fifth["fixed"] - first["fixed"]
    delta_ebit = fifth["ebit"] - first["ebit"]
    path_details = {}
    for name, path in paths.items():
        start, end = path["states"][0], path["states"][4]
        path_details[name] = {
            "rate": path["rate"],
            "year_1_capex": round(start["capex"], 3),
            "five_year_capex": round(sum(r["capex"] for r in path["states"][:5]), 3),
            "year_5_ebit": round(end["ebit"], 3),
            "year_5_debt": round(end["debt"], 3),
            "year_5_distributable_parent_retained": round(end["parent_retained"], 3),
            "year_5_nwc": round(end["nwc"], 3),
            "first_5_dividends": round(sum(r["distribution"] for r in path["states"][:5]), 3),
        }

    def summary_row(s):
        return {
            key: round(s[key], 3)
            for key in [
                "revenue",
                "ebit",
                "capex",
                "depreciation",
                "fixed",
                "nwc",
                "cash",
                "debt",
                "nci_equity",
                "perpetual",
                "net_income",
                "new_upstream",
                "distribution",
                "parent_retained",
                "parent_cash",
                "nci_profit",
            ]
        }

    return {
        "symbol": DATA["symbol"],
        "report_period": DATA["report_period"],
        "information_cutoff": DATA["information_cutoff"],
        "valuation_note": DATA["valuation_note"],
        "return_model_note": DATA["return_model_note"],
        "value_range": {
            "low": scenarios["base_low"],
            "high": scenarios["base_high"],
            "currency": "CNY",
        },
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": DATA["information_cutoff"],
            "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
        },
        "scenarios": {"currency": "CNY", **scenarios, "horizon_note": DATA["horizon_note"]},
        "shares": round(SHARES * 1e9),
        "central": round(central["value"], 2),
        "secondary": round(secondary["value"], 2),
        "terminal_pv_share": round(central["tail_pv_after_y5"] / central["value"], 4),
        "first_year": summary_row(first),
        "fifth_year": summary_row(fifth),
        "year_1_to_5": {
            "added_ebit": round(delta_ebit, 3),
            "added_fixed": round(delta_production_capital, 3),
            "added_fixed_and_nwc": round(net_growth_capital, 3),
            "pretax_incremental_return_on_fixed": round(delta_ebit / delta_production_capital, 4),
        },
        "scenario_economics_cny_bn": path_details,
        "margin_sensitivity_at_10pct": {
            str(margin): round(run("base", 0.10, margin)["value"], 2) for margin in (-0.005, 0.005)
        },
        "credit_freeze_unvalued": {k: round(v, 3) for k, v in run("structural")["failure"].items()},
    }


if __name__ == "__main__":
    (HERE / "2026-Q3-output.json").write_text(
        json.dumps(issuer_result(), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
