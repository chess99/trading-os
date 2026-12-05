#!/usr/bin/env python3
"""中国平安长期普通分配模型。运行本文件，在同目录生成简明输出。"""

import json
import math
from pathlib import Path


def present(cash, r, terminal=0.0):
    return sum(
        payment / (1 + r) ** (i + 1) for i, payment in enumerate(cash)
    ) + terminal / (1 + r) ** len(cash)


def projection(assumptions):
    # Q3 CSM not disclosed: H1 balance 737.775 plus Q3 estimated new 7.4,
    # interest 5.3, release 16.4 -> 734.1. No favourable assumption revision.
    life_share = assumptions["life_group_proxy"]
    csm = assumptions["csm_open_estimate"]
    life_core, life_actual, life_minimum = (
        assumptions[k] for k in ("life_core", "life_actual", "life_min")
    )
    pc_core, pc_actual, pc_minimum = (
        assumptions[k] for k in ("pc_core", "pc_actual", "pc_min")
    )
    bank_open_book = assumptions["bank_equity"] - assumptions["bank_noncommon"]
    bank_common, bank_cet1, rwa = (
        bank_open_book,
        assumptions["bank_cet1"],
        assumptions["bank_rwa"],
    )
    other_book = assumptions["other_equity"]
    cash = (
        sum(assumptions["liquid_assets"])
        - assumptions["shares_h"] * assumptions["cash_dividend_h"]
        - assumptions.get("liquidity_haircut", 0.0)
    )
    legal, equity = assumptions["legal_parent"], assumptions["group_equity"]
    shares = assumptions["shares_a"] + assumptions["shares_h"]
    conversion_carrying = sum(assumptions["parent_convertible_liabilities"])
    usd_put_cny = assumptions["bond_principal_usd"] * assumptions["put_fx_usd"]
    hkd_put_cny = assumptions["bond_principal_hkd"] * assumptions["put_fx_hkd"]
    retained_l = 0.0
    retained_p = 0.0
    parent_debt = sum(assumptions["parent_rollover"])
    new_debt = 0.0
    receivable = 0.0
    legal_l = legal_p = legal_b = legal_o = 0.0
    reserve_l = reserve_p = reserve_b = reserve_o = 0.0
    indirect_bank_cash = 0.0
    ev_cohorts = []
    rows = []
    for year in range(1, assumptions.get("horizon", 80) + 1):
        opening_cash = cash
        opening_legal = legal
        opening_eq = equity
        cyclical_shock = year <= 3 and assumptions["shock"] > 0
        factor = (
            (1 - assumptions["shock"] * [1, 0.65, 0.25][year - 1])
            if cyclical_shock
            else 1.0
        )
        # Structural hypothesis permanently weaker product economics, no recovery.
        new = (
            assumptions["new_csm"]
            * (1 + assumptions["new_growth"]) ** (min(year, 10) - 1)
            * (1 + assumptions["g"]) ** max(0, year - 10)
        )
        new *= factor
        release = (csm * (1 + assumptions["csm_interest"]) + new) * assumptions[
            "csm_release"
        ]
        csm = csm * (1 + assumptions["csm_interest"]) + new - release
        # Historical baseline investment income includes all original invested capital;
        # only cumulative NEW retained capital earns additional 2.5% here.
        scale = (1 + assumptions["g"]) ** max(0, year - 10)
        life_profit = (
            release
            + assumptions["life_other"] * scale
            + assumptions["life_inv"] * scale
            + 0.025 * retained_l
        ) * (1 - assumptions["life_tax"])
        loss = assumptions["haircut"] if year == 1 else 0.0
        if assumptions.get("ev_emergence"):
            # Independent actuarial income emergence, not calibrated to CSM/DDM.
            # Attributable VIF is converted to level economic earnings at the
            # disclosed 8.5% actuarial discount rate over 30 years. New NBV
            # creates 15-year earnings cohorts, not immediate cash income.
            inv_drop = (
                0.04 - (0.035 if assumptions["life_inv"] < 23 else 0.0375)
            ) / 0.005
            rate = 0.085
            old_vif = (
                (assumptions["life_adjusted_ev"] - assumptions["life_book"])
                - 10.0
                - assumptions["ev_shock_half_point"] * inv_drop
            )
            old_years = assumptions.get("ev_old_years", 30)
            new_years = assumptions.get("ev_new_years", 15)
            old_income = (
                old_vif * rate / (1 - (1 + rate) ** -old_years)
                if year <= old_years
                else 0.0
            )
            nbv = (
                34.0
                * (1 - assumptions["nbv_shock_half_point"] * inv_drop)
                * (1 + assumptions["new_growth"]) ** min(year, 10)
                * max(0.0, (20 - year) / 10 if year > 10 else 1.0)
            )
            ev_cohorts.append((year, nbv * rate / (1 - (1 + rate) ** -new_years)))
            new_income = sum(
                v for born, v in ev_cohorts if 0 <= year - born < new_years
            )
            nav_income = (
                (
                    assumptions["life_book"]
                    - bank_open_book * assumptions["life_book_indirect_bank"]
                )
                * (0.035 if assumptions["life_inv"] < 23 else 0.0375)
                * scale
            )
            life_profit = (
                old_income + new_income + nav_income
            ) / life_share + 0.025 * retained_l
        life_profit = life_profit * factor - loss
        capital_growth = (
            assumptions["life_min_growth"] if year <= 10 else assumptions["g"]
        )
        life_minimum *= 1 + capital_growth
        required_capital = max(
            1.35 * life_minimum - life_core, 1.80 * life_minimum - life_actual, 0.0
        )
        life_injection = max(0.0, required_capital - life_profit)
        # Parent injects on solvency shortfall; economic effect not an extra loss.
        life_core += life_profit + life_injection
        life_actual += life_profit + life_injection
        appropr_l = min(
            0.10 * max(0.0, life_profit + min(legal_l, 0.0)),
            max(0.0, 18.0013215855 - reserve_l),
        )
        reserve_l += appropr_l
        legal_l += life_profit - appropr_l
        extra = max(
            0.0,
            min(life_core - 1.35 * life_minimum, life_actual - 1.80 * life_minimum)
            - 44.322 * scale,
        )
        target = (
            assumptions["remission"]
            + min(max(year - 5, 0), 5) * 0.055 * assumptions["transition"]
        )
        life_dividend = min(
            max(
                0.0,
                target * life_profit
                + (assumptions["release"] * extra if year > 5 else 0.0),
            ),
            max(0.0, life_core - 1.35 * life_minimum),
            max(0.0, life_actual - 1.80 * life_minimum),
            max(0.0, legal_l),
        )
        life_core -= life_dividend
        life_actual -= life_dividend
        legal_l -= life_dividend
        retained_l += life_profit + life_injection - life_dividend
        prem = (
            assumptions["pc_premium"]
            * (1 + assumptions["pc_growth"]) ** min(year, 10)
            * (1 + assumptions["g"]) ** max(0, year - 10)
        )
        cor = assumptions["pc_cor"] + 0.025 * (1 - factor)
        pc_profit = (
            prem * (1 - cor)
            + assumptions["pc_invest"] * scale
            - 3.0 * scale
            + 0.025 * retained_p
        ) * 0.80
        if cyclical_shock:
            pc_profit -= assumptions["shock"] * 10
        pc_minimum *= 1 + (assumptions["pc_growth"] if year <= 10 else assumptions["g"])
        pc_injection = max(
            0.0,
            max(1.5 * pc_minimum - pc_core, 2.0 * pc_minimum - pc_actual) - pc_profit,
        )
        pc_core += pc_profit + pc_injection
        pc_actual += pc_profit + pc_injection
        appropr_p = min(
            0.10 * max(0.0, pc_profit + min(legal_p, 0.0)), max(0.0, 10.5 - reserve_p)
        )
        reserve_p += appropr_p
        legal_p += pc_profit - appropr_p
        pc_surplus = max(
            0.0,
            min(pc_core - 1.5 * pc_minimum, pc_actual - 2 * pc_minimum) - 10.22 * scale,
        )
        pc_dividend = min(
            max(
                0.0,
                (0.35 + min(max(year - 5, 0), 5) * 0.07 * assumptions["transition"])
                * pc_profit
                + (assumptions["release"] * pc_surplus if year > 5 else 0.0),
            ),
            max(0.0, pc_core - 1.5 * pc_minimum),
            max(0.0, pc_actual - 2 * pc_minimum),
            max(0.0, legal_p),
        )
        pc_core -= pc_dividend
        pc_actual -= pc_dividend
        legal_p -= pc_dividend
        retained_p += pc_profit + pc_injection - pc_dividend
        roe = assumptions["bank_roe"] - (0.035 * (1 - factor))
        operating_bank_equity = min(
            bank_common, rwa * (bank_open_book / assumptions["bank_rwa"])
        )
        bank_profit = (
            operating_bank_equity * roe
            + max(0.0, bank_common - operating_bank_equity) * 0.025
        )  # surplus earns cash yield, not banking ROE
        rwa *= 1 + (assumptions["bank_rwa_growth"] if year <= 10 else assumptions["g"])
        bank_injection = max(0.0, 0.095 * rwa - (bank_cet1 + bank_profit))
        bank_common += bank_profit + bank_injection
        bank_cet1 += bank_profit + bank_injection
        appropr_b = min(
            0.10 * max(0.0, bank_profit + min(legal_b, 0.0)),
            max(0.0, 9.702959099 - reserve_b),
        )
        reserve_b += appropr_b
        legal_b += bank_profit - appropr_b
        bank_dividend = min(
            max(
                0.0,
                (0.30 + min(max(year - 5, 0), 5) * 0.07 * assumptions["transition"])
                * bank_profit
                + (
                    assumptions["release"] * max(0.0, bank_cet1 - 0.095 * rwa - 5.0)
                    if year > 5
                    else 0.0
                ),
            ),
            max(0.0, bank_cet1 - 0.095 * rwa),
            max(0.0, legal_b),
        )
        bank_common -= bank_dividend
        bank_cet1 -= bank_dividend
        legal_b -= bank_dividend
        other_profit = other_book * assumptions["other_roe"] * factor
        strategic_investment = (
            assumptions["strategic"][year - 1]
            if year <= 5
            else 2.0 * (1 + assumptions["g"]) ** (year - 6)
        )
        # Strategic capex/capital injections buy yielding assets; not discarded or released at TV.
        appropr_o = min(
            0.10 * max(0.0, other_profit + min(legal_o, 0.0)),
            max(0.0, 10.0 - reserve_o),
        )
        reserve_o += appropr_o
        legal_o += other_profit - appropr_o
        other_dividend = min(
            max(0.0, legal_o),
            max(0.0, other_profit - other_book * assumptions["other_growth"]),
        )
        other_book += other_profit + strategic_investment - other_dividend
        legal_o -= other_dividend
        # Bank 49.56% is direct mother holding. The indirect group interest must pass
        # through life legal entities; no second booking of bank profit.
        # Receipt is statutory income at the intermediary, but NOT group income
        # or fresh solvency capital: the bank investment becomes cash. No bank
        # retained earnings are credited to life capital (conservative double-
        # gearing exclusion). Both payout routes share the SAME capital ceiling.
        indirect_received = bank_dividend * (
            assumptions["bank_group"] - assumptions["bank_direct"]
        )
        holder_income = indirect_received / assumptions["life_holder"]
        holder_appropr = min(
            0.10 * max(0.0, holder_income + min(legal_l, 0.0)),
            max(0.0, 18.0013215855 - reserve_l),
        )
        reserve_l += holder_appropr
        legal_l += holder_income - holder_appropr
        indirect_bank_cash += indirect_received
        # Re-open the provisional insurance payout and allocate the common
        # legal/capital budget pro rata across both routes, not insurance-first.
        # This prevents lawful transit cash from being permanently subordinated.
        life_core += life_dividend
        life_actual += life_dividend
        legal_l += life_dividend
        retained_l += life_dividend
        desired_indirect = (
            indirect_bank_cash
            * assumptions.get("indirect_up_rate", 0.8)
            / assumptions["life_holder"]
        )
        total_desired = life_dividend + desired_indirect
        joint_paid = min(
            total_desired,
            max(0.0, life_core - 1.35 * life_minimum),
            max(0.0, life_actual - 1.8 * life_minimum),
            max(0.0, legal_l),
        )
        weight = joint_paid / total_desired if total_desired else 0.0
        life_dividend *= weight
        gross_indirect = desired_indirect * weight
        indirect_up = gross_indirect * assumptions["life_holder"]
        indirect_bank_cash -= indirect_up
        life_core -= life_dividend + gross_indirect
        life_actual -= life_dividend + gross_indirect
        legal_l -= life_dividend + gross_indirect
        retained_l -= life_dividend + gross_indirect
        declared = (
            life_dividend * life_share
            + pc_dividend * assumptions["p_and_c_group"]
            + bank_dividend * assumptions["bank_direct"]
            + indirect_up
            + other_dividend
        )
        injections = (
            life_injection * life_share
            + pc_injection * assumptions["p_and_c_group"]
            + bank_injection * assumptions["bank_group"]
            + strategic_investment
        )
        delayed = declared * assumptions["delay"] if year <= 2 else 0.0
        received = declared - delayed + receivable
        receivable = delayed
        redemption = 0.0
        conversion_equity = 0.0
        settlement_gain = 0.0
        if assumptions["convert"]:
            if year == 1:
                shares += assumptions[
                    "conversion_shares"
                ]  # Current contract plus future antidilution budget
                conversion_equity = (
                    conversion_carrying  # Q3 bonds + derivative removed; no new cash
                )
        else:
            if year == 1:
                redemption = assumptions.get("cash_settlement", usd_put_cny)
            if year == 2 and not assumptions.get("cash_settlement"):
                redemption = hkd_put_cny
            if redemption:
                carrying = (
                    conversion_carrying
                    if assumptions.get("cash_settlement")
                    else conversion_carrying
                    * redemption
                    / (usd_put_cny + hkd_put_cny)
                )
                settlement_gain = carrying - redemption
        parent_income = 0.025 * cash - 2.3 * scale - 0.035 * (parent_debt + new_debt)
        if year == 1 and not assumptions["convert"]:
            parent_income -= usd_put_cny * assumptions["bond_coupon_usd"]
        loan_runoff = (
            min(parent_debt, sum(assumptions["parent_rollover"]) / 5)
            if assumptions.get("loan_runoff") and year <= 5
            else 0.0
        )
        parent_debt -= loan_runoff
        cash += received + parent_income - injections - redemption - loan_runoff
        # Legal net income follows declared dividends, not collection of old receivable.
        legal += declared + parent_income + settlement_gain
        desired = (
            assumptions["target_dps"]
            * (1 + assumptions["dps_growth"]) ** (year - 1)
            * shares
            if year <= 5
            else max(0.0, received + parent_income - injections)
            + assumptions["release"]
            * max(0.0, cash - assumptions["liquid_buffer"] * scale)
        )
        finance = max(0.0, assumptions["liquid_buffer"] * scale - cash)
        # Recoverable financing uses parent bonds/loans, not invented equity. Subsequent
        # surplus first repays debt before discretionary shareholder distribution.
        cash += finance
        new_debt += finance
        repay = min(
            new_debt,
            max(
                0.0,
                cash
                - assumptions["liquid_buffer"] * scale
                - (desired if year <= 5 else 0.0),
            ),
        )
        cash -= repay
        new_debt -= repay
        div = min(
            max(0.0, desired),
            max(0.0, cash - assumptions["liquid_buffer"] * scale),
            max(0.0, legal),
        )
        cash -= div
        legal -= div
        profit = (
            life_profit * life_share
            + pc_profit * assumptions["p_and_c_group"]
            + bank_profit * assumptions["bank_group"]
            + other_profit
            + parent_income
            + settlement_gain
        )
        equity += profit - div + conversion_equity
        assert (
            abs(
                cash
                - (
                    opening_cash
                    + received
                    + parent_income
                    - injections
                    - redemption
                    - loan_runoff
                    + finance
                    - repay
                    - div
                )
            )
            < 1e-7
        )
        assert (
            abs(
                legal
                - (opening_legal + declared + parent_income + settlement_gain - div)
            )
            < 1e-7
        )
        assert abs(equity - (opening_eq + profit - div + conversion_equity)) < 1e-7
        assert (
            min(
                life_core / life_minimum - 1.35,
                life_actual / life_minimum - 1.8,
                pc_core / pc_minimum - 1.5,
                pc_actual / pc_minimum - 2.0,
                bank_cet1 / rwa - 0.095,
            )
            > -1e-9
        )
        assert min(cash, legal, div) > -1e-9
        assert new_debt < 30.0  # stressed refinancing budget capped at CNY30bn
        rows.append(
            dict(
                year=year,
                csm=csm,
                new_csm=new,
                csm_release=release,
                life_profit=life_profit,
                life_min=life_minimum,
                life_core=life_core,
                life_actual=life_actual,
                life_remit=life_dividend,
                pc_profit=pc_profit,
                pc_min=pc_minimum,
                pc_core=pc_core,
                pc_remit=pc_dividend,
                life_legal=legal_l,
                pc_legal=legal_p,
                bank_legal=legal_b,
                life_reserve=reserve_l,
                pc_reserve=reserve_p,
                bank_reserve=reserve_b,
                indirect_bank_cash=indirect_bank_cash,
                indirect_bank_up=indirect_up,
                indirect_bank_received=indirect_received,
                indirect_holder_statutory_income=holder_income,
                indirect_holder_reserve=holder_appropr,
                bank_profit=bank_profit,
                bank_common_equity=bank_common,
                bank_rwa=rwa,
                bank_cet1=bank_cet1,
                bank_remit=bank_dividend,
                other_equity=other_book,
                other_profit=other_profit,
                other_remit=other_dividend,
                strategic_investment=strategic_investment,
                group_profit=profit,
                parent_declared=declared,
                parent_received=received,
                parent_receivable=receivable,
                capital_injections=injections,
                parent_income=parent_income,
                parent_cash=cash,
                parent_legal=legal,
                normal_loan_repaid=loan_runoff,
                normal_parent_debt=parent_debt,
                redemption=redemption,
                settlement_gain=settlement_gain,
                new_borrowing=finance,
                debt_repaid=repay,
                extra_debt=new_debt,
                conversion_equity=conversion_equity,
                shares=shares,
                dividend=div,
                dps=div / shares,
                equity=equity,
            )
        )
    per_share = [payment["dps"] for payment in rows]
    tail = (
        per_share[-1]
        * (1 + assumptions["g"])
        / (assumptions["cost"] - assumptions["g"])
    )
    value = present(per_share, assumptions["cost"], tail)
    tv5 = present(per_share[5:], assumptions["cost"], tail)
    # Same ordinary-holder realizability bridge in residual-income form.
    # Opening book and conversion are not additive windfalls: use fully
    # converted opening book, then clean-surplus earnings and terminal book
    # subtraction. Terminal value is ONLY continuation of permitted dividends.
    initial_book = assumptions["group_equity"] + (
        conversion_carrying if assumptions["convert"] else 0.0
    )
    opening_book = initial_book
    residual = []
    for row in rows:
        clean_earnings = row["equity"] - opening_book + row["dividend"]
        residual.append(
            (clean_earnings - assumptions["cost"] * opening_book) / row["shares"]
        )
        opening_book = row["equity"]
    residual_value = initial_book / rows[0]["shares"] + present(
        residual, assumptions["cost"], tail - opening_book / rows[-1]["shares"]
    )
    assert abs(residual_value - value) < 1e-7
    return dict(
        realizable_residual_value=residual_value,
        residual_terminal_book_deduction=opening_book / rows[-1]["shares"],
        value=value,
        tv5=tv5,
        distributions=per_share[:5],
        tail80_pv=tail / (1 + assumptions["cost"]) ** len(rows),
        tv5_pv_share=tv5 / (1 + assumptions["cost"]) ** 5 / value,
        rows=rows,
        params=assumptions,
    )


