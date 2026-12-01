"""云南白药普通股现金分配、上海医药持股和期末流动资产。运行 python 2026-Q3.py。"""
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
INPUT = HERE / "2026-Q3-input.json"
OUTPUT = HERE / "2026-Q3-output.json"


def present_value(distributions, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(distributions, 1)) + terminal / (1 + rate) ** len(distributions)


def opening_liquidity(facts, case):
    funded_claims = sum(facts[key] for key in ("short_debt", "current_maturity", "long_debt", "noncurrent_lease"))
    return (facts["cash_equivalent"] + facts["trading_assets"] * case["trade_asset_recovery"]
            - funded_claims - facts["minority_equity"] - case["working_cash"])


def operating_earnings(industrial, trade, industrial_margin, trade_margin, selling_rate, case, assumptions, tax):
    gross = industrial * industrial_margin + trade * trade_margin
    other_costs = (industrial + trade) * (assumptions["overhead_share_of_sales"] + case["loss_to_sales"])
    return (gross - industrial * selling_rate - other_costs) * (1 - tax) - assumptions["minority_annual"]


def project(facts, a, case):
    # 金额均为亿元。母公司流动性是集团资金的子集，只用于约束外付。
    industrial, trade = a["industrial_revenue_start"], a["trade_revenue_start"]
    excess = opening_liquidity(facts, case)
    legal = facts["parent_undistributed_h1"] - facts["special_dividend_paid"]
    treasury = 0.0
    shares = facts["shares"] / 1e8
    stake = facts["sph_book_common"] * facts["sh_sph"] / facts["sph_total_shares"]
    stake_dividend = sum(facts["sph_last_two_dividends_per_share"]) * facts["sh_sph"] / 1e8 * case["sph_cash_factor"]
    stake_profit = a["sph_first_year_profit"] * case["terminal_sph_roe"] / 0.066
    rows = []
    for year in range(5):
        old_industrial, old_trade = industrial, trade
        industrial *= (1 + case["volume"][year]) * (1 + case["price_mix"][year])
        trade *= 1 + case["trade_growth"][year]
        # 第五个周年期含2030年12月及其后11个月，续期尚未获准。
        tax = a["tax"] if year < 4 else (a["tax"] + a["tax_after_2030"] * 11) / 12
        core = operating_earnings(industrial, trade, case["industrial_margin"][year], case["trade_margin"],
                                  case["selling_to_industry"][year], case, a, tax)
        # 收入收缩时不预设库存和坏账按账面收回。
        extra_capital = (max(industrial - old_industrial, 0) * case["industrial_capital_per_added_sales"]
                         + max(trade - old_trade, 0) * case["trade_capital_per_added_sales"])
        core_cash = core - a["maintenance_net_of_nonlease_depreciation"] - extra_capital
        group_cash = core_cash + stake_dividend
        upstream = case["subsidiary_declarations"] * industrial / a["industrial_revenue_start"]
        parent_cash = core_cash * a["parent_core_share"] + upstream * case["parent_settlement_share"] + stake_dividend
        parent_profit = core * a["parent_core_share"] + upstream + stake_profit
        target = case["target_payout"] * max(0, core + stake_profit)
        paid = max(0, min(target, treasury + parent_cash, legal + parent_profit - a["parent_legal_buffer"], excess + group_cash))
        previous_excess = excess
        legal += parent_profit - paid
        treasury += parent_cash - paid
        excess += group_cash - paid
        stake += stake_profit - stake_dividend
        assert isclose(previous_excess + group_cash, excess + paid, abs_tol=1e-8)
        assert min(treasury, excess, legal - a["parent_legal_buffer"]) > -1e-8
        rows.append(dict(core=core, industrial=industrial, trade=trade, incremental_capital=extra_capital,
                         core_cash=core_cash, group_cash=group_cash, associate_profit=stake_profit,
                         associate_dividend=stake_dividend, parent_cash=parent_cash, parent_profit=parent_profit,
                         payout=paid, closing_excess=excess, legal_balance=legal, parent_liquid_balance=treasury))
        stake_profit *= 1 + case["sph_growth"]
        stake_dividend *= 1 + case["sph_growth"]

    g = case["terminal_core_growth"]
    year6_capital = g * (industrial * case["industrial_capital_per_added_sales"] + trade * case["trade_capital_per_added_sales"])
    stable_core = operating_earnings(industrial, trade, case["industrial_margin"][-1], case["trade_margin"],
                                     case["selling_to_industry"][-1], case, a, a["tax_after_2030"])
    year6_cash = (stable_core - a["maintenance_net_of_nonlease_depreciation"]) * (1 + g) - year6_capital
    year6_upstream_cap = year6_cash * a["parent_core_share"] + upstream * (1 + g) * case["parent_settlement_share"]
    year6_distributable = min(year6_cash * case["terminal_transfer"], year6_upstream_cap)
    # 清算系数只作用于累计结余，代表可上划现值；未把结余的利息另作经营收益。
    realizable_cash = excess * case["liquidation_fraction"]
    sh_growth = min(a["sph_terminal_growth"], case["sph_growth"])
    sh_value = stake * (case["terminal_sph_roe"] - sh_growth) / (case["sph_required"] - sh_growth)
    distributions = [row["payout"] / shares for row in rows]
    endpoints = []
    for rate in sorted(set(case["discount"]), reverse=True):
        # 永续期不能上划的新增经营结余仍有普通股价值，按五年延迟及同一回收率计。
        deferred_cash = max(0, year6_cash - year6_distributable) * case["liquidation_fraction"] / (1 + rate) ** 5
        core_value = (year6_distributable + deferred_cash) / (rate - g)
        terminal = (core_value + sh_value + realizable_cash) / shares
        value = present_value(distributions, terminal, rate)
        endpoints.append(dict(rate=rate, value=value, terminal=terminal, core_terminal=core_value,
                              stake_terminal=sh_value, group_cash_terminal=realizable_cash,
                              terminal_pv_share=terminal / (1 + rate) ** 5 / value))
    return rows, distributions, endpoints


