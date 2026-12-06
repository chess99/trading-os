"""中国中免普通股价值。金额亿元，股数亿股。仅使用同目录输入与 Python 标准库。"""
import argparse
import copy
import json
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parent


def present_value(cash_flows, rate, terminal=0.0):
    discounted_cash = sum(cash / (1 + rate)**year for year, cash in enumerate(cash_flows, 1))
    return discounted_cash + terminal / (1 + rate)**len(cash_flows)


def opening_equity(facts, scenario):
    cash = (facts["q3_money"] + facts["estimated_q3_time_deposits"]
            - facts["excluded_declared_cash_dividend"] - facts["restricted_deposits_budget"]
            - facts["operating_cash_reserve"] - facts["minority_financial_assets_budget"]
            - scenario["minority_financial_assets_adjustment"]
            - facts["h1_related_party_deposits"] * scenario["related_deposit_loss"])
    # 仅限上市母公司已能支配的余额，属于上述合并普通股资源的一部分。
    parent_cash = min(facts["parent_available_cash_budget"], cash)
    assert 0 <= parent_cash <= cash
    return cash, parent_cash, facts["owner_bank_debt"]


def operating_year(facts, path, index, previous_working_capital):
    channels = {}
    for name, plan in path["channels"].items():
        initial = plan["revenue"]
        growth = plan["first_growth"]
        revenue = initial * (1 + growth)**min(index, 4)
        revenue *= (1 + plan["later_growth"])**max(0, index - 4)
        revenue *= plan.get("shock", [1.0] * 10)[index]
        margin = plan["pre_rent_margin"] + plan["margin_recovery"] * min(index, 4) / 4
        variable_rent = revenue * plan["variable_rent"]
        fixed_rent = plan["fixed_rent"][index]
        if name == "airports":
            # 浦东 T2/S2、虹桥与首都 T3 分别承担合同固定费。其余机场预算已在 fixed_rent。
            fixed_rent += (facts["shanghai_fixed_cash_rent"] + facts["beijing_fixed_cash_rent"]) * path["hub_fixed_factor"][index]
        after_rent = revenue * margin - variable_rent - fixed_rent
        depreciation = revenue * plan["owned_depreciation_rate"]
        maintenance = revenue * plan["maintenance_rate"]
        tax_rate = plan["cash_tax_rate"] + plan.get("cash_tax_rate_after_2027", 0) * min(index, 3) / 3
        taxes = max(0.0, (after_rent - depreciation) * tax_rate)
        owner_share = plan["parent_profit_share"]
        owner_working_capital = revenue * plan["working_capital_rate"] * owner_share
        channels[name] = {
            "revenue": revenue,
            "fixed_cash_rent": fixed_rent,
            "variable_cash_rent": variable_rent,
            "after_rent_ebitda": after_rent,
            "owner_operating_profit": (after_rent - depreciation - taxes) * owner_share,
            "owner_operating_cash_pre_working_capital": (after_rent - taxes - maintenance) * owner_share,
            "owner_working_capital": owner_working_capital,
            "owner_depreciation": depreciation * owner_share,
            "owner_maintenance_capex": maintenance * owner_share,
        }
    owner_wc = sum(channel["owner_working_capital"] for channel in channels.values())
    wc_investment = owner_wc - previous_working_capital
    growth_capex = path["growth_capex"][index]
    if index < 3:
        growth_capex += path["extra_growth_capex_first_three"]
    owner_pre_wc = sum(channel["owner_operating_cash_pre_working_capital"] for channel in channels.values())
    owner_operating_cash = owner_pre_wc - wc_investment - growth_capex - path["corporate_overhead"]
    assert abs(owner_operating_cash + wc_investment + growth_capex + path["corporate_overhead"] - owner_pre_wc) < 1e-9
    return {
        "channels": channels,
        "revenue": sum(channel["revenue"] for channel in channels.values()),
        "owner_profit_pre_finance": sum(channel["owner_operating_profit"] for channel in channels.values()) - path["corporate_overhead"],
        "owner_operating_cash": owner_operating_cash,
        "owner_operating_cash_before_nonmaintenance_investment": owner_pre_wc - path["corporate_overhead"],
        "owner_working_capital": owner_wc,
        "working_capital_investment": wc_investment,
        "growth_capex": growth_capex,
        "net_owned_capital_addition": growth_capex + sum(channel["owner_maintenance_capex"] - channel["owner_depreciation"]
                                                        for channel in channels.values()),
    }


