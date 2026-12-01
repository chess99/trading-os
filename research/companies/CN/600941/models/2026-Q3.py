"""中国移动2026年三季报。python 2026-Q3.py 从同目录输入重算简明结果，仅依赖标准库。"""

import json
from copy import deepcopy
from pathlib import Path


def present_value(payments, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(payments, 1))


def opening(inputs):
    shares = inputs["shares"]
    issued = shares["a"] + shares["hk"] - shares["treasury"]
    diluted = issued + sum(count for count, _ in shares["options"])
    fx = shares["hkd_cny"]
    october = shares["october_exercise_cash_hkd"] * fx
    exercise = sum(count * strike * fx for count, strike in shares["options"])
    pool = (
        sum(inputs["financial_assets"].values())
        - sum(inputs["obligations"].values())
        + october
        + exercise
    )
    equity = inputs["equity_q3_cas"] + october + exercise
    return diluted, dict(
        pool=pool, parent_cash=0.0, parent_reserve=0.0, receivable=0.0, equity=equity
    )


def distribute(
    balance,
    operating_profit,
    operating_cash,
    associate_profit,
    associate_cash,
    fund_yield,
    payout,
    upstream,
    delay,
    parent_cost,
):
    # 经营利润已含母公司费用。上划仅限法律上可宣派部分；实际结算还受子公司现金约束。
    financial_income = balance["pool"] * fund_yield
    cash_added = operating_cash + associate_cash + financial_income
    group_funds = balance["pool"] + cash_added
    common_profit = operating_profit + associate_profit + financial_income
    target = max(0.0, common_profit * payout)
    legal_income = max(0.0, operating_profit * upstream + financial_income + associate_cash)
    # 按拟付款需要向子公司提取，期初留存、已宣未收和当期利润分开。
    declared = min(legal_income, max(0.0, target + parent_cost - balance["parent_reserve"]))
    receivable = balance["receivable"] + declared
    received = min(
        balance["receivable"] + (1 - delay) * declared,
        max(0.0, group_funds - balance["parent_cash"] + parent_cost),
    )
    cash = balance["parent_cash"] + received - parent_cost
    reserve = balance["parent_reserve"] + declared - parent_cost
    dividend = max(0.0, min(target, group_funds, reserve, cash))
    next_balance = dict(
        pool=group_funds - dividend,
        parent_cash=cash - dividend,
        parent_reserve=reserve - dividend,
        receivable=receivable - received,
        equity=balance["equity"] + common_profit - dividend,
    )
    assert min(next_balance.values()) >= -1e-5
    assert next_balance["parent_cash"] <= next_balance["pool"] + 1e-5
    assert abs(
        next_balance["parent_reserve"] - next_balance["parent_cash"] - next_balance["receivable"]
    ) < 1e-5 * max(1.0, target)
    return next_balance, dict(
        common_profit=common_profit,
        financial_income=financial_income,
        dividend=dividend,
        parent_declared=declared,
        parent_received=received,
    )


def project(inputs, case):
    shares, balance = opening(inputs)
    results = []
    net_additional_capital = 0.0
    for i in range(5):
        ebit = (
            case["network"][i] * case["network_margin"][i]
            + case["compute"][i] * case["compute_margin"][i]
            + case["intelligent"][i] * inputs["intelligent_margin"]
            + case["other"][i] * inputs["other_margin"]
            - inputs["central_cost"]
        )
        operating_profit = (ebit - inputs["lease_interest"]) * (
            1 - inputs["normalized_tax"]
        ) - inputs["minority_profit"]
        operating_cash = (
            operating_profit
            + case["depreciation"][i]
            - case["capex"][i]
            - case["principal"][i]
            - case["wc"][i]
        )
        # 固定资本净投入排除使用权折旧；租赁在利润和现金端分别扣除利息和本金。
        net_additional_capital += (
            case["capex"][i] - case["depreciation"][i] + case["rou"][i] + case["wc"][i]
        )
        balance, row = distribute(
            balance,
            operating_profit,
            operating_cash,
            inputs["associate_income"][i],
            inputs["associate_dividends"][i],
            case["fund_yield"],
            case["payout"][i],
            case["upstream"][i],
            case["delayed"][i],
            inputs["parent_cost_in_operating_expenses"],
        )
        results.append(
            {
                **row,
                **balance,
                "operating_profit": operating_profit,
                "operating_cash": operating_cash,
                "capex": case["capex"][i],
                "net_added_capital": net_additional_capital,
                "dps": row["dividend"] / shares,
            }
        )
    return results, balance


