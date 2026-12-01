"""贵州茅台。用 python3 2026-Q3.py 读取同目录输入并重算输出，金额单位亿元。"""

import json
from math import isclose
from pathlib import Path

HOME_DIR = Path(__file__).resolve().parent


def pv(cash_flows, rate, terminal):
    """持有人年末收款，terminal 为最后一笔分红以后的剩余权益。"""
    value = terminal
    for cash in reversed(cash_flows):
        value = (value + cash) / (1 + rate)
    return value


def guarded_distribution(prior_profit, payout, statutory_pool, cash_capacity, floor):
    """限制股利，首年已经批准的中期股利含在全年分红中。"""
    assert floor <= min(statutory_pool, cash_capacity)
    return max(floor, min(prior_profit * payout, statutory_pool, cash_capacity))


def starting_values(f):
    shares = f["shares"] / 1e8
    sales = [
        current + (annual - prior) * (1 + growth)
        for annual, prior, current, growth in zip(
            f["fy25_product_sales"], f["nine_months_25"], f["nine_months_26"], f["fy26_q4_product_growth"]
        )
    ]
    q4_profit = f["fy25_q4_parent_income"] * (1 + f["fy26_q4_profit_growth"])
    liquid = sum(f["sep_liquid_assets"].values()) - sum(
        f[k] for k in ("sep_deposits", "sep_minority_equity", "lease_current", "lease_long",
                        "operating_cash_floor", "finance_cash_floor")
    )
    bridge = (q4_profit - f["q4_net_investment"]) * f["basis_days_after_quarter"] / f["q4_days"]
    return dict(shares=shares, product_sales=sales, earnings=f["nine_months_parent_income"] + q4_profit,
                september_liquid=liquid, cutoff_bridge=bridge, liquid=liquid + bridge, fund=f["sep_fund_book"])


