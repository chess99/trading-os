"""紫金矿业有限矿山现金模型。运行 python 2026-Q3.py，输出位于本文件旁。"""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / "2026-Q3-input.json").read_text())
FIN = DATA["finance"]
YEARS = 40


def pv(payments, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(payments, 1))


def opening():
    """从9月合并表到代表年度期初。两笔债券的账面债务替换为面值。"""
    f = FIN
    parent_debt = sum(f["parent_debt"])
    bonds = [amount * f["usd"] for amount in f["cb_usd"]]
    project_debt = (sum(f["group_debt"]) - parent_debt - f["cb_book_proxy"]) * f[
        "project_debt_attribution"
    ]
    jv_claim = (sum(f["jv_usd_debt"]) - f["jv_usd_cash"]) * f["usd"] * f["jv_holding"] - f[
        "jv_zi_claim_cny"
    ]
    target_net_cash = (
        f["chifeng_cash"] - sum(f["chifeng_debt"]) + f["chifeng_issue_net_hkd"] * f["hkd"]
    ) * f["chifeng_stake"]
    purchase = f["chifeng_a_payment"] + f["chifeng_hk_shares"] * f["chifeng_hk_price"] * f["hkd"]
    parent_cash = (
        f["parent_cash"]
        + f["parent_share_q4_cash"]
        - f["repurchase_paid"]
        + f["staff_price"] * f["staff_shares"]
    )
    sub_cash = (
        (f["issuer_cash_equiv"] - f["parent_cash"]) * f["cash_attribution"]
        + f["ordinary_equity_q4cash"]
        - f["parent_share_q4_cash"]
        - purchase
        + target_net_cash
    )
    assets = (
        sum(f["financial_assets"]) * f["financial_attribution"]
        + f["nonmodeled_associates"]
        - f["derivative_net_liability"]
        - f["chifeng_previous_holding"]
    )
    return dict(
        parent_cash=parent_cash,
        sub_cash=sub_cash,
        parent_debt=parent_debt,
        project_debt=project_debt + jv_claim,
        cb=bonds,
        financial_assets=assets,
        purchase=purchase,
        target_net_cash=target_net_cash,
        jv_claim=jv_claim,
        net_claim=parent_debt + project_debt + jv_claim + sum(bonds) - parent_cash - sub_cash,
    )


def operations(path, tail_price=1):
    """控股与合营项目以最终经济权益计入。销售成本含折旧，现金扣实际维持和发展支出。"""
    mines = DATA["mines"]
    stock = {m["name"]: m["recoverable"] * (0.85 if m["metal"] == "li" else 1) for m in mines}
    increments = {m["name"]: 0.0 for m in mines}
    wassa_remaining = (240000 - 213807.41) * 0.0000311034768
    rows = []
    for year in range(1, YEARS + 1):
        inflation = 1.015 ** (year - 1)
        price = path["price_first"][year - 1] if year <= 5 else path["tail"] * tail_price
        volume = path["volume_first"][year - 1] if year <= 5 else path["volume_tail"]
        cost_factor = path["unit_cost"] if not path.get("recovery") or year <= 3 else 1
        capital_factor = path["growth"] if not path.get("recovery") or year <= 3 else 1
        out = dict.fromkeys(
            (
                "profit",
                "da",
                "sustaining",
                "development",
                "wc",
                "cu",
                "au",
                "li",
                "kamoa",
                "chifeng",
                "revenue",
            ),
            0.0,
        )
        for m in mines:
            name, metal, stake = m["name"], m["metal"], m["stake"]
            plan = m["output"][year - 1] if year <= 5 else m["output"][-1] * 0.995 ** (year - 5)
            if name == "卡莫阿直接":
                plan = min(plan * volume, 450)
            else:
                plan *= volume
            quantity = min(plan, stock[name]) if year <= m["years"] else 0
            stock[name] -= quantity
            unit = 1000 if metal == "au" else 1_000_000
            unit_price = DATA["metal_prices"][metal] * price * inflation
            revenue = quantity * unit_price / unit
            expense = (
                quantity
                * m["cost_including_da"]
                * inflation
                * 1.003 ** (year - 1)
                * cost_factor
                / unit
            )
            depreciation = quantity * m["da"] * inflation / unit
            sustain = quantity * m["sustaining"] * inflation * cost_factor / unit
            develop = m["growth"][year - 1] * capital_factor if year <= 5 else 0
            # La Arena开工后固定付款已包括在第4年支出，合同金额不随建造成本变化。
            if name == "阿瑞那二期" and year == 4:
                develop += 0.35 * (1 - capital_factor)
            pretax = revenue * (1 - path["royalty"]) - expense
            profit = pretax - max(0, pretax) * path["tax"]
            if name == "赤峰矿山":
                wassa = quantity * 0.35
                phase_one = min(wassa, wassa_remaining / 0.105)
                wassa_remaining = max(0, wassa_remaining - phase_one * 0.105)
                concession = (
                    (phase_one * 0.105 * 0.8 + (wassa - phase_one) * 0.055 * 0.7)
                    * unit_price
                    / 1000
                )
                profit -= concession * FIN["chifeng_stake"] * 0.62 * 0.90 / stake
                out["chifeng"] = quantity * stake
            if name == "卡莫阿直接":
                out["kamoa"] = quantity * stake
            wc = revenue * 0.015 if year <= 5 else 0
            increments[name] += wc
            if quantity > 0 and (stock[name] <= 1e-8 or year == m["years"]):
                wc -= increments[name] * 0.98
                increments[name] = 0
            for key, amount in (
                (metal, quantity),
                ("profit", profit),
                ("da", depreciation),
                ("sustaining", sustain),
                ("development", develop),
                ("wc", wc),
                ("revenue", revenue),
            ):
                out[key] += amount * stake
        # 有色副产品等按税后利润汇总，已扣武里蒂卡银流权益；不重复计卡莫阿硫酸。
        other_fade = 1 if year <= 5 else max(0, (26 - year) / 21)
        other_profit = (8 + 0.5 * min(year - 1, 4)) * other_fade * inflation * price
        overhead = 7.5 * inflation * (1 if year <= 5 else max(0.15, (41 - year) / 36))
        out["profit"] += other_profit - overhead
        out["development"] += (1.8 if year <= 5 else 0.6) * other_fade * inflation * capital_factor
        out["fcf"] = out["profit"] + out["da"] - out["sustaining"] - out["development"] - out["wc"]
        rows.append(out)
    return rows