def value(inputs, case, endpoint, periods=500):
    rate, growth, marginal_return = endpoint
    assert rate > growth >= 0 and marginal_return > growth
    shares, _ = opening(inputs)
    years, balance = project(inputs, case)
    last = years[-1]
    terminal_payments = []
    for t in range(1, periods + 1):
        scale = (1 + growth) ** t
        op = last["operating_profit"] * scale
        # Y6—10逐步达到可持续的净投入率和联营实收股利率。
        weight = min(t / 5, 1.0)
        op_cash = scale * (
            last["operating_cash"] * (1 - weight)
            + last["operating_profit"] * (1 - growth / marginal_return) * weight
        )
        assoc = inputs["associate_income"][-1] * scale
        assoc_cash = scale * (
            (1 - weight) * inputs["associate_dividends"][-1]
            + weight * inputs["associate_income"][-1] * 0.45
        )
        balance, row = distribute(
            balance,
            op,
            op_cash,
            assoc,
            assoc_cash,
            case["fund_yield"],
            case["permanent_payout"],
            case["upstream"][-1],
            0.0,
            inputs["parent_cost_in_operating_expenses"] * scale,
        )
        terminal_payments.append(row["dividend"] / shares)
    terminal = present_value(terminal_payments, rate)
    current = present_value([row["dps"] for row in years], rate) + terminal / (1 + rate) ** 5
    return dict(
        current=current,
        terminal=terminal,
        terminal_fraction=terminal / (1 + rate) ** 5 / current,
        years=years,
    )


def math_checks():
    assert abs(present_value([10, 11], 0.1) - (10 / 1.1 + 11 / 1.21)) < 1e-12
    start = dict(pool=10.0, parent_cash=0.0, parent_reserve=0.0, receivable=0.0, equity=100.0)
    first, row = distribute(start, 10.0, 8.0, 0.0, 0.0, 0.0, 0.8, 1.0, 0.25, 0.0)
    assert row["dividend"] == 6 and first["receivable"] == 2 and first["pool"] == 12
    second, row = distribute(first, 10.0, 8.0, 0.0, 0.0, 0.0, 0.8, 1.0, 0.0, 0.0)
    assert row["dividend"] == 8 and second["receivable"] == 0 and second["equity"] == 106
    # 下一年期初网络资产零增长、每年收付10元，10%折现率对应永续100元。
    assert abs(present_value([10.0] * 500, 0.1) - 100) < 1e-8


