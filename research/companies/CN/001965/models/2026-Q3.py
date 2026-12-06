#!/usr/bin/env python3
"""招商公路 2026-Q3。金额用亿元，股数用亿股，每股金额用元。"""

import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENDPOINTS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


def present_value(payments, rate):
    return sum(payment / (1 + rate) ** year for year, payment in enumerate(payments, 1))


def holder_value(distributions, terminal, rate):
    return present_value(distributions, rate) + terminal / (1 + rate) ** len(distributions)


def finite_cashflow(cash, growth, years, rate):
    """有限期限内按给定增速收现，权利终止时按零残值处理。"""
    return present_value([cash * (1 + growth) ** index for index in range(years)], rate)


def funding_budget(opening, shared, case, distributions=None):
    """在支付普通股之前完成养护、扩建、融资、少数股东与集团现金保留。"""
    ordinary_debt = sum(opening["economic_debt_components"].values())
    perpetual = opening["perpetual_economic_principal"]
    cash = opening["cash_equivalents"] - opening["finance_company_deposit"] * case["deposit_haircut"]
    parent = case["parent_cash"]
    parent_cash = shared["opening_parent_cash_proxy"] - parent["deposit_share"] * opening["finance_company_deposit"] * case["deposit_haircut"]
    parent_debt = shared["opening_parent_financing_proxy"]
    parent_headroom = shared["opening_parent_distributable_profit_proxy"]
    rows = []
    for index, (legacy, expanded, other, associate_cash, maintenance, project, commitment,
                minority, debt_change, declared_profit, target_payout) in enumerate(
        zip(case["legacy_operating_cash"], case["expanded_operating_cash"], case["other_operating_cash"],
            case["investee_cash_collected"], case["maintenance"], case["project_payments"],
            shared["fund_commitment"], case["minority_cash"], case["net_debt_issuance"],
            case["ordinary_profit_base_for_distribution"],
            case["payout"], strict=True)
    ):
        rate = case["debt_rates"][index]
        debt_end = ordinary_debt + debt_change
        debt_interest = (ordinary_debt + debt_end) / 2 * rate
        perpetual_coupon = perpetual * case["perpetual_rates"][index]
        business_cash = legacy + expanded + other + associate_cash - maintenance - project - commitment
        parent_headroom += declared_profit * parent["legal_profit_share"]
        parent_net_borrowing = parent["net_borrowing"][index]
        parent_debt_end = parent_debt + parent_net_borrowing
        parent_interest = (parent_debt + parent_debt_end) / 2 * rate
        parent_direct_cash = parent["legacy_and_other_operating_cash"][index] + expanded
        parent_investee_cash = associate_cash * parent["direct_investee_fraction"]
        sub_cash = parent["subsidiary_remittance"][index]
        parent_maintenance = parent["maintenance"][index]
        assert sub_cash + parent["legacy_and_other_operating_cash"][index] <= legacy + other
        assert 0 <= parent_maintenance <= maintenance
        assert 0 <= parent_debt_end <= debt_end
        parent_pre_distribution = (parent_cash + parent_direct_cash + parent_investee_cash + sub_cash
                                   + parent_net_borrowing - project - parent_maintenance - commitment
                                   - parent_interest - perpetual_coupon)
        parent_available = parent_pre_distribution - parent["minimum_cash"]
        pre_distribution = cash + business_cash + debt_change - debt_interest - perpetual_coupon - minority
        legal_budget = min(parent_headroom, parent_available)
        cash_capacity = max(0, min(pre_distribution - case["operating_cash_floor"], legal_budget))
        target_cash = declared_profit * target_payout
        if distributions is None:
            distribution_per_share = round(min(target_cash, cash_capacity) / opening["shares"], 4)
        else:
            distribution_per_share = distributions[index]
        common_cash = distribution_per_share * opening["shares"]
        assert 0 <= common_cash <= cash_capacity + 0.0035
        cash_end = pre_distribution - common_cash
        parent_cash_end = parent_pre_distribution - common_cash
        assert cash_end >= case["operating_cash_floor"] - 0.0035
        assert parent["minimum_cash"] - 0.0035 <= parent_cash_end <= cash_end
        assert debt_end >= 0
        assert isclose(cash_end - cash,
                       business_cash + debt_change - debt_interest - perpetual_coupon - minority - common_cash,
                       abs_tol=1e-9)
        parent_headroom -= common_cash
        rows.append({
            "year": shared["projection_years"][index], "operating_cash": legacy + expanded + other,
            "investee_cash": associate_cash, "maintenance": maintenance, "project_payments": project,
            "fund_commitment": commitment, "minority_cash": minority, "ordinary_debt_interest": debt_interest,
            "perpetual_coupon": perpetual_coupon, "net_debt_issuance": debt_change, "ending_debt": debt_end,
            "parent_cash_available": parent_available, "group_cash_capacity": cash_capacity,
            "parent_direct_investee_cash": parent_investee_cash, "parent_subsidiary_remittance": sub_cash,
            "parent_ending_cash": parent_cash_end, "parent_ending_debt": parent_debt_end,
            "cash_paid_to_common": common_cash, "per_share": distribution_per_share, "ending_cash": cash_end,
        })
        cash, ordinary_debt = cash_end, debt_end
        parent_cash, parent_debt = parent_cash_end, parent_debt_end
    return rows


