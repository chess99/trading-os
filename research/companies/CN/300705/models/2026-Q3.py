"""复算九典制药 2026-Q3 条件经营价值。运行 python 2026-Q3.py。"""
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def discounted(amount, rate, years):
    return amount / (1 + rate) ** years


def terminal_value(earning_power, growth, incremental_return, discount_rate):
    """earning_power 为第五年已扣日常维护及超额维护的税后经营收益。"""
    assert 0 <= growth < min(discount_rate, incremental_return)
    next_earnings = earning_power * (1 + growth)
    return max(0, next_earnings * (1 - growth / incremental_return) / (discount_rate - growth))


def enterprise_value(cash_flows, end_value, discount_rate):
    future_pv = discounted(end_value, discount_rate, len(cash_flows))
    explicit_pv = sum(discounted(cash, discount_rate, y) for y, cash in enumerate(cash_flows, 1))
    return explicit_pv + future_pv, future_pv


def shares(capital, conversion=False, treasury_delivered=False):
    common = capital["shares_issued"] - (0 if treasury_delivered else capital["treasury"])
    return common + (capital["convertible_face"] / capital["conversion_price"] if conversion else 0)


def equity_bridge(capital, case, conversion=False):
    cash = capital["cash_equivalents"] + capital["liquid_investments"] + capital["deposit"]
    bank = sum(capital[key] for key in ("short_debt", "current_long_term_liabilities", "long_debt", "leases"))
    bond_cash = [0 if conversion else capital["convertible_face"] * amount
                 for amount in capital["coupon_to_maturity"]]
    bond_pv = sum(discounted(payment, case["debt_rate"], year)
                  for payment, year in zip(bond_cash, capital["payment_times"]))
    noncore = case["noncore_pv_fraction"] * (capital["associates"] + capital["other_equities"])
    # 回购分支取得诺纳剩余权益，按H1净资产近似分配Q3少数权益，另一分支保留少数权益。
    nona_minority = min(capital["minority_book"], capital["nona_H1_equity"] * capital["nona_outside_fraction"])
    other_minority = capital["minority_book"] - nona_minority
    nona_claim = discounted(case["put_payment_y3"], case["debt_rate"], 3) if case["put_payment_y3"] else nona_minority
    bridge = cash - case["cash_buffer"] + noncore - bank - bond_pv - other_minority - nona_claim
    return {"cash_assets": cash, "bank_and_leases": bank, "bond_contract_pv": bond_pv,
            "noncore_investments_pv": noncore, "other_minority_claim": other_minority,
            "nona_outside_claim": nona_claim, "net_adjustment": bridge}, bond_cash


def revenue_base(facts, assumptions):
    topical, ingredients = facts["nine_month_topicals"], facts["nine_month_ingredients"]
    remaining = facts["2026M9"][0] - topical - ingredients
    return [value * assumptions["revenue_scale"] for value in (topical, remaining, ingredients)]


def conditional_path(data, case, conversion=False, treasury_delivered=False):
    """企业DCF按合并口径；融资流只进权益桥及独立的集团资金压力测试。"""
    facts, capital, assumptions = data["financials"], data["capital"], data["assumptions"]
    segments = revenue_base(facts, assumptions)
    bridge, bond_cash = equity_bridge(capital, case, conversion)
    opening_liquidity = bridge["cash_assets"]
    minimum_liquidity = opening_liquidity
    annual = []
    for year in range(1, 6):
        growth = case["early_growth"] if year <= 2 else case["later_growth"]
        next_segments = [rev * (1 + g) for rev, g in zip(segments, growth)]
        # 各业务增收分别配新增资本，收缩品类的产能不假设可立即变现。
        positive_increase = sum(max(0, after - before) for before, after in zip(segments, next_segments))
        segments = next_segments
        sales = sum(segments)
        lo, hi = case["commercial_margin"]
        margin = lo + (hi - lo) * (year - 1) / 4
        pretax = sales * (margin - case["rd_share"] - assumptions["surtax_fraction"])
        nopat = pretax - max(0, pretax) * assumptions["tax"]
        upkeep = sales * case["extra_upkeep"]
        incremental_fixed = positive_increase * case["fixed_per_increment"]
        incremental_wc = positive_increase * case["wc_per_increment"]
        if year == 1:
            incremental_wc += case["working_capital_drag_y1"]
        cash_flow = nopat - upkeep - incremental_fixed - incremental_wc
        assert math.isclose(cash_flow + upkeep + incremental_fixed + incremental_wc, nopat)
        # 集团暂缓派息、维持原银行余额；不把授信担保当提款。保守地使用全额现金利息。
        cash_service = bridge["bank_and_leases"] * case["debt_rate"]
        cash_service += bond_cash[year - 1] if year <= 3 else 0
        cash_service += case["put_payment_y3"] if year == 3 else 0
        closing_liquidity = opening_liquidity + cash_flow - cash_service
        minimum_liquidity = min(minimum_liquidity, closing_liquidity)
        opening_liquidity = closing_liquidity
        annual.append({"sales": sales, "nopat": nopat, "extra_upkeep": upkeep, "incremental_fixed": incremental_fixed,
                       "incremental_wc": incremental_wc, "fcff": cash_flow})
    end = annual[-1]
    terminal = terminal_value(end["nopat"] - end["extra_upkeep"], case["steady_growth"], case["steady_roic"], case["wacc"])
    ev, terminal_pv = enterprise_value([row["fcff"] for row in annual], terminal, case["wacc"])
    count = shares(capital, conversion, treasury_delivered)
    equity = ev + bridge["net_adjustment"]
    assert math.isclose(ev, equity - bridge["net_adjustment"])
    return {"per_share": max(0, equity / count), "shares": count, "enterprise_pv": ev,
            "terminal_pv_share_of_enterprise": terminal_pv / ev, "year5_operating_terminal": terminal,
            "group_cash_above_buffer_minimum": minimum_liquidity - case["cash_buffer"],
            "year1": annual[0], "year5": end, "equity_bridge": bridge}


