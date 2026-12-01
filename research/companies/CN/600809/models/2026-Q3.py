"""山西汾酒。直接运行本文件，读取同目录输入并重建简明结果。经营金额为亿元。"""
import json
from math import isclose
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def forecast(facts, opening, path):
    group = (
        facts["cash"] + facts["other_current_assets"] - opening["other_current_nondeposit_allowance"]
        - facts["pledged_deposits_h1"] - opening["operating_reserve"] - facts["minority_equity"]
        - facts["old_dividend_payable"] + opening["fy26_q4_cash_surplus_credit"]
    )
    initial_free_cash = group
    parent = opening["parent_available"]
    legal = facts["parent_retained_h1"]
    assert 0 <= parent <= group and legal >= 0
    home = facts["home_9m"] + (facts["home_fy25"] - facts["home_prior_9m"]) * (1 + opening["fy26_home_q4_growth"])
    away = facts["away_9m"] + (facts["away_fy25"] - facts["away_prior_9m"]) * (1 + opening["fy26_away_q4_growth"])
    prior_profit = facts["common_earnings_9m"] + opening["fy26_q4_common_profit"]
    rows = []
    for year in range(5):
        prior_revenue = home + away + opening["other_revenue"]
        home *= 1 + path["home_growth"][year]
        away *= 1 + path["away_growth"][year]
        revenue = home + away + opening["other_revenue"]
        earnings = revenue * path["margins"][year]
        net_capex = path["gross_capex"][year] - path["owned_da"][year]
        working = max(0, revenue - prior_revenue) * path["growth_working_capital"] + path["working_drain"][year]
        cash_interest = group * opening["net_cash_yield"]
        common_profit = earnings + cash_interest
        fcfe = common_profit - net_capex - working - path["rent_cash_gap"][year]
        cash_before = group
        parent_cash_in = fcfe * path["parent_share"]
        parent += parent_cash_in
        group += fcfe
        dividend = min(prior_profit * path["payout"][year], legal, parent, group)
        assert 0 <= dividend <= group and dividend <= legal
        legal += common_profit * path["parent_profit_share"] - dividend
        parent -= dividend
        group -= dividend
        assert 0 <= parent <= group and isclose(group, cash_before + fcfe - dividend)
        rows.append(dict(revenue=revenue, earnings=earnings, interest=cash_interest, net_capex=net_capex, working=working,
                         fixed_and_working=net_capex+working, fcfe=fcfe, dividend=dividend,
                         group=group, parent=parent, legal=legal))
        prior_profit = common_profit
    return rows, initial_free_cash


def present_value(dividends, terminal, discount):
    return sum(dividend / (1 + discount) ** year for year, dividend in enumerate(dividends, 1)) + terminal / (1 + discount)**len(dividends)


def value(rows, path, terms, shares):
    last = rows[-1]
    rate, growth, roic = (terms[key] for key in ("discount", "growth", "incremental_return"))
    assert 0 <= growth < rate and growth < roic
    delay = path["defer_years"]
    dividends = [row["dividend"] / shares for row in rows]
    immediate = min(last["parent"], last["legal"])
    # 正常派息至少再用一年，其余现金需等子公司结算与法定利润释放。
    eligible_cash = immediate / (1 + rate) + (last["group"] - immediate) / (1 + rate)**delay
    upstream_factor = path["parent_share"] + (1 - path["parent_share"]) / (1 + rate)**delay
    new_fcfe = last["earnings"] * (1 + growth) * (1 - growth / roic)
    terminal = (new_fcfe * upstream_factor / (rate - growth) + eligible_cash) / shares
    value_now = present_value(dividends, terminal, rate)
    result = dict(value=round(value_now, 2), terminal=round(terminal, 2),
                  terminal_pv_share=round(terminal / (1+rate)**5/value_now, 4),
                  terminal_cash_per_share=round(eligible_cash/shares, 2))
    if "exit_pe" in terms:
        exit_equity = (last["earnings"] * terms["exit_pe"] + eligible_cash) / shares
        result["earnings_cross_check"] = round(present_value(dividends, exit_equity, rate), 2)
    return result


def main():
    data = json.loads((DIRECTORY / f"{PERIOD}-input.json").read_text())
    facts, opening, paths = data["facts"], data["opening"], data["paths"]
    assert isclose(present_value([1, 1], 10, 0.10), 10)
    base, initial = forecast(facts, opening, paths["base"])
    ends = {k: value(base, paths["base"], terms, facts["shares"]) for k, terms in data["base_bounds"].items()}
    stress = {}
    for scenario in ("structural", "cyclical", "bull"):
        path = paths[scenario]
        rows, same_cash = forecast(facts, opening, path)
        assert isclose(initial, same_cash)
        stress[scenario] = value(rows, path, path, facts["shares"])
        stress[scenario].update(y5_revenue=round(rows[-1]["revenue"],2), y5_profit=round(rows[-1]["earnings"],2),
                                y5_cash=round(rows[-1]["group"],2))
    anchors = dict(structural_bear=stress["structural"]["value"], cyclical_bear=stress["cyclical"]["value"],
                   base_low=ends["low"]["value"], base_high=ends["high"]["value"], bull=stress["bull"]["value"])
    assert list(anchors.values()) == sorted(anchors.values()) and anchors["structural_bear"] > 0
    paid = [round(row["dividend"] / facts["shares"], 4) for row in base]
    terminals = {k: row["terminal"] for k,row in ends.items()}
    for k, terms in data["base_bounds"].items():
        assert abs(present_value(paid, terminals[k], terms["discount"]) - ends[k]["value"]) < 0.011
    sensitivity_paths = {
        "cash_transfer_stress": (
            dict(paths["base"], parent_share=0.55, parent_profit_share=0.58, defer_years=5),
            dict(opening, parent_available=35),
        ),
        "margin_minus_three_points": (
            dict(paths["base"], margins=[m - 0.03 for m in paths["base"]["margins"]]), opening,
        ),
        "extra_cash_capex_20": (
            dict(paths["base"], gross_capex=[c + 4 for c in paths["base"]["gross_capex"]]), opening,
        ),
    }
    sensitivities = {}
    for name, (path, opening_case) in sensitivity_paths.items():
        rows, _ = forecast(facts, opening_case, path)
        sensitivities[name] = {k: value(rows, path, terms, facts["shares"])["value"]
                               for k, terms in data["base_bounds"].items()}
        sensitivities[name]["distributions"] = [round(row["dividend"]/facts["shares"], 2) for row in rows]
    result = dict(symbol=data["symbol"], report_period=PERIOD,
                  value_range=dict(currency="CNY", low=anchors["base_low"], high=anchors["base_high"]),
                  return_model=dict(schema_version=1,method="annual_common_equity_irr_v1",currency="CNY",
                                    model_as_of=data["as_of"],base_case_distributions_per_share=paid,
                                    base_case_terminal_equity_value_range_per_share=dict(year_5=terminals)),
                  scenarios=dict(currency="CNY", **anchors), base_valuation=ends, alternative_paths=stress, sensitivities=sensitivities,
                  opening_free_cash=round(initial,2), base_years=[{k: round(v,2) for k,v in row.items()} for row in base])
    result["return_model_note"] = data["return_model_note"]
    result["valuation_note"] = data["valuation_note"]
    result["information_cutoff"] = data["as_of"]
    result["scenarios"]["horizon_note"] = data["horizon_note"]
    (DIRECTORY / f"{PERIOD}-output.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
