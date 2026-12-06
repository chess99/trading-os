"""使用标准库复算。python 2026-Q3.py [--input 文件] [--output 文件]。"""

import argparse
import copy
import json
import math
from pathlib import Path


SEGMENTS = ("china_ex_kangyou", "foreign_ex_cme_kangyou", "cme", "kangyou")
RETURN_NOTE = (
    "Y1至Y5为截至2027年至2031年12月6日的五个十二个月，均按期末收付。基准两端用同一组税前普通股现金分配，"
    "按同一10.5%年度权益折现率汇同独立第五年末每股权益回折。分配受53%归母经营净利目标、母公司可支付现金和"
    "留存收益、集团归属流动性约束，扣除2026年10月已付股利并为激励回购留现。"
    "第五年末权益含第6至8年过渡及第9年后经营现金现值、已付分配后的集团归属金融本金折减值及非银行投资回收额。"
    "按已发行187847422股完全稀释，库存股与激励回购均不计永久净注销。两端使用永续增长率1.5%和2.5%，第6至8年分别向对应增长和资本占用过渡，"
    "同期增长资本按16%增量回报配对。第五年权益以普通股继续享有经营和归属本金为条件。"
)


def discount(cashflows, rate):
    return math.fsum(cash / (1 + rate) ** year for year, cash in enumerate(cashflows, 1))


def holder_pv(distributions, year5_equity, rate):
    return discount(distributions, rate) + year5_equity / (1 + rate) ** len(distributions)


def opening_bridge(data):
    history = data["historical"]
    balance = history["q3_balance"]
    policy = data["asset_bridge_budget"]
    parent = history["h126"]
    short_assets = math.fsum(
        (balance["cash_equivalents"], balance["trading_assets"], balance["other_current_assets"],
         balance["maturing_noncurrent"], -policy["other_current_nonfinancial_reserve"])
    )
    liquid_common = math.fsum(
        (short_assets, -policy["operating_cash_reserve"], -policy["nci_cash_reserve"],
         -balance["post_q3_paid_dividend"])
    )
    return {
        "bank_liquid_after_paid_dividend": liquid_common,
        "bank_long": balance["other_noncurrent_assets"] - policy["other_noncurrent_nonfinancial_reserve"],
        "nonbank_investments": policy["nonbank_investments"],
        "bank_debt": balance["borrowings_ex_lease"] - policy["nci_share_of_borrowing"],
        "parent_available_proxy": parent["parent_cash"] - policy["parent_operating_cash_reserve"]
        - balance["post_q3_paid_dividend"],
        "parent_earned_surplus_proxy": parent["parent_retained_earnings"] - balance["post_q3_paid_dividend"],
        "fully_diluted_shares": balance["share_capital"],
        "current_dividend_eligible_shares": balance["share_capital"] - balance["treasury_shares"],
    }


def initial_segments(data):
    return {name: dict(data["opening_segments"][name]) for name in SEGMENTS}


def segment_growths(config, year):
    domestic = (1 + config["domestic_net_price"][year]) * (1 + config["domestic_volume_mix"][year]) - 1
    return (domestic, config["foreign_growth"][year], config["cme_growth"][year], config["kangyou_growth"][year])


def operate(state, config, model, growth_rates, margins):
    rows = {}
    for index, name in enumerate(SEGMENTS):
        segment = state[name]
        initial_revenue = segment["revenue"]
        new_revenue = initial_revenue * (1 + growth_rates[index])
        gross_capex = new_revenue * config["maintenance_capex_as_revenue"]
        gross_capex += max(0, new_revenue - initial_revenue) * config["fixed_growth_capex_as_incremental_sales"]
        depreciation = new_revenue * model["d_and_a_ex_lease_as_revenue"]
        nwc = new_revenue * config["nwc_as_revenue"][index]
        delta_nwc = nwc - segment["opening_nwc"]
        fixed_capital = segment["opening_fixed_operating_capital"] + gross_capex - depreciation
        nopat = new_revenue * margins[name]
        rows[name] = {
            "revenue": new_revenue, "gross_capex": gross_capex, "depreciation": depreciation,
            "nwc": nwc, "delta_nwc": delta_nwc, "fixed_operating_capital": fixed_capital,
            "nopat": nopat, "operating_cash": nopat + depreciation - gross_capex - delta_nwc,
        }
        assert math.isclose(
            nopat - rows[name]["operating_cash"],
            fixed_capital - segment["opening_fixed_operating_capital"] + delta_nwc, abs_tol=1e-10
        )
        segment.update(revenue=new_revenue, opening_nwc=nwc, opening_fixed_operating_capital=fixed_capital)
    return rows


