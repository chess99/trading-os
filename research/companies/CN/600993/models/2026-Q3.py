#!/usr/bin/env python3
"""马应龙普通股现金模型。默认读取同目录输入并重新生成简明结果。"""

import argparse
import copy
import json
from math import isclose
from pathlib import Path


def parameters(inputs, name, overrides):
    return {**inputs["defaults"], **inputs["paths"][name], **(overrides or {})}


def initial(inputs, case):
    """建立经济主体期初账。未分户部分保留为预算和不可变现调节项。"""
    state = {}
    for entity, assumptions in inputs["opening_entities"].items():
        state[entity] = {
            "treasury": 0.0,
            "cd": 0.0,
            "investments": 0.0,
            "lease": 0.0,
            "capital_reserve": 0.0,
            "legacy_dividend_payable": 0.0,
            **assumptions,
            "losses": [],
            "external_debt": 0.0,
            "historical_support_used": 0.0,
            "loans": dict(inputs["intracompany_loans"].get(entity, {})),
            "loan_allowances": {},
            "investment_costs": {},
        }
    for entity, accounts in state.items():
        if accounts["parent"]:
            state[accounts["parent"]]["investment_costs"][entity] = accounts["cost"]
    parent = state["P"]
    disclosed = inputs["disclosed"]
    assert isclose(parent["cash"], disclosed["q3_parent_cash"], abs_tol=1e-6)
    assert isclose(sum(a["cash"] for a in state.values()), disclosed["q3_group_cash"], abs_tol=1e-6)
    assert isclose(
        sum(parent["investment_costs"].values()),
        inputs["subsidiary_investment_cost_budget"],
        abs_tol=1e-6,
    )
    assert isclose(
        parent["investments"] + inputs["subsidiary_investment_cost_budget"],
        disclosed["q3_parent_long_equity_investments"],
        abs_tol=1e-6,
    )
    rest_available_fraction = (
        disclosed["q3_group_cash_equivalents"] - disclosed["q3_parent_cash_equivalents"]
    ) / (disclosed["q3_group_cash"] - disclosed["q3_parent_cash"])
    for entity, accounts in state.items():
        if entity != "P":
            accounts["cash"] *= rest_available_fraction
    parent["cash"] = disclosed["q3_parent_cash_equivalents"]
    assert isclose(
        sum(a["cash"] for a in state.values()), disclosed["q3_group_cash_equivalents"], abs_tol=1e-6
    )
    parent["cash"] += case.get("parent_cash_adjustment", 0.0)
    outside_equity_excluding_pool = (
        130.4467 * (1 - state["DH"]["ownership"])
        + 25.6717647059 * (1 - state["DHLOW"]["ownership"])
        + (176 + 27.4247 * state["BJ"]["ownership"] - 61.058) * (1 - state["MED"]["ownership"])
        + 27.4247 * (1 - state["BJ"]["ownership"])
        + 133 * (1 - state["OTHER"]["ownership"])
    )
    pool = state["POOL"]
    pool_ownership = 1 - (disclosed["q3_group_nci_equity"] - outside_equity_excluding_pool) / 712
    pool["ownership"] = case.get("pool_share", pool_ownership)
    delta = case["pool_face"] - pool["loans"]["P"]
    pool["loans"]["P"] = case["pool_face"]
    parent["re"] -= delta
    pool["re"] += delta
    parent["loans"]["COMM"] = case.get("logistics_face", parent["loans"]["COMM"])
    for entity, accounts in state.items():
        accounts["rou_asset"] = accounts["lease"]
        debt_to_group = sum(a["loans"].get(entity, 0.0) for a in state.values())
        identifiable_assets = (
            sum(
                accounts[field]
                for field in ("cash", "capital", "treasury", "cd", "investments", "rou_asset")
            )
            + sum(accounts["loans"].values())
            + sum(accounts["investment_costs"].values())
        )
        liabilities_and_equity = debt_to_group + sum(
            accounts[field]
            for field in (
                "paid",
                "reserve",
                "capital_reserve",
                "re",
                "legacy_dividend_payable",
                "external_debt",
                "lease",
            )
        )
        accounts["other_net_book_assets"] = liabilities_and_equity - identifiable_assets
    return state


