"""古井贡酒普通股现金分配与残余收益模型。直接运行即读取同目录输入并写出结果。"""
import json
from math import isclose
from pathlib import Path


def cash_bridge(facts, assumptions):
    """先扣金融负债和流动性底线，再保守隔离少数权益可能占用的期初财资。"""
    f, a = facts, assumptions
    debt = sum(f[k] for k in ("debt_short", "debt_current", "debt_long", "lease_noncurrent"))
    operating_buffer = f["nine_month_operating_cash_spent"] / 9 * a["operating_cash_months"]
    minority_buffer = f["minority_equity"] * a["minority_liquidity_reserve_fraction"]
    net_cash = f["cash_equivalents"] + f["financial_investments"] - debt - operating_buffer - minority_buffer - a["open_construction_settlement"]
    parent_cash = f["h1_parent_cash"] + f["h1_parent_investments"] - f["paid_july"] - a["parent_operating_buffer"]
    return {"debt": debt, "operating_buffer": operating_buffer, "minority_buffer": minority_buffer,
            "existing_construction_settlement": a["open_construction_settlement"],
            "common_surplus": net_cash, "parent_headroom_proxy": min(parent_cash, net_cash)}


def year_end(open_cash, operating_profit, interest, capex, depreciation, working_capital, distribution):
    owner_cash = operating_profit + depreciation - capex - working_capital
    close_cash = open_cash + owner_cash + interest - distribution
    assert isclose(distribution + close_cash - open_cash, owner_cash + interest, abs_tol=1e-8)
    return owner_cash, close_cash


def discounted_claim(distributions, terminal_equity, rate):
    return sum(d / (1 + rate) ** t for t, d in enumerate(distributions, 1)) + terminal_equity / (1 + rate) ** len(distributions)


def terminal_operating_claim(profit, growth, reinvestment_return, rate):
    assert 0 <= growth < min(rate, reinvestment_return)
    return profit * (1 + growth) * (1 - growth / reinvestment_return) / (rate - growth)


def run_path(path, facts, assumptions, bridge, shares):
    cash = bridge["common_surplus"]
    parent_cash = bridge["parent_headroom_proxy"]
    legal_cap = facts["parent_legal_profit_q3"]
    dividends = []
    profits = []
    reinvestment = []
    headroom = []
    for t, revenue in enumerate(path["revenue"]):
        profit = revenue * path["margin"][t]
        interest = cash * assumptions["net_interest_on_excess"]
        capex = path["capex"][t] + path["completion_capex"][t]
        depreciation = path["depreciation"][t]
        working = path["working_capital_absorption"][t]
        owner_cash, before_div = year_end(cash, profit, interest, capex, depreciation, working, 0)
        # 母公司上划/自产现金只设年度派息上限；它是集团资金的一部分，不加入集团余款。
        parent_before = parent_cash + min(owner_cash + interest, (owner_cash + interest) * path["parent_cash_conversion"])
        legal_before = legal_cap + profit * assumptions["parent_profit_share"]
        approved = facts["approved_interim_per_share"] * shares if t == 0 else 0
        available = min(parent_before, legal_before, before_div)
        assert available >= approved
        dividend = min(available, max(approved, (profit + interest) * path["payout"][t]))
        _, cash = year_end(cash, profit, interest, capex, depreciation, working, dividend)
        parent_cash = parent_before - dividend
        legal_cap = legal_before - dividend
        assert min(legal_cap, cash, parent_cash) >= -1e-9
        dividends.append(dividend / shares)
        profits.append(profit)
        reinvestment.append(capex - depreciation + working)
        headroom.append(parent_cash)

    endpoints = []
    for rate, growth in path["endpoints"]:
        operating = terminal_operating_claim(profits[-1], growth, path["terminal_roic"], rate)
        terminal = (operating + cash) / shares
        current = discounted_claim(dividends, terminal, rate)
        endpoints.append({"value": current, "terminal": terminal, "terminal_share": terminal / (1 + rate) ** 5 / current})
    return {"dividends": dividends, "endpoints": endpoints, "end_cash": cash, "profits": profits,
            "reinvestment": reinvestment, "parent_headroom": min(headroom)}