def calculate(inputs):
    math_checks()
    cases = inputs["scenarios"]
    base = cases["base"]
    low = value(inputs, base, inputs["core"]["low"])
    high = value(inputs, base, inputs["core"]["high"])
    paths = {name: value(inputs, case, case["risk"]) for name, case in cases.items()}
    for case, endpoint, original in [
        (base, inputs["core"]["low"], low),
        (base, inputs["core"]["high"], high),
        *[(case, case["risk"], paths[name]) for name, case in cases.items()],
    ]:
        assert abs(value(inputs, case, endpoint, 400)["current"] - original["current"]) < 0.0001
    symbol = inputs["symbol"]
    currency = "HKD" if symbol.startswith("HK:") else "CNY"
    divisor = inputs["shares"]["hkd_cny"] if currency == "HKD" else 1.0

    def convert(x, precision=2):
        return round(x / divisor, precision)

    anchors = [
        convert(paths["structural_bear"]["current"]),
        convert(paths["cyclical_bear"]["current"]),
        convert(low["current"]),
        convert(high["current"]),
        convert(paths["bull"]["current"]),
    ]
    assert anchors == sorted(anchors) and anchors[0] > 0
    value_range = dict(low=anchors[2], high=anchors[3], currency=currency)
    horizon = (
        "截止日起五年显性派息，第六至十年向可持续再投资率过渡，以同一普通"
        "股口径折现；弱周期保留网络客户，结构受损时通信净价、云利润和可上"
        "划比例持续下移。"
    )
    names = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    scenarios = {name: anchors[index] for index, name in enumerate(names)}
    scenarios.update(currency=currency, horizon_note=horizon)
    dividends = [convert(row["dps"], 4) for row in low["years"]]
    terminals = dict(year_5=dict(low=convert(low["terminal"]), high=convert(high["terminal"])))
    model = dict(
        schema_version=1,
        method="annual_common_equity_irr_v1",
        currency=currency,
        model_as_of=inputs["information_cutoff"],
        base_case_distributions_per_share=dividends,
        base_case_terminal_equity_value_range_per_share=terminals,
    )
    for label in ("low", "high"):
        rate = inputs["core"][label][0]
        assert (
            abs(
                present_value(dividends, rate)
                + terminals["year_5"][label] / (1 + rate) ** 5
                - value_range[label]
            )
            < 0.012
        )
    shares, balance = opening(inputs)
    normal_profit = (
        inputs["reference"]["ttm_profit"] + sum(row["common_profit"] for row in low["years"][:2])
    ) / 3
    secondary = [convert(normal_profit * multiple / shares) for multiple in inputs["pe"]]
    five = low["years"]
    incremental_return = (five[-1]["operating_profit"] - five[0]["operating_profit"]) / (
        five[-1]["net_added_capital"] - five[0]["net_added_capital"]
    )
    sensitivity = deepcopy(base)
    sensitivity["capex"] = [x + 10 for x in base["capex"]]
    capex_sensitivity = convert(
        value(inputs, sensitivity, base["risk"])["current"] - paths["base"]["current"]
    )
    valuation_note = (
        "基准用受子公司依法上划、母公司到账及集团现金约束的普通股股息折现"
        "，低高端分别取9%及8%折现率；以正常化归母盈利的10—12倍核"
        "对，金融及联营权益只计一次。"
    )
    return_note = (
        "五个连续十二个月的税前普通股现金分配，按2027—2031年经营"
        "预算近似。已付中期股息排除；按全部已授期权行权后221.15亿股"
        "及匹配的行权资金计算。第五年末价值含后续可分配经营现金及金融收益"
        "，长期80%派付预算受集团资金和母公司实际收款约束。"
    )
    if currency == "HKD":
        return_note += (
            " 香港每股按一股普通股及1港元兑0.85603元人民币换算；港股"
            "通个人综合28%红利税仅适用于现金股息。"
        )
    return dict(
        symbol=symbol,
        report_period="2026-Q3",
        value_range=value_range,
        valuation_note=valuation_note,
        return_model=model,
        return_model_note=return_note,
        scenarios=scenarios,
        secondary_value=secondary,
        auxiliary_normalized_profit_cny_bn=round(normal_profit, 3),
        diluted_shares_bn=round(shares, 9),
        opening_financial_pool_cny_bn=round(balance["pool"], 3),
        base_years_cny_bn=[{k: round(v, 4) for k, v in row.items()} for row in five],
        term_value_fraction=[
            round(low["terminal_fraction"], 4),
            round(high["terminal_fraction"], 4),
        ],
        scenarios_audit={
            name: dict(
                year1_dps=convert(p["years"][0]["dps"]),
                year5_dps=convert(p["years"][-1]["dps"]),
                terminal=convert(p["terminal"]),
                year5_pool_cny_bn=round(p["years"][-1]["pool"], 2),
            )
            for name, p in paths.items()
        },
        incremental_operating_return_y1_to_y5=round(incremental_return, 4),
        value_change_plus_10bn_capex_five_years=capex_sensitivity,
    )


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    inputs = json.loads((folder / "2026-Q3-input.json").read_text())
    result = calculate(inputs)
    (folder / "2026-Q3-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