def ordinary_payment(cash, retained_earnings, reserve, current_profit, payout, release_rate):
    """先保留下期营运和付款所需现金，再按母公司法定留存约束派发。"""
    available_cash = max(0.0, cash - reserve)
    normal = max(0.0, current_profit) * payout
    surplus = max(0.0, available_cash - normal) * release_rate
    actual = min(max(0.0, retained_earnings), available_cash, normal + surplus)
    return actual, normal, surplus


def discount(payments, rate):
    return sum(payment / (1 + rate) ** year for year, payment in enumerate(payments, start=1))


def hand_check():
    assert ordinary_payment(100, 60, 20, 50, 0.5, 0.2) == (36.0, 25.0, 11.0)
    assert ordinary_payment(100, 30, 20, 50, 0.5, 0.2)[0] == 30.0
    assert isclose(discount([20, 121], 0.10), 20 / 1.10 + 100)


def taxpay(ebt, losses, tax, year):
    losses = [[y, v] for y, v in losses if year - y <= 5 and v > 1e-10]
    used = 0
    if ebt < 0:
        losses.append([year, -ebt])
        return 0, losses, used
    taxable = ebt
    for x in losses:
        take = min(taxable, x[1])
        x[1] -= take
        taxable -= take
        used += take
    return taxable * tax, losses, used


def reserve_profit(s, ni):
    old = s["re"]
    s["re"] += ni
    transferable = min(max(0, s["re"] - max(old, 0)) * 0.10, max(0, 0.5 * s["paid"] - s["reserve"]))
    s["re"] -= transferable
    s["reserve"] += transferable
    return transferable