def annual_case(f, case, rate, growth):
    start = starting_values(f)
    core, series = start["product_sales"]
    liquid, fund = start["liquid"], start["fund"]
    parent_cash = f["forecast_parent_net_cash_start"]
    legal_pool = f["parent_re_at_sep"]
    subsidiary_pool = f["estimated_transferable_subsidiary_reserve"]
    prior_profit = start["earnings"]
    shares = start["shares"]
    income = []
    investments = []
    flows = []
    liquid_history = []
    upstream_history = []
    project_budget = sum(budget * (1 - invested) for budget, invested in f["major_projects_budget_and_invested_fraction"])
    net_fixed_investment = sum(case["capex"]) - sum(case["depreciation"])
    remaining_project = max(0, project_budget * case["project_completion_fraction"] - net_fixed_investment)
    core1, core5, series1, series5 = case["margin_year1_year5"]
    for year in range(1, 11):
        if year <= 5:
            ix = year - 1
            core_growth, series_growth = case["core_growth"][ix], case["series_growth"][ix]
            core_margin = core1 + (core5 - core1) * ix / 4
            series_margin = series1 + (series5 - series1) * ix / 4
            investment = case["capex"][ix] - case["depreciation"][ix] + case["working_capital"][ix]
        else:
            mix = (year - 5) / 5
            core_growth = case["core_growth"][-1] * (1 - mix) + growth * mix
            series_growth = case["series_growth"][-1] * (1 - mix) + growth * mix
            core_margin, series_margin = core5, series5
        core *= 1 + core_growth
        series *= 1 + series_growth
        op = core * core_margin + series * series_margin
        if year > 5:
            required_steady = op * growth / case["steady_incremental_return"]
            investment = investments[4] * (1 - mix) + required_steady * mix
            if year <= 9:
                # 过渡期前四年为尚未完成的项目保留工程款，同时支付正常周转增量。
                transitional_working = case["working_capital"][-1] * (1 - mix)
                investment = max(investment, transitional_working + remaining_project / 4)

        interest = liquid * f["net_cash_yield"]
        profit = op + interest
        free_cash = profit - investment
        call = f["fund_calls"][year - 1] if year <= len(f["fund_calls"]) else 0
        # 单体现金是集团金融资产的一部分，用作分配上限，不加进财富。
        parent_own, upstream = (op * part for part in case["parent_cash_parts"])
        parent_cash += parent_own + upstream - call
        # 现金来源为扣投入后的本部营业及已上划利润，作为可累积分配能力的保守近似。
        reserve_rate = f["appropriation_rate"]
        subsidiary_pool += (op - parent_own) * (1 - reserve_rate) - upstream
        assert subsidiary_pool >= -1e-8
        legal_pool += (parent_own + upstream) * (1 - reserve_rate)
        capacity = min(liquid + free_cash - call, parent_cash - f["forecast_parent_liquid_reserve"])
        payout = max(.75, case["ordinary_payout"]) if year == 1 else case["ordinary_payout"]
        approved = shares * f["dividend_announced"] if year == 1 else 0
        dividend = guarded_distribution(prior_profit, payout, legal_pool, capacity, approved)
        opening_assets = liquid + fund
        fund += call
        liquid += free_cash - call - dividend
        parent_cash -= dividend
        legal_pool -= dividend
        assert isclose(liquid + fund, opening_assets + free_cash - dividend, abs_tol=1e-7)
        assert min(legal_pool, liquid, parent_cash - f["forecast_parent_liquid_reserve"]) >= -1e-8
        if year == 1:
            assert dividend + 1e-8 >= .75 * start["earnings"]
        income.append(op)
        investments.append(investment)
        flows.append(dividend / shares)
        liquid_history.append(liquid)
        upstream_history.append(upstream)
        prior_profit = profit

    # 稳态资本回报决定永续留存。第10年经营价值只收经营现金，不带金融资产利息。
    steady_payout = min(1 - growth / case["steady_incremental_return"], case.get("terminal_payout_cap", 1))
    steady_fcf = income[-1] * (1 + growth) * steady_payout
    operating_terminal = steady_fcf / (rate - growth)
    delay = case["surplus_delay_years"]
    # 财务公司准备金已预留；子公司未披露的期初可上划利润按零计。
    # 先由子公司宣派，再由母公司决定分配；后者金额还受单体现金/法定利润约束。
    total_surplus = liquid + fund * case["fund_recovery"]
    releasable = min(total_surplus, parent_cash - f["forecast_parent_liquid_reserve"] + subsidiary_pool,
                     legal_pool + subsidiary_pool * (1 - reserve_rate))
    releasable = max(0, releasable)
    residual = total_surplus - releasable
    # 未能说明本金如何合法转出的部分只收低息，不给本金返还；基金不假设额外收益。
    realized_pv = releasable / (1 + rate) ** delay
    liquid_interest = min(liquid, releasable) * f["net_cash_yield"]
    realized_pv += pv([liquid_interest] * delay, rate, 0)
    locked_interest_pv = max(0, liquid - releasable) * f["net_cash_yield"] / rate
    terminal10 = (operating_terminal + realized_pv + locked_interest_pv) / shares
    terminal5 = pv(flows[5:], rate, terminal10)
    value = pv(flows[:5], rate, terminal5)
    assert isclose(value, pv(flows, rate, terminal10), abs_tol=1e-8)
    incremental_capital = sum(investments[1:5])
    return dict(value=value, terminal5=terminal5, flows=flows[:5], terminal_weight=terminal5 / (1 + rate)**5 / value,
                year10_financial_assets=total_surplus, year10_releasable=releasable, year10_locked=residual,
                major_project_tail_after_y5=remaining_project,
                y1_parent_op_cash=income[0] * case["parent_cash_parts"][0], y1_upstream=upstream_history[0],
                y1_operating_income=income[0], y5_operating_income=income[4], y5_financial_assets=liquid_history[4]+fund,
                y1_to_y5_incremental_capital=incremental_capital,
                incremental_operating_return=(income[4] - income[0]) / incremental_capital)


