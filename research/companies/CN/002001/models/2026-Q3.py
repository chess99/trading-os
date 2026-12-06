"""Rebuild 新和成 ordinary equity in RMB 100m and 100m fully diluted shares."""
import json
from copy import deepcopy
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent
PERIOD = "2026-Q3"


def pv(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def income(case, year, debt, tax):
    volume = case["solid_volume"][year]
    price = case["solid_price"][year]
    solid_sales = volume * price / 10
    solid_gross = volume * (price - case["solid_cost"][year]) / 10
    sales = solid_sales
    gross = solid_gross
    for business in ("nutrition_ex_solid", "aroma", "materials", "other"):
        sales += case[business][0][year]
        gross += case[business][0][year] * case[business][1][year]
    operating_profit = gross - sales * case["operating_expense_ratio"]
    nopat = operating_profit * (1 - tax)
    interest = debt * case["debt_cost"] * (1 - tax)
    controlled_earnings = nopat - interest - case["minority_annual_earnings"]
    liquid_jv = case["liquid_volume"][year] * case["liquid_unit_net"][year] / 10
    liquid_jv *= case["liquid_share"]
    equity_method_earnings = liquid_jv + case["other_equity_method_earnings"]
    jv_cash = equity_method_earnings * case["jv_cash_payout"][year]
    return dict(revenue=sales, gross=gross, ebit=operating_profit, nopat=nopat,
                interest=interest, controlled_earnings=controlled_earnings,
                owner_income=controlled_earnings + equity_method_earnings,
                equity_method_earnings=equity_method_earnings, jv_cash=jv_cash,
                solid_revenue=solid_sales, solid_gross=solid_gross)


def opening_balance(facts):
    debt = (sum(facts["q3_interest_bearing_debt"].values()) + facts["october_funding"]
            - facts["october_due_principal"])
    interest_at_maturity = (facts["october_due_principal"] * facts["october_due_rate"]
                            * facts["october_due_days"] / 365)
    buyback_increment = facts["november_buybacks_cumulative"] - facts["q3_buybacks_cumulative"]
    cash = (facts["q3_cash_equivalents"] + facts["q3_liquid_financial_assets"]
            - facts["h1_foreign_cash_proxy"] - facts["interim_dividend_paid"]
            - buyback_increment + facts["october_funding"] - facts["october_due_principal"]
            - interest_at_maturity - facts["q3_minority_equity"])
    parent_cash = (facts["h1_parent_cash_equivalents"] + facts["h1_parent_financial_assets"]
                   - facts["november_buybacks_cumulative"] - facts["interim_dividend_paid"]
                   + facts["october_funding"] - facts["october_due_principal"]
                   - interest_at_maturity)
    book = facts["q3_ordinary_equity"] - facts["interim_dividend_paid"] - buyback_increment
    nwc = sum(facts["q3_operating_nwc"].values())
    return dict(liquid_assets=cash, debt=debt, parent_liquid_proxy=parent_cash,
                owner_book_proxy=book, first_scp_interest_reserved=interest_at_maturity, operating_nwc=nwc,
                buyback_remaining_floor=facts["buyback_floor"] - facts["november_buybacks_cumulative"])


def terminal_values(case, last, excess, ending_debt, ending_book):
    rate = case["equity_cost"]
    growth = case["terminal_growth"]
    tax = case["tax"]
    # After the five forecast years, excess above the liquidity reserve is
    # recovered over three years, with a case-dependent recovery fraction.
    excess_pv = pv([excess * case["excess_recovery"] / 3] * 3, rate)
    tail = []
    post_y5_interest = ending_debt * case["debt_cost"] * (1 - tax)
    for step in range(1, 5):
        factor = (1 + growth) ** step
        nopat = last["nopat"] * factor
        net_reinvestment = nopat * growth / case["steady_incremental_roic"]
        controlled_cash = nopat - post_y5_interest - case["minority_annual_earnings"]
        controlled_cash -= net_reinvestment + case["tail_completion_capex"][step - 1]
        jv_cash = last["jv_cash"] * factor
        tail.append(controlled_cash + jv_cash)
    # Refinance remaining principal at a steady nominal balance. The
    # recurring nominal interest does not share operating growth.
    continuing_at_y8 = ((tail[-1] + post_y5_interest) / (rate - growth)
                        - post_y5_interest / rate)
    continuing_pv = continuing_at_y8 / (1 + rate) ** 3
    y5 = excess_pv + pv(tail[:3], rate) + continuing_pv

    # Justified price/book from the ordinary operating equity, not the
    # group total. Strip cash surplus from book and add its realizable PV.
    operating_book = ending_book - excess
    ni_forward = ((last["nopat"] + last["equity_method_earnings"]) * (1 + growth)
                  - post_y5_interest - case["minority_annual_earnings"])
    roe = ni_forward / operating_book
    justified_pb = (roe - growth) / (rate - growth)
    pb_terminal = (operating_book * justified_pb + excess_pv
                   - pv(case["tail_completion_capex"][:3], rate))
    return y5, pb_terminal, continuing_pv, tail, excess_pv, roe


def forecast(facts, case, payout_target):
    shares = facts["shares"]
    opening = opening_balance(facts)
    cash = opening["liquid_assets"]
    debt = opening["debt"]
    parent_cash = opening["parent_liquid_proxy"]
    parent_legal = facts["h1_parent_retained_earnings"] - facts["interim_dividend_paid"]
    nwc = opening["operating_nwc"]
    owner_book = opening["owner_book_proxy"]
    reserve = case["group_cash_floor"]
    years = []
    distributions = []
    for year, dps in enumerate(payout_target):
        debt_due = case["net_debt_repayment"][year]
        financing_balance = debt - debt_due
        projection = income(case, year, (debt + financing_balance) / 2, case["tax"])
        new_nwc = projection["revenue"] * case["nwc_to_revenue"][year]
        nwc_use = new_nwc - nwc
        growth_capex = case["growth_capex"][year]
        allocated_capex = case["materials_growth_capex"][year] + case["aroma_growth_capex"][year]
        assert growth_capex >= allocated_capex >= 0
        maintenance_capex = case["maintenance_capex"][year]
        # Gross profit includes D&A. The project schedules below are cash
        # outlays still to be incurred, above replacement/maintenance.
        controlled_cash = (projection["controlled_earnings"] + case["depreciation"][year]
                           - growth_capex - maintenance_capex - nwc_use)
        buyback = opening["buyback_remaining_floor"] if year == 0 else 0
        parent_debt_due = case["parent_debt_payment_share"] * debt_due
        parent_own_cash = min(case["parent_own_fcf"], max(0, controlled_cash))
        cash_trial = cash + controlled_cash + projection["jv_cash"] - debt_due - buyback
        downstream_open = max(0, cash - parent_cash - reserve)
        sub_current_cash = controlled_cash - parent_own_cash - (debt_due - parent_debt_due)
        sub_cash_available = max(0, downstream_open + sub_current_cash)
        # A controlled subsidiary dividend is a group-internal transfer.
        # The opening stock of cash and current incremental cash each have a ceiling.
        upstream = min(case["upstream_ceiling"][year], sub_cash_available,
                       max(0, sub_current_cash) * case["subsidiary_upstream_rate"]
                       + downstream_open * case["subsidiary_cash_draw_rate"])
        parent_trial = (parent_cash + parent_own_cash + upstream + projection["jv_cash"]
                        - parent_debt_due - buyback)
        parent_legal += case["parent_own_distributable_profit"] + upstream + projection["jv_cash"]
        group_room = cash_trial - reserve
        parent_room = parent_trial - case["parent_cash_floor"]
        planned = dps * shares
        paid = max(0, min(planned, group_room, parent_room, parent_legal))
        distributions.append(dps if paid == planned else paid / shares)
        cash_after = cash_trial - paid
        parent_cash_after = parent_trial - paid
        owner_book += projection["owner_income"] - paid - buyback
        assert financing_balance >= 0
        assert cash_after >= reserve - 1e-9 and parent_cash_after >= -1e-9
        assert cash_after + 1e-9 >= parent_cash_after >= 0
        assert isclose(cash_after - cash, controlled_cash + projection["jv_cash"] - debt_due
                       - buyback - paid, abs_tol=1e-9)
        assert isclose(parent_cash_after - parent_cash, parent_own_cash + upstream
                       + projection["jv_cash"] - parent_debt_due - buyback - paid, abs_tol=1e-9)
        parent_legal -= paid
        assert parent_legal >= -1e-9
        years.append(projection | dict(year=2027 + year, depreciation=case["depreciation"][year],
                                      maintenance=maintenance_capex, growth_capex=growth_capex,
                                      nwc_use=nwc_use, net_investment=growth_capex + maintenance_capex
                                      + nwc_use - case["depreciation"][year],
                                      group_cash_before_debt_distribution=controlled_cash
                                      + projection["jv_cash"], ordinary_distribution=paid,
                                      group_liquid_assets=cash_after, parent_liquid=parent_cash_after,
                                      upstream=upstream, parent_legal_proxy=parent_legal,
                                      debt=financing_balance, buyback_outlay=buyback))
        cash, parent_cash, debt, nwc = cash_after, parent_cash_after, financing_balance, new_nwc

    excess = cash - reserve
    y5, pb_y5, perpetuity, tail, excess_pv, roe = terminal_values(case, years[-1], excess,
                                                                 debt, owner_book)
    rate = case["equity_cost"]
    value = pv(distributions, rate) + y5 / shares / (1 + rate) ** 5
    check = pv(distributions, rate) + pb_y5 / shares / (1 + rate) ** 5
    material_sales, material_gross_margin = case["materials"]
    material_nopat = [sales * (margin - case["operating_expense_ratio"]) * (1 - case["tax"])
                      for sales, margin in zip(material_sales, material_gross_margin)]
    material_capex = sum(case["materials_growth_capex"][1:])
    material_nwc = (material_sales[-1] * case["nwc_to_revenue"][-1]
                    - material_sales[0] * case["nwc_to_revenue"][0])
    material_roc = (material_nopat[-1] - material_nopat[0]) / (material_capex + material_nwc)
    return dict(materials_inc_roic_2027_2031=material_roc, value=value, pb_roe_value=check, dps=distributions, y5_per_share=y5 / shares,
                equity_cost=rate, y5_pv_share=y5 / shares / (1 + rate) ** 5 / value,
                perpetuity_pv_share=perpetuity / shares / (1 + rate) ** 5 / value,
                y5_excess_cash=excess, y5_pv_excess_cash=excess_pv,
                y5_book=owner_book, pb_forward_roe=roe, years=years,
                tail_owner_cash=tail,
                inc_roic_2027_2031=(years[-1]["nopat"] - years[0]["nopat"])
                / sum(row["net_investment"] for row in years[1:]))


def hand_check():
    # With flat cash of 10, 10% cost, zero growth and no excess, three
    # transition years plus a perpetuity from year 4 are worth 100 at Y5.
    case = dict(equity_cost=.10, terminal_growth=0, tax=.15, excess_recovery=1,
                debt_cost=.02, steady_incremental_roic=.12, minority_annual_earnings=0,
                tail_completion_capex=[0, 0, 0, 0])
    row = dict(nopat=10, jv_cash=0, equity_method_earnings=0)
    y5, pb_y5, _, _, _, _ = terminal_values(case, row, 0, 0, 100)
    assert isclose(y5, 100) and isclose(pb_y5, 100)
    assert isclose(pv([10, 10, 10, 10, 110], .10), 100)


def main(data):
    hand_check()
    facts = data["opening"]
    rows = {key: forecast(facts, case, data["payout_targets"][case["payout_key"]])
            for key, case in data["scenarios"].items()}
    lower, upper = rows["base_low"], rows["base_high"]
    assert lower["dps"] == upper["dps"] == data["payout_targets"]["base"]
    for name, result in rows.items():
        distributions = result["dps"].copy()
        distributions[-1] += result["y5_per_share"]
        direct = pv(distributions, result["equity_cost"])
        assert isclose(direct, result["value"], abs_tol=1e-12), name
    anchors = {key: result["value"] for key, result in rows.items()}
    ordered = [anchors[key] for key in ("structural_bear", "cyclical_bear", "base_low",
                                        "base_high", "bull")]
    assert sorted(ordered) == ordered and ordered[0] >= 0
    currency = "CNY"
    cutoff = data["information_cutoff"]
    output = dict(symbol=data["symbol"], report_period=PERIOD,
                  value_range=dict(low=lower["value"], high=upper["value"], currency=currency),
                  return_model=dict(schema_version=1, method="annual_common_equity_irr_v1",
                                    currency=currency, model_as_of=cutoff,
                                    base_case_distributions_per_share=lower["dps"],
                                    base_case_terminal_equity_value_range_per_share=dict(
                                        year_5=dict(low=lower["y5_per_share"], high=upper["y5_per_share"]))),
                  scenarios=dict(currency=currency, **anchors, horizon_note=data["horizon_note"]),
                  return_model_note=data["return_model_note"], opening_bridge=opening_balance(facts),
                  case_results=rows)
    sensitivity = {}
    for name, adjust in data["base_low_sensitivities"].items():
        modified = deepcopy(data["scenarios"]["base_low"])
        field, delta = adjust
        if field == "materials_margin":
            modified["materials"][1] = [margin + delta for margin in modified["materials"][1]]
        elif field == "nutrition_ex_solid_margin":
            modified["nutrition_ex_solid"][1] = [margin + delta for margin in modified["nutrition_ex_solid"][1]]
        elif isinstance(modified[field], list):
            modified[field] = [item + delta for item in modified[field]]
        else:
            modified[field] += delta
        result = forecast(facts, modified, data["payout_targets"]["base"])
        sensitivity[name] = result["value"] - lower["value"]
    output["base_low_sensitivity_per_share_change_cny"] = sensitivity
    return output


if __name__ == "__main__":
    inputs = json.loads((HERE / f"{PERIOD}-input.json").read_text(encoding="utf-8"))
    result = main(inputs)
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