def residual_income(equity, cash, cfg, endpoint):
    """独立用实际普通股净资产和经营资本回报逐年计算剩余收益。"""
    book = equity - cash
    rate, growth = endpoint["r"], endpoint["g"]
    current = equity
    for t, roe in enumerate(cfg["five_year_roe"], 1):
        current += (roe - rate) * book / (1 + rate) ** t
        book *= 1 + cfg["book_growth"]
    current += (endpoint["terminal_roe"] - rate) * book / (rate - growth) / (1 + rate) ** 5
    return current


def build(data):
    # 同一计算函数的手算特例：现金10、利润2、净重投1、派息1，期末仍为10；
    # 不增长的盈利1以10%资本化为10，以每年1派息持有五年亦值10。
    assert year_end(10, 2, 0, 1.5, 1, 0.5, 1) == (1, 10)
    assert isclose(terminal_operating_claim(1, 0, 0.15, 0.10), 10)
    assert isclose(discounted_claim([1] * 5, 10, 0.10), 10)
    f, a = data["facts"], data["assumptions"]
    assert isclose(f["a_shares"] + f["b_shares"], f["issued_shares"])
    shares = f["issued_shares"] + f["dilutive_shares"]
    bridge = cash_bridge(f, a)
    paths = {k: run_path(p, f, a, bridge, shares) for k, p in data["paths"].items()}
    base = paths["base"]
    lower, upper = base["endpoints"]
    lo, hi = round(lower["value"], 2), round(upper["value"], 2)
    scenario = {"currency": "CNY",
                "structural_bear": round(paths["structural_bear"]["endpoints"][0]["value"], 2),
                "cyclical_bear": round(paths["cyclical_bear"]["endpoints"][0]["value"], 2),
                "base_low": lo, "base_high": hi, "bull": round(paths["bull"]["endpoints"][0]["value"], 2),
                "horizon_note": "以截止后五年的派息和第五年末经营价值、留存净现金折至当期。结构情景下费用难降、积酒继续占款；周期情景的补货修复推迟；乐观情景同步增加产线和周转投入。A/B股共5.286亿股。"}
    values = [scenario[k] for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")]
    assert sorted(values) == values and values[0] >= 0
    cross = a["cross_check"]
    cross_values = [round(residual_income(f["book_common"], bridge["common_surplus"], cross, cross[k]) / shares, 2) for k in ("low", "high")]
    # 检验支配变量：仅减少基准末期利润率，其余输入按原路径计算。
    sensitivity = dict(data["paths"]["base"])
    sensitivity["margin"] = list(sensitivity["margin"])
    sensitivity["margin"][-1] -= 0.01
    reduced = run_path(sensitivity, f, a, bridge, shares)
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "value_range": {"low": lo, "high": hi, "currency": "CNY"},
        "valuation_note": f"主法将五年实际股利和期末普通股经营价值、留存现金折现，基准收入由150亿元恢复到177亿元，剔除财资收益的普通股经营净利率由11%升至16.5%。剩余收益法交叉估值{cross_values[0]:.2f}—{cross_values[1]:.2f}元。",
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": data["cutoff"], "base_case_distributions_per_share": [round(x, 4) for x in base["dividends"]],
                         "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": round(lower["terminal"], 4), "high": round(upper["terminal"], 4)}}},
        "return_model_note": "五年按预测普通股经营利润及少量余款利息预算派息，受集团可用现金、母公司现金与法定利润约束。首年包含已获股东会通过的每股1元中期股利，7月已派股利不再计入。终值含扣除增长投入后的经营价值和已扣历年分配的余款，A/B总股本5.286亿股，无额外回购增厚。",
        "scenarios": scenario, "cash_bridge_cny_100m": {k: round(v, 3) for k, v in bridge.items()},
        "cross_check_value_per_share": cross_values, "base_end_surplus_cny_100m": round(base["end_cash"], 3),
        "terminal_pv_fraction": [round(e["terminal_share"], 3) for e in base["endpoints"]],
        "base_operating_profit_cny_100m": [round(x, 3) for x in base["profits"]],
        "base_reinvestment_cny_100m": [round(x, 3) for x in base["reinvestment"]],
        "lowest_base_parent_cash_headroom_cny_100m": round(base["parent_headroom"], 3),
        "y5_margin_minus_one_pt_per_share": [round(e["value"], 2) for e in reduced["endpoints"]]
    }


if __name__ == "__main__":
    root = Path(__file__).parent
    inputs = json.loads((root / "2026-Q3-input.json").read_text())
    (root / "2026-Q3-output.json").write_text(json.dumps(build(inputs), ensure_ascii=False, indent=2) + "\n")
