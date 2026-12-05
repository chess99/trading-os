"""金山办公：分部经营、分配预算与普通股折现。标准库；直接运行生成同目录结果。"""
import argparse
from copy import deepcopy
import json
from pathlib import Path


def forecast_segments(facts, assumptions):
    """用三项已披露分部同比反推上年九个月，其他业务按合并差额。"""
    prior_nine = [
        h / (1 + a) + q / (1 + b)
        for h, q, a, b in zip(
            facts["h1_26_segments"], facts["q3_26_segments"],
            facts["h1_26_growth_first_three"], facts["q3_26_growth_first_three"]
        )
    ]
    prior_nine.append(facts["nine_month_25_revenue"] - sum(prior_nine))
    return [
        h + q + (fy - nine) * (1 + g)
        for h, q, fy, nine, g in zip(
            facts["h1_26_segments"], facts["q3_26_segments"],
            facts["fy25_segments"], prior_nine, assumptions["fy26_q4_segment_growth"]
        )
    ]


def opening_financial_assets(facts):
    return (facts["q3_cash_equivalents"] + facts["q3_liquid_investments"]
            + facts["q3_maturing_deposits"] + facts["q3_other_current"]
            - facts["h1_nondeposit_current"] + facts["q3_other_noncurrent"]
            - facts["h1_nondeposit_noncurrent"])


def prepare(assumptions, case):
    p = deepcopy(assumptions)
    p.update(case)
    growth = p["base_growth"]
    margin = p["base_nopat_margins"]
    for i, values in enumerate(case.get("first_growth", [])):
        growth[i][:len(values)] = values
    initial_margins = case.get("first_margins", [])
    margin[:len(initial_margins)] = initial_margins
    for t in range(10):
        for rates in growth:
            rates[t] += case.get("all_growth_shift", 0)
            if t >= 5:
                rates[t] += case.get("later_growth_shift", 0)
        margin[t] += case.get("all_margin_shift", 0)
        if t >= 5:
            margin[t] += case.get("later_margin_shift", 0)
    return p


