"""盐津铺子普通股现金折现及终态盈利复核。仅依赖同目录 JSON 和 Python 标准库。"""

import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path


def pv(payments, hurdle):
    return sum(payment / (1 + hurdle) ** year for year, payment in enumerate(payments, 1))


def owner_value(dividends, endpoint, hurdle):
    return pv(dividends, hurdle) + endpoint / (1 + hurdle) ** len(dividends)


def opening_balance(facts):
    unrestricted = facts["cash_equivalents"]
    floor = facts["operating_cash_floor"]
    debt = (
        facts["short_term_debt"] + facts["current_portion_of_noncurrent_liabilities"]
        - facts["current_lease_estimated_h1"] + facts["long_term_debt"]
    )
    working_capital = (
        facts["accounts_receivable"] + facts["prepayments"] + facts["inventory"]
        - facts["trade_payable"] - facts["notes_payable"] - facts["contract_liabilities"]
        + facts["capital_payables_h1_proxy"]
    )
    minority_reserve = facts["minority_cash_budget"]
    fluid_cash = unrestricted - floor - minority_reserve
    assert fluid_cash >= 0
    assert facts["cash_reported"] >= unrestricted
    assert facts["already_registered_restricted_shares"] <= facts["shares_registered"]
    assert isclose(
        facts["already_registered_restricted_shares"] * facts["grant_price"],
        facts["restricted_stock_repurchase_obligation_h1"], abs_tol=0.000001,
    )
    return {
        "fully_diluted_shares": facts["shares_registered"] - facts["ungranted_treasury_shares"],
        "restricted_cash": facts["cash_reported"] - unrestricted,
        "operating_cash_floor": floor,
        "minority_cash_allocation": minority_reserve,
        "opening_excess_cash": fluid_cash,
        "bank_debt": debt,
        "bank_debt_less_unrestricted_cash": debt - unrestricted,
        "working_capital": working_capital,
        "operating_invested_capital_proxy": (
            working_capital + facts["property_plant_equipment"] + facts["construction_in_progress"]
            + facts["asset_prepayments_proxy"]
        ),
    }


def forecast(path, config, base):
    years = config["assumptions"]["years"]
    taxes = config["assumptions"]["tax_by_year"]
    minority_rate = config["assumptions"]["minority_profit_rate"]
    revenue = config["facts"]["current_run_rate_revenue_2026E"]
    cash = base["opening_excess_cash"]
    floor = base["operating_cash_floor"]
    debt = base["bank_debt"]
    wc = base["working_capital"]
    shares = base["fully_diluted_shares"]
    capital = base["operating_invested_capital_proxy"]
    parent_legal_profit = config["facts"]["parent_distributable_retained_earnings_h1"]
    opening_refunds = config["facts"]["announced_uncompleted_employee_cancellations"] * config["facts"]["grant_price"]
    assert path["refunds"][0] >= opening_refunds
    proceeds = []
    for idx, year in enumerate(years):
        revenue *= 1 + path["growth"][idx]
        oprofit = revenue * path["ebit_margin"][idx]
        minority = revenue * minority_rate
        end_debt = path["debt_end"][idx]
        interest = (debt + end_debt) / 2 * path["debt_rate"]
        nopat = oprofit * (1 - taxes[idx]) - minority
        profit = nopat - interest * (1 - taxes[idx])
        depreciation = revenue * path["da_rate"][idx]
        capex_for_new_and_maintained_assets = revenue * path["capex_rate"][idx]
        old_capital_cash_commitment = config["facts"]["capital_payables_h1_proxy"] if idx == 0 else 0
        cash_capex = capex_for_new_and_maintained_assets + old_capital_cash_commitment
        end_wc = revenue * path["working_capital_rate"][idx]
        net_reinvestment = capex_for_new_and_maintained_assets - depreciation + end_wc - wc
        capital += net_reinvestment
        end_floor = revenue * path["floor_rate"]
        floor_change = end_floor - floor
        refunds = path["refunds"][idx]
        common_cash = (
            profit - net_reinvestment - old_capital_cash_commitment
            - floor_change + end_debt - debt - refunds
        )
        available = cash + common_cash
        parent_legal_profit += path["parent_annual_legally_distributable_profit"][idx]
        dividend = min(path["dividends"][idx] * shares, path["parent_cap"][idx],
                       parent_legal_profit, max(0.0, available))
        parent_legal_profit -= dividend
        end_cash = available - dividend
        assert end_cash >= 0.0, (year, end_cash)
        assert end_debt >= 0.0 and dividend >= 0.0 and cash_capex >= depreciation
        assert parent_legal_profit >= 0.0
        assert isclose(end_cash, cash + profit + depreciation - cash_capex - (end_wc - wc)
                       - floor_change - (debt - end_debt) - refunds - dividend, abs_tol=1e-10)
        proceeds.append({
            "year": year, "revenue": revenue, "operating_profit": oprofit,
            "ownership_adjusted_nopat": nopat, "common_profit": profit,
            "interest": interest, "minority_cash_earnings": minority,
            "depreciation": depreciation, "capex": cash_capex,
            "old_capital_payable_cash": old_capital_cash_commitment, "working_capital_change": end_wc - wc,
            "operating_cash_floor": end_floor, "bank_debt_repayment": debt - end_debt,
            "bank_debt": end_debt, "restricted_share_refunds": refunds,
            "common_cash_before_dividends": common_cash,
            "parent_cash_distribution_cap": path["parent_cap"][idx],
            "estimated_parent_distributable_retained_earnings": parent_legal_profit,
            "common_distributions": dividend, "distributions_per_share": dividend / shares,
            "retained_excess_cash": end_cash, "net_reinvestment": net_reinvestment,
            "reinvestment_capital": capital,
        })
        cash, debt, wc, floor = end_cash, end_debt, end_wc, end_floor
    return proceeds


