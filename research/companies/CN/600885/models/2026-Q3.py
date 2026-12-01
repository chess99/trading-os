"""宏发股份：从经营资本、集团现金和母公司支付能力推算普通股分配。Python 3 标准库。"""
from dataclasses import dataclass
import json
from math import isclose
from pathlib import Path


@dataclass
class Capital:
    sales: float
    working: float
    productive: float
    nopat: float
    extra_working: float = 0


def opening(data):
    quarter, parent, annual = data["quarter"], data["parent"], data["annual"]
    sales = quarter["sales"] + annual["sales_q4"] * (1 + data["assumptions"]["start_q4_sales_growth"])
    working = (quarter["receivable"] + quarter["bills_receivable"] + quarter["inventory"] + quarter["prepayment"]
               - quarter["payable"] - quarter["bills_payable"] - quarter["customer_advances"])
    productive = sum(quarter[key] for key in ("ppe", "cip", "rou", "intangible", "deferred_costs"))
    core_margin = (quarter["sales"] - quarter["total_cost"] + quarter["finance_cost"]
                   - quarter["credit_loss"] - quarter["impairment"]) / quarter["sales"]
    capital = Capital(sales, working, productive, sales * core_margin * (1 - data["assumptions"]["tax"]))
    debt = sum(quarter[key] for key in ("short_debt", "long_debt", "current_maturities", "lease_debt"))
    return capital, debt


def financial_value(payments, rate, future):
    """从同一时点折现每期末现金和期末剩余经济价值。"""
    return sum(cash / (1 + rate) ** i for i, cash in enumerate(payments, 1)) + future / (1 + rate) ** len(payments)


def reserve_allocation(retained, profit, reserve, paid_capital):
    accrual = min(max(0, 0.5 * paid_capital - reserve), 0.1 * max(0, profit + min(0, retained)))
    return retained + profit - accrual, reserve + accrual