def payment(parent_cash, reserve, retained, desired):
    """持有人现金须同时满足子公司上划、母公司现金与可分配利润约束。"""
    return max(0, min(parent_cash - reserve, retained, desired))


def finance(path, ops, conversion):
    o = opening()
    f = FIN
    parent, sub = o["parent_cash"], o["sub_cash"]
    parent_debt, project_debt = o["parent_debt"], o["project_debt"]
    bonds = list(o["cb"])
    # 未来激励库存股最终过户，保守按全部发行股份承担经济成本，不预记未来认购款。
    shares = f["issued"] + f["option_shares"]
    statutory = f["surplus"]
    retained = f["parent_retained"]
    rows = []
    asset = o["financial_assets"]
    closure = 8.0 * 1.015 ** (YEARS - 1)
    for year, op in enumerate(ops, 1):
        previous = parent + sub - parent_debt - project_debt - sum(bonds)
        converted_face = 0
        interest = (
            parent_debt * path["interest"]
            + project_debt * (path["interest"] + 0.009)
            + sum(bond * f["cb_coupons"][j] for j, bond in enumerate(bonds))
        )
        deposit = (parent + sub) * 0.012
        direct = min(2, max(0, 0.05 * op["profit"]))
        local_interest = interest - parent_debt * path["interest"]
        parent_result = direct - parent_debt * path["interest"] + parent * 0.012
        sub_profit = op["profit"] - direct - local_interest + sub * 0.012
        parent += parent_result
        sub += op["fcf"] - direct - local_interest + sub * 0.012
        proceeds = f["option_shares"] * f["option_price"] if year == 1 else 0
        staff_budget = (f["repurchase_budget"] - f["repurchase_paid"]) if year == 1 else 0
        parent += proceeds - staff_budget
        realization = 0
        if year == 3:
            realization = asset * 0.97
            sub += realization
            asset = 0
        if year in (3, 5):
            k = 0 if year == 3 else 1
            # 转换时消灭本金并发行H股，否则债券以普通借款再融资，后续以余现偿清。
            if conversion[k]:
                shares += f["cb_shares"][k]
                converted_face = bonds[k]
            else:
                project_debt += bonds[k]
            bonds[k] = 0
        # 先给矿山留下周转及闭矿资金，境外子公司没有无条件上划义务。
        sub_floor = (
            15 if year <= 30 else max(3.0, closure + sum(max(0, -r["fcf"]) for r in ops[year:]))
        )
        extra = (
            max(0, sub - sub_floor - project_debt - sum(bonds)) * 0.65
            if year > 5 and year % 3 == 0
            else 0
        )
        declaration = min(max(0, sub - sub_floor), max(0, sub_profit) * path["remit"] + extra)
        leakage = declaration * 0.03
        sub -= declaration
        parent += declaration - leakage
        parent_profit = parent_result + declaration - leakage
        provision = min(
            max(0, retained + parent_profit) * 0.10,
            max(0, parent_profit) * 0.10,
            max(0, 0.5 * shares * 0.1 - statutory),
        )
        statutory += provision
        retained += parent_profit - provision
        desired = max(0, op["profit"] - interest + deposit - leakage) * (
            path["dividend"] if year <= 5 else path["tail_dividend"]
        )
        if (
            path.get("structural")
            and year > 5
            and parent + sub - parent_debt - project_debt - sum(bonds) < closure + 20
        ):
            desired = 0
        if (
            year > 5
            and not path.get("structural")
            and parent_debt + project_debt + sum(bonds) < 1e-9
        ):
            desired += extra * 0.97
        # 新借款只填补项目最低现金及到期债务，不能为达到分红目标融资。
        new_parent = max(0, 3.0 - parent)
        new_sub = max(0, sub_floor - sub)
        parent += new_parent
        sub += new_sub
        parent_debt += new_parent
        project_debt += new_sub
        assert parent_debt + project_debt + sum(bonds) <= 210, "超出情景融资容量"
        debt_service = parent_debt / (YEARS - year + 1) if year > 5 else 0
        dividend = payment(parent, 3.0 + debt_service, retained, desired)
        retained -= dividend
        parent -= dividend
        repayment = min(parent_debt, max(0, parent - 3))
        parent -= repayment
        parent_debt -= repayment
        repayment = min(project_debt, max(0, sub - sub_floor))
        sub -= repayment
        project_debt -= repayment
        net = parent + sub - parent_debt - project_debt - sum(bonds)
        change = (
            op["fcf"]
            - interest
            + deposit
            - leakage
            + proceeds
            - staff_budget
            + realization
            + converted_face
            - dividend
        )
        assert abs(net - previous - change) < 1e-7 and retained >= -1e-7
        rows.append(
            dict(
                shares=shares,
                dps=dividend / shares,
                dividend=dividend,
                upstream=declaration - leakage,
                interest=interest,
                net_debt=-net,
                retained=retained,
                profit=op["profit"] - interest + deposit - leakage,
            )
        )
    final = parent + sub + asset - closure - parent_debt - project_debt - sum(bonds)
    assert final >= 0, "退出时债权人不能全额受偿"
    flows = [r["dps"] for r in rows] + [0, final / shares]
    return rows, flows


