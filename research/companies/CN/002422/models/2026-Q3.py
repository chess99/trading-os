#!/usr/bin/env python3
"""Model Kelun Pharmaceutical ordinary equity. CNY billions and billion shares."""

import argparse
import copy
import json
import math
from pathlib import Path


def interpolate(anchors, year):
    for index, (right_year, right_value) in enumerate(anchors):
        if year <= right_year:
            if index == 0:
                return right_value
            left_year, left_value = anchors[index - 1]
            weight = (year - left_year) / (right_year - left_year)
            return left_value + weight * (right_value - left_value)
    return anchors[-1][1]


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def value_at_cutoff(distributions, remaining_equity, rate):
    return present_value(distributions, rate) + remaining_equity / (1 + rate) ** len(distributions)


def settle(state, profit, funding_cash, minimum, budget, principal=0, receipt=0):
    """Pay only from the legal issuer's own remaining cash and legal earnings."""
    cash_available = state["cash"] + funding_cash + receipt - principal
    legal_available = state["legal"] + profit + receipt
    payment = max(0.0, min(budget, cash_available - minimum, legal_available))
    closing = {"cash": cash_available - payment, "legal": legal_available - payment,
               "debt": state["debt"] - principal}
    assert math.isclose(state["cash"] + funding_cash + receipt,
                        closing["cash"] + principal + payment, abs_tol=1e-10)
    assert math.isclose(state["legal"] + profit + receipt,
                        closing["legal"] + payment, abs_tol=1e-10)
    assert closing["debt"] >= -1e-10
    return closing, payment


def manufacturing_step(state, nopat, capex_net_of_depreciation, working_capital_change, cfg, year,
                       financed_rate, managed_dividends, receipt=0, dividend_cap=None):
    interest_after_tax = state["debt"] * financed_rate * (1 - cfg["tax"])
    earnings = nopat - interest_after_tax
    cash_flow = earnings - capex_net_of_depreciation - working_capital_change
    principal = min(state["debt"], cfg["repay_annual"] if year <= 5 else cfg["repay_later"])
    if managed_dividends:
        excess = max(0, state["cash"] - cfg["minimum_cash"])
        allowance = min(max(0, earnings) * cfg["payout"], max(0, cash_flow))
        budget = allowance + (0.40 * excess if year > 5 else 0)
    elif dividend_cap is not None:
        budget = dividend_cap
    else:
        excess = max(0, state["cash"] - cfg["minimum_cash"])
        budget = max(0, cash_flow + receipt - principal) + 0.35 * excess
    legal_profit = earnings - max(0, earnings) * cfg["legal_reserve"]
    closing, payout = settle(state, legal_profit, cash_flow,
                             cfg["minimum_cash"], budget, principal, receipt)
    assert closing["cash"] >= 0, (year, closing)
    return closing, payout, cash_flow, earnings, interest_after_tax


def licensed_product(year, cfg, shared, prior):
    # Equivalent treatment courses and manufacturer's net realised revenue per course.
    treated = interpolate(cfg["china_patients_thousands"], year)
    china_price = interpolate(cfg["china_net_price_thousands"], year)
    other_cn = interpolate(cfg["china_other_products"], year)
    china_sales = treated * china_price / 1_000 + other_cn
    foreign_patients = interpolate(cfg["foreign_patients_thousands"], year)
    foreign_price = interpolate(cfg["foreign_net_price_thousands"], year)
    foreign_sales = foreign_patients * foreign_price / 1_000
    royalties_accrued = foreign_sales * cfg["royalty"]
    # Payment crosses a reporting year for part of the accrual, with a net withholding allowance.
    def cash_royalty(royalty):
        return royalty * (1 - shared["royalty_cash_haircut"])
    lag = shared["royalty_one_year_lag"]
    royalties_cash = cash_royalty((1 - lag) * royalties_accrued + lag * prior["royalty"])
    milestones = cfg["milestone_cash"].get(str(year), 0)
    rd = interpolate(cfg["research"], year)
    cogs = china_sales * cfg["product_cost"]
    selling = china_sales * interpolate(cfg["selling_ratio"], year)
    overhead = interpolate(cfg["overhead"], year)
    related_services = interpolate(cfg["related_services_within_selling"], year)
    assert selling + 1e-10 >= related_services
    ebit = china_sales - cogs - selling - rd - overhead
    # China taxes are conservatively reserved on positive combined income without tax-loss credits.
    tax = max(0, ebit + royalties_accrued + milestones) * shared["tax"]
    profit = ebit + cash_royalty(royalties_accrued) + milestones - tax
    capex_net = interpolate(cfg["net_capex"], year)
    working_capital = china_sales * shared["working_capital"]
    wc_change = working_capital - prior["working_capital"]
    fcf = ebit + royalties_cash + milestones - tax - capex_net - wc_change
    return {"eq_treated_china_k": treated, "china_net_price_cny_k": china_price,
            "china_sales": china_sales, "foreign_sales": foreign_sales,
            "foreign_patients_k": foreign_patients,
            "royalty": royalties_accrued, "royalty_cash": royalties_cash,
            "milestone_cash": milestones, "rd": rd, "profit": profit, "fcf": fcf,
            "net_capex": capex_net, "working_capital": working_capital,
            "related_services_within_selling": related_services}


