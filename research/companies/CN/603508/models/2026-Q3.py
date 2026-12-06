"""思维列控三季报。金额为人民币百万元，股数为百万股，每股金额为元。"""

from __future__ import annotations

import json
import sys
from math import isclose
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
if (HERE / "2026-Q3" / "model.py").is_file():
    operating_engine = HERE / "2026-Q3"
else:
    repository = next(parent for parent in HERE.parents if (parent / "AGENTS.md").is_file())
    operating_engine = repository / "research" / "companies" / "CN" / "603508" / "models" / "2026-Q3"
sys.path.insert(0, str(operating_engine))

from model import fund_distribution, operating_pv, operating_step, roll_financial_cash, zero_growth_epv


def discounted_holder_value(distributions, future_equity, rate):
    dividend_pv = sum(dividend / (1 + rate) ** year for year, dividend in enumerate(distributions, 1))
    equity_pv = future_equity / (1 + rate) ** len(distributions)
    return dividend_pv + equity_pv, dividend_pv, equity_pv


def realizable_cash(cash, yield_after_tax, discount_rate, years):
    return cash * ((1 + yield_after_tax) / (1 + discount_rate)) ** years


def forecast(facts, assumptions, scenario):
    a = assumptions | scenario
    a["rd_ratio"] += a.get("rd_delta", 0)
    a["sga_ratio"] += a.get("sga_delta", 0)
    rate = a["discount_rate"]
    growth = a["terminal_growth"]
    tax = a["tax_rate"]
    shares = facts["shares"]
    yield_after_tax = a["aftertax_financial_yield"]
    revenues = list(a["normalized_start_revenue"])
    opening_revenue = sum(revenues)
    old_revenue = opening_revenue
    old_nwc = sum(facts["nwc_assets"].values()) - sum(facts["nwc_liabilities"].values()) - facts["equipment_prepayment_proxy_from_h1"]
    old_productive = sum(facts["productive_assets"].values()) + facts["equipment_prepayment_proxy_from_h1"]
    reserve_floor = opening_revenue * a["operating_cash_ratio"]
    old_reserve = reserve_floor
    starting_capital = old_nwc + old_productive + reserve_floor
    opening_liquid_assets = facts["financial_assets"]["cash_and_deposits"] + facts["financial_assets"]["trading_financial"]
    owner_cash = opening_liquid_assets - reserve_floor - a["minority_excess_financial_assets"] - facts["external_interest_debt"]
    other_equity = facts["financial_assets"]["other_equity"]
    opening_financial_assets = owner_cash + other_equity
    parent_cash = facts["parent_cash_h1"] + facts["parent_trading_h1"] - a.get("parent_cash_reduction", 0)
    parent_earnings = facts["parent_re_q3"]
    parent_floor = a["parent_min_cash"]
    approved = facts["approved_unpaid_dividend_per_share"] * shares
    assert isclose(approved, facts["approved_unpaid_dividend_total"], abs_tol=1e-6)
    assert min(parent_cash - parent_floor, parent_earnings, owner_cash) >= approved

    growth_paths = a["growth_first5"]
    margin_shocks = a.get("margin_shock", [0] * 5)
    working_capital_ratios = a.get("nwc_ratios", [a["nwc_ratio"]] * 5)
    rows = []
    owner_share = 1 - a["minority_operating_share"]
    for year in range(1, 12):
        budget_year = min(year, 5) - 1
        transition = min(max(year - 5, 0) / 5, 1)
        segment_growth = [path[budget_year] * (1 - transition) + growth * transition for path in growth_paths]
        margin_change = margin_shocks[budget_year] - transition * a["post5_margin_fade_total"]
        margins = [m + margin_change for m in a["gross_margins"][:3]] + a["gross_margins"][3:]
        revenues = [revenue * (1 + segment_rate) for revenue, segment_rate in zip(revenues, segment_growth)]
        row = operating_step(revenues, margins, old_revenue, old_nwc, old_reserve, old_productive,
                             a, tax, working_capital_ratios[budget_year], reserve_floor)
        row.update(year=year, owner_fcff=row["fcff"] * owner_share, owner_nopat=row["nopat"] * owner_share,
                   segments=list(revenues))
        if year <= 5:
            finance_income = owner_cash * yield_after_tax
            owner_profit = row["owner_nopat"] + finance_income
            approved_component = approved if year == 1 else 0.0
            regular_target = max(0, owner_profit * a["payout"] - approved_component)
            upstream = max(0, min(
                facts["last_actual_upstream"] * revenues[2] / a["normalized_start_revenue"][2],
                row["nopat"] * a["lanxin_profit_fraction_group_nopat"] * a["upstream_profit_cap"],
                row["fcff"] * a["lanxin_cash_fraction_group_fcff"] * a["upstream_cash_cap"],
            ))
            if year in a.get("upstream_delay_years", []):
                upstream = 0.0
            parent_interest = max(parent_cash - parent_floor, 0) * yield_after_tax
            parent_contribution = parent_interest - a["parent_annual_internal_interest"] + upstream
            parent_net_income = row["nopat"] * a["parent_own_profit_fraction_group_nopat"] + parent_contribution
            newly_retained = parent_net_income - max(0, parent_net_income) * a["statutory_appropriation_rate"]
            parent_cash_flow = row["fcff"] * a["parent_own_cash_fraction_group_fcff"] + parent_contribution
            parent_cash_flow -= a["parent_annual_internal_lease_cash"] + a.get("extra_parent_payments", {}).get(str(year), 0)
            funds_before = parent_cash + parent_cash_flow
            legal_available = parent_earnings + newly_retained
            ordinary, binding = fund_distribution(regular_target, funds_before - approved_component,
                                                  legal_available - approved_component, parent_floor)
            distributable_total = owner_cash + row["owner_fcff"] + finance_income
            ordinary = min(ordinary, distributable_total - approved_component)
            assert ordinary >= 0
            paid = approved_component + ordinary
            rolling_cash, credited_interest = roll_financial_cash(owner_cash, row["owner_fcff"], yield_after_tax, paid)
            parent_cash_close = funds_before - paid
            parent_earnings_close = legal_available - paid
            assert min(parent_cash_close, parent_earnings_close, rolling_cash) >= 0
            assert isclose(rolling_cash + paid, distributable_total)
            assert isclose(credited_interest, finance_income)
            assert isclose(parent_cash_close + paid, parent_cash + parent_cash_flow)
            assert isclose(parent_earnings_close + paid, parent_earnings + newly_retained)
            owner_cash, parent_cash, parent_earnings = rolling_cash, parent_cash_close, parent_earnings_close
            row.update(distribution=paid / shares, approved_distribution=approved_component / shares,
                       owner_profit=owner_profit, owner_financial_cash=owner_cash, parent_cash=parent_cash,
                       parent_retained_earnings=parent_earnings, upstream=upstream, payout_binding=binding)
        old_revenue, old_nwc, old_reserve, old_productive = (row[key] for key in
            ("revenue", "nwc", "operating_cash", "productive_assets"))
        rows.append(row)

    operating_now = operating_pv(rows, rate, growth, as_of_year=0)
    operating_year5 = operating_pv(rows, rate, growth, as_of_year=5)
    lag = a["financial_distribution_lag_after_y5"]
    finance_value_year5 = realizable_cash(owner_cash, yield_after_tax, rate, lag)
    finance_value_year5 += realizable_cash(other_equity, 0, rate, lag)
    terminal = (operating_year5["value"] + finance_value_year5) / shares
    distributions = [row["distribution"] for row in rows[:5]]
    value, dividends_now, terminal_now = discounted_holder_value(distributions, terminal, rate)

    normalized_margins = [m + margin_shocks[0] for m in a["gross_margins"][:3]] + a["gross_margins"][3:]
    normalized = operating_step(a["normalized_start_revenue"], normalized_margins, opening_revenue,
                                old_nwc, old_reserve, old_productive, a, tax, a["nwc_ratio"], reserve_floor)
    opening_finance_value = realizable_cash(opening_financial_assets - other_equity, yield_after_tax, rate, 5 + lag)
    opening_finance_value += realizable_cash(other_equity, 0, rate, 5 + lag)
    epv = zero_growth_epv(normalized["nopat"] * owner_share, rate, opening_finance_value, shares)
    asset_value = (operating_now["value"] + opening_financial_assets) / shares
    capital_added = rows[4]["operating_capital"] - rows[0]["operating_capital"]
    return {
        "share_value": value, "rate": rate, "steady_growth": growth, "five_year_distributions": distributions,
        "year_5_terminal": terminal, "distribution_present_value": dividends_now, "terminal_present_value": terminal_now,
        "year_5_operating_value_per_share": operating_year5["value"] / shares,
        "year_5_financial_value_per_share": finance_value_year5 / shares,
        "year_5_financial_assets_per_share": (owner_cash + other_equity) / shares,
        "year_5_financial_release_lag": lag, "opening_financial_assets": opening_financial_assets,
        "operating_plus_finance_at_par_check": asset_value, "zero_growth_earnings_value": epv,
        "year_5_value_share_of_today": terminal_now / value,
        "year_10_continuing_operations_pv_share_of_today": operating_now["terminal_pv"] / shares / value,
        "year_11_fcff_growth": rows[10]["owner_fcff"] / rows[9]["owner_fcff"] - 1,
        "operating_roic_ex_goodwill": normalized["nopat"] / starting_capital,
        "operating_roic_incl_goodwill": normalized["nopat"] / (starting_capital + facts["goodwill"]),
        "incremental_roic_y1_to_y5": (rows[4]["nopat"] - rows[0]["nopat"]) / capital_added,
        "years": rows[:5],
    }