def trailing(values):
    annual, current, previous = values
    return annual + current - previous


def build(data):
    f, a = data["facts"], data["calibration"]
    archive = {}
    shares = f["shares"] / 1e8
    for name, case in data["cases"].items():
        rows, dividends, ends = project(f, a, case)
        archive[name] = {
            "opening_excess": round(opening_liquidity(f, case), 3),
            "dividends": [round(amount, 4) for amount in dividends],
            "years": [{k: round(v, 3) for k, v in row.items()} for row in rows],
            "endpoints": [{k: round(v, 5) for k, v in end.items()} for end in ends]
        }
    base = archive["base"]
    bounds = [round(endpoint["value"], 2) for endpoint in base["endpoints"]]
    terminal = [round(endpoint["terminal"], 2) for endpoint in base["endpoints"]]
    # 第二法从扣非TTM利润剥离联营及存款利息，单列持股收益权与可实现结余。
    base_case = data["cases"]["base"]
    owner_profit = (trailing(f["ttm_adjusted_profit_components"]) - trailing(f["ttm_equity_method_components"])
                    - trailing(f["ttm_deposit_interest_components"]) * (1 - a["tax"]))
    second = [(owner_profit * core_multiple + a["sph_first_year_profit"] * sh_multiple
               + base["opening_excess"] * base_case["liquidation_fraction"]) / shares
              for core_multiple, sh_multiple in zip(a["core_crosscheck_pe"], a["sph_crosscheck_pe"])]
    scenarios = {key: round(archive[key]["endpoints"][0]["value"], 2) for key in ("structural_bear", "cyclical_bear", "bull")}
    assert 0 <= scenarios["structural_bear"] <= scenarios["cyclical_bear"] <= bounds[0] <= bounds[1] <= scenarios["bull"]
    scenarios.update(currency="CNY", base_low=bounds[0], base_high=bounds[1],
                     horizon_note="四条路径均将未来五年股息及第五年末普通股权益折现至资料截止日。结构受损压低工业毛利与子公司资金上划；周期偏弱的销量先降后升；上行需要新品复购、费用效率和回款同时改善。")
    sensitivities = {}
    for key, alternative, inputs in [
        ("税惠延续", base_case, {**a, "tax_after_2030": a["tax"]}),
        ("2031年起按25%纳税", base_case, {**a, "tax_after_2030": 0.25}),
        ("子公司现金结算比例降至六成", {**base_case, "parent_settlement_share": 0.60}, a),
        ("工业毛利率持续低两个百分点", {**base_case, "industrial_margin": [v - 0.02 for v in base_case["industrial_margin"]]}, a),
    ]:
        _, test_dividends, test_bounds = project(f, inputs, alternative)
        sensitivities[key] = dict(low=round(test_bounds[0]["value"], 2), high=round(test_bounds[-1]["value"], 2),
                                  first_dividend=round(test_dividends[0], 2))
    ret = dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY", model_as_of=data["cutoff"],
               base_case_distributions_per_share=base["dividends"],
               base_case_terminal_equity_value_range_per_share={"year_5": dict(low=terminal[0], high=terminal[1])})
    return dict(symbol=data["symbol"], report_period=data["period"], value_range=dict(low=bounds[0], high=bounds[1], currency="CNY"),
                return_model=ret, scenarios=scenarios,
                valuation_note=f"基准工业销量年增3.0%–3.6%，净价与品类结构合计年增0.3%–0.5%。经营分配按8.3%–9.4%折现，上海医药持股和结余资金单计，核心价值每股{bounds[0]:.2f}—{bounds[1]:.2f}元。扣非盈利分部倍数交叉检验为{second[0]:.2f}—{second[1]:.2f}元。",
                return_model_note=f"以17.8426亿股计，五年税前每股现金分配为{'、'.join(f'{v:.2f}' for v in base['dividends'])}元，受母公司利润、资金上划和集团融资约束。第五年末每股{terminal[0]:.2f}—{terminal[1]:.2f}元，含持续经营、上海医药股权和折减后的留存资金。2026年9月已付特别股息不计入。",
                sensitivity=sensitivities, core_earnings_crosscheck=round(owner_profit, 3), crosscheck_value=[round(x, 2) for x in second], paths=archive)


if __name__ == "__main__":
    # 同一现值函数的手算例：年付1元，终值10元，要求回报10%，初值应为10元。
    assert isclose(present_value([1] * 5, 10, 0.10), 10.0)
    data = json.loads(INPUT.read_text())
    output = build(data)
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
    print(output["value_range"], output["crosscheck_value"], output["scenarios"], output["return_model"])
