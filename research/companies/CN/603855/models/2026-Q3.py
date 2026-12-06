"""华荣股份 2026-Q3。以同目录输入复算，金额为亿元，股数为亿股。"""
import json
import math
import sys
from copy import deepcopy
from pathlib import Path


def present_value(distributions, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(distributions, 1)) + (
        terminal / (1 + rate) ** len(distributions)
    )


def advance(previous_sales, sales, margin, case, assumptions, legacy_cash=0):
    growth_revenue = max(0, sales - previous_sales)
    depreciation = assumptions["maintenance_rate"] * sales
    capex = depreciation + case["fixed_capital_per_increment"] * growth_revenue
    working_capital = case["working_capital_per_increment"] * growth_revenue
    financing_cost = case["financing_rate"] * sales
    minority = case["minority_take"] * sales
    before_bonus = (sales * margin - financing_cost) * (1 - assumptions["effective_tax"]) - minority
    incentive = case["bonus_share"] * max(0, before_bonus)
    earnings = before_bonus - incentive
    parent_access_gap = earnings * case["cash_not_accessible"]
    available = earnings + depreciation - capex - working_capital - legacy_cash - parent_access_gap
    assert math.isclose(available + capex + working_capital + legacy_cash + parent_access_gap,
                        earnings + depreciation)
    return dict(sales=sales, common_earnings=earnings, depreciation=depreciation, capex=capex,
                net_working_capital_added=working_capital, legacy_cash_drag=legacy_cash,
                parent_access_gap=parent_access_gap, operating_financing_cost=financing_cost,
                minority_profit=minority, cash_incentive=incentive, common_cash_available=available)


def project(case, assumptions, shares, opening_cash, common_payout):
    business = assumptions["opening_sales_buckets"].copy()
    prior_sales = sum(business.values())
    parent_earnings_avail = assumptions["issuer_q3"]["parent_retained_earnings"]
    cash_reserve = opening_cash
    years = []
    distributions = []
    for year, margin in enumerate(case["margin"]):
        business = {key: amount * (1 + case["growth"][key][year]) for key, amount in business.items()}
        sales = sum(business.values())
        row = advance(prior_sales, sales, margin, case, assumptions, case["legacy_cash"][year])
        parent_earnings_avail += max(0, row["common_earnings"]) * case["parent_earnings_share"]
        capacity = max(0, min(cash_reserve + row["common_cash_available"], parent_earnings_avail))
        if common_payout:
            per_share = common_payout[year]
            assert per_share * shares <= capacity
        else:
            per_share = math.floor(min(capacity, max(0, row["common_cash_available"])
                                       * case["payout_ratio"]) / shares * 100) / 100
        dividend = per_share * shares
        ending_cash = cash_reserve + row["common_cash_available"] - dividend
        assert ending_cash >= 0 and math.isclose(ending_cash + dividend,
                                                 cash_reserve + row["common_cash_available"])
        cash_reserve = ending_cash
        parent_earnings_avail -= dividend
        years.append(dict(year=year + 1, **row, **business, dividends=dividend, cash_reserve=cash_reserve))
        distributions.append(per_share)
        prior_sales = sales

    growth = case["terminal_growth"]
    year_six = advance(prior_sales, prior_sales * (1 + growth), case["margin"][-1], case, assumptions)
    rate = case["discount_rate"]
    assert rate > growth >= 0 and year_six["common_cash_available"] > 0
    recurring_equity = year_six["common_cash_available"] / (rate - growth)
    extra_equity = cash_reserve + assumptions["recoverable_nonoperating_assets_y5"]
    terminal = round((recurring_equity + extra_equity) / shares, 4)
    terminal_pe = (year_six["common_earnings"] * case["terminal_pe"] + extra_equity) / shares
    value = present_value(distributions, terminal, rate)
    incremental_profit = years[-1]["common_earnings"] - years[0]["common_earnings"]
    incremental_capital = sum(
        row["capex"] - row["depreciation"] + row["net_working_capital_added"] for row in years[1:]
    )
    return dict(distributions_per_share=distributions, years=years, y6=year_six, discount_rate=rate,
                terminal_growth=growth, y5_common_equity_per_share=terminal,
                y5_cash_and_nonoperating_assets=extra_equity, terminal_pe=case["terminal_pe"],
                current_value_per_share=round(value, 2),
                terminal_present_value_fraction=terminal / (1 + rate) ** 5 / value,
                secondary_value_per_share=round(present_value(distributions, terminal_pe, rate), 2),
                y1_to_y5_incremental_common_profit=incremental_profit,
                y1_to_y5_incremental_investment=incremental_capital)