def calculate(doc):
    f, cases = doc["facts_and_bridge"], doc["scenarios"]
    start = starting_values(f)
    rows = {}
    for name, case in cases.items():
        rows[name] = [annual_case(f, case, r, g) for r, g in zip(case["discount_rates"], case["steady_growth"])]
    low, high = rows["base"]
    assert low["flows"] == high["flows"]
    values = {
        "structural_bear": round(rows["structural_bear"][0]["value"], 2),
        "cyclical_bear": round(rows["cyclical_bear"][0]["value"], 2),
        "base_low": round(low["value"], 2),
        "base_high": round(high["value"], 2),
        "bull": round(rows["bull"][0]["value"], 2),
    }
    assert list(values.values()) == sorted(values.values()) and all(v > 0 for v in values.values())
    # 独立用年度实际销量、单位收入与产品毛利率正常化，估计经营利润倍数。
    a = doc["secondary"]
    gross = 0
    for volume, sales, v_factor, p_factor, margin in zip(f["fy25_volumes_tonnes"], f["fy25_product_sales"],
            a["normal_volume_vs_fy25"], a["net_realization_vs_fy25"], f["fy25_gross_margins"]):
        normal_volume = volume * v_factor
        normal_unit_price = (sales / volume) * p_factor
        gross += normal_volume * normal_unit_price * margin
    normal_op = gross * a["gross_to_parent_operating_profit"]
    financial_assets = start["liquid"] + start["fund"]
    secondary_values = [(normal_op * m + financial_assets) / start["shares"] for m in a["operating_multiples"]]
    # 同一正式函数的手算特例：年付8元，8%永续，每股价值100；已批准分红不与末期重复。
    assert isclose(pv([8]*5, .08, 100), 100, abs_tol=1e-9)
    assert guarded_distribution(80, .8, 100, 60, 25) == 60
    assert guarded_distribution(80, .8, 100, 90, 25) == 64
    sensitivities = {}
    case = cases["base"]
    r, g = sum(case["discount_rates"])/2, sum(case["steady_growth"])/2
    sensitivities["midpoint_cash_assumptions"] = round(annual_case(f, case, r, g)["value"],2)
    sensitivities["unverified_opening_subsidiary_reserve_500"] = round(annual_case({**f, "estimated_transferable_subsidiary_reserve":500}, case, r, g)["value"],2)
    sensitivities["steady_payout_limited_to_79pct"] = round(annual_case(f, {**case, "terminal_payout_cap": .79}, r, g)["value"],2)
    sensitivities["discount_up_one_point"] = round(annual_case(f, case, r+.01, g)["value"],2)
    sensitivities["ten_more_years_to_access_surplus"] = round(annual_case(f, {**case,"surplus_delay_years":case["surplus_delay_years"]+10}, r, g)["value"],2)
    sensitivities["core_margin_down_three_points"] = round(annual_case(f, {**case,"margin_year1_year5":[v-.03 if i<2 else v for i,v in enumerate(case["margin_year1_year5"])]}, r, g)["value"],2)
    def short(row):
        return {k: round(v, 4) for k, v in row.items() if k not in ("value","terminal5","flows")}
    return {
        "symbol":doc["symbol"],"report_period":doc["report_period"],"information_cutoff":doc["information_cutoff"],
        "valuation_note": doc["valuation_note"], "return_model_note": doc["return_model_note"],
        "value_range":{"low":values["base_low"],"high":values["base_high"],"currency":"CNY"},
        "return_model":{"schema_version":1,"method":"annual_common_equity_irr_v1","currency":"CNY","model_as_of":doc["information_cutoff"],
            "base_case_distributions_per_share":[round(v,2) for v in low["flows"]],
            "base_case_terminal_equity_value_range_per_share":{"year_5":{"low":round(low["terminal5"],2),"high":round(high["terminal5"],2)}}},
        "scenarios":{"currency":"CNY",**values,"horizon_note":"四条路径同时改变两类酒收入、利润率、必要投入、股利支付与留存资金可取回时间。基准两端使用同一前五年经营路径。"},
        "opening_bridge":start,"base_case_checks":{"low":short(low),"high":short(high)},
        "case_dividends":{k:[round(v,2) for v in s[0]["flows"]] for k,s in rows.items()},
        "secondary":{"normal_operating_income":round(normal_op,2),"range":[round(v,2) for v in secondary_values]},
        "sensitivities":sensitivities
    }


if __name__ == "__main__":
    inputs = json.loads((HOME_DIR / "2026-Q3-input.json").read_text())
    result = calculate(inputs)
    (HOME_DIR / "2026-Q3-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
