"""国电南瑞。用同目录 -input.json 复算，写出 -output.json。金额为亿元。"""

import json
from math import isclose
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent


def opening_balance(facts, assumptions):
    common_share = facts["q3_parent_book_equity"] / (
        facts["q3_parent_book_equity"] + facts["q3_minority_book_equity"]
    )
    deposits = sum(facts[key] for key in (
        "h1_current_maturing_deposits", "h1_other_current_deposits", "h1_noncurrent_deposits"
    ))
    liquid = (facts["q3_cash_equivalents"] + facts["q3_trading_financial_assets"]
              + deposits * assumptions["deposit_recognition"])
    obligations = sum(facts["q3_debt_and_leases"]) + facts["q3_long_payables"] + facts["q3_dividends_payable"]
    earmarked = assumptions["earmarked_cash_at_q3"]
    common_cash = common_share * (liquid - obligations - assumptions["q3_operating_cash_reserve"] - earmarked)
    post_quarter_payment = facts["plan_spent_at_oct31"] - facts["plan_spent_at_q3"]
    remaining_budget = facts["plan_ceiling"] - facts["plan_spent_at_oct31"]
    booked = post_quarter_payment + remaining_budget + facts["restricted_share_refund"]
    q4_profit = assumptions["q4_sales_estimate"] * assumptions["q4_operating_parent_margin"]
    stub_cash = (q4_profit * assumptions["q4_profit_share_by_cutoff"]
                 + assumptions["pre_cutoff_working_capital_release"] - assumptions["pre_cutoff_common_net_investment"])
    return {
        "common_fraction": common_share, "earmarked_cash": earmarked, "gross_liquid": liquid, "obligations": obligations,
        "post_quarter_payment": post_quarter_payment, "balance_of_repurchase_plan": remaining_budget,
        "incentive_cash_with_refund": booked, "stub_cash": stub_cash,
        "common_cash": common_cash - booked + stub_cash,
        "sales_reference": facts["q3_cumulative_sales"] + assumptions["q4_sales_estimate"],
        "payout_earnings_reference": facts["q3_cumulative_parent_profit"] + q4_profit
    }


def present_value(payments, terminal, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(payments, 1)) + terminal / (1 + rate) ** len(payments)


def value_path(config, case, bridge):
    facts = config["facts"]
    shares = facts["issued_shares"]
    own = bridge["common_fraction"]
    net_yield = config["opening"]["interest_net"]
    r, g = case["discount"], case["long_growth"]
    assert r > g >= 0
    funds = bridge["common_cash"]
    earmarked = bridge["earmarked_cash"]
    project_schedule = config["opening"]["earmarked_annual_project_use"]
    sales = bridge["sales_reference"]
    prior_target = case["payout"] * bridge["payout_earnings_reference"]
    prior_interim = facts["h1_dividend_paid_september"]
    reserve = facts["parent_statutory_reserve_h1"]
    # 九月已发股利大于六月母公司留存，期初不预认未披露的新宣派。
    parent_retained = 0.0
    dividends, earnings, liquidity, net_capital = [], [], [], []

    for year in range(1, 11):
        # Y6 至 Y10 逐步达到成熟业务的经营增速和利润率。
        step = max(year - 5, 0) / 5
        if year <= 5:
            growth = case["growth"][year - 1]
            margin = case["margin"][year - 1]
            stock_change = case["extra_working"][year - 1]
            extra_plant = case["extra_net_plant"][year - 1]
        else:
            growth = case["growth"][-1] * (1 - step) + g * step
            margin = case["margin"][-1] * (1 - step) + case["long_margin"] * step
            stock_change = extra_plant = 0
        added_sales = sales * growth
        sales += added_sales
        # 维持性购建与相应折摊相抵。净扩产不因收入下降自动变现。
        investment = own * (
            added_sales * (case["incremental_working"] + case["incremental_cash"])
            + max(0, added_sales) * case["incremental_fixed"] + stock_change + extra_plant
        )
        operating_profit = sales * margin
        profit = operating_profit + funds * net_yield
        # 募投资金留在专户，只可按预算支付合资格的实际购建。
        plant_addition = max(0, added_sales) * case["incremental_fixed"] + extra_plant
        use = min(earmarked, plant_addition, project_schedule[year - 1]) if year <= len(project_schedule) else 0.0
        prior_earmarked = earmarked
        earmarked -= use
        cash_generated = profit - investment + own * use
        cash_before_payment = funds + cash_generated
        payout = case["payout"] * (1 - step) + case["parent_cash_mature"] * step
        annual_target = profit * payout
        interim = annual_target * 0.25
        parent_profit = profit * (case["parent_legal"] * (1 - step) + max(case["parent_legal"], case["parent_cash_mature"]) * step)
        appropriation = min(max(shares * 0.5 - reserve, 0), max(parent_profit, 0) * 0.1)
        reserve += appropriation
        legal_capacity = parent_retained + parent_profit - appropriation
        remittance_capacity = profit * (case["parent_cash"] * (1 - step) + case["parent_cash_mature"] * step)
        dividend = max(0, min(prior_target - prior_interim + interim, cash_before_payment,
                              legal_capacity, remittance_capacity))
        parent_retained = legal_capacity - dividend
        closing = cash_before_payment - dividend
        assert parent_retained >= -1e-9 and 0 <= reserve <= shares / 2 + 1e-9
        assert closing >= 0 and isclose(closing + dividend, funds + cash_generated)
        assert isclose(closing + dividend + own * earmarked,
                       funds + profit - investment + own * prior_earmarked)
        funds = closing
        dividends.append(dividend / shares)
        earnings.append(operating_profit)
        liquidity.append(funds)
        net_capital.append(investment)
        prior_target, prior_interim = annual_target, interim

    # 到期时的账户余款与第11年以后的经营现金分开，资金收益仅计其等待期间。
    assert abs(earmarked) < 1e-8
    lag_factor = ((1 + net_yield) / (1 + r)) ** case["remittance_lag"]
    steady_investment = own * sales * g * sum(case[k] for k in ("incremental_working", "incremental_cash", "incremental_fixed"))
    steady_free_cash = sales * (1 + g) * case["long_margin"] - steady_investment
    terminal10 = (funds + steady_free_cash / (r - g)) * lag_factor / shares
    terminal5 = present_value(dividends[5:], terminal10, r)
    value = present_value(dividends[:5], terminal5, r)
    assert isclose(value, present_value(dividends, terminal10, r))
    assert min(dividends + [steady_free_cash, value]) >= 0

    pe_low, pe_high = config["auxiliary_year5_pe"]
    cross = [
        present_value(dividends[:5], (earnings[4] * multiple + liquidity[4] * lag_factor) / shares, r)
        for multiple in (pe_low, pe_high)
    ]
    return {
        "present_value": value, "distributions": dividends[:5], "terminal_year5": terminal5,
        "terminal_year5_pv_fraction": terminal5 / (1 + r) ** 5 / value,
        "terminal_year10_pv_fraction": terminal10 / (1 + r) ** 10 / value,
        "year5_operating_common_profit": earnings[4], "year5_common_cash": liquidity[4],
        "year1_to_year5_incremental_return": (earnings[4] - earnings[0]) / sum(net_capital[1:5]) if sum(net_capital[1:5]) else None,
        "net_capital_investment_year1_to_5": net_capital[:5], "auxiliary": cross
    }