def project(facts, path):
    cash, parent_cash, debt = opening_equity(facts, path)
    legal_retained = facts["parent_distributable_retained_budget"]
    working_capital = facts["normalized_owner_operating_working_capital"]
    owned_capital = facts["estimated_owner_fixed_and_intangible_capital"]
    years = []
    for i in range(10):
        row = operating_year(facts, path, i, working_capital)
        working_capital = row["owner_working_capital"]
        owned_capital += row["net_owned_capital_addition"]
        operating_cash = row["owner_operating_cash"]
        deposit_income = max(0, cash) * path["net_deposit_yield"]
        interest = debt * path["bank_after_tax_interest_rate"]
        principal = min(debt, path["scheduled_debt_principal"][i])
        # 合并口径的资金本金只滚动一次。母公司从首年正现金按可上划比例、随后持续收股利。
        available_cash = cash + deposit_income + operating_cash - interest - principal
        upstream = min(max(0, operating_cash - interest - principal) * path["upstream_ratio"],
                       max(0, row["owner_profit_pre_finance"] - interest) * path["maximum_legal_upstream_ratio"])
        parent_pre_dividend = parent_cash + deposit_income * path["parent_interest_share"] + upstream
        parent_pre_dividend += min(0, operating_cash - interest - principal) * path["parent_support_share"]
        new_parent_profit = upstream + deposit_income * path["parent_interest_share"]
        legal_pre_dividend = legal_retained + new_parent_profit * (1 - path["parent_statutory_profit_holdback"])
        normalized_profit = row["owner_profit_pre_finance"] + deposit_income - interest
        target_distribution = max(0, path["payout_ratio"] * normalized_profit)
        dividend = min(target_distribution,
                       max(0, parent_pre_dividend - path["parent_reserve"]),
                       max(0, legal_pre_dividend), max(0, available_cash))
        new_cash = available_cash - dividend
        parent_cash = min(new_cash, parent_pre_dividend - dividend)
        legal_retained = legal_pre_dividend - dividend
        new_debt = debt - principal
        assert abs(cash + operating_cash + deposit_income - interest - principal - dividend - new_cash) < 1e-9
        assert new_cash >= 0 and parent_cash >= 0 and legal_retained >= 0
        row.update(owner_common_profit=normalized_profit, legal_retained=legal_retained,
                   cash=new_cash, parent_cash=parent_cash, debt=new_debt,
                   dividends=dividend, interest=interest, principal=principal,
                   deposit_income=deposit_income, upstream=upstream,
                   owner_operating_capital=owned_capital + working_capital + facts["operating_cash_reserve"])
        years.append(row)
        cash, debt = new_cash, new_debt
    return years


def holder_value(years, path, assumptions):
    rate = assumptions["rate"]
    sustainable_growth = assumptions["terminal_growth"]
    incremental_return = assumptions["terminal_incremental_roic"]
    # 第六年后，经营可分现金只含经营、必要资本和存货，银行义务单独计价。
    mature_capacity = years[-1]["owner_operating_cash_before_nonmaintenance_investment"]
    mature_capacity *= 1 + sustainable_growth
    mature_cash = mature_capacity * (1 - sustainable_growth / incremental_return)
    assert mature_cash > 0 and 0 <= sustainable_growth < rate and sustainable_growth < incremental_return
    terminal_operating = mature_cash / (rate - sustainable_growth)
    year_five = years[4]
    operating_after_year_five = present_value(
        [year["owner_operating_cash"] for year in years[5:]], rate, terminal_operating
    )
    # 现金在第五年结存，以可回收率估计剩余金融价值。第五年后本金不再与经营流重复滚入。
    financial_at_five = (
        year_five["cash"] * assumptions["cash_recovery"] - year_five["debt"]
        + path["affiliate_value"] - path["other_nonoperating_obligations"]
    )
    residual = operating_after_year_five + financial_at_five
    dividends = [year["dividends"] for year in years[:5]]
    today = present_value(dividends, rate, residual)
    return {
        "rate": rate, "terminal_growth": sustainable_growth,
        "terminal_incremental_roic": incremental_return, "cash_recovery": assumptions["cash_recovery"],
        "today": today, "year_5_residual": residual,
        "year_5_operating_value": operating_after_year_five, "year_5_financial_value": financial_at_five,
        "year_10_operating_terminal_pv_share": terminal_operating / (1 + rate)**10 / today,
        "distributions": dividends,
    }


def normal_earnings_value(facts, base, years, assumptions):
    # 去掉暂时的周转释放及外部融资利息，维持租金和维持性资本，再扣尚未支付的工程预算。
    normalized_cash = sum(row["owner_operating_cash_before_nonmaintenance_investment"] for row in years[2:5]) / 3
    normalized_cash *= 1 - assumptions["normal_growth"] / assumptions["normal_incremental_roic"]
    operating = normalized_cash / (assumptions["normal_cap_rate"] - assumptions["normal_growth"])
    cash, _, debt = opening_equity(facts, base)
    excess = cash * assumptions["normal_cash_recovery"] - debt + base["affiliate_value"] - base["other_nonoperating_obligations"]
    staged_projects = present_value(base["growth_capex"][:5], assumptions["normal_cap_rate"])
    return {"cash": normalized_cash, "operating": operating, "financial": excess,
            "growth_capex_pv": staged_projects, "equity": operating + excess - staged_projects}


def selected_rows(years):
    result = {}
    for i in (0, 2, 4, 9):
        result[str(i + 1)] = years[i]
    return result