def run_case(path, rate, tail_price=1, locked=None):
    ops = operations(path, tail_price)
    # 各到期节点选择两种资本状态中对债券持有人有利的一项。两笔先比较后到期债券。
    conversions = [False, False]
    if locked is None:
        for k, year in ((1, 5), (0, 3)):
            conversions[k] = True
            _, possible = finance(path, ops, conversions)
            conversion_value = FIN["cb_shares"][k] * (
                possible[year - 1] + pv(possible[year:], rate)
            )
            conversions[k] = conversion_value > FIN["cb_usd"][k] * FIN["usd"]
    else:
        conversions = locked
    rows, flows = finance(path, ops, conversions)
    value = pv(flows, rate)
    terminal = pv(flows[5:], rate)
    assert abs(value - pv(flows[:5], rate) - terminal / (1 + rate) ** 5) < 1e-9
    return dict(
        pv=value,
        y5=terminal,
        terminal_fraction=terminal / (1 + rate) ** 5 / value,
        conversion=conversions,
        dps=flows[:5],
        financing=rows[:5],
        mining=ops[:5],
        discount_rate=rate,
    )


def residual_income(roe, years, rate, conversion):
    """净资产年增2%；盈利减留存形成股利。超额ROE衰减完毕后以普通股账面值退出。"""
    book = (
        FIN["group_parent_equity"]
        - FIN["cb_equity"]
        + 14.0
        + FIN["option_price"] * FIN["option_shares"]
        + FIN["staff_price"] * FIN["staff_shares"]
        - FIN["repurchase_budget"]
    )
    shares = FIN["issued"] + FIN["option_shares"]
    payouts = []
    for year in range(1, years + 1):
        if year in (3, 5):
            k = 0 if year == 3 else 1
            if conversion[k]:
                book += FIN["cb_usd"][k] * FIN["usd"]
                shares += FIN["cb_shares"][k]
        earned_roe = rate + (roe - rate) * (1 - (year - 1) / years)
        payouts.append(book * (earned_roe - 0.02) / shares)
        book *= 1.02
    payouts[-1] += book / shares
    return pv(payouts, rate)


