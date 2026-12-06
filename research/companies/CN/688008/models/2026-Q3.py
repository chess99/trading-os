"""Rebuild the December 2026 Montage issuer model in CNY per A share."""

from dataclasses import asdict, dataclass
import json
from math import isclose
from pathlib import Path
import sys


SCENARIOS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


@dataclass
class Cash:
    parent: float
    subsidiary: float
    earmarked: float
    legal: float

    @property
    def total(self):
        return self.parent + self.subsidiary + self.earmarked


def blend(start, end, weight):
    return [lo + (hi - lo) * weight for lo, hi in zip(start, end)]


def present_value(distributions, terminal, discount_rate):
    return sum(cash / (1 + discount_rate) ** year
               for year, cash in enumerate(distributions, start=1)
               ) + terminal / (1 + discount_rate) ** len(distributions)


def starting_equity(facts, basis):
    assert isclose(facts["A_current"] + facts["A_treasury"], facts["A_issued"])
    assert facts["A_grants_already_eligible"] <= facts["A_grants_remaining"]
    assert facts["A_pending_cancellation"] + facts["A_grants_remaining"] <= facts["A_treasury"]

    shares = (facts["A_current"] + facts["H_shares"] +
              facts["A_grants_remaining"] + facts["H_grants"])
    restricted_cash = facts["q3_cash"] - facts["q3_cash_equivalents"]
    risk_assets = (facts["q3_other_noncurrent_financial_assets"] +
                   facts["q3_long_term_investments"] + facts["q3_other_equity_investments"])
    net_cash = (
        facts["q3_cash"] + facts["q3_trading_financial_assets"] - restricted_cash
        + risk_assets * basis["recoverable_financial_assets_fraction"]
        - facts["q3_debt"] - facts["q3_lease_and_current_maturity"] - facts["q3_nci"]
        - facts["q3_dividends_payable_paid_after_q3"] - facts["post_q3_paid_buyback"]
        - basis["starting_operating_reserve"]
    )
    parent = basis["starting_parent_usable"]
    earmarked = basis["starting_specified_proceeds"]
    cash = Cash(parent, net_cash - parent - earmarked, earmarked,
                basis["starting_parent_distributable"])
    assert min(cash.parent, cash.subsidiary, cash.earmarked, cash.legal) >= 0
    return shares, cash


def operating_cash(sales, margins, rd, budget, prior_nwc):
    revenue = sum(sales)
    gross = [product_revenue * margin for product_revenue, margin in zip(sales, margins)]
    operating_cost = revenue * budget["other_opex_share"]
    ebit = sum(gross) - rd - operating_cost
    ebit_after_tax = ebit - max(ebit, 0) * budget["tax"]
    depreciation = revenue * budget["dep_share"]
    capex = revenue * budget["capex_share"]
    nwc = revenue * budget["nwc_share"]
    free_cash = ebit_after_tax - capex + depreciation - (nwc - prior_nwc)
    return {
        "revenue_by_product": sales, "gross_profit_by_product": gross, "revenue": revenue,
        "gross_profit": sum(gross), "rd": rd, "operating_cost": operating_cost,
        "ebit_after_tax": ebit_after_tax, "capex": capex, "dep": depreciation,
        "nwc": nwc, "free_cash": free_cash
    }


def distribute(opening, operations, budget, year):
    free_cash = operations["free_cash"]
    direct_profit = budget["direct_parent_share"] * operations["ebit_after_tax"]
    parent_operation_cash = budget["direct_parent_share"] * free_cash
    nonrecurring_cost = budget.get("nonrecurring_cash_cost", 0.0)
    subsidiary_cash_generation = free_cash - parent_operation_cash - nonrecurring_cost
    subsidiary_before_remittance = opening.subsidiary + subsidiary_cash_generation

    # Restricted funding pays a subset of R&D already charged above. The strategic
    # allocation is a separate use, with zero assumed resale or operating contribution.
    specified_funding = min(opening.earmarked, operations["rd"], budget["proceeds_use"])
    earmarked = opening.earmarked - specified_funding
    strategic_cost = min(earmarked, budget["strategic_budget"])
    earmarked -= strategic_cost
    subsidiary_before_remittance += specified_funding
    distributable_sub_cash = max(
        0.0, min(subsidiary_before_remittance, subsidiary_cash_generation)
    )
    upstream = distributable_sub_cash * budget["upstream_share"]
    leakage = upstream * budget["upstream_leakage"]
    subsidiary = subsidiary_before_remittance - upstream
    parent = (opening.parent + parent_operation_cash + upstream - leakage -
              budget["parent_Hengqin_funding"])

    # Retain 10% of additional positive parent profit for the statutory reserve.
    legal = opening.legal + 0.90 * max(0.0, direct_profit + upstream - leakage)
    desired_distribution = budget["payout_share"] * max(0.0, operations["ebit_after_tax"])
    distribution = max(0.0, min(desired_distribution, parent, legal))
    closing = Cash(parent - distribution, subsidiary, earmarked, legal - distribution)
    assert min(closing.parent, closing.subsidiary, closing.earmarked, closing.legal) >= -1e-10
    assert isclose(opening.total + free_cash - strategic_cost - nonrecurring_cost - leakage
                   - budget["parent_Hengqin_funding"] - distribution, closing.total,
                   abs_tol=1e-10)
    return {
        "year": year, **operations, "specified_rd_funding": specified_funding,
        "strategic_cost": strategic_cost, "nonrecurring_cash_cost": nonrecurring_cost, "upstream": upstream, "withholding_and_remit": leakage,
        "Hengqin_parent_payments": budget["parent_Hengqin_funding"],
        "distribution": distribution, "cash": asdict(closing)
    }, closing