def project(model, path):
    common = model["common"]
    states = copy.deepcopy(common["opening"])
    mature = path["mature"]
    cy = path["chuanning"]
    bio = path["biotech"]
    models = common["manufacturers"]
    last_financial = common["turnaround_year"]
    prev_mature_sales = common["mature_sales_reference"]
    prev_cy_sales = common["chuanning_sales_reference"]
    prev_bio = {"working_capital": common["biotech"]["initial_working_capital"], "royalty": 0}
    results = []
    closed = False

    for year in range(1, last_financial + 1):
        growth_factor = (1 + path["terminal_growth"]) ** max(0, year - 10)
        infusion_units = interpolate(mature["infusion_billion_units"], year) * growth_factor
        infusion_price = interpolate(mature["infusion_net_price"], year)
        mature_sales = (infusion_units * infusion_price
                        + interpolate(mature["other_sales"], year) * growth_factor)
        mature_margin = interpolate(mature["ebit_margin"], year)
        mature_nopat = mature_sales * mature_margin * (1 - models["parent"]["tax"])
        mature_capex_net = interpolate(mature["net_capex"], year) * growth_factor
        mature_wc = (mature_sales - prev_mature_sales) * mature["wc_ratio"]
        prev_mature_sales = mature_sales
        parent_fraction = common["mature_parent_fraction"]
        cy_sales = common["chuanning_sales_reference"] * interpolate(cy["volume_index"], year)
        cy_sales *= interpolate(cy["net_price_index"], year) * growth_factor
        cy_nopat = cy_sales * interpolate(cy["ebit_margin"], year) * (1 - models["chuanning"]["tax"])
        cy_capex_net = interpolate(cy["net_capex"], year) * growth_factor
        cy_wc = (cy_sales - prev_cy_sales) * cy["wc_ratio"]
        prev_cy_sales = cy_sales
        affiliate = path["affiliate_dividend"] * growth_factor

        states["other"], other_dividend, other_fcf, other_profit, _ = manufacturing_step(
            states["other"], mature_nopat * (1 - parent_fraction),
            mature_capex_net * (1 - parent_fraction), mature_wc * (1 - parent_fraction),
            models["other"], year, path["debt_rate"], True,
        )
        states["chuanning"], cy_dividend, cy_fcf, cy_profit, _ = manufacturing_step(
            states["chuanning"], cy_nopat, cy_capex_net, cy_wc,
            models["chuanning"], year, path["debt_rate"], True,
        )

        biotech = licensed_product(year, bio, common["biotech"], prev_bio)
        release = 0.
        biotech_dividend = 0.
        if not closed:
            # A failed programme is curtailed while there is enough cash to wind down,
            # with no assumed claim on the parent or new financing.
            exit_year = bio["exit_year"]
            cash_after_ops = states["biotech"]["cash"] + biotech["fcf"]
            if year == exit_year or cash_after_ops < common["biotech"]["shutdown_threshold"]:
                winddown_cost = common["biotech"]["winddown_cost"]
                # Only current residual working capital is released. Earlier changes are in fcf.
                post_creditor_cash = cash_after_ops + biotech["working_capital"] - winddown_cost
                assert post_creditor_cash >= 0
                release = post_creditor_cash * bio.get("exit_cash_realisation", common["biotech"]["exit_cash_realisation"])
                states["biotech"] = {"cash": 0, "legal": 0, "debt": 0}
                closed = True
            else:
                # Optional sensitivity: a formally approved loss offset changes legal
                # capacity only. A profit and sufficient cash are still required.
                if year == bio.get("eligible_reserve_offset_year"):
                    states["biotech"]["legal"] = max(0, states["biotech"]["legal"])
                budget = 0 if year < bio["earliest_dividend_year"] else float("inf")
                states["biotech"], biotech_dividend = settle(
                    states["biotech"], biotech["profit"] * (
                        1 - common["biotech"]["legal_reserve"] if biotech["profit"] > 0 else 1),
                    biotech["fcf"], common["biotech"]["minimum_cash"], budget,
                )
        else:
            biotech = {key: 0 for key in biotech}
        prev_bio = biotech
        up_other = other_dividend * common["ownership"]["other"]
        up_chuanning = cy_dividend * common["ownership"]["chuanning"]
        up_bio = (biotech_dividend + release) * common["ownership"]["biotech"]
        receipts = up_other + up_chuanning + up_bio + affiliate
        if year <= 5:
            budget = path["five_year_dividend_budgets"][year - 1]
        else:
            budget = None
        states["parent"], distribution, parent_fcf, parent_profit, _ = manufacturing_step(
            states["parent"], mature_nopat * parent_fraction, mature_capex_net * parent_fraction,
            mature_wc * parent_fraction, models["parent"], year, path["debt_rate"], False,
            receipt=receipts, dividend_cap=budget,
        )
        ordinary_profit = (
            parent_profit + other_profit * common["ownership"]["other"]
            + cy_profit * common["ownership"]["chuanning"] + biotech["profit"] * common["ownership"]["biotech"]
            + affiliate
        )
        operating_owner_cash_pre_finance = (
            (mature_nopat - mature_capex_net - mature_wc)
            * (parent_fraction + (1 - parent_fraction) * common["ownership"]["other"])
            + (cy_nopat - cy_capex_net - cy_wc) * common["ownership"]["chuanning"] + affiliate
        )
        results.append({
            "year": year, "mature_infusions": infusion_units, "mature_price": infusion_price,
            "mature_sales": mature_sales, "mature_nopat": mature_nopat, "mature_capex_net": mature_capex_net,
            "mature_wc": mature_wc, "chuanning_sales": cy_sales, "chuanning_nopat": cy_nopat,
            "chuanning_capex_net": cy_capex_net, "chuanning_wc": cy_wc,
            "chuanning_fcf": cy_fcf, "mature_fcf": parent_fcf + other_fcf,
            "business": biotech, "biotech_exit": release, "upstream_other": up_other,
            "upstream_chuanning": up_chuanning, "upstream_biotech": up_bio,
            "affiliate": affiliate, "ordinary_profit_proxy": ordinary_profit,
            "owner_cash_pre_finance_ex_biotech": operating_owner_cash_pre_finance,
            "distribution": distribution, "closing": copy.deepcopy(states),
        })

    assert closed
    assert all(state["debt"] < 1e-9 for state in states.values())
    return results