def simulate(data, path, *, capital_return=None, horizon=160):
    q, p, annual, a = data["quarter"], data["parent"], data["annual"], data["assumptions"]
    cap, opening_debt = opening(data)
    principal = opening_debt
    parent_cash, parent_re, parent_reserve = p["cash"], p["retained_profit"], p["reserve"]
    parent_claim, old_dividend, old_minority = p["intercompany_loan"], p["old_dividend_due"], q["minority_payable"]
    parent_liability = p["liability"]
    op_cash = q["cash_equivalents"] - parent_cash
    deposit, funds = q["monetary_funds"] - q["cash_equivalents"], q["financial_assets"]
    op_retained = 0.0
    common = p["opco_stake"] * (1 - path["effective_lower_minority"])
    rows = []
    for year in range(1, horizon + 1):
        transition = min(1.0, max(0, year - 5) / 5)
        index = min(5, year) - 1
        growth = path["growth"][index] + transition * (path["steady_growth"] - path["growth"][4])
        margin = path["margins"][index] + transition * (path["steady_margin"] - path["margins"][4])
        revenue = cap.sales * (1 + growth)
        revenue_increase = revenue - cap.sales
        # 压力情景多出的周转天数按本年规模计，到实际恢复年份才释放。
        extra_working = revenue * path["extra_days"][index] / 365
        new_working = revenue_increase * path["working_capital"] + extra_working - cap.extra_working
        new_productive = max(0, revenue_increase) * path["productive_capital"]
        maintenance = cap.sales * a["depreciation_sales"]
        tax = a["tax"]
        nopat = revenue * margin * (1 - tax)
        if capital_return is not None:
            # 辅助入口：存量税后经营利润逐年折损，新资本取得指定回报，独立于预测利润率。
            incremental_return = capital_return + transition * (data["crosscheck"]["long_capital_return"] - capital_return)
            fade = data["crosscheck"]["incumbent_annual_fade"] * (1 - transition)
            nopat = cap.nopat * (1 - fade) + (new_working + new_productive) * incremental_return
        financial_income = op_cash * a["cash_yield"] + (deposit + funds) * a["deposit_yield"]
        parent_interest = parent_claim * a["parent_loan_rate"]
        taxable = nopat / (1 - tax) + financial_income - principal * path["interest_rate"] - parent_interest
        sub_profit = taxable - max(0, taxable) * tax
        investment = new_working + new_productive
        op_free_cash = sub_profit - investment  # 已扣折旧的净利，加回折旧后支付维护+净成长投入。
        opening_liquid = op_cash + parent_cash + deposit + funds
        op_cash += op_free_cash
        if year == 1:
            op_cash += funds
            funds = 0.0
        if year == a["deposit_release_year"]:
            op_cash += deposit
            deposit = 0.0
        buffer = a["fixed_cash_floor"] * revenue
        borrowing = max(0, buffer - op_cash)
        principal += borrowing
        op_cash += borrowing
        if principal > revenue * 0.15:
            raise ValueError("资金缺口超过假设信用额度")
        repayment = min(principal - opening_debt, max(0, op_cash - buffer))
        principal -= repayment
        op_cash -= repayment

        minority_old_paid = min(old_minority, max(0, op_cash - buffer))
        old_minority -= minority_old_paid
        op_cash -= minority_old_paid
        old_paid = min(old_dividend, max(0, op_cash - buffer)) if year > path["delay"] else 0
        old_dividend -= old_paid
        op_cash -= old_paid
        loan_paid = min(parent_claim, p["intercompany_loan"] / a["repay_loan_years"], max(0, op_cash - buffer))
        parent_claim -= loan_paid
        op_cash -= loan_paid

        # 上划限制同时检验业务层新利润、流动性和历史已宣派能力。
        op_retained += sub_profit - max(0, sub_profit) * (a["opco_reserve_fraction"] if year <= 5 else 0)
        target_declaration = annual["last_parent_subdividend"] * (1 + path["remittance_growth"]) ** min(year, 5) / common
        release = min(1, max(0, year - 5) / path["normalization_years"])
        available = min(max(0, op_cash - buffer), max(0, op_retained))
        declared = min(available, target_declaration + release * available) if year > path["delay"] else 0
        op_retained -= declared
        op_cash -= declared
        new_parent_dividend = common * declared
        minority_distribution = declared - new_parent_dividend
        operating_overhead = a["parent_overhead"] * (1 + a["long_growth"]) ** (year - 1)
        parent_interest_income = parent_cash * a["cash_yield"]
        non_dividend_income = parent_interest + parent_interest_income - operating_overhead
        after_tax_income = non_dividend_income - max(0, non_dividend_income) * a["parent_tax"]
        parent_profit = new_parent_dividend + after_tax_income
        parent_cash += old_paid + loan_paid + parent_profit
        liability_paid = min(parent_liability, max(0, parent_cash))
        parent_cash -= liability_paid
        parent_liability -= liability_paid
        parent_re, parent_reserve = reserve_allocation(parent_re, parent_profit, parent_reserve, p["capital"])
        available_parent = max(0, min(parent_cash - 1.0, parent_re))
        routine_payout = max(0, common * sub_profit * path["pay_fraction"])
        payout = min(available_parent, routine_payout + release * available_parent)
        parent_cash -= payout
        parent_re -= payout

        ending_liquid = op_cash + parent_cash + deposit + funds
        change = (op_free_cash + after_tax_income + borrowing - repayment - minority_old_paid
                  - minority_distribution - payout - liability_paid)
        assert isclose(ending_liquid, opening_liquid + change, abs_tol=0.00001)
        assert min(parent_cash, op_cash, parent_claim, old_dividend, old_minority) >= -0.00001
        cap = Capital(revenue, cap.working + new_working, cap.productive + new_productive, nopat, extra_working)
        rows.append(dict(sales=revenue, nopat=nopat, operating_capital=cap.working + cap.productive,
                         common_profit=common * sub_profit + after_tax_income, sub_profit=sub_profit, net_reinvestment=investment,
                         capex=maintenance + new_productive, working_investment=new_working, maint=maintenance,
                         payout=payout / q["shares"], parent_declaration=new_parent_dividend, op_cash=op_cash,
                         parent_cash=parent_cash, parent_retained=parent_re, parent_reserve=parent_reserve, debt=principal))

    payments = [row["payout"] for row in rows]
    # 曲线成熟后用最后一期股利推持续价值；截点后尾部仅占十万分位量级，另核期限延长。
    tail = payments[-1] * (1 + path["steady_growth"]) / (path["rate"] - path["steady_growth"])
    terminal = financial_value(payments[5:], path["rate"], tail)
    value = financial_value(payments[:5], path["rate"], terminal)
    assert isclose(value, financial_value(payments, path["rate"], tail), abs_tol=1e-8)
    return value, terminal, rows


def test_flat_business(data):
    # 100万元收入、10%利润率、10万股、零税/投资/债务，利润全额上划且立即派发。
    toy = {"quarter": dict.fromkeys(data["quarter"], 0), "parent": dict.fromkeys(data["parent"], 0),
           "annual": dict.fromkeys(data["annual"], 0), "assumptions": data["assumptions"].copy()}
    toy["quarter"].update(sales=100, total_cost=90, shares=10, cash_equivalents=1, monetary_funds=1)
    toy["parent"].update(cash=1, opco_stake=1, capital=10, reserve=5)
    toy["annual"]["last_parent_subdividend"] = 10
    toy["assumptions"].update(tax=0, cash_yield=0, deposit_yield=0, parent_overhead=0, fixed_cash_floor=0,
                              opco_reserve_fraction=0, long_growth=0)
    path = data["paths"]["base"] | dict(growth=[0]*5, margins=[0.1]*5, effective_lower_minority=0,
                                       remittance_growth=0, pay_fraction=1, steady_margin=0.1, steady_growth=0, rate=0.1)
    value, terminal, rows = simulate(toy, path, horizon=20)
    assert all(isclose(row["payout"], 1) for row in rows)
    assert isclose(value, 10) and isclose(terminal, 10)