def run_period(cash, prior_nwc, year, sales, margins, rd, budget):
    operations = operating_cash(sales, margins, rd, budget, prior_nwc)
    return distribute(cash, operations, budget, year)


def shared_first_five(cash, prior_nwc, shared):
    rows = []
    for index, sales in enumerate(shared["revenue"]):
        year = index + 1
        margins = blend(shared["margin_start"], shared["margin_end"], index / 4)
        budget = {**shared, **{
            field: shared[field][index] for field in
            ("payout_share", "proceeds_use", "strategic_budget", "parent_Hengqin_funding")
        }}
        row, cash = run_period(cash, prior_nwc, year, sales, margins, shared["rd"][index], budget)
        rows.append(row)
        prior_nwc = row["nwc"]
    return rows, cash


def nonbase_first_five(cash, prior_nwc, path, facts, label):
    rows = []
    for year in range(1, 6):
        sales = blend(facts["forecast_2026_revenue_by_product"], path["y5_revenue"], year / 5)
        if label == "cyclical_bear":
            utilization = [0.99, 0.96, 1.01, 1.03, 1.0][year - 1]
            sales = [value * utilization for value in sales]
        budget = {**path, "nonrecurring_cash_cost": path.get("special_cost_year_2", 0.0)
                  if year == 2 else 0.0}
        row, cash = run_period(cash, prior_nwc, year, sales, path["margin_end"],
                               sum(sales) * path["rd_share"], budget)
        prior_nwc = row["nwc"]
        rows.append(row)
    return rows, cash


def terminal_from_year_five(last, cash, margin_at_year_five, path, shares):
    continuation = []
    for year in range(6, 11):
        weight = (year - 5) / 5
        sales = blend(last["revenue_by_product"], path["y10_revenue"], weight)
        margins = blend(margin_at_year_five, path["terminal_margin"], weight)
        preceding = continuation[-1] if continuation else last
        budget = {**path, "strategic_budget": 0.0}
        row, cash = run_period(cash, preceding["nwc"], year, sales, margins,
                               sum(sales) * path["rd_share"], budget)
        continuation.append(row)
    sales = [sales * (1 + path["g"]) for sales in path["y10_revenue"]]
    steady = operating_cash(sales, path["terminal_margin"],
                            sum(sales) * path["rd_share"], path, continuation[-1]["nwc"])
    assert path["rate"] > path["g"]
    continuation_cash = path["terminal_transfer"] * (
        steady["free_cash"] - path["parent_Hengqin_funding"]
    )
    ongoing_value = continuation_cash / (path["rate"] - path["g"])
    net_subsidiary_recovery = (cash.subsidiary * path["terminal_sub_cash"]
                               * (1 - path["upstream_leakage"]))
    recoverable_cash = min(
        cash.parent * path["terminal_parent_cash"] + net_subsidiary_recovery
        + cash.earmarked * path["terminal_earmarked"],
        cash.legal + 0.90 * net_subsidiary_recovery
    )
    year_five_equity = present_value([row["distribution"] for row in continuation],
                                     ongoing_value + recoverable_cash, path["rate"]) / shares
    return year_five_equity, {
        "year_10": continuation[-1], "steady_operating_cash": steady,
        "steady_ordinary_cash": continuation_cash, "ongoing_value_at_year_10": ongoing_value,
        "cash_recovery_at_year_10": recoverable_cash
    }


def result_for_path(early, cash, margin_at_year_five, path, shares):
    terminal, bridge = terminal_from_year_five(early[-1], cash, margin_at_year_five, path, shares)
    dividends = [row["distribution"] / shares for row in early]
    value = present_value(dividends, terminal, path["rate"])
    return {
        "current_value": value, "year_5_equity": terminal, "distribution_per_share": dividends,
        "rate": path["rate"], "g": path["g"], "year_5": early[-1], **bridge,
        "year_5_equity_pv_share": terminal / ((1 + path["rate"]) ** 5 * value),
        "steady_business_value_pv_share": bridge["ongoing_value_at_year_10"] /
        ((1 + path["rate"]) ** 10 * value * shares)
    }