def common_amount(rows, state, field):
    return math.fsum(rows[name][field] * state[name]["ownership"] for name in SEGMENTS)


def forecast(data, config, terminal_growth):
    state = initial_segments(data)
    model = data["model"]
    policy = data["asset_bridge_budget"]
    bridge = opening_bridge(data)
    rate = config["discount_rate"]
    liquid = bridge["bank_liquid_after_paid_dividend"]
    parent_cash = bridge["parent_available_proxy"]
    parent_surplus = bridge["parent_earned_surplus_proxy"]
    nonbank_investments = bridge["nonbank_investments"]
    retained_return = policy["financial_asset_retained_yield_after_tax"]
    years = []
    for index in range(5):
        margins = {name: config["margins_after_tax"][name][index] for name in SEGMENTS}
        rows = operate(state, config, model, segment_growths(config, index), margins)
        nopat = common_amount(rows, state, "nopat")
        operating_cash = common_amount(rows, state, "operating_cash")
        first_year = index == 0
        debt_principal = bridge["bank_debt"] * first_year
        debt_interest = debt_principal * config["debt_cost_after_tax"]
        equity_buyback = policy["incentive_buyback_y1"] * first_year
        reserve_cash = config["integration_and_contract_reserve_y1"] * first_year
        fund_call = policy["nonbank_fund_call_y1"] * first_year
        bank_return = (liquid + bridge["bank_long"]) * retained_return
        liquidity_start = liquid
        liquid += operating_cash + bank_return - debt_principal - debt_interest - equity_buyback - reserve_cash - fund_call
        parent_cash += min(0, operating_cash) + config["upstream_fraction"] * max(0, operating_cash)
        parent_cash -= (
            policy["parent_share_of_borrowing"] * first_year
            + debt_interest + equity_buyback + reserve_cash + fund_call
        )
        # H1 unconsolidated opening surplus, rolled by a conservative remittable operating profit proxy.
        parent_surplus += config["upstream_fraction"] * nopat - debt_interest
        distribution = max(0, min(nopat * config["payout_target_nopat"], liquid, parent_cash, parent_surplus))
        liquid -= distribution
        parent_cash -= distribution
        parent_surplus -= distribution
        nonbank_investments += fund_call
        assert liquid >= 0
        assert math.isclose(
            liquidity_start + operating_cash + bank_return,
            liquid + debt_principal + debt_interest + equity_buyback + reserve_cash + fund_call + distribution,
            abs_tol=1e-10
        )
        years.append({
            "year": index + 1, "revenue": sum(row["revenue"] for row in rows.values()),
            "group_gross_capex": sum(row["gross_capex"] for row in rows.values()),
            "common_operating_nopat": nopat, "common_operating_cash": operating_cash,
            "nci_operating_profit": sum(row["nopat"] for row in rows.values()) - nopat,
            "common_operating_capital": common_amount(rows, state, "fixed_operating_capital") + common_amount(rows, state, "nwc"),
            "distribution": distribution, "retained_liquid": liquid,
            "parent_available": parent_cash, "parent_surplus": parent_surplus,
            "bank_return": bank_return, "debt_principal": debt_principal, "debt_interest": debt_interest,
        })

    last_margins = {name: config["margins_after_tax"][name][-1] for name in SEGMENTS}
    transition_cash = []
    for weight in model["transition_weights"]:
        rates = tuple(terminal_growth + (last - terminal_growth) * weight for last in segment_growths(config, 4))
        rows = operate(state, config, model, rates, last_margins)
        transition_nopat = common_amount(rows, state, "nopat")
        modeled_cash = common_amount(rows, state, "operating_cash")
        explicit_reinvestment = transition_nopat - modeled_cash
        steady_reinvestment = transition_nopat * terminal_growth / config["terminal_roiic"]
        # Reserve any incremental capital needed to approach the long-run intensity.
        extra_capital = max(0, steady_reinvestment - explicit_reinvestment) * (1 - weight)
        transition_cash.append(modeled_cash - extra_capital)
    final_nopat = common_amount(rows, state, "nopat") * (1 + terminal_growth)
    reinvestment = final_nopat * terminal_growth / config["terminal_roiic"]
    continuing_equity = (final_nopat - reinvestment) / (rate - terminal_growth)
    year5_operating = discount(transition_cash, rate) + continuing_equity / (1 + rate) ** len(transition_cash)
    year5_nonoperating = (liquid + bridge["bank_long"]) * config["retained_asset_realization"]
    year5_nonoperating += nonbank_investments * policy["nonbank_investment_recoverability"]
    year5_equity = year5_operating + year5_nonoperating
    distributions = [year["distribution"] for year in years]
    year5_aux_equity = transition_cash[0] * model["auxiliary_y5_multiple_on_y6_operating_cash"] + year5_nonoperating
    share_scale = 1e8 / bridge["fully_diluted_shares"]
    holder_total = holder_pv(distributions, year5_equity, rate)
    capital_delta = years[-1]["common_operating_capital"] - years[0]["common_operating_capital"]
    incremental_profit = years[-1]["common_operating_nopat"] - years[0]["common_operating_nopat"]
    return {
        "discount_rate": rate, "terminal_growth": terminal_growth, "terminal_roiic": config["terminal_roiic"],
        "current_per_share": holder_total * share_scale,
        "distributions_per_share": [value * share_scale for value in distributions],
        "year5_equity_per_share": year5_equity * share_scale,
        "year5_operating_equity": year5_operating, "year5_nonoperating_equity": year5_nonoperating,
        "pv_post_year8_share": continuing_equity / (1 + rate) ** 8 / holder_total,
        "pv_year5_equity_share": year5_equity / (1 + rate) ** 5 / holder_total,
        "steady_reinvestment": reinvestment,
        "y6_y8_common_operating_cash": transition_cash,
        "y9_common_operating_cash": final_nopat - reinvestment,
        "y5_bank_assets_before_realization": liquid + bridge["bank_long"],
        "y5_nonbank_assets_before_realization": nonbank_investments,
        "method_two_current_per_share": holder_pv(distributions, year5_aux_equity, rate) * share_scale,
        "first_five_years": years,
        "y1_to_y5_implied_roiic": incremental_profit / capital_delta,
    }