def compact(value):
    """保留足以独立复算的精度，消除不同 Python 版本的浮点求和尾差。"""
    if isinstance(value, float):
        return round(value, 9)
    if isinstance(value, list):
        return [compact(item) for item in value]
    if isinstance(value, dict):
        return {key: compact(item) for key, item in value.items()}
    return value


def main():
    assert abs(pv([11, 12.1], 0.1) - 20) < 1e-10
    assert payment(12, 3, 6, 8) == 6
    paths = DATA["scenarios"]
    base = run_case(paths["base"], paths["base"]["discount"])
    low, high = [
        run_case(
            paths["base"], rate, paths["base"]["terminal_price_multipliers"][j], base["conversion"]
        )
        for j, rate in enumerate(paths["base"]["terminal_rates"])
    ]
    cases = {
        k: run_case(paths[k], paths[k]["discount"]) for k in ("structural", "cyclical", "bull")
    }
    assert low["dps"] == base["dps"] == high["dps"]
    cases.update(base=base, low=low, high=high)
    v = {"low": round(low["pv"], 2), "high": round(high["pv"], 2), "currency": "CNY"}
    note = (
        "各情景按2027—2031年实际股利及剩余矿山寿命现金折现。"
        "结构受损持续压低回收与上划，周期低谷第三年后修复，乐观增产需要新增工程资本。"
    )
    scenario = dict(
        currency="CNY",
        structural_bear=round(cases["structural"]["pv"], 2),
        cyclical_bear=round(cases["cyclical"]["pv"], 2),
        base_low=v["low"],
        base_high=v["high"],
        bull=round(cases["bull"]["pv"], 2),
        horizon_note=note,
    )
    assert list(scenario.values())[1:6] == sorted(list(scenario.values())[1:6])
    model = dict(
        schema_version=1,
        method="annual_common_equity_irr_v1",
        currency="CNY",
        model_as_of=DATA["as_of"],
        base_case_distributions_per_share=[round(x, 6) for x in base["dps"]],
        base_case_terminal_equity_value_range_per_share={
            "year_5": {"low": round(low["y5"], 6), "high": round(high["y5"], 6)}
        },
    )
    # 交叉检查保持相同核心资本状态；若将来转股，净权益同时加入本金、分母加入股份。
    secondary = [
        residual_income(0.18, 16, 0.10, base["conversion"]),
        residual_income(0.22, 20, 0.09, base["conversion"]),
    ]
    sensitivity = {}
    for metal, change in (("au", 100), ("cu", 10000)):
        DATA["metal_prices"][metal] -= change
        sensitivity[metal + "_down"] = round(run_case(paths["base"], 0.095)["pv"], 3)
        DATA["metal_prices"][metal] += change
    sensitivity["cb2029_alternative"] = round(
        run_case(paths["base"], 0.095, locked=[not base["conversion"][0], False])["pv"], 3
    )
    for label, delta in (("q4_owner_cash_zero", -12), ("q4_owner_cash_plus6", 6)):
        FIN["ordinary_equity_q4cash"] += delta
        sensitivity[label] = round(run_case(paths["base"], 0.095)["pv"], 3)
        FIN["ordinary_equity_q4cash"] -= delta
    for label, mod in (("remittance_down", {"remit": 0.50}), ("growth_capex_up", {"growth": 1.25})):
        sensitivity[label] = round(run_case(dict(paths["base"], **mod), 0.095)["pv"], 3)
    result = dict(
        symbol=DATA["symbol"],
        report_period=DATA["report_period"],
        value_range=v,
        return_model=model,
        scenarios=scenario,
        valuation_note="主方法按有限经济寿命折现逐矿穿透权益对应的普通股分配。核心两端的股权折现率为10%和9%，第六年起金属净实现价围绕同一中枢上下浮动4%。辅助以账面普通股权益和有限超额ROE交叉核验。",
        return_model_note="2027—2031年矿山先支付维持、发展、融资及当地留存，再经母公司现金与法定利润约束派息。两端首五年股利一致，第五年终值分别折现剩余矿年及清偿后的本金。A股按人民币普通股税前列示，激励回购的净注销为零。",
        opening_bridge=opening(),
        pb_roe=secondary,
        sensitivities=sensitivity,
        paths={
            k: {x: y for x, y in c.items() if x not in ("financing", "mining")}
            for k, c in cases.items()
        },
        base_five_years=[
            dict(year=2027 + i, **o, after_finance=base["financing"][i])
            for i, o in enumerate(base["mining"])
        ],
    )
    (HERE / "2026-Q3-output.json").write_text(
        json.dumps(compact(result), ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