def model(data):
    facts = data["facts"]
    basis = data["basis"]
    shares, opening = starting_equity(facts, basis)
    shared = basis["shared_years"]
    nwc = facts["forecast_2026_end_operating_nwc"]
    early, cash = shared_first_five(opening, nwc, shared)
    results = {}
    for label in SCENARIOS:
        path = basis["paths"][label]
        if label.startswith("base"):
            results[label] = result_for_path(early, cash, shared["margin_end"], path, shares)
        else:
            alternate, alternate_cash = nonbase_first_five(opening, nwc, path, facts, label)
            results[label] = result_for_path(alternate, alternate_cash, path["margin_end"], path, shares)

    anchors = [row["current_value"] for row in results.values()]
    assert anchors == sorted(anchors) and anchors[0] >= 0
    low, high = results["base_low"], results["base_high"]
    assert low["distribution_per_share"] == high["distribution_per_share"]
    assert low["year_5"] == high["year_5"]

    crosscheck = {}
    for label, multiple in zip(("base_low", "base_high"), basis["cash_matrix_multiples"]):
        row = results[label]
        auxiliary_y5_equity = (
            row["year_5"]["ebit_after_tax"] * multiple
            + basis["cash_matrix_excess_cash_recovery"] * (cash.parent + cash.subsidiary)
        ) / shares
        crosscheck[label] = {
            "terminal_multiple": multiple, "year_5_value": auxiliary_y5_equity,
            "current_value": present_value(row["distribution_per_share"], auxiliary_y5_equity, row["rate"])
        }

    core_sensitivity = {}
    for label in ("base_low", "base_high"):
        path = basis["paths"][label]
        core_sensitivity[label] = {
            "discount_plus_1pp": result_for_path(early, cash, shared["margin_end"],
                                                 {**path, "rate": path["rate"] + 0.01},
                                                 shares)["current_value"],
            "all_terminal_gross_margins_minus_5pp": result_for_path(
                early, cash, shared["margin_end"],
                {**path, "terminal_margin": [margin - 0.05 for margin in path["terminal_margin"]]},
                shares)["current_value"],
            "terminal_existing_sub_cash_recovery_minus_30pp": result_for_path(
                early, cash, shared["margin_end"],
                {**path, "terminal_sub_cash": path["terminal_sub_cash"] - 0.30},
                shares)["current_value"]
        }

    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"currency": "CNY", "low": low["current_value"], "high": high["current_value"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": low["distribution_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["year_5_equity"], "high": high["year_5_equity"]}
            }
        },
        "scenarios": {
            "currency": "CNY", **{label: row["current_value"] for label, row in results.items()},
            "horizon_note": "同一完全稀释股数和期初普通股桥。结构受损含客户二供和份额永久减损，周期弱含备货占用与上划放缓，较乐观随新品增长增加研发、测试和周转投入。正式两端共享五年现金，采用两条第六年起的延续路径。"
        },
        "return_model_note": "基准五年分配共享同一经营预算、完全稀释股数与母公司法定留存约束。核心下端按10.75%、上端按9.75%折现各自独立的第五年末权益及同一组五笔每股分配。终值包括第六至第十年过渡经营和可实现净现金，未假定经常性注销。",
        "opening_cash": asdict(opening), "diluted_shares": shares,
        "first_five_common": early, "primary": results, "earnings_matrix": crosscheck,
        "sensitivity": core_sensitivity
    }


def self_check():
    # One period: 10×60% − 1 R&D − 1 other cost = 4 EBIT, taxed to 3.
    # 3 + 0.2 D&A − 0.5 capex − 1 new working capital = 1.7 new cash.
    budget = {"other_opex_share": .10, "tax": .25, "dep_share": .02,
              "capex_share": .05, "nwc_share": .20, "direct_parent_share": 0.0,
              "proceeds_use": .2, "strategic_budget": .1, "upstream_share": .50,
              "upstream_leakage": 0.0, "parent_Hengqin_funding": 0.0, "payout_share": .20}
    row, cash = run_period(Cash(0, 0, 1, 0), 1, 1, [10], [.60], 1, budget)
    assert isclose(row["free_cash"], 1.7)
    assert isclose(row["distribution"], .6)
    assert isclose(row["upstream"], .85)
    assert isclose(cash.total, 2.0)
    assert isclose(present_value([1], 10, .10), 10)


if __name__ == "__main__":
    self_check()
    source = Path(__file__).with_name("2026-Q3-input.json")
    if len(sys.argv) > 1:
        source = Path(sys.argv[1])
    data = json.loads(source.read_text(encoding="utf-8"))
    print(json.dumps(model(data), ensure_ascii=False, indent=2, allow_nan=False))