def calculate(config):
    # 手算：两年每年派 11，第二年另付 121；折现 10%，现值 10+9.0909+100。
    assert isclose(present_value([11, 11], 121, 0.1), 10 + 11 / 1.21 + 100)
    bridge = opening_balance(config["facts"], config["opening"])
    cases = config["cases"]
    # 用同一经营和支付函数检验：零增长、无再投资与滞留、每年付清10，资本成本10%，价值100。
    flat = cases["base"] | {
        "growth": [0] * 5, "margin": [0.1] * 5, "extra_working": [0] * 5, "extra_net_plant": [0] * 5,
        "long_growth": 0, "long_margin": 0.1, "discount": 0.1, "payout": 1, "parent_legal": 1,
        "parent_cash": 1, "parent_cash_mature": 1, "remittance_lag": 0,
    }
    test_config = config | {"facts": {"issued_shares": 1, "h1_dividend_paid_september": 2.5,
                                      "parent_statutory_reserve_h1": 0.5}}
    check = value_path(test_config, flat, {"common_cash": 0, "common_fraction": 1, "earmarked_cash": 0,
                                         "sales_reference": 100, "payout_earnings_reference": 10})
    assert isclose(check["present_value"], 100) and check["distributions"] == [10] * 5
    paths = {key: value_path(config, case, bridge) for key, case in cases.items()}
    for key, override in config["base_endpoints"].items():
        paths["base_" + key] = value_path(config, cases["base"] | override, bridge)
    low, high = paths["base_low"], paths["base_high"]
    assert low["distributions"] == high["distributions"] == paths["base"]["distributions"]
    order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    values = [paths[name]["present_value"] for name in order]
    assert values == sorted(values)
    horizon = "结构受损、阶段延期、基准交付、较乐观复制四条路径共用期初现金与稀释股本。锚点为截至资料日的经济现值，第五年终值另计。"
    scenarios = {key: round(paths[key]["present_value"], 2) for key in order}
    base = paths["base"]
    stress = cases["base"] | {"margin": [v - 0.01 for v in cases["base"]["margin"]],
                              "long_margin": cases["base"]["long_margin"] - 0.01}
    sensitivity = {
        "归母经营利润率永久少1个百分点": stress,
        "增量销售周转资本多10个百分点": cases["base"] | {"incremental_working": cases["base"]["incremental_working"] + 0.1},
        "稳态上划再迟两年": cases["base"] | {"remittance_lag": cases["base"]["remittance_lag"] + 2}
    }
    return {
        "symbol": config["symbol"], "report_period": config["period"],
        "value_range": {"low": scenarios["base_low"], "high": scenarios["base_high"], "currency": "CNY"},
        "scenarios": {"currency": "CNY", **scenarios, "horizon_note": horizon},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": config["cutoff"], "base_case_distributions_per_share": [round(value, 4) for value in base["distributions"]],
            "base_case_terminal_equity_value_range_per_share": {"year_5": {
                "low": round(low["terminal_year5"], 4), "high": round(high["terminal_year5"], 4)
            }}
        },
        "return_model_note": "年度分配含上年末期和当年中期红利，受母公司可分利润、上划现金和集团归母资金三项限制。五年末普通股价值含后续五年过渡分配、扣增长再投资的持续经营价值及只计一次的留存资金。按80.32亿股完全稀释，不计激励库存股增厚。",
        "opening_bridge_100m_CNY": {key: round(value, 4) for key, value in bridge.items()},
        "sensitivity_CNY": {key: round(value_path(config, scenario, bridge)["present_value"], 2)
                            for key, scenario in sensitivity.items()},
        "case_diagnostics": {name: {key: [round(x, 4) for x in value] if isinstance(value, list) else round(value, 4)
                                    for key, value in path.items()} for name, path in paths.items()}
    }


if __name__ == "__main__":
    config = json.loads((DIRECTORY / "2026-Q3-input.json").read_text())
    target = DIRECTORY / "2026-Q3-output.json"
    target.write_text(json.dumps(calculate(config), ensure_ascii=False, indent=2) + "\n")