def summarize_trading_amount(liquidity):
    stats = {}
    for security, values in liquidity.items():
        sessions = values["trading_amount_by_date"]
        assert len(sessions) == 20 and sorted(sessions) == list(sessions)
        amounts = list(sessions.values())
        stats[security] = {"currency": values["currency"], "first": min(sessions), "last": max(sessions),
                           "sessions": len(sessions), "daily_mean": mean(amounts), "daily_median": median(amounts)}
    return stats


def solve(data):
    facts = data["facts"]
    paths = data["paths"]
    assert facts["a_shares"] + facts["h_shares"] == facts["diluted_ordinary_shares"]
    shares = facts["diluted_ordinary_shares"] / 1e8
    assert abs(facts["excluded_declared_cash_dividend"] - shares * facts["excluded_declared_per_share"]) < 1e-8
    assert abs(present_value([11.0, 12.1], 0.10, 0) - 20.0) < 1e-10
    runs = {name: project(facts, path) for name, path in paths.items()}
    mapping = {"structural_bear": "structural_bear", "cyclical_bear": "cyclical_bear",
               "base_low": "base", "base_high": "base", "bull": "bull"}
    values = {name: holder_value(runs[path_name], paths[path_name], data["assumptions"][name])
              for name, path_name in mapping.items()}
    distributions = values["base_low"]["distributions"]
    assert distributions == values["base_high"]["distributions"]
    monetary_anchors = [round(values[name]["today"] / shares, 2) for name in mapping]
    assert all(value >= 0 for value in monetary_anchors) and monetary_anchors == sorted(monetary_anchors)
    anchors = dict(zip(mapping, monetary_anchors))

    for end in ("base_low", "base_high"):
        entry = values[end]
        reconstructed = present_value([distribution / shares for distribution in distributions],
                                      entry["rate"], entry["year_5_residual"] / shares)
        assert abs(reconstructed - entry["today"] / shares) < 1e-10

    hkd_per_cny = 1 / facts["cny_per_hkd"]
    terminal = {end: values[f"base_{end}"]["year_5_residual"] / shares for end in ("low", "high")}
    formal_return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": data["information_cutoff"],
        "base_case_distributions_per_share": [x / shares for x in distributions],
        "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
    }
    auxiliary = normal_earnings_value(facts, paths["base"], runs["base"], data["auxiliary"])
    auxiliary["per_share"] = auxiliary["equity"] / shares
    y1, y5 = runs["base"][0], runs["base"][4]
    delta_capital = y5["owner_operating_capital"] - y1["owner_operating_capital"]
    delta_profit = y5["owner_profit_pre_finance"] - y1["owner_profit_pre_finance"]
    sensitivities = {}
    for case, edits in data["sensitivities"].items():
        path = copy.deepcopy(paths["base"])
        for field, amount in edits.items():
            target, name = field.split(".")
            if target == "path":
                path[name] += amount
            else:
                path["channels"][target][name] += amount
        s = holder_value(project(facts, path), path, data["assumptions"]["base_high"])
        sensitivities[case] = (s["today"] - values["base_high"]["today"]) / shares
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": formal_return_model,
        "scenarios": {"currency": "CNY", **anchors, "horizon_note": data["horizon_note"]},
        "return_model_note": data["return_model_note"],
        "base_reconciliation": {end: {k: v for k, v in values[end].items() if k != "distributions"}
                                for end in ("base_low", "base_high")},
        "operating_forecast": {name: selected_rows(years) for name, years in runs.items()},
        "opening_common_financial": dict(zip(("owner_surplus_cash", "parent_available_cash", "owner_debt"),
                                             opening_equity(facts, paths["base"]))),
        "first_to_fifth_year_capital_return": {"operating_capital_increase": delta_capital,
                                              "taxed_operating_profit_increase": delta_profit,
                                              "increase_ratio": delta_profit / delta_capital},
        "auxiliary_earnings_power": auxiliary, "sensitivities_cny_per_share_vs_base_high": sensitivities,
        "trading_amount_last_20_sessions": summarize_trading_amount(data["liquidity"]),
        "h_share_economic_bridge": {
            "cny_per_hkd": facts["cny_per_hkd"], "ordinary_shares_per_unit": 1,
            "gross_scenario_hkd": {name: round(value * hkd_per_cny, 2) for name, value in anchors.items()},
            "gross_distributions_hkd_per_share": [amount * hkd_per_cny / shares for amount in distributions],
            "southbound_net_dividend_hkd_per_share": [amount * hkd_per_cny / shares * (1 - facts["southbound_tax_rate"])
                                                     for amount in distributions],
            "year_5_residual_hkd_per_share": {end: amount * hkd_per_cny for end, amount in terminal.items()},
        },
        "annual_dividend_and_financial_bridge": [{k: row[k] for k in ("dividends", "owner_common_profit", "cash",
                                                   "debt", "upstream", "interest", "principal", "parent_cash",
                                                   "deposit_income", "legal_retained")}
                                                  for row in runs["base"][:5]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path, default=ROOT / "2026-Q3-output.json")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    result = solve(data)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