def main(data):
    assert isclose(discounted_holder_value([10] * 5, 100, .10)[0], 100)
    assert isclose(realizable_cash(100, 0, .10, 2), 100 / 1.21)

    facts = data["facts"]
    assumptions = data["assumptions"]
    results = {key: forecast(facts, assumptions, params) for key, params in data["scenarios"].items()}
    low, base, high = (results[key] for key in ("base_low", "base", "base_high"))
    assert low["five_year_distributions"] == base["five_year_distributions"] == high["five_year_distributions"]
    public_cases = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    assert all(results[key]["opening_financial_assets"] == base["opening_financial_assets"] for key in public_cases)
    ordered = [results[key]["share_value"] for key in public_cases]
    assert 0 <= ordered[0] and all(left <= right for left, right in zip(ordered, ordered[1:]))
    for case in results.values():
        assert isclose(case["year_11_fcff_growth"], case["steady_growth"], abs_tol=1e-9)

    horizon_note = (
        "四情景均从2026年12月起按五年实际分配及独立第五年末普通股终值定价，股本和期初金融权益桥一致。"
        "核心两端经营与分配路径相同，采用10%及9%权益资本成本。终值分列后续经营现金与低收益留存资金，"
        "结构性不利、周期性偏弱与乐观路径同步改变经营、周转和分红约束。"
    )
    valuation_note = (
        "核心为五年预计实付股利与第五年末普通股终值折现，基准端点采用10%及9%资本成本。"
        "利润包含有证据的安防与高铁监测扩展，普速以旧型在役设备更新为主。第五年末终值由第6—10年"
        "及稳态归母经营现金流和预计延后五年兑现的低收益金融资金组成。"
        f"零增长正常化盈利资本化复核为{low['zero_growth_earnings_value']:.2f}—{high['zero_growth_earnings_value']:.2f}元。"
        f"同为9.5%资本成本，按当前经营现金流加金融资产面值计值为{base['operating_plus_finance_at_par_check']:.2f}元，"
        f"纳入分派约束及低收益留存后为{base['share_value']:.2f}元。"
    )
    dividend_text = "、".join(f"{value:.4f}" for value in base["five_year_distributions"])
    return_model_note = (
        f"第1—5年每股税前实付股利预算{dividend_text}元，第一年内含董事会已通过、截至资料截止尚未见"
        "实施公告的0.3163元。常规预算取约60%正常化归母净利润、母公司付款能力和可分配利润约束。"
        f"第五年末每股终值{low['year_5_terminal']:.2f}—{high['year_5_terminal']:.2f}元，已扣除五年已付股息，"
        "低收益留存另按预计分派时间折现。股本381,274,377股，回购及净注销预算为零。"
    )

    def summarized_case(case):
        return {key: round(case[key], 9) for key in (
            "share_value", "rate", "year_5_terminal", "distribution_present_value", "terminal_present_value",
            "year_5_operating_value_per_share", "year_5_financial_value_per_share", "year_5_financial_assets_per_share",
            "year_5_financial_release_lag", "zero_growth_earnings_value", "operating_plus_finance_at_par_check",
            "year_5_value_share_of_today", "year_10_continuing_operations_pv_share_of_today", "year_11_fcff_growth",
        )} | {"five_year_distributions": [round(x, 9) for x in case["five_year_distributions"]]}

    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": data["information_cutoff"],
        "value_range": {"low": round(low["share_value"], 2), "high": round(high["share_value"], 2), "currency": "CNY"},
        "valuation_note": valuation_note, "return_model_note": return_model_note,
        "scenarios": {key: round(results[key]["share_value"], 2) for key in public_cases}
        | {"currency": "CNY", "horizon_note": horizon_note},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": [round(x, 4) for x in base["five_year_distributions"]],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": round(low["year_5_terminal"], 2), "high": round(high["year_5_terminal"], 2)}
            },
        },
        "scenarios_computation": {key: summarized_case(case) for key, case in results.items()},
        "base_cash_and_equity_bridge": {
            "initial_owner_financial_assets_cny_m": round(base["opening_financial_assets"], 4),
            "initial_parent_cash_and_trading_cny_m": round(facts["parent_cash_h1"] + facts["parent_trading_h1"], 4),
            "initial_parent_retained_earnings_cny_m": round(facts["parent_re_q3"], 4),
            "operating_roic_ex_goodwill": round(base["operating_roic_ex_goodwill"], 4),
            "operating_roic_including_goodwill": round(base["operating_roic_incl_goodwill"], 4),
            "incremental_roic_year_1_to_5": round(base["incremental_roic_y1_to_y5"], 4),
            "base_annual_budget_cny_m_unless_per_share": [
                {key: round(row[key], 4) for key in (
                    "revenue", "nopat", "owner_profit", "owner_fcff", "capex", "rd", "nwc", "owner_financial_cash",
                    "parent_cash", "parent_retained_earnings", "upstream", "distribution", "approved_distribution",
                )} for row in base["years"]
            ],
        },
        "diagnostics": {name: {
            "share_value": round(case["share_value"], 4),
            "distribution_per_share": [round(value, 4) for value in case["five_year_distributions"]],
        } for name, params in data["diagnostics"].items() for case in [forecast(facts, assumptions, params)]},
    }


if __name__ == "__main__":
    config = json.loads((HERE / "2026-Q3-input.json").read_text(encoding="utf-8"))
    print(json.dumps(main(config), ensure_ascii=False, allow_nan=False, indent=2))