def terminal_bridge(rows, opening, shared, case):
    """第5年末，从合并经营资产和参股现金流折算到招商公路普通股。"""
    tail = case["tail"]
    last = rows[-1]
    first_tail_year = last["year"] + 1
    residual_rate = case["tail_asset_rate"]
    net_legacy = case["legacy_operating_cash"][-1] - tail["legacy_maintenance"]
    net_expanded = case["expanded_operating_cash"][-1] - tail["expanded_maintenance"]
    net_other = case["other_operating_cash"][-1] - tail["other_maintenance"]
    assert isclose(
        tail["legacy_maintenance"] + tail["expanded_maintenance"] + tail["other_maintenance"],
        last["maintenance"], abs_tol=1e-9,
    )
    assert isclose(sum(cohort["share"] for cohort in tail["legacy_cohorts"]), 1, abs_tol=1e-9)
    assert isclose(sum(cohort["share"] for cohort in tail["investee_cohorts"]), 1, abs_tol=1e-9)
    operating_legacy = sum(
        finite_cashflow(net_legacy * cohort["share"] * (1 + cohort["growth"]), cohort["growth"],
                        max(0, cohort["end_year"] - first_tail_year + 1), residual_rate)
        for cohort in tail["legacy_cohorts"]
    )
    expansion = finite_cashflow(
        net_expanded * (1 + tail["expanded_growth"]), tail["expanded_growth"],
        max(0, tail["expanded_end_year"] - first_tail_year + 1), residual_rate,
    )
    # 非路产团队以可持续的小额净经营现金估值，未来维护已从现金中扣除。
    other_operations = net_other / residual_rate
    investee = sum(
        finite_cashflow(last["investee_cash"] * cohort["share"] * (1 + cohort["growth"]), cohort["growth"],
                        cohort["years"], case["tail_investee_rate"])
        for cohort in tail["investee_cohorts"]
    )
    # 少数股东按已扣其对应项目融资的可持续权益现金流定价，避免重复扣一遍少数权益账面值。
    minority = finite_cashflow(
        last["minority_cash"] * (1 + tail["minority_growth"]), tail["minority_growth"],
        tail["minority_years"], case["tail_investee_rate"],
    ) * tail.get("minority_value_factor", 1)
    excess_cash = max(0, last["ending_cash"] - case["operating_cash_floor"]) * tail["cash_realization"]
    bridge = {
        "legacy_roads": operating_legacy,
        "expanded_jingjintang": expansion,
        "other_operations": other_operations,
        "investee_distributions": investee,
        "excess_cash": excess_cash,
        "ordinary_debt": -last["ending_debt"],
        "perpetual": -opening["perpetual_economic_principal"],
        "minority_equity": -minority,
    }
    bridge["common_equity"] = max(0, sum(bridge.values()))
    bridge["common_per_share"] = bridge["common_equity"] / opening["shares"]
    return bridge


def project_npv(case, terminal):
    net_payments = [
        cash - maintenance - capital for cash, maintenance, capital in zip(
            case["expanded_operating_cash"], case["expanded_maintenance"], case["project_payments"],
            strict=True,
        )
    ]
    return holder_value(net_payments, terminal["expanded_jingjintang"], case["tail_asset_rate"])


def residual_income_check(opening, case, rows, check):
    """按普通股账面与经济利润独立校验，期末按存量可回收权益收敛。"""
    book = opening["parent_equity"] - opening["other_equity_instruments"]
    start_book = book
    rate = check["discount_rate"]
    profits = case["operating_period_ordinary_earnings"]
    residual = []
    for profit, row in zip(profits, rows, strict=True):
        residual.append(profit - book * rate)
        book += profit - row["cash_paid_to_common"]
    for _ in range(check["tail_years"]):
        profit = book * check["tail_roe"]
        residual.append(profit - book * rate)
        book += profit * (1 - check["tail_payout"])
    closing_adjustment = book * (check["closing_recovery"] - 1)
    return (start_book + present_value(residual, rate)
            + closing_adjustment / (1 + rate) ** len(residual)) / opening["shares"]