def simulate(inputs, name, years, start=None, overrides=None):
    c = parameters(inputs, name, overrides)
    r = c["rate"]
    s = initial(inputs, c) if start is None else copy.deepcopy(start["state"])
    first = 1 if start is None else start["year"] + 1
    rows = []
    pv = 0
    pay5 = []
    state5 = None
    failure = None
    for year in range(first, years + 1):
        opening = copy.deepcopy(s)
        flows = {
            k: {
                "loan_interest_in": 0.0,
                "loan_interest_out": 0.0,
                "principal_in": 0.0,
                "principal_out": 0.0,
                "new_loan_in": 0.0,
                "new_loan_out": 0.0,
                "dividend_in": 0.0,
                "dividend_out": 0.0,
                "nci_dividend": 0.0,
                "capital_return_in": 0.0,
                "capital_return_out": 0.0,
                "nci_capital_return": 0.0,
                "realized_cost": 0.0,
                "capital_gain": 0.0,
                "capital_gain_tax": 0.0,
                "credit_loss": 0.0,
                "credit_recovery": 0.0,
                "legacy_dividend_payment": 0.0,
            }
            for k in s
        }
        for lender, a in opening.items():
            for borrower, face in a["loans"].items():
                rate = (
                    0 if borrower in ["MED", "BJ"] else 0.01 if borrower in ["GWK", "P"] else 0.02
                )
                interest = face * rate
                flows[lender]["loan_interest_in"] += interest
                flows[borrower]["loan_interest_out"] += interest
        legacy = s["P"]["legacy_dividend_payable"]
        s["P"]["cash"] -= legacy
        s["P"]["legacy_dividend_payable"] = 0
        flows["P"]["legacy_dividend_payment"] = legacy
        # All actual EBIT entries exclude treasury yield and intercompany interest.
        for k, a in s.items():
            f = flows[k]
            old = opening[k]
            base = inputs["opening_entities"][k]
            tax = 0.25 if c.get("tax25") and k in ["P", "DH"] else base["tax"]
            g = (
                c["growth"]
                if k == "P"
                else c["dh_growth"]
                if k in ["DH", "DHLOW"]
                else 0.02
                if k in ["COMM", "OTHER"]
                else 0.01
            )
            if year > 5:
                if k == "P":
                    g = c.get("tail_growth", g)
                if k in ["DH", "DHLOW"]:
                    g = c.get("tail_dh_growth", g)
                g = 0.01 + (g - 0.01) * max(0, (10 - year) / 5)
            if c.get("structural") and year > 2:
                g = 0 if k != "GWK" else -0.01
            if year == 1:
                newrev = base["revenue"] * (
                    0.94 if c.get("structural") and k in ["P", "DH", "DHLOW"] else 1
                )
            else:
                newrev = old["revenue"] * (1 + g)
            if c.get("cycle"):
                factor = {1: 0.92, 2: 0.95, 3: 1}.get(year, 1)
                prev = {1: 1, 2: 0.92, 3: 0.95, 4: 1}.get(year, 1)
                newrev *= factor / prev
            margin = c["p_margin"] if k == "P" else base["margin"]
            if k == "P" and year > 5:
                margin = c.get("tail_margin", margin) - min(0.035, (year - 5) * 0.0025)
            if k in ["DH", "DHLOW"]:
                margin = c.get("dh_margin", margin)
                if year > 5:
                    margin = max(0.075, margin - (year - 5) * 0.001)
            if c.get("structural"):
                if k in ["DH", "DHLOW"]:
                    margin = 0.06
                if k in ["COMM", "MED", "BJ"]:
                    margin = -0.005 if year <= 3 else 0.002
            if c.get("cycle") and year <= 2:
                margin -= 0.025 if k in ["P", "DH"] else 0.002
            if k == "BJ" and year > 3 and not c.get("structural"):
                margin = 0.012
            if k == "GWK":
                newrev = (
                    base["revenue"]
                    * (1.01 ** (year - 1))
                    * c.get("rent_factor", 1)
                    * (1 if year <= 9 else 0.8)
                )
            ebit = newrev * margin
            if c.get("hospital_stop") and k == "BJ" and year >= 4:
                newrev = 0
                ebit = -12 if year == 4 else 0
            growthcap = (
                max(0, newrev - old["revenue"])
                * (
                    {
                        "P": 0.20,
                        "DH": 0.23,
                        "DHLOW": 0.22,
                        "COMM": 0.16,
                        "MED": 0.30,
                        "BJ": 0.30,
                        "GWK": 0,
                        "OTHER": 0.25,
                        "POOL": 0,
                    }[k]
                )
            )
            research = (
                25 if k == "P" and year <= 5 else 12 * (1.01 ** (year - 6)) if k == "P" else 0
            )
            growthcap = (growthcap + research) * c["capital_factor"]
            # capital method: separately estimated mature productive asset return plus
            # lower incremental return on actual additional deployed capital.
            if c.get("method") == "capital":
                rr = (
                    c.get("capital_return", 0.735)
                    if k == "P"
                    else {
                        "DH": 0.65,
                        "DHLOW": 0.10,
                        "COMM": 0.035,
                        "MED": 0.008,
                        "BJ": -0.015,
                        "GWK": 0.05,
                        "POOL": 0,
                        "OTHER": 0.025,
                    }[k]
                )
                ebit = base["capital"] * rr * (1.01 ** (year - 1)) + max(
                    0, old["capital"] - base["capital"]
                ) * (0.25 if k == "P" else 0.12)
            maintenance = max(0, old["capital"]) * (0.045 if k == "P" else 0.04)
            # Mature replacement included: depreciation and maintenance cash both persist.
            lease_interest = old["lease"] * 0.04
            lease_principal = old["lease"] * 0.20
            lease_renewal = lease_principal * (newrev / old["revenue"] if old["revenue"] else 1)
            a["lease"] = old["lease"] - lease_principal + lease_renewal
            lease_depreciation = lease_principal
            a["rou_asset"] = old["rou_asset"] - lease_depreciation + lease_renewal
            treasury_yield = max(0, old["treasury"]) * 0.02
            cd_yield = old["cd"] * 0.022
            cash_yield = max(0, old["cash"]) * 0.012
            treas_release = min(
                a["treasury"], base.get("treasury", 0) / 3 if k == "P" else max(0, a["treasury"])
            )
            cd_release = min(a["cd"], base.get("cd", 0) / c["cd_years"]) if k == "P" else 0
            finloss = (treas_release + cd_release) * c.get("fin_loss", 0)
            a["treasury"] -= treas_release
            a["cd"] -= cd_release
            inv_release = min(a["investments"], base.get("investments", 0) / 10) if year >= 5 else 0
            inv_yield = old["investments"] * 0.02
            a["investments"] -= inv_release
            # Sale at book is explicit conditional budget, not asserted market value;
            # separate downside recovery implemented through same realized P&L/cash bridge.
            inv_loss = inv_release * (0.4 if c.get("structural") else 0)
            operating_ebt = ebit - lease_interest
            ebt = (
                operating_ebt
                + treasury_yield
                + cd_yield
                + cash_yield
                + inv_yield
                + f["loan_interest_in"]
                - f["loan_interest_out"]
                - old["external_debt"] * c["debt_rate"]
                - finloss
                - inv_loss
            )
            taxcash, a["losses"], lossused = taxpay(ebt, a["losses"], tax, year)
            ni = ebt - taxcash
            a["capital"] += growthcap
            # EBIT has lease depreciation; add it back and pay actual lease principal.
            cashflow = (
                ni
                + maintenance
                + lease_depreciation
                - maintenance
                - growthcap
                - lease_principal
                + treas_release
                + cd_release
                + inv_release
            )
            a["cash"] += cashflow
            reserve = 0
            a["revenue"] = newrev
            f.update(
                revenue=newrev,
                ebit=ebit,
                growth_capital=growthcap,
                research_capital=research,
                maintenance_capex=maintenance,
                depreciation=maintenance,
                lease_interest=lease_interest,
                lease_depreciation=lease_depreciation,
                lease_principal=lease_principal,
                lease_non_cash_renewal=lease_renewal,
                treasury_yield=treasury_yield,
                cd_yield=cd_yield,
                cash_yield=cash_yield,
                investment_yield=inv_yield,
                treasury_release=treas_release,
                cd_release=cd_release,
                investment_release=inv_release,
                financial_loss=finloss + inv_loss,
                ebt=ebt,
                tax=taxcash,
                net_income=ni,
                tax_loss_used=lossused,
                statutory_transfer=reserve,
                operating_cash_change=cashflow,
                tax_rate=tax,
            )
        # Principal must actually leave payer, reach creditor, never create profit.
        for lender in ["POOL", "P"]:
            for borrower, face in list(s[lender]["loans"].items()):
                reserve = max(2, s[borrower]["revenue"] * 0.04)
                scheduled = (
                    min(face, c["pool_face"] / 7)
                    if borrower == "P"
                    else min(face, 10 if borrower == "GWK" else 5)
                )
                actual = min(scheduled, max(0, s[borrower]["cash"] - reserve))
                s[borrower]["cash"] -= actual
                s[lender]["cash"] += actual
                s[lender]["loans"][borrower] -= actual
                flows[borrower]["principal_out"] += actual
                flows[lender]["principal_in"] += actual
                allowance = s[lender]["loan_allowances"].get(borrower, 0)
                reverse = min(actual, allowance)
                s[lender]["loan_allowances"][borrower] = allowance - reverse
                flows[lender]["credit_recovery"] += reverse
        # Support is an actual new loan with a finite external funding envelope.
        for k in [x for x in s if x != "P"]:
            need = max(0, 2 + s[k]["revenue"] * 0.025 - s[k]["cash"])
            if need:
                limit = c["support_limit"] * (1.01 ** (year - 1))
                already = sum(f["new_loan_in"] for f in flows.values())
                if c.get("hospital_stop") and k in ["MED", "BJ"] and year >= 4:
                    limit = 0
                if already + need > limit + 1e-8:
                    failure = {
                        "year": year,
                        "entity": k,
                        "reason": "subsidiary financing cap",
                        "unfunded": need,
                    }
                    break
                s["P"]["historical_support_used"] += need
                s["P"]["cash"] -= need
                s[k]["cash"] += need
                s["P"]["loans"][k] = s["P"]["loans"].get(k, 0) + need
                flows[k]["new_loan_in"] += need
                flows["P"]["new_loan_out"] += need
                if k in ["MED", "BJ"]:
                    s["P"]["loan_allowances"][k] = s["P"]["loan_allowances"].get(k, 0) + need
                    flows["P"]["credit_loss"] += need
        if failure:
            break
        if s["P"]["cash"] < 0:
            need = -s["P"]["cash"]
            cap = c["debt_limit"]
            if s["P"]["external_debt"] + need > cap:
                failure = {
                    "year": year,
                    "entity": "P",
                    "reason": "parent financing cap",
                    "unfunded": need,
                }
                break
            s["P"]["external_debt"] += need
            s["P"]["cash"] += need
            flows["P"]["external_draw"] = need
        # Bottom-up real cash distributions; statutory profit and cash checked separately.
        for k in ["DHLOW", "BJ", "DH", "COMM", "MED", "GWK", "POOL", "OTHER"]:
            a = s[k]
            f = flows[k]
            parent = a["parent"]
            reserve = max(2, a["revenue"] * 0.04)
            f["statutory_transfer"] = reserve_profit(
                a, f["net_income"] + f["dividend_in"] - f["credit_loss"] + f["credit_recovery"]
            )
            dividend = min(
                max(0, a["re"]),
                max(0, a["cash"] - reserve),
                max(0, f["net_income"]) * 0.85 + max(0, a["cash"] - reserve) * 0.12,
            )
            if year <= c.get("upstream_delay", 0):
                dividend = 0
            a["cash"] -= dividend
            a["re"] -= dividend
            portion = dividend * a["ownership"]
            nci = dividend - portion
            s[parent]["cash"] += portion
            flows[parent]["dividend_in"] += portion
            f["dividend_out"] = dividend
            f["nci_dividend"] = nci
            capreturn = 0
            if k == "POOL" and year >= c["cap_return_start"]:
                capreturn = min(a["paid"] * 0.15, max(0, a["cash"] - reserve))
                oldpaid = a["paid"]
                a["paid"] -= capreturn
                a["cash"] -= capreturn
                gross = capreturn * a["ownership"]
                cost = (
                    min(
                        s[parent]["investment_costs"][k],
                        s[parent]["investment_costs"][k] * capreturn / oldpaid,
                    )
                    if oldpaid
                    else 0
                )
                s[parent]["investment_costs"][k] -= cost
                gain = gross - cost
                gtax = max(0, gain) * flows[parent]["tax_rate"]
                s[parent]["cash"] += gross - gtax
                s[parent]["re"] += gain - gtax
                flows[parent]["capital_return_in"] += gross
                flows[parent]["realized_cost"] += cost
                flows[parent]["capital_gain"] += gain
                flows[parent]["capital_gain_tax"] += gtax
                f["capital_return_out"] = capreturn
                f["nci_capital_return"] = capreturn - gross
        a = s["P"]
        f = flows["P"]
        f["statutory_transfer"] = reserve_profit(
            a, f["net_income"] + f["dividend_in"] - f["credit_loss"] + f["credit_recovery"]
        )
        reserve = c["reserve_factor"] * max(100, 205 * a["revenue"] / 2050) + min(
            sum(s["POOL"]["loans"].values()), c["pool_face"] / 7
        )
        debt_repay = min(a["external_debt"], max(0, a["cash"] - reserve))
        a["external_debt"] -= debt_repay
        a["cash"] -= debt_repay
        f["external_repay"] = debt_repay
        div, normal, extra = ordinary_payment(
            a["cash"],
            a["re"],
            reserve,
            f["net_income"] + f["dividend_in"] - f["credit_loss"] + f["credit_recovery"],
            c["payout_early"] if year <= 5 else c["payout_late"],
            c["extra_rate"] if year >= c["extra_start"] else 0,
        )
        f["normal_payment_budget"] = normal
        f["surplus_payment_budget"] = extra
        f["parent_cash_reserve"] = reserve
        a["cash"] -= div
        a["re"] -= div
        f["dividend_out"] = div
        for k, a in s.items():
            f = flows[k]
            o = opening[k]
            cash_expected = (
                o["cash"]
                + f["operating_cash_change"]
                + f["principal_in"]
                - f["principal_out"]
                + f["new_loan_in"]
                - f["new_loan_out"]
                + f["dividend_in"]
                - f["dividend_out"]
                + f["capital_return_in"]
                - f["capital_return_out"]
                - f["capital_gain_tax"]
                + f.get("external_draw", 0)
                - f.get("external_repay", 0)
                - f["legacy_dividend_payment"]
            )
            re_expected = (
                o["re"]
                + f["net_income"]
                - f["statutory_transfer"]
                + f["dividend_in"]
                - f["dividend_out"]
                + f["capital_gain"]
                - f["capital_gain_tax"]
                - f["credit_loss"]
                + f["credit_recovery"]
            )
            assert abs(a["cash"] - cash_expected) < 1e-6 and abs(a["re"] - re_expected) < 1e-6, (
                year,
                k,
            )
            owed = sum(x["loans"].get(k, 0) for x in s.values())
            assets = (
                a["cash"]
                + a["capital"]
                + a["treasury"]
                + a["cd"]
                + a["investments"]
                + sum(a["loans"].values())
                - sum(a["loan_allowances"].values())
                + sum(a["investment_costs"].values())
                + a["rou_asset"]
                + a["other_net_book_assets"]
            )
            assert (
                abs(
                    assets
                    - owed
                    - a["legacy_dividend_payable"]
                    - a["external_debt"]
                    - a["lease"]
                    - a["paid"]
                    - a["reserve"]
                    - a["capital_reserve"]
                    - a["re"]
                )
                < 1e-5
            ), (year, k, "balance")
            assert (
                a["cash"] >= -1e-8
                and a["paid"] >= -1e-8
                and f["dividend_out"]
                <= max(0, o["re"] + f["net_income"] - f["statutory_transfer"] + f["dividend_in"])
                + 1e-6
            )
        assert (
            abs(sum(x["loan_interest_in"] - x["loan_interest_out"] for x in flows.values())) < 1e-8
        )
        assert abs(sum(x["principal_in"] - x["principal_out"] for x in flows.values())) < 1e-8
        assert abs(sum(x["new_loan_in"] - x["new_loan_out"] for x in flows.values())) < 1e-8
        assert (
            abs(
                sum(
                    x["dividend_out"] - x["dividend_in"] - x["nci_dividend"] for x in flows.values()
                )
                - div
            )
            < 1e-8
        )
        assert (
            abs(
                sum(
                    x["capital_return_in"] - x["capital_return_out"] + x["nci_capital_return"]
                    for x in flows.values()
                )
            )
            < 1e-8
        )
        pv += div / inputs["shares_million"] / (1 + r) ** (year - first + 1)
        row = {
            "year": year,
            "opening": opening,
            "flows": flows,
            "closing": copy.deepcopy(s),
            "ordinary_cash_per_share": div / inputs["shares_million"],
            "cumulative_present_value": pv,
            "external_nci_cash": sum(
                f["nci_dividend"] + f["nci_capital_return"] for f in flows.values()
            ),
        }
        rows.append(row)
        if year <= 5:
            pay5.append(div / inputs["shares_million"])
        if year == 5:
            state5 = {"year": 5, "state": copy.deepcopy(s)}
    return {
        "case": name,
        "rate": r,
        "years": years,
        "first_year": first,
        "feasible": failure is None,
        "failure": failure,
        "value_per_share": pv if failure is None else None,
        "first5": pay5,
        "state5": state5,
        "closing_state": s,
        "annual": rows,
    }