def simulate(facts, assumptions, case):
    p = prepare(assumptions, case)
    segments = forecast_segments(facts, p)
    revenue = sum(segments)
    reserve = revenue * p["operating_cash_ratio"]
    oct_spend = facts["oct_repurchase_cost"] - facts["sep_repurchase_cost"]
    group_free = opening_financial_assets(facts) - oct_spend - reserve
    parent_cash = p["parent_cash_open_before_oct_buyback"] - oct_spend
    sub_cash = group_free - parent_cash
    parent_legal = p["parent_legal_open"]
    sub_legal = 0.0  # 未披露的期初子公司可分配利润，不借用来保证分配。
    parent_reserve = facts["h1_parent_reserve"]
    shares = facts["q3_issued"] - facts["oct_treasury"]
    treasury = facts["oct_treasury"]
    issued = facts["q3_issued"]
    book = facts["q3_common_book"] - oct_spend
    parent_share = p["parent_own_earnings_share"]
    fund_value = facts["q3_associates"]
    years = []
    for t in range(1, p["financial_years"] + 1):
        open_free = parent_cash + sub_cash
        prev_reserve = reserve
        segments = [
            s * (1 + (rates[t - 1] if t <= 10 else p["mature_growth"]))
            for s, rates in zip(segments, p["base_growth"])
        ]
        revenue = sum(segments)
        operating_profit = revenue * p["base_nopat_margins"][min(9, t - 1)]
        reserve = revenue * p["operating_cash_ratio"]
        net_capex = revenue * p["net_capex_to_revenue"]
        op_cash = operating_profit - net_capex - (reserve - prev_reserve)
        parent_interest = (parent_cash + prev_reserve * parent_share) * p["cash_yield_after_tax"]
        sub_interest = (sub_cash + prev_reserve * (1 - parent_share)) * p["cash_yield_after_tax"]
        interest = parent_interest + sub_interest

        fund_receipt = fund_book_change = 0.0
        if t == p["fund_sale_year"]:
            receipt = fund_value * p["fund_recovery"]
            tax = min(facts["q3_deferred_tax_liability"],
                      max(0, receipt - p["identified_fund_cost"]) * p["tax_rate_on_fund_gain"])
            fund_receipt = receipt - tax
            fund_book_change = fund_receipt - fund_value + facts["q3_deferred_tax_liability"]
        # 基金本金转为现金，只有相对账面税后净值的变化影响留存利润。
        fund_parent = p["fund_parent_fraction"]
        parent_profit = operating_profit * parent_share + parent_interest + fund_book_change * fund_parent
        sub_profit = operating_profit * (1 - parent_share) + sub_interest + fund_book_change * (1 - fund_parent)
        parent_cash += op_cash * parent_share + parent_interest + fund_receipt * fund_parent
        sub_cash += op_cash * (1 - parent_share) + sub_interest + fund_receipt * (1 - fund_parent)
        sub_legal += sub_profit

        spend = shares_bought = 0.0
        if t == 1:
            spend = facts["buyback_minimum"] - facts["oct_repurchase_cost"]
            shares_bought = p["future_repurchase_shares"]
            parent_cash -= spend
            shares -= shares_bought
            treasury += shares_bought
        vested = proceeds = 0.0
        if t <= len(p["grants_if_vested"]):
            vested = p["grants_if_vested"][t - 1] * p.get("vest_fraction", 1.0)
            proceeds = p["grant_cash_if_vested"] * vested / sum(p["grants_if_vested"])
            parent_cash += proceeds
            shares += vested
            from_treasury = min(treasury, vested)
            treasury -= from_treasury
            issued += vested - from_treasury

        # 进入成熟期后每年释放一部分有来源利润及可用现金支持的留存。
        maturity = min(max((t - p["ramp_start"] + 1) / 5, 0), 1)
        upstream = p["near_upstream"] + maturity * (p["mature_upstream"] - p["near_upstream"])
        payout = p["near_payout"] + maturity * (p["mature_payout"] - p["near_payout"])
        sub_capacity = max(0, sub_legal - p["sub_profit_buffer"] * max(sub_profit, 0))
        declared = min(max(sub_cash, 0), sub_capacity,
                       upstream * max(sub_profit, 0) + maturity * sub_capacity / p["release_years"])
        sub_legal -= declared
        sub_cash -= declared
        parent_cash += declared
        reserve_add = min(max(issued / 2 - parent_reserve, 0),
                          0.1 * max(0, parent_profit + declared + min(parent_legal, 0)))
        parent_reserve += reserve_add
        parent_legal += parent_profit + declared - reserve_add

        group_before_dividend = parent_cash + sub_cash
        target = max(0, operating_profit + interest) * payout
        target += maturity * max(0, group_before_dividend) / p["release_years"]
        dividend = min(target, max(0, parent_cash - p["parent_cash_floor"]),
                       max(0, parent_legal), max(0, group_before_dividend))
        parent_cash -= dividend
        parent_legal -= dividend
        book += operating_profit + interest + fund_book_change + proceeds - spend - dividend

        end_free = parent_cash + sub_cash
        change = op_cash + interest + fund_receipt + proceeds - spend - dividend
        assert abs(end_free - open_free - change) < 1e-5
        assert abs(issued - treasury - shares) < 1e-8
        assert min(parent_cash, sub_cash, dividend, treasury) >= -1e-7
        years.append(dict(revenue=revenue, op_profit=operating_profit, op_cash=op_cash,
                          reserve=reserve, net_capex=net_capex, dividends=dividend,
                          dps=dividend/shares, interest=interest, parent_profit=parent_profit,
                          upstream=declared, parent_legal=parent_legal, group_liquid=end_free+reserve,
                          book=book, shares=shares))
    return years


def present_value(payments, rate):
    return sum(value / (1 + rate)**year for year, value in enumerate(payments, 1))


def holder_value(rows, rate):
    # 第五年末权益仅含其后实际可支付股利。保留近五年与远期价值的一致视角。
    dividends = [row["dps"] for row in rows]
    terminal = present_value(dividends[5:], rate)
    early_value = present_value(dividends[:5], rate)
    later_value = terminal / (1 + rate)**5
    assert abs(present_value(dividends, rate) - (early_value + later_value)) < 1e-7
    return early_value + later_value, terminal, later_value / (early_value + later_value)


def normalized_book_value(rows, roe, growth_after_ten, rate, book_growth):
    """辅助法：期初普通股净资产×正常整体ROE，保留增长所需账面资本。"""
    book_per_share = rows[4]["book"] / rows[4]["shares"]
    payments = []
    for growth in book_growth:
        payments.append(book_per_share * (roe - growth))
        book_per_share *= 1 + growth
    terminal_ten = book_per_share * (roe - growth_after_ten) / (rate - growth_after_ten)
    year_five = present_value(payments, rate) + terminal_ten / (1+rate)**5
    return present_value([row["dps"] for row in rows[:5]], rate) + year_five / (1+rate)**5