def build_model(data):
    opening = data["opening_q3"]
    shared = data["assumptions"]
    cases = data["cases"]
    assert isclose(opening["gross_group_equity"] - opening["minority_book"],
                   opening["parent_equity"], abs_tol=1e-8)
    assert isclose(opening["money_funds"] - opening["restricted_and_cash_exclusions"],
                   opening["cash_equivalents"], abs_tol=1e-8)
    assert opening["issued_shares"] - opening["treasury_shares"] + opening["incremental_dilution"] == opening["shares"]
    assert sum(shared["fund_commitment"]) == data["events"]["ai_fund_total_commitment"]
    scenarios = {}
    bridge_output = {}
    common_distributions = funding_budget(opening, shared, cases["base_low"])
    distributions = [row["per_share"] for row in common_distributions]
    budgets = {}
    for name in ENDPOINTS:
        case = cases[name]
        common = distributions if name in ("base_low", "base_high") else None
        rows = funding_budget(opening, shared, case, common)
        budgets[name] = rows
        terminal = terminal_bridge(rows, opening, shared, case)
        terminal_ps = round(terminal["common_per_share"], 4)
        cash_per_share = [row["per_share"] for row in rows]
        discount_rate = case["holder_discount_rate"]
        fair_value = holder_value(cash_per_share, terminal_ps, discount_rate)
        scenarios[name] = round(fair_value, 2)
        bridge_output[name] = {
            "value": scenarios[name], "unrounded_value": round(fair_value, 8), "rate": discount_rate,
            "five_distributions": cash_per_share, "terminal_value": terminal_ps,
            "terminal_pv_fraction": round(1 - present_value(cash_per_share, discount_rate) / fair_value, 4),
            "terminal_common_equity_bridge": {key: round(value, 4) for key, value in terminal.items()},
            "cumulative_project_cash": sum(row["project_payments"] for row in rows),
            "jingjintang_project_npv_pre_financing": round(project_npv(case, terminal), 2),
        }
    assert list(scenarios.values()) == sorted(scenarios.values()) and min(scenarios.values()) > 0
    assert [row["per_share"] for row in budgets["base_high"]] == distributions
    rest = data["result_contract"]
    year5 = {"low": bridge_output["base_low"]["terminal_value"],
             "high": bridge_output["base_high"]["terminal_value"]}
    assert year5["low"] < year5["high"]
    checks = {name: round(residual_income_check(opening, cases[name], budgets[name], assumption), 2)
              for name, assumption in data["residual_income_check"].items()}
    base_case = cases["base_low"]
    sensitivity = {}
    for name, change in data["sensitivities"].items():
        altered = deepcopy(base_case)
        if "investee_cash_factor" in change:
            altered["investee_cash_collected"] = [
                amount * change["investee_cash_factor"] for amount in base_case["investee_cash_collected"]
            ]
        if "expanded_end_year" in change:
            altered["tail"]["expanded_end_year"] = change["expanded_end_year"]
        if "project_cost" in change:
            altered["project_payments"][0] += change["project_cost"]
            altered["net_debt_issuance"][0] += change["project_cost"]
            altered["parent_cash"]["net_borrowing"][0] += change["project_cost"]
        if "subsidiary_remittance_factor" in change:
            altered["parent_cash"]["subsidiary_remittance"] = [
                receipt * change["subsidiary_remittance_factor"]
                for receipt in base_case["parent_cash"]["subsidiary_remittance"]
            ]
        if "terminal_minority_equity_factor" in change:
            altered["tail"]["minority_value_factor"] = change["terminal_minority_equity_factor"]
        rows = funding_budget(opening, shared, altered)
        terminal = terminal_bridge(rows, opening, shared, altered)
        value = holder_value([row["per_share"] for row in rows], terminal["common_per_share"],
                             altered["holder_discount_rate"])
        sensitivity[name] = round(value - bridge_output["base_low"]["unrounded_value"], 2)
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "information_cutoff": data["information_cutoff"],
        "value_range": {"low": scenarios["base_low"], "high": scenarios["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": year5},
        },
        "scenarios": {"currency": "CNY", **scenarios, "horizon_note": rest["horizon_note"]},
        "return_model_note": rest["note"],
        "five_year_cash_budget_base_low": [{key: round(value, 4) for key, value in row.items()}
                                             for row in budgets["base_low"]],
        "scenario_bridge": bridge_output,
        "residual_income_check": checks,
        "sensitivity_per_share_vs_base_low": sensitivity,
    }


def checks():
    # 10%折现率下，两年依次收11和12.1元，第二年末另有121元，现值=10+10+100=120元。
    assert isclose(holder_value([11.0, 12.1], 121.0, 0.1), 120.0)
    assert isclose(finite_cashflow(11.0, 0.1, 3, 0.1), 30.0)
    assert finite_cashflow(4.0, 0.02, 0, 0.1) == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE / "2026-Q3-input.json")
    parser.add_argument("--output", type=Path, help="输出文件，省略时写至标准输出")
    args = parser.parse_args()
    checks()
    result = build_model(json.loads(args.input.read_text(encoding="utf-8")))
    report = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
