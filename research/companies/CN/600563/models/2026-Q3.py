"""法拉电子。现金单位为十亿元；运行本文件，读取同目录输入并重建本期输出。"""
from pathlib import Path
import json
import math

HERE = Path(__file__).resolve().parent
BILLION = 1e9


def present_value(payments, terminal, rate):
    """各年末分配，最后一次分配后的股权终值。"""
    return sum(amount / (1 + rate) ** t for t, amount in enumerate(payments, 1)) + terminal / (1 + rate) ** len(payments)


def year_month(s):
    year, month = map(int, s.split("-"))
    return 12 * year + month - 1


def cd_redemptions(deposits, opening_balance, first_month):
    # 附注仅有各行本金与到期月份区间。各区间等额到期；账面余额中的应计息一起释放。
    total = sum(row["principal"] for row in deposits)
    start = year_month(first_month)
    weights = [0.0] * 11
    for row in deposits:
        first, last = map(year_month, (row["first"], row["last"]))
        for month in range(first, last + 1):
            weights[(month - start) // 12] += row["principal"] / ((last - first + 1) * total)
    assert math.isclose(sum(weights), 1)
    return [opening_balance * weight for weight in weights]


def run_path(data, case, common_dividends=None):
    q, h, policy = data["q3"], data["h1"], data["common"]
    annual, prior = data["annual_2025"], data["nine_months_2025"]
    revenue = [(annual["revenue"] + q["revenue"] - prior["revenue"]) / BILLION]
    prior_profit = (annual["parent_net_income"] + q["parent_net_income"] - prior["parent_net_income"]) / BILLION
    growth = case["revenue_growth"]
    stable_growth, discount = growth[-1], case["discount_rate"]
    assert discount > stable_growth
    for change in growth + [stable_growth, stable_growth]:
        revenue.append(revenue[-1] * (1 + change))
    shares = data["shares"] / BILLION
    locked_cd = h["long_cd_carrying"] / BILLION
    redemptions = cd_redemptions(h["cd_principal_maturities"], locked_cd, policy["start_month"])
    equity_investment = h["trading_equity_assets"] / BILLION
    funds = (q["cash"] + q["trading_financial"] + q["short_financial"]) / BILLION + locked_cd - equity_investment
    foreign_funds = (h["group_cash"] - h["mother_cash"] + h["group_short_financial"] - h["mother_short_financial"]) / BILLION
    parent_retained = h["mother_retained_earnings"] / BILLION
    debt = q["financial_debt"] / BILLION
    tax_due = (h["financial_fv_dtl"] + h["cd_interest_dtl"]) / BILLION
    equity_recovery = equity_investment * case["equity_asset_recovery"] + q["affiliate"] / BILLION
    cash_buffer = policy["operating_cash"]
    cash_ratio = cash_buffer / revenue[0]
    asset_bridge = funds + equity_recovery - cash_buffer - debt - tax_due

    equipment_payables = h["capital_payables"] / BILLION
    nwc = (sum(q["working_assets"].values()) - sum(q["working_liabilities"].values())) / BILLION + equipment_payables
    operating_fixed = (sum(q["operating_long_assets"].values()) + q["other_noncurrent_assets"]) / BILLION - locked_cd
    capital = operating_fixed + nwc + cash_buffer - equipment_payables
    gross = h["gross_fixed_assets"]
    stock = [gross[key] / BILLION for key in ("buildings", "machines", "other")]
    residual = 1 - policy["residual"]
    lives = case["asset_lives"]
    mix = policy["asset_mix"]
    replacement_rate = sum(w * residual / life for w, life in zip(mix, lives))
    other_amortization = (gross["vehicles"] * residual / 6 + gross["solar"] * residual / 12 + 2 * sum(h["other_half_year_amortization"])) / BILLION
    initial_maintenance = sum(v * residual / life for v, life in zip(stock, lives)) + other_amortization
    coefficient = case["incremental_capital_per_sales"]
    stable_physical = coefficient - (case["nwc_to_sales"] + cash_ratio - policy["capital_ap_ratio"]) / (1 + stable_growth)
    rows = []

    for idx in range(11):
        sales = revenue[idx + 1]
        new_nwc = sales * case["nwc_to_sales"]
        new_buffer = sales * cash_ratio
        new_ap = sales * policy["capital_ap_ratio"]
        delta_nwc, delta_cash, delta_ap = new_nwc - nwc, new_buffer - cash_buffer, new_ap - equipment_payables
        required = coefficient * max(0, revenue[idx + 2] - sales)
        required_fixed_cash = required - delta_nwc - delta_cash
        overseas = case["foreign_capex"][idx] if idx < 5 else 0
        weight = min(1, max(0, (idx - 4) / 5))
        physical_cost = sum(v * residual / life for v, life in zip(stock, lives)) + other_amortization
        fixed_maintenance = (1 - weight) * physical_cost + weight * stable_physical * replacement_rate * sales
        half_year_rate = (1 - weight) * replacement_rate / 2
        budget = policy["initial_capex_budgets"][idx] if idx < 2 else policy["steady_capex_to_sales"] * sales
        # 新增能力同时覆盖下一年销售、已安排海外支出与现有投资计划；同一设备只付一次。
        budget_capacity = ((1 - weight) * (budget - fixed_maintenance) + weight * required_fixed_cash + delta_ap) / (1 + (1 - weight) * half_year_rate)
        additions = max(0, overseas, required_fixed_cash + delta_ap, budget_capacity)
        maintenance = fixed_maintenance + half_year_rate * additions
        capex = maintenance + additions - delta_ap
        stock = [v + w * additions for v, w in zip(stock, mix)]
        margin = case["premaintenance_margin"][min(idx, 9)]
        ebit = margin * sales - maintenance
        nopat = ebit - max(0, ebit) * policy["tax"]
        investment = capex - maintenance + delta_nwc + delta_cash
        assert investment + 1e-9 >= required
        operating_fixed += additions
        new_capital = operating_fixed + new_nwc + new_buffer - new_ap
        assert math.isclose(new_capital - capital, investment, abs_tol=1e-8)
        free_cash = nopat - investment
        foreign_profit = max(0, nopat) * case["foreign_profit_share"][idx]
        injection = max(0, policy["foreign_minimum"] - (foreign_funds + foreign_profit - overseas))
        foreign_end = foreign_funds + foreign_profit - overseas + injection
        available_parent_flow = free_cash + delta_cash - foreign_profit + overseas - injection
        planned = max(0, prior_profit) * case["payout"]
        if idx < 5 and common_dividends is not None:
            planned = common_dividends[idx] * shares
        earning_balance = max(0, funds - cash_buffer - foreign_funds - planned + available_parent_flow / 2)
        finance_income = earning_balance * policy["investment_yield"] * (1 - policy["finance_tax"])
        interest = debt * policy["debt_interest"] / 2
        redemption = redemptions[idx]
        prior_cd_tax_paid = redemption / (h["long_cd_carrying"] / BILLION) * h["cd_interest_dtl"] / BILLION
        locked_cd -= redemption
        tax_due -= prior_cd_tax_paid
        before_dividend = funds + free_cash + delta_cash + finance_income - interest - debt - prior_cd_tax_paid
        book_ebit = sales * (margin - policy["book_da_ratio"])
        parent_profit = book_ebit - max(0, book_ebit) * policy["tax"] - foreign_profit + finance_income - interest
        legal_room = parent_retained + parent_profit
        liquidity = before_dividend - foreign_end - locked_cd - tax_due - max(0, new_buffer - policy["foreign_minimum"])
        assert liquidity > -1e-8
        dividend = min(planned, max(0, liquidity), max(0, legal_room))
        if common_dividends is not None and idx < 5:
            assert math.isclose(planned, dividend, abs_tol=1e-8)
        funds = before_dividend - dividend
        parent_retained = legal_room - dividend
        prior_profit = max(0, min(parent_profit, nopat - foreign_profit + finance_income - interest))
        bridge = funds + equity_recovery - tax_due - new_buffer
        rows.append(dict(sales=sales, nopat=nopat, cash_capex=capex, maintenance=maintenance, capital=new_capital, investment=investment,
                         free_cash=free_cash, dividend=dividend / shares, equity_bridge=bridge, parent_payment_headroom=liquidity - dividend))
        nwc, cash_buffer, equipment_payables, capital = new_nwc, new_buffer, new_ap, new_capital
        foreign_funds, debt = foreign_end, 0
    cash_flows = [row["free_cash"] for row in rows]
    assert math.isclose(cash_flows[10], cash_flows[9] * (1 + stable_growth), rel_tol=1e-7)
    steady_value = cash_flows[10] / (discount - stable_growth)
    operating_5 = present_value(cash_flows[5:10], steady_value, discount)
    terminal = (operating_5 + rows[4]["equity_bridge"]) / shares
    dividends = [r["dividend"] for r in rows[:5]]
    equity = present_value(dividends, terminal, discount)
    flat_ebit = revenue[0] * case["premaintenance_margin"][0] - initial_maintenance
    flat_nopat = flat_ebit - max(0, flat_ebit) * policy["tax"]
    auxiliary = (flat_nopat / discount + asset_bridge) / shares
    return dict(value=equity, terminal=terminal, dividends=dividends, rows=rows, auxiliary=auxiliary, opening_bridge=asset_bridge,
                year5_operating=operating_5, year5_bridge=rows[4]["equity_bridge"], discount=discount,
                year5_fraction=terminal / (1 + discount) ** 5 / equity,
                stable_fraction=steady_value / (1 + discount) ** 10 / shares / equity)


def calculate(data):
    mid = run_path(data, data["cases"]["mid"])
    paths = {}
    for name, case in data["cases"].items():
        fixed = mid["dividends"] if name in ("base_low", "base_high") else None
        paths[name] = run_path(data, case, fixed)
    names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    anchors = [round(paths[name]["value"], 2) for name in names]
    assert anchors == sorted(anchors) and min(anchors) > 0
    distributions = [round(v, 6) for v in mid["dividends"]]
    terminal = {side: round(paths["base_" + side]["terminal"], 4) for side in ("low", "high")}
    weaker_margin = data["cases"]["mid"].copy()
    weaker_margin["premaintenance_margin"] = [m - .01 for m in weaker_margin["premaintenance_margin"]]
    sensitivity = run_path(data, weaker_margin)
    compact = {}
    for name, path in paths.items():
        rows = path["rows"]
        compact[name] = dict(discount=path["discount"], value=round(path["value"], 4), year5=round(path["terminal"], 4),
                             dps=[round(i, 4) for i in path["dividends"]], y5_pv_fraction=round(path["year5_fraction"], 4),
                             stable_pv_fraction=round(path["stable_fraction"], 4), y5_sales_bn=round(rows[4]["sales"], 4),
                             y5_nopat_bn=round(rows[4]["nopat"], 4), capex_5y_bn=round(sum(r["cash_capex"] for r in rows[:5]), 4),
                             y5_operating_bn=round(path["year5_operating"], 4), y5_net_assets_bn=round(path["year5_bridge"], 4),
                             y1_y5_incremental_return=round((rows[4]["nopat"] - rows[0]["nopat"]) / (rows[4]["capital"] - rows[0]["capital"]), 4))
    return dict(symbol=data["symbol"], report_period=data["report_period"], value_range=dict(low=anchors[2], high=anchors[3], currency="CNY"),
                valuation_note="主法将五年实际可付股利和第五年除息后权益折现，低、高端折现率分别为10%和9%。第五年经营价值由第六至十年现金及稳态延续价值构成。无增长、足额更新的现有业务资本化为辅助法，两者共用普通股归属。",
                return_model=dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY", model_as_of=data["cutoff"],
                                  base_case_distributions_per_share=distributions, base_case_terminal_equity_value_range_per_share=dict(year_5=terminal)),
                return_model_note="五个年度自2026年12月起。基准按前期利润约45%安排普通股派息，受母公司累计利润、存单到期、境外资金和营运储备限制。两端使用同一组五次分配，按各自经营现金和派息后净金融资产计算第五年权益，除以2.25亿股。",
                scenarios=dict(currency="CNY", **dict(zip(names, anchors)), horizon_note="均为资料日每股价值。结构受损路径持续降价和增加资本占用，周期逆风路径在需求恢复后重建盈利，基准延续现有客户，较乐观路径要求高附加值订单与海外厂投产同步。"),
                paths=compact, mid_margin_minus_one_point=round(sensitivity["value"], 4), mid_no_growth_check=round(mid["auxiliary"], 4), mid_opening_bridge_bn=round(mid["opening_bridge"],4))


if __name__ == "__main__":
    # 同一折现函数的手算特例：每年1元，5年末含10元终值，折现10%，现值为10元。
    assert math.isclose(present_value([1] * 5, 10, .1), 10)
    source = json.loads((HERE / "2026-Q3-input.json").read_text())
    result = calculate(source)
    (HERE / "2026-Q3-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