def main():
    folder = Path(__file__).resolve().parent
    data = json.loads((folder / "2026-Q3-input.json").read_text())
    # 同一正式折现函数的手算特例：首年末1元、终值10元，10%折回恰为10元。
    assert isclose(financial_value([1], 0.1, 10), 10)
    assert reserve_allocation(-2, 12, 0, 100) == (9, 1)
    test_flat_business(data)
    base = data["paths"]["base"]
    paths = {key: base | endpoint for key, endpoint in data["base_endpoints"].items()}
    paths.update({key: path for key, path in data["paths"].items() if key != "base"})
    values, details, terminals = {}, {}, {}
    first5 = None
    for name, path in paths.items():
        value, terminal, rows = simulate(data, path)
        longer, _, _ = simulate(data, path, horizon=220)
        assert abs(longer - value) < 0.002
        values[name] = round(value, 2)
        terminals[name] = round(terminal, 5)
        details[name] = {
            "Y1_Y5_sales": [round(rows[i]["sales"], 1) for i in [0, 4]],
            "Y1_Y5_common_profit": [round(rows[i]["common_profit"], 1) for i in [0, 4]],
            "Y1_Y5_change_nopat_over_change_capital": round((rows[4]["nopat"] - rows[0]["nopat"]) /
                                                            (rows[4]["operating_capital"] - rows[0]["operating_capital"]), 4),
            "five_year_capex": [round(row["capex"], 1) for row in rows[:5]],
            "five_year_working_investment": [round(row["working_investment"], 1) for row in rows[:5]],
            "five_year_new_parent_dividend": [round(row["parent_declaration"], 1) for row in rows[:5]],
            "five_year_dps": [round(row["payout"], 6) for row in rows[:5]],
            "terminal_pv_share": round(terminal / (1 + path["rate"]) ** 5 / value, 4),
            "Y5_parent_cash_retained_reserve": [round(rows[4][key], 2) for key in ("parent_cash","parent_retained","parent_reserve")],
            "Y5_operating_cash_debt": [round(rows[4][key], 2) for key in ("op_cash","debt")]
        }
        if name.startswith("base_"):
            current = details[name]["five_year_dps"]
            if first5 is not None:
                assert current == first5
            first5 = current

    ordered = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    assert [values[k] for k in ordered] == sorted(values.values())
    auxiliary = []
    for endpoint, roc in zip(("base_low","base_high"), data["crosscheck"]["new_capital_returns"]):
        auxiliary_path = paths[endpoint] | {"growth":[data["crosscheck"]["initial_sales_growth"],0.09,0.08,0.065,0.05]}
        auxiliary.append(round(simulate(data, auxiliary_path, capital_return=roc)[0], 2))
    risk = paths["base_low"]
    slow = risk | {"delay": 2, "remittance_growth": 0.05}
    margin_stress = risk | {"margins": [margin - 0.01 for margin in risk["margins"]], "steady_margin": risk["steady_margin"] - 0.01}
    rates = {key: paths[key]["rate"] for key in paths}
    result = {
        "symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": data["information_cutoff"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency":"CNY"},
        "return_model": {"schema_version":1, "method":"annual_common_equity_irr_v1","currency":"CNY",
            "model_as_of":data["information_cutoff"],"base_case_distributions_per_share":first5,
            "base_case_terminal_equity_value_range_per_share":{"year_5":{"low":terminals["base_low"],"high":terminals["base_high"]}}},
        "scenarios":{"currency":"CNY", **{name: values[name] for name in ordered},
                     "horizon_note":"各情景均为截至资料日的人民币普通股现值。结构受损对应压价、高营运资本与上划延迟，周期弱对应订单后移及周转恢复，乐观对应高压产品扩量并减少单位投资；基准两端共享前五年分配。"},
        "valuation_note":"以逐年普通股分配折现为主。基准前五年收入增速自14%降至5.5%，每增加1元收入需增投0.36元周转资本和0.32元长期资本。低、高端分别按9.5%、8.5%折现，第十年经营利润率收敛至14.0%、15.3%。存量利润加新增资本回报的辅助估计为{}—{}元。".format(*auxiliary),
        "return_model_note":"未来五年分配由新增子公司股利、经营现金与母公司法定可分利润共同约束。旧应收股利及集团往来本金仅作资金回收，第五年终值续算其后分配。普通股分母15.476亿股，未计预测净注销。",
        "discount_rates": rates, "auxiliary_value": auxiliary, "path_diagnostics_mCNY":details,
        "delay_diagnostic_low":round(simulate(data,slow)[0],2),
        "one_point_margin_stress_low":round(simulate(data,margin_stress)[0],2)
    }
    (folder / "2026-Q3-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result


if __name__ == "__main__":
    main()