def calculate(data):
    h, p, cases = data["historical"], data["forecasts"], data["cases"]
    runs = {name:simulate(h, p, case) for name, case in cases.items()}
    values = {name:holder_value(rows, cases[name]["discount"]) for name, rows in runs.items()}
    low, high = [round(values[k][0], 2) for k in ("base_low", "base_high")]
    base = runs["base_low"][:5]
    assert base == runs["base_high"][:5]
    assert abs(present_value([11, 12.1], 0.1) - 20) < 1e-10
    assert abs(normalized_book_value([{"book":100,"shares":1,"dps":10}]*5, .10, 0, .10, [0]*5)-100) < 1e-9
    assert abs(holder_value([{"dps":10}]*200, .1)[0]-100) < 1e-5
    order = ["structural_bear","cyclical_bear","base_low","base_high","bull"]
    assert [values[k][0] for k in order] == sorted(v[0] for v in values.values())
    horizon = "均为资料日的一股人民币价值。个人付费、机构交付、现金储备、上划与激励随情景变化；基准两端共享前五年股利，由后续经营及分配差异和折现率形成。"
    scenarios = {"currency":"CNY", **{k:round(values[k][0], 2) for k in order}, "horizon_note":horizon}
    dist = [round(row["dps"], 6) for row in base]
    terminal = {k:round(values["base_"+k][1], 4) for k in ("low", "high")}
    residual = p["residual_income"]
    alternate = []
    for endpoint in ("low", "high"):
        alt = normalized_book_value(base, residual["roe_"+endpoint], residual["g_"+endpoint],
                                    residual["r_"+endpoint+"_value"], residual["book_growth"])
        alternate.append(round(alt, 2))
    sensitivity = {}
    for name, override in [
        ("late_margins_minus_2pp", {"later_margin_shift": -0.02}),
        ("without_mature_release", {"mature_payout":p["near_payout"],"mature_upstream":p["near_upstream"],"release_years":1e12}),
        ("without_portfolio_premium", {"fund_recovery":12/h["q3_associates"]}),
    ]:
        central = dict(discount=0.0985)
        central.update(override)
        sensitivity[name] = round(holder_value(simulate(h,p,central),central["discount"])[0], 2)
    centre = dict(discount=.0985)
    sensitivity["central"] = round(holder_value(simulate(h,p,centre),.0985)[0], 2)
    y0 = sum(forecast_segments(h,p))
    for row in base:
        assert row["op_cash"] <= row["op_profit"]
    incremental = sum((row["revenue"]-base[0]["revenue"])*.50 + row["net_capex"]
                      for row in base[1:]) + base[-1]["reserve"]-base[0]["reserve"]
    valuation_note = (f"主法按经营、基金、资金上划及母公司分配预算折现，后续分配折回第五年再分别以10.4%和9.3%折到资料日，得每股{low:.2f}—{high:.2f}元。"
                      f"整体正常化ROE与账面再投资交叉检验为{alternate[0]:.2f}—{alternate[1]:.2f}元。")
    return_note = ("五年实际持有人现金采用预计普通股股利。集团先留研发、云资源、实施及经营流动性，子公司须产生新利润并上划，母公司分红受未分配利润及现金制约。"
                   f"第五年末剩余股利价值为每股{terminal['low']:.2f}—{terminal['high']:.2f}元；基准期末完全稀释约{base[-1]['shares']:.3f}亿股，回购用于激励。")
    return {"symbol":data["symbol"],"report_period":data["report_period"],"information_cutoff":data["as_of"],
            "value_range":{"low":low,"high":high,"currency":"CNY"},
            "return_model":{"schema_version":1,"method":"annual_common_equity_irr_v1","currency":"CNY",
                "model_as_of":data["as_of"],"base_case_distributions_per_share":dist,
                "base_case_terminal_equity_value_range_per_share":{"year_5":terminal}},
            "scenarios":scenarios,"valuation_note":valuation_note,"return_model_note":return_note,
            "diagnostics":{"forecast_fy26_revenue":round(y0,4),"money_units":"亿元",
                "pre_oct_financial_assets":round(opening_financial_assets(h),4),
                "year1_to_5":[{k:round(v,4) for k,v in row.items()} for row in base],
                "y1_to_y5_incremental_budget":round(incremental,3),
                "y1_to_y5_incremental_profit_over_budget":round((base[4]["op_profit"]-base[0]["op_profit"])/incremental,4),
                "secondary_value_range":alternate,"sensitivity_per_share":sensitivity,
                "scenario_audit":{k:{"discount":cases[k]["discount"],"terminal_pv_share":round(values[k][2],4),
                    "y5_revenue":round(runs[k][4]["revenue"],2),"y5_op_profit":round(runs[k][4]["op_profit"],2),
                    "y5_dps":round(runs[k][4]["dps"],3),"y5_shares":round(runs[k][4]["shares"],6)} for k in order}}}


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=folder/"2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=folder/"2026-Q3-output.json")
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