def main():
    directory = Path(__file__).resolve().parent
    inputs = json.loads((directory / "2026-Q3-input.json").read_text())
    base = inputs["opening"] | inputs["base"]
    paths = {key: base | changes for key, changes in inputs["paths"].items()}
    cases = {name: projection(settings) for name, settings in paths.items()}
    auxiliary = {
        name: projection(paths[name] | {"ev_emergence": True})
        for name in ("base_low", "base_high")
    }
    sensitivity_changes = {
        "required_return_plus_1pt": {"cost": base["cost"] + 0.01},
        "bank_and_life_capital_growth_5pct": {
            "bank_rwa_growth": 0.05,
            "life_min_growth": 0.05,
        },
        "cap_remittance_at_initial_targets": {"transition": 0.0, "release": 0.0},
        "csm_open_minus_20bn": {"csm_open_estimate": base["csm_open_estimate"] - 20},
        "current_conversion_terms": {
            "conversion_shares": sum(base["convertibles_h_shares"])
        },
        "cash_put_at_par": {"convert": False},
        "full_market_cash_substitution_80bn": {
            "convert": False,
            "cash_settlement": 80.0,
        },
        "life_group_profit_share_92pct": {"life_group_proxy": 0.92},
    }
    sensitivity = {
        name: projection(base | changes)
        for name, changes in sensitivity_changes.items()
    }
    mid = cases["base"]
    assert math.isclose(present([10] * 5, 0.10, 100), 100, abs_tol=1e-9)
    # Uncollected subsidiary dividends reduce cash, preserve declared legal income.
    first = mid["rows"][0]
    delayed = projection(base | {"delay": 0.5})["rows"][0]
    assert math.isclose(
        first["parent_cash"] - delayed["parent_cash"],
        0.5 * first["parent_declared"],
        abs_tol=1e-8,
    )
    assert math.isclose(first["parent_legal"], delayed["parent_legal"], abs_tol=1e-8)
    for case in [*cases.values(), *auxiliary.values(), *sensitivity.values()]:
        assert math.isclose(
            present(case["distributions"], case["params"]["cost"], case["tv5"]),
            case["value"],
            abs_tol=1e-7,
        )
    for endpoint in ("base_low", "base_high"):
        assert all(
            abs(a - b) < 1e-9
            for a, b in zip(cases[endpoint]["distributions"], mid["distributions"])
        )
    names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    anchors = {n: round(cases[n]["value"], 2) for n in names}
    assert list(anchors.values()) == sorted(anchors.values())
    terminal = {key: round(cases["base_" + key]["tv5"], 2) for key in ("low", "high")}
    interval = {key: anchors["base_" + key] for key in ("low", "high")} | {
        "currency": "CNY"
    }
    notes = "结构性损伤永久降低新签、投资利差和银行回报。周期走弱在较低的正常经营假设上仅冲击前三年，两项下行均按两个回售日以现金还本。基准与上行按实物转股。全部为同一截止日的人民币普通股现值。"
    valuation_note = (
        f"主法按分部税后收益、监管与法人分配约束计算普通股现金。核心低高端股权成本{paths['base_low']['cost']:.0%}/{paths['base_high']['cost']:.0%}，"
        f"未来首年新业务CSM预算{paths['base_low']['new_csm']*10:.0f}—{paths['base_high']['new_csm']*10:.0f}亿元。"
        f"辅助精算利润经同一付款约束折现为{auxiliary['base_low']['value']:.2f}—{auxiliary['base_high']['value']:.2f}元；内含价值与CSM均不另加。"
    )
    return_note = (
        f"未来五个完整年度只列税前普通现金股息。按首年转股、完全稀释{mid['rows'][0]['shares']*10:.2f}亿股推算。"
        f"第五年分配后，以剩余保单和资本继续产生的现金折现，终值为{terminal['low']:.2f}—{terminal['high']:.2f}元。"
        "现金回售时保留原股数并扣本金；10月支付的已宣派中期股息不计入未来收益。"
    )
    fields = (
        "group_profit",
        "parent_declared",
        "parent_received",
        "capital_injections",
        "redemption",
        "dividend",
        "parent_cash",
        "parent_legal",
        "extra_debt",
        "shares",
    )

    def diagnostics(case):
        return dict(
            value=round(case["value"], 4),
            tv5=round(case["tv5"], 4),
            dps=[round(n, 4) for n in case["distributions"]],
            tv5_pv_share=round(case["tv5_pv_share"], 4),
            year_1={key: round(case["rows"][0][key], 4) for key in fields},
        )

    out = dict(
        symbol=inputs["symbol"],
        report_period=inputs["report_period"],
        information_cutoff=inputs["information_cutoff"],
        value_range=interval,
        valuation_note=valuation_note,
        return_model=dict(
            schema_version=1,
            method="annual_common_equity_irr_v1",
            currency="CNY",
            model_as_of=inputs["information_cutoff"],
            base_case_distributions_per_share=[
                round(n, 6) for n in mid["distributions"]
            ],
            base_case_terminal_equity_value_range_per_share={"year_5": terminal},
        ),
        return_model_note=return_note,
        scenarios={"currency": "CNY", **anchors, "horizon_note": notes},
        discount_rates={key: paths["base_" + key]["cost"] for key in ("low", "high")},
        ordinary_cash_units=inputs["units"],
        case_financials={k: diagnostics(c) for k, c in cases.items()},
        method_two_cny={k: round(c["value"], 2) for k, c in auxiliary.items()},
        base_five_year_bridges=[
            {k: round(row[k], 4) for k in fields} for row in mid["rows"][:5]
        ],
        sensitivities_cny={k: round(c["value"], 2) for k, c in sensitivity.items()},
    )
    (directory / "2026-Q3-output.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