def solve(data):
    if not math.isclose(present_value([1] * 5, 10, 0.1), 10):
        raise AssertionError("10% 下，五笔 1 元与第五年 10 元面值的现值应正好等于 10 元")
    facts = data["issuer_q3"]
    issued = facts["q3_issued_shares"] - facts["oct_canceled_restricted_shares"]
    outstanding = issued - facts["treasury_shares"]
    shares = (outstanding + facts["possible_treasury_reissue"]) / 1e8
    parent_cash = facts["parent_cash_equivalents"] + facts["parent_trading_securities"]
    opening_cash = parent_cash - facts["parent_short_debt"] - data["parent_cash_floor"] - facts["oct_cancel_cash"]
    opening_cash -= facts["related_nonoperating_payable_reserve"]
    assert opening_cash >= 0
    assert facts["possible_treasury_reissue"] <= facts["treasury_shares"]
    keys = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    results = {key: project(data["cases"][key], data, shares, opening_cash,
                            data["common_payout"] if key.startswith("base") else None) for key in keys}
    values = [results[key]["current_value_per_share"] for key in keys]
    assert values == sorted(values) and values[0] >= 0
    for key in ("base_low", "base_high"):
        assert results[key]["distributions_per_share"] == data["common_payout"]
    sensitivities = {}
    for name, rate_delta, growth_delta, wc_delta, legacy_delta, bonus_share in (
        ("discount_rate_plus_1pp", .01, 0, 0, 0, None),
        ("terminal_growth_minus_1pp", 0, -.01, 0, 0, None),
        ("growth_working_capital_plus_10pp", 0, 0, .10, 0, None),
        ("y1_and_y2_collect_less_100m_total", 0, 0, 0, .50, None),
        ("bonus_at_15pct_of_pre_bonus_profit", 0, 0, 0, 0, .15),
    ):
        case = deepcopy(data["cases"]["base_low"])
        case["discount_rate"] += rate_delta
        case["terminal_growth"] += growth_delta
        case["working_capital_per_increment"] += wc_delta
        case["legacy_cash"][:2] = [drag + legacy_delta for drag in case["legacy_cash"][:2]]
        if bonus_share is not None:
            case["bonus_share"] = bonus_share
        sensitivities[name] = project(case, data, shares, opening_cash, None)["current_value_per_share"]
    baseline = project(data["cases"]["base_low"], data, shares, opening_cash, None)
    low = results["base_low"]["y5_common_equity_per_share"]
    high = results["base_high"]["y5_common_equity_per_share"]
    assert low <= high
    return dict(
        symbol=data["symbol"], report_period=data["report_period"],
        value_range=dict(low=values[2], high=values[3], currency="CNY"),
        return_model=dict(schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
                          model_as_of=data["information_cutoff"],
                          base_case_distributions_per_share=data["common_payout"],
                          base_case_terminal_equity_value_range_per_share=dict(year_5=dict(low=low, high=high))),
        scenarios=dict(currency="CNY", **dict(zip(keys, values)), horizon_note=data["horizon_note"]),
        return_model_note=data["return_model_note"],
        equity_bridge=dict(issued_shares=issued, currently_outstanding_shares=outstanding,
                           possible_treasury_reissue=facts["possible_treasury_reissue"],
                           fully_diluted_shares=round(shares * 1e8), opening_accessible_cash=opening_cash),
        case_detail=results,
        sensitivity=dict(baseline_flexible_payout=baseline["current_value_per_share"], **sensitivities),
    )


if __name__ == "__main__":
    path = Path(__file__).resolve()
    model_input = Path(sys.argv[1]) if len(sys.argv) > 1 else path.with_name(path.stem + "-input.json")
    print(json.dumps(solve(json.loads(model_input.read_text())), ensure_ascii=False, indent=2))