def residual_value(rows, rate, growth, cut_index):
    # The permanent mature distribution is taken from the final year after debt amortisation.
    # CN and other subsidiaries finish distributing economically attributable recurring cash;
    # cash beyond their legal floors is already released by the upstream payout rule.
    assert rows[-1]["upstream_biotech"] == 0
    stable_distribution = rows[-1]["distribution"]
    mature_residual = stable_distribution * (1 + growth) / (rate - growth)
    explicit_pv = present_value([row["distribution"] for row in rows[cut_index:]], rate)
    value = explicit_pv + mature_residual / (1 + rate) ** (len(rows) - cut_index)
    return value, mature_residual


def judge(model, path):
    rows = project(model, path)
    rate = path["equity_rate"]
    cash_5 = [row["distribution"] for row in rows[:5]]
    residual_5, continuation = residual_value(rows, rate, path["terminal_growth"], 5)
    cutoff = value_at_cutoff(cash_5, residual_5, rate)
    full_projection, _ = residual_value(rows, rate, path["terminal_growth"], 0)
    assert math.isclose(cutoff, full_projection, abs_tol=1e-9)
    return {"rows": rows, "cash_5": cash_5, "residual_5": residual_5, "continuation": continuation,
            "cutoff": cutoff, "terminal_share": 1 - present_value(cash_5, rate) / cutoff}


def earnings_cross_check(model, anchor, path, m):
    rows = anchor["rows"]
    row_5 = rows[4]
    common = model["common"]
    nonbio_year5_equity = row_5["owner_cash_pre_finance_ex_biotech"] * m["cash_multiple"]
    for issuer in ("parent", "other", "chuanning"):
        weights = common["ownership"]
        w = 1 if issuer == "parent" else weights[issuer]
        st = row_5["closing"][issuer]
        # Cash retained in these issuers beyond their operating floors can discharge debt.
        nonbio_year5_equity += w * (max(0, st["cash"] - common["manufacturers"][issuer]["minimum_cash"])
                                    - st["debt"])
    bio_remaining_value = present_value([row["upstream_biotech"] for row in rows[5:]],
                                        m["biotech_discount_rate"])
    return value_at_cutoff(anchor["cash_5"], nonbio_year5_equity + bio_remaining_value,
                           path["equity_rate"])