def terminal(path, years, assumptions):
    final = years[-1]
    revenue = final["revenue"]
    profit = final["ownership_adjusted_nopat"]
    terminal_tax_factor = 1 - assumptions["terminal_tax"]
    ending_after_tax_interest = final["bank_debt"] * path["debt_rate"] * terminal_tax_factor
    starting_investment_rate = final["net_reinvestment"] / revenue
    hurdle = path["discount"]
    sustainable_growth = path["terminal_growth"]
    roi = path["terminal_reinvestment_return"]
    assert 0 <= sustainable_growth < min(hurdle, roi)
    horizon = assumptions["transition_end_year"] - final["year"]
    assert horizon > 0
    future = []
    for year in range(1, horizon + 1):
        transition_fraction = year / horizon
        growth = path["growth"][-1] * (1 - transition_fraction) + sustainable_growth * transition_fraction
        margin = (
            path["ebit_margin"][-1] * (1 - transition_fraction)
            + path["terminal_ebit_margin"] * transition_fraction
        )
        tax_factor = ((1 - assumptions["tax_by_year"][-1]) * (1 - transition_fraction)
                      + terminal_tax_factor * transition_fraction)
        next_revenue = revenue * (1 + growth)
        next_profit = next_revenue * (margin * tax_factor - assumptions["minority_profit_rate"])
        reinvestment = max(
            starting_investment_rate * next_revenue * (1 - transition_fraction),
            (next_profit - profit) / roi, 0.0,
        )
        floor_growth = (next_revenue - revenue) * path["floor_rate"]
        future.append(next_profit - reinvestment - floor_growth - final["bank_debt"] * path["debt_rate"] * tax_factor)
        revenue, profit = next_revenue, next_profit
    next_profit = profit * (1 + sustainable_growth)
    tail_operating_cash = (
        next_profit - profit * sustainable_growth / roi
        - revenue * sustainable_growth * path["floor_rate"]
    )
    # 永续期银行余额固定，经营现金增长，税后利息为等额流。
    tail_value = tail_operating_cash / (hurdle - sustainable_growth) - ending_after_tax_interest / hurdle
    operating_equity = pv(future, hurdle) + tail_value / (1 + hurdle) ** horizon
    retained_value = final["retained_excess_cash"] / (1 + hurdle) ** path.get("retained_cash_delay", 0)
    return {
        "transition_cash_flows": future,
        "perpetuity_at_transition_end": tail_value,
        "operating_equity": operating_equity,
        "retained_cash_value": retained_value,
        "total_equity": operating_equity + retained_value,
    }


def evaluate(path_name, config, base, overrides=None):
    path = deepcopy(config["paths"][path_name])
    if path_name in {"base_low", "base_high"}:
        path["dividends"] = config["assumptions"]["base_dividends_per_share"]
    if overrides:
        path.update(overrides)
    years = forecast(path, config, base)
    end_equity = terminal(path, years, config["assumptions"])
    shares = base["fully_diluted_shares"]
    dividend_per_share = [year["distributions_per_share"] for year in years]
    end_per_share = end_equity["total_equity"] / shares
    hurdle = path["discount"]
    value = owner_value(dividend_per_share, end_per_share, hurdle)
    final = years[-1]
    pe_end = (final["common_profit"] * path["exit_pe"] + end_equity["retained_cash_value"]) / shares
    paired_profit = final["ownership_adjusted_nopat"] - years[0]["ownership_adjusted_nopat"]
    paired_capital = final["reinvestment_capital"] - years[0]["reinvestment_capital"]
    assert isclose(paired_capital, sum(row["net_reinvestment"] for row in years[1:]), abs_tol=1e-10)
    return {
        "today": value, "discount": hurdle, "distribution_per_share": dividend_per_share,
        "terminal_equity_per_share": end_per_share,
        "discounted_terminal_share_of_value": end_per_share / (1 + hurdle) ** len(years) / value,
        "secondary_today": owner_value(dividend_per_share, pe_end, hurdle),
        "secondary_exit_pe": path["exit_pe"],
        "years": years, "terminal": end_equity,
        "paired_incremental_nopat_y1_y5": paired_profit,
        "paired_incremental_capital_y1_y5": paired_capital,
        "paired_incremental_return_y1_y5": paired_profit / paired_capital if paired_capital > 0 else None,
    }