def run_checks(data, base_low, base_high):
    # 两年简化手算：1/(1.1) + (2+10)/(1.1**2) = 10.82644628099。
    assert math.isclose(holder_pv([1, 2], 10, 0.10), 10.826446280991735, abs_tol=1e-12)
    # 单分部资本算例：销售+2，税后利润1.2，折旧0.48，资本开支1.1，营运资本增0.4。
    demo_state = {name: {"revenue": 10, "opening_nwc": 2, "opening_fixed_operating_capital": 3}
                  for name in SEGMENTS}
    demo_config = {"nwc_as_revenue": [0.2] * 4, "maintenance_capex_as_revenue": 0.05,
                   "fixed_growth_capex_as_incremental_sales": 0.25}
    demo = operate(
        demo_state, demo_config, {"d_and_a_ex_lease_as_revenue": 0.04},
        [0.2] * 4, {name: 0.10 for name in SEGMENTS},
    )
    assert math.isclose(demo[SEGMENTS[0]]["operating_cash"], 0.18, abs_tol=1e-10)
    assert base_low["first_five_years"] == base_high["first_five_years"]
    for result in (base_low, base_high):
        recomputed = holder_pv(result["distributions_per_share"], result["year5_equity_per_share"],
                               result["discount_rate"])
        assert math.isclose(recomputed, result["current_per_share"], abs_tol=1e-10)
    opening_revenue = math.fsum(segment["revenue"] for segment in initial_segments(data).values())
    hist = data["historical"]
    expected = hist["fy25"]["revenue"] + hist["ytd26_q3"]["revenue"] - hist["ytd25_q3"]["revenue"]
    assert math.isclose(opening_revenue, expected, abs_tol=0.01)