def recurring_ordinary_profit(row):
    """按最终归属汇总主体税后收益，剔除资本交易及内部股利。"""
    state = row["closing"]
    shares = {}
    for entity, accounts in state.items():
        ownership = accounts["ownership"]
        parent = accounts["parent"]
        while parent is not None:
            ownership *= state[parent]["ownership"]
            parent = state[parent]["parent"]
        shares[entity] = ownership
    return sum(
        shares[entity] * (flow["net_income"] - flow["credit_loss"] + flow["credit_recovery"])
        for entity, flow in row["flows"].items()
    )


def run_model(inputs):
    hand_check()
    years = inputs["explicit_years"]
    paths = {name: simulate(inputs, name, years) for name in inputs["paths"]}
    assert all(path["feasible"] for path in paths.values()), {
        name: path["failure"] for name, path in paths.items() if not path["feasible"]
    }
    base = paths["base"]
    dividends = base["first5"]
    terminal = {}
    modeled_value = {}
    terminal_weight = {}
    for side in ("low", "high"):
        name = "core_" + side
        path = paths[name]
        assert path["first5"] == dividends and path["state5"] == base["state5"]
        rate = path["rate"]
        remaining = simulate(inputs, name, years, start=base["state5"])
        terminal[side] = remaining["value_per_share"]
        present_tail = terminal[side] / (1 + rate) ** 5
        modeled_value[side] = discount(dividends, rate) + present_tail
        assert isclose(path["value_per_share"], modeled_value[side], abs_tol=1e-10)
        terminal_weight[side] = present_tail / modeled_value[side]
    center_tail = simulate(inputs, "base", years, start=base["state5"])["value_per_share"]
    price = {name: path["value_per_share"] for name, path in paths.items()}
    assert (
        price["structural_bear"]
        <= price["cyclical_bear"]
        <= modeled_value["low"]
        <= price["base"]
        <= modeled_value["high"]
        <= price["bull"]
    )
    valuation = {side: round(value, 2) for side, value in modeled_value.items()}
    reconstructed = {
        side: discount(dividends, paths[f"core_{side}"]["rate"])
        + terminal[side] / (1 + paths[f"core_{side}"]["rate"]) ** 5
        for side in terminal
    }
    assert all(round(value, 2) == valuation[side] for side, value in reconstructed.items())
    statement = inputs.get("contract_notes", {})
    result = {
        "schema": "trading_os_research_result_v1",
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "information_cutoff": inputs["information_cutoff"],
        "value_range": {**valuation, "currency": "CNY"},
        "valuation_note": statement.get("valuation_note", ""),
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": dividends,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
        },
        "return_model_note": statement.get("return_model_note", ""),
        "scenarios": {
            "currency": "CNY",
            "structural_bear": round(price["structural_bear"], 2),
            "cyclical_bear": round(price["cyclical_bear"], 2),
            "base_low": valuation["low"],
            "base_high": valuation["high"],
            "bull": round(price["bull"], 2),
            "horizon_note": statement.get("horizon_note", ""),
        },
        "decision_profile": inputs.get("decision_profile", {}),
        "capital_return_profile": inputs.get("capital_return_profile", {}),
        "diagnostics": {
            "shares_million": inputs["shares_million"],
            "center_current_value": price["base"],
            "center_year_5_terminal": center_tail,
            "explicit_years": years,
            "center_current_value_180_years": simulate(inputs, "base", 180)["value_per_share"],
            "core_required_return": {side: paths["core_" + side]["rate"] for side in terminal},
            "core_terminal_share_of_present_value": terminal_weight,
            "path_values": price,
            "first_five_years": [
                {
                    "year": row["year"],
                    "parent_external_revenue": row["flows"]["P"]["revenue"],
                    "parent_ebit": row["flows"]["P"]["ebit"],
                    "parent_necessary_new_capital": row["flows"]["P"]["growth_capital"],
                    "parent_cash": row["closing"]["P"]["cash"],
                    "parent_reserve": row["flows"]["P"]["parent_cash_reserve"],
                    "parent_remaining_intragroup_debt": row["closing"]["POOL"]["loans"]["P"],
                    "parent_upstream_dividends": row["flows"]["P"]["dividend_in"],
                    "ordinary_recurring_profit_proxy": recurring_ordinary_profit(row),
                    "external_nci_cash": row["external_nci_cash"],
                    "common_distribution_per_share": row["ordinary_cash_per_share"],
                }
                for row in base["annual"][:5]
            ],
        },
    }
    return result, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    here = Path(__file__).resolve()
    parser.add_argument("--input", type=Path, default=here.with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=here.with_name("2026-Q3-output.json"))
    parser.add_argument("--full-output", type=Path)
    args = parser.parse_args()
    result, paths = run_model(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    if args.full_output:
        args.full_output.write_text(json.dumps(paths, ensure_ascii=False) + "\n")
    print(json.dumps(result["value_range"], ensure_ascii=False))


if __name__ == "__main__":
    main()