def report_extract(case, model):
    detail_years = {1, 2, 3, 4, 5, 6, 8, 10, 13, 16, 20, 24, 28}
    first_five = model["rows"][:5]
    mature_investment = sum(row["mature_capex_net"] + row["mature_wc"] for row in first_five[1:])
    chuanning_investment = sum(row["chuanning_capex_net"] + row["chuanning_wc"] for row in first_five[1:])
    return {"equity_rate": case["equity_rate"], "debt_rate": case["debt_rate"],
            "years_2_to_5_net_investment_cny_bn": {"mature": mature_investment, "chuanning": chuanning_investment},
            "terminal_growth": case["terminal_growth"],
            "cash_5_cny_bn": model["cash_5"], "year_5_equity_cny_bn": model["residual_5"],
            "terminal_pv_fraction": model["terminal_share"],
            "steady_equity_at_year_28_cny_bn": model["continuation"],
            "operating_samples_cny_bn": [row for row in model["rows"] if row["year"] in detail_years]}


def self_test():
    # One unit each at years 1 and 2, and 110 of remaining equity at year 2, discounted at 10%.
    assert math.isclose(value_at_cutoff([1, 1], 110, .10), 1 / 1.1 + 111 / 1.21)
    opening = {"cash": 1.0, "legal": -0.5, "debt": .4}
    ending, dividend = settle(opening, 1.0, .8, .8, 10.0, .1)
    assert math.isclose(dividend, .5) and math.isclose(ending["cash"], 1.2)
    assert math.isclose(ending["debt"], .3) and ending["legal"] == 0


def calculate(model):
    self_test()
    common = model["common"]
    shares = common["parent_shares_billion"]
    biotech_shares = common["biotech_share_facts"]
    assert math.isclose(common["ownership"]["biotech"],
                        biotech_shares["unambiguously_owned_million"]
                        / (biotech_shares["reported_issued_million"] + biotech_shares["rsu_million"]))
    assert math.isclose(shares, common["parent_issued_billion"] - common["parent_treasury_billion"]
                        + common["parent_treasury_possible_reissue_billion"])
    chuanning_shares = common["chuanning_share_facts"]
    assert math.isclose(common["ownership"]["chuanning"],
                        (chuanning_shares["direct"] + chuanning_shares["via_group"]) / chuanning_shares["issued"])
    assert sum(st["cash"] for st in common["opening"].values()) <= common["reference_group_liquid_assets"]
    assert math.isclose(sum(st["debt"] for st in common["opening"].values()),
                        common["reference_modelled_debt"], abs_tol=1e-9)
    path_low = model["scenarios"]["base"]
    path_high = copy.deepcopy(path_low)
    path_high.update(model["base_high"])
    specs = {"structural_bear": model["scenarios"]["structural_bear"],
             "cyclical_bear": model["scenarios"]["cyclical_bear"],
             "base_low": path_low, "base_high": path_high, "bull": model["scenarios"]["bull"]}
    results = {name: judge(model, case) for name, case in specs.items()}
    low, high = results["base_low"], results["base_high"]
    assert low["cash_5"] == high["cash_5"]
    points = {name: round(result["cutoff"] / shares, 2) for name, result in results.items()}
    assert list(points.values()) == sorted(points.values()) and points["structural_bear"] >= 0
    assert low["residual_5"] < high["residual_5"]
    cross = [
        round(earnings_cross_check(model, result, path, m) / shares, 2)
        for result, path, m in zip((low, high), (path_low, path_high), model["cross_check"])
    ]
    scenario_change = {}
    for field, value in model["biotech_sensitivity"].items():
        adjusted = copy.deepcopy(path_low)
        adjusted["biotech"][field] = value
        scenario_change[field] = round(judge(model, adjusted)["cutoff"] / shares, 2)
    return {
        "symbol": model["symbol"], "report_period": model["report_period"],
        "value_range": {"currency": "CNY", "low": points["base_low"], "high": points["base_high"]},
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
                         "model_as_of": model["cutoff"],
                         "base_case_distributions_per_share": [round(x / shares, 8) for x in low["cash_5"]],
                         "base_case_terminal_equity_value_range_per_share": {"year_5": {
                             "low": round(low["residual_5"] / shares, 8),
                             "high": round(high["residual_5"] / shares, 8)}}},
        "scenarios": {"currency": "CNY", **points, "horizon_note": model["horizon_note"]},
        "return_model_note": model["return_model_note"], "cross_check_per_share": cross,
        "parent_shares_billion": shares,
        "biotech_sensitivities_at_base_low_per_share": scenario_change,
        "audit": {name: report_extract(case, results[name]) for name, case in specs.items()},
    }


def main():
    stem = Path(__file__).with_suffix("")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=stem.with_name(stem.name + "-input.json"))
    parser.add_argument("--output", type=Path, default=stem.with_name(stem.name + "-output.json"))
    args = parser.parse_args()
    args.output.write_text(json.dumps(calculate(json.loads(args.input.read_text())), ensure_ascii=False,
                                      indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