def build(data):
    configs = data["scenarios"]
    assumptions = data["model"]
    base = configs["base"]
    low = forecast(data, base, assumptions["base_low_terminal_growth"])
    high = forecast(data, base, assumptions["base_high_terminal_growth"])
    anchor_outputs = {"base_low": low, "base_high": high}
    for name in ("structural_bear", "cyclical_bear", "bull"):
        config = configs[name]
        anchor_outputs[name] = forecast(data, config, config["terminal_growth"])
    ordered = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = {name: round(anchor_outputs[name]["current_per_share"], 2) for name in ordered}
    assert 0 <= anchors["structural_bear"] and list(anchors.values()) == sorted(anchors.values())
    run_checks(data, low, high)
    center_growth = (low["terminal_growth"] + high["terminal_growth"]) / 2
    sensitivities = {}
    base_center = forecast(data, base, center_growth)
    for label, discount_rate_change in (("discount_rate_1pt_down", -0.01), ("discount_rate_1pt_up", 0.01)):
        changed = {**base, "discount_rate": base["discount_rate"] + discount_rate_change}
        sensitivities[label] = forecast(data, changed, center_growth)["current_per_share"]
    foreign_margin = copy.deepcopy(base)
    foreign_margin["margins_after_tax"][SEGMENTS[1]] = [m - 0.01 for m in base["margins_after_tax"][SEGMENTS[1]]]
    sensitivities["foreign_margin_1pt_down"] = forecast(data, foreign_margin, center_growth)["current_per_share"]
    worse_capital = {**base, "nwc_as_revenue": [base["nwc_as_revenue"][0], base["nwc_as_revenue"][1] + .04,
                                               *base["nwc_as_revenue"][2:]]}
    sensitivities["foreign_nwc_ratio_4pt_up"] = forecast(data, worse_capital, center_growth)["current_per_share"]
    lower_recovery = {**base, "retained_asset_realization": base["retained_asset_realization"] - 0.15}
    sensitivities["y5_bank_principal_recovery_15pt_down"] = forecast(data, lower_recovery, center_growth)["current_per_share"]
    domestic_price = {**base, "domestic_net_price": [base["domestic_net_price"][0] - .08, *base["domestic_net_price"][1:]]}
    sensitivities["domestic_y1_net_price_another_8pt_down"] = forecast(data, domestic_price, center_growth)["current_per_share"]
    scenario_audit = {
        name: {
            key: value for key, value in result.items() if key != "first_five_years"
        } | {
            "y1_y5_common_operating_nopat": [result["first_five_years"][index]["common_operating_nopat"] for index in (0, 4)],
            "y1_y5_revenue": [result["first_five_years"][index]["revenue"] for index in (0, 4)],
            "y1_y5_group_gross_capex": [result["first_five_years"][index]["group_gross_capex"] for index in (0, 4)],
        }
        for name, result in anchor_outputs.items()
    }
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "scenarios": {"currency": "CNY", **anchors,
                      "horizon_note": "同一普通股股数与期初账面权利桥。结构受损下渠道和净价持续走弱，周期性弱在第三年修复，基准两端只变永续增长率及其过渡，乐观加入可复验证的海外份额和国内履约量。"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": low["distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": low["year5_equity_per_share"], "high": high["year5_equity_per_share"]}
            },
        },
        "return_model_note": RETURN_NOTE,
        "opening_bridge": opening_bridge(data),
        "base_first_five_years": low["first_five_years"],
        "scenario_audit": scenario_audit,
        "base_center_per_share": base_center["current_per_share"],
        "sensitivities": sensitivities,
    }


def stable_precision(value):
    """Retain publication precision independently of floating-point tail variation."""
    if isinstance(value, float):
        return round(value, 12)
    if isinstance(value, dict):
        return {key: stable_precision(item) for key, item in value.items()}
    if isinstance(value, list):
        return [stable_precision(item) for item in value]
    return value


def main():
    here = Path(__file__).resolve()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=here.with_name(here.stem + "-input.json"))
    parser.add_argument("--output", type=Path, default=here.with_name(here.stem + "-output.json"))
    args = parser.parse_args()
    result = stable_precision(build(json.loads(args.input.read_text(encoding="utf-8"))))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