def calculate(config):
    paths = config["paths"]
    base = opening_balance(config["facts"])
    views = {name: evaluate(name, config, base) for name in paths}
    low, high = views["base_low"], views["base_high"]
    order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    values = [round(views[name]["today"], 2) for name in order]
    assert sorted(values) == values and values[0] >= 0
    dividends = low["distribution_per_share"]
    assert all(isclose(x, y) for x, y in zip(dividends, high["distribution_per_share"]))
    assert all(isclose(x, y) for x, y in zip(dividends, config["assumptions"]["base_dividends_per_share"]))
    assert isclose(
        config["facts"]["debt_due_in_next_year_proxy"],
        base["bank_debt"] - config["facts"]["long_term_debt"], abs_tol=1e-8,
    )
    endpoint = {name: round(view["terminal_equity_per_share"], 6)
                for name, view in (("low", low), ("high", high))}
    for price, end, view in zip(values[2:4], endpoint.values(), (low, high)):
        assert abs(owner_value(dividends, end, view["discount"]) - price) <= 0.005001
    # 手算特例：五年零分红，期末收回 32，折现率 100%，现值恰好为 1。
    assert isclose(owner_value([0] * 5, 32, 1), 1)
    # 另一特例：两笔分配 1、2 及第二年终值 4，折现率 0%，合计为 7。
    assert isclose(owner_value([1, 2], 4, 0), 7)
    reference = paths["base_low"]
    sensitivities = {
        "各年及稳态EBIT率低1个百分点": {
            "ebit_margin": [margin - .01 for margin in reference["ebit_margin"]],
            "terminal_ebit_margin": reference["terminal_ebit_margin"] - .01,
        },
        "前三年各多付资本开支收入的1个百分点": {
            "capex_rate": [rate + .01 if i < 3 else rate for i, rate in enumerate(reference["capex_rate"])],
        },
        "折现率上升1个百分点": {"discount": reference["discount"] + .01},
        "稳态增长率低1个百分点": {"terminal_growth": reference["terminal_growth"] - .01},
        "母公司首年可用于分红金额上限降至1.2亿元": {"parent_cap": [1.2, *reference["parent_cap"][1:]]},
        "第五年富余现金全部推迟三年可分": {"retained_cash_delay": 3},
    }
    sensitivity_results = {}
    for label, overrides in sensitivities.items():
        result = evaluate("base_low", config, base, overrides)
        sensitivity_results[label] = {
            "value": round(result["today"], 2),
            "first_year_cash_per_share": round(result["distribution_per_share"][0], 4),
        }
    return {
        "symbol": config["symbol"],
        "report_period": config["report_period"],
        "value_range": {"low": values[2], "high": values[3], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": config["as_of"],
            "base_case_distributions_per_share": [round(cash, 4) for cash in dividends],
            "base_case_terminal_equity_value_range_per_share": {"year_5": endpoint},
        },
        "scenarios": {
            "currency": "CNY", **dict(zip(order, values)),
            "horizon_note": "四情景均采用登记股本。结构损伤经由份额、利润率、渠道占款和融资成本传导；基准端点共享五笔母公司现金分红，终值分别折现。",
        },
        "return_model_note": (
            "五年每股现金分配依次为0.95、1.05、1.20、1.35、1.50元。核心低、高端分别按10.3%、9.7%折现，"
            "第五年权益含第六至十年过渡现金、永续值和当时留存富余现金。2.70186388亿股已含登记限制性股票，"
            "前三年先留出激励退款，再按母公司留存、上划能力和必要资本约束分红。"
        ),
        "opening": base,
        "paths": views,
        "base_low_sensitivity_per_share": sensitivity_results,
    }


def main():
    default_input = Path(__file__).with_name("2026-Q3-input.json")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=default_input)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    config = json.loads(args.input.read_text(encoding="utf-8"))
    report = json.dumps(calculate(config), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