def quarter_facts(facts):
    output = {}
    for name, end, start in (("2026Q1","2026Q1",None), ("2026Q2","2026H1","2026Q1"),
                            ("2026Q3","2026M9","2026H1"), ("2025Q4","2025FY","2025M9")):
        items = facts[end] if start is None else [a - b for a, b in zip(facts[end], facts[start])]
        sales, cost, sell, admin, rd, tax = items
        contribution = sales - cost - sell - admin
        output[name] = {"sales": sales, "gross_margin": 1 - cost / sales, "commercial_margin": contribution / sales,
                        "contribution": contribution, "reported_rd": rd, "surtax": tax}
    return output


def no_growth_value(data, case, quarters):
    """辅助收益能力法。两个完整新价季外推实际税附和贡献，单独用历史年度总研发预算。"""
    facts = data["financials"]
    earnings = sum(quarters[q]["contribution"] - quarters[q]["surtax"] for q in ("2026Q2", "2026Q3")) * 2
    rd = sum(facts["rd_spend_2023_2024_2025"]) / 3
    sales = 2 * sum(quarters[q]["sales"] for q in ("2026Q2", "2026Q3"))
    # 同样保留超额维护。平量意味着无增长资本；季节误差及组合变化由方法对照呈现。
    normal_cash = (earnings - rd) * (1 - data["assumptions"]["tax"]) - sales * case["extra_upkeep"]
    bridge, _ = equity_bridge(data["capital"], case)
    return {"annual_sales": sales, "annual_cash": normal_cash,
            "per_share": max(0, (normal_cash / case["wacc"] + bridge["net_adjustment"]) / shares(data["capital"]))}


def calculate(data):
    # 年现金1、贴现10%、零增长，第五年经营终值10，总现值应仍为10。
    terminal = terminal_value(1, 0, 0.12, 0.10)
    assert math.isclose(enterprise_value([1] * 5, terminal, 0.10)[0], 10)
    assumptions = data["assumptions"]
    cases = assumptions["scenarios"]
    paths = {key: conditional_path(data, case) for key, case in cases.items()}
    middle = cases["conditional_middle"]
    middle_sensitivity = {
        "discount_endpoints": [conditional_path(data, dict(middle, wacc=rate))["per_share"]
                               for rate in assumptions["middle_discount_endpoints"]],
        "commercial_margin_down_2pp": conditional_path(data, dict(middle, commercial_margin=[
            margin - 0.02 for margin in middle["commercial_margin"]]))["per_share"],
        "rd_up_2pp": conditional_path(data, dict(middle, rd_share=middle["rd_share"] + 0.02))["per_share"],
        "bond_conversion_instead_of_cash": conditional_path(data, middle, conversion=True)["per_share"],
        "treasury_delivered": conditional_path(data, middle, treasury_delivered=True)["per_share"]
    }
    q = quarter_facts(data["financials"])
    values = [paths[name]["per_share"] for name in ("structural_bear","cyclical_bear","conditional_middle","bull")]
    assert values == sorted(values)
    # 对照两种互斥转债状态，不同时增加股数、扣除兑付现金。
    conversion, _ = equity_bridge(data["capital"], middle, True)
    assert conversion["bond_contract_pv"] == 0
    assert shares(data["capital"], True) > shares(data["capital"])
    scenarios = {name: round(paths[name]["per_share"], 2) for name in ("structural_bear","cyclical_bear","bull")}
    scenarios.update(currency="CNY", base_low=None, base_high=None,
                     horizon_note="条件实验，人民币元/股，五年显性经营期并折回资料截止日。持续压价、短期去库存及新品增长三条路径分别计入研发、资本投入与少数权益。中间路径未获采纳，基准两端留空。")
    return {"symbol": data["symbol"], "report_period": data["report_period"], "value_range": None, "return_model": None,
            "valuation_note": "两季完整集采期的毛利扣销售和管理后占收入比例从24.7%降至21.1%。新品净贡献与2028年采购期后的利润留存无法收窄，终态现金折现仅作条件检验。",
            "return_model_note": "未确立持续经营利润基准。母公司及主要子公司的季末可上划现金、诺纳回购状态和债券兑付资金也未同时确定，历史分红与合并自由现金不足以给出五次普通股现金分配及独立第五年权益终值。",
            "scenarios": scenarios, "quarter_facts": q, "conditional_paths": paths,
            "conditional_middle_sensitivity": middle_sensitivity,
            "no_growth_cross_check": no_growth_value(data, middle, q)}


def output_precision(obj):
    """工作表保留八位，避免不同 Python 版本的浮点末位差异进入归档。"""
    if isinstance(obj, dict):
        return {key: output_precision(value) for key, value in obj.items()}
    if isinstance(obj, list):
        return [output_precision(value) for value in obj]
    return round(obj, 8) if isinstance(obj, float) else obj


if __name__ == "__main__":
    inputs = json.loads((HERE / f"{PERIOD}-input.json").read_text())
    output = output_precision(calculate(inputs))
    (HERE / f"{PERIOD}-output.json").write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
