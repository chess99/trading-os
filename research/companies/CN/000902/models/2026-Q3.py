"""新洋丰 2026-Q3 普通股模型。直接运行输出简明 JSON，输入默认同目录。"""

import argparse
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import json
from math import floor, isclose
from pathlib import Path

YUAN_PER_YI = 100_000_000
TONNE_GP_CONVERSION = 100  # 百万吨 × 元/吨 ÷ 100 = 亿元。
NAMES = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
NOTE = (
    "五年每股分配为0.08、0.28、0.38、0.50、0.56元。普通股基准保留1,254,734,903股，"
    "第1年按洋丰转债合同现金偿付约11.20亿元。第五年末普通股价值纳入常态经营权益、"
    "竹园沟有限期现金以及扣过分红、经营储备和上划折扣的超额现金。存续银行借款按续作付息计值。"
    "同一笔分红分别按10.75%和9.75%折现，配对应第五年末权益。"
)
HORIZON_NOTE = (
    "折现至信息截止日的人民币普通股价值。结构性不利路径假定配方溢价和渠道信用长期受损，"
    "周期性弱路径假定回款和硫磷成本需两至三年修复。基准由复合肥结构改善、"
    "有条件的竹园沟爬坡及首期支出支撑。较乐观路径同时计入更多建设和周转投入。"
)


def present_value(distributions, exit_value, rate):
    return sum(cash / (1 + rate) ** year
               for year, cash in enumerate(distributions, 1)) + exit_value / (1 + rate) ** len(distributions)


def cents(value):
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def reference_path(opening, common, inputs, convert=False, constrain_dividends=False):
    rate = inputs["discount_rate"]
    tax_fraction = 1 - common["tax_rate"]
    shares = opening["shares"]
    if convert:
        shares += int(opening["convertible_face"] * YUAN_PER_YI / opening["convertible_price"])
    redemption = 0 if convert else opening["convertible_face"] * opening["convertible_redemption_factor"]
    dividend_budgets = inputs.get("dividends", common["base_distributions_per_share"])
    distributions = []
    opening_free_cash = (opening["unrestricted_group_cash"] - common["cash_floor"]) * common["common_shared_cost_share"]
    free_cash = opening_free_cash
    parent_cash = common["opening_parent_discretionary_cash"]
    parent_distributable = opening["h1_legal_parent_retained_earnings"]
    bank = opening["bank_debt_proxy_common"]
    annual = []

    for i, dps in enumerate(dividend_budgets):
        regular_gp = inputs["regular_volume"][i] * inputs["regular_unit_gp"][i] / TONNE_GP_CONVERSION
        special_gp = inputs["special_volume"][i] * inputs["special_unit_gp"][i] / TONNE_GP_CONVERSION
        phosphate_gp = inputs["phosphate_gp"][i] + inputs["processing_savings"][i]
        core_ebit = ((regular_gp + special_gp + phosphate_gp) * common["common_fertilizer_share"]
                     + inputs["chemical_gp"][i] * common["common_chemical_share"]
                     - inputs["shared_cost"][i] * common["common_shared_cost_share"])
        mine_ebit = inputs["mine_volume"][i] * inputs["mine_pretax_net_spread"] / TONNE_GP_CONVERSION * common["mineral_owner_share"]
        assert inputs["mine_volume"][i] <= 1.8
        borrowing = inputs["bank_net_borrowing"][i]
        end_bank = bank + borrowing
        interest = (bank + end_bank) / 2 * inputs["bank_rate"]
        core_profit = (core_ebit - interest) * tax_fraction
        mine_profit = mine_ebit * tax_fraction
        owner_profit = core_profit + mine_profit
        attributable_maintenance = inputs["maintenance"][i] * common["common_shared_cost_share"]
        mine_expansion = inputs["mine_expansion_capex"][i]
        other_expansion = inputs["expansion_capex"][i] - mine_expansion
        assert other_expansion >= 0
        attributable_expansion = (other_expansion * common["common_shared_cost_share"]
                                  + mine_expansion * common["mineral_owner_share"])
        attributable_depreciation = inputs["depreciation"][i] * common["common_shared_cost_share"]
        working_capital = inputs["working_capital_change"][i] * common["common_shared_cost_share"]
        guarantee = inputs["external_guarantee_loss"][i]
        cash_from_operations = owner_profit + attributable_depreciation - working_capital
        excess_before_financing = cash_from_operations - attributable_maintenance - attributable_expansion
        repayment = redemption if i == 0 else 0
        cash_before_distribution = free_cash + excess_before_financing + borrowing - repayment - guarantee
        parent_net_bank_borrowing = inputs["parent_net_bank_borrowing"][i]
        assert min(0, borrowing) <= parent_net_bank_borrowing <= max(0, borrowing)
        collection = inputs["parent_existing_receivable_recovery_y1"] if i == 0 else 0
        upstream = max(0, excess_before_financing * inputs["upstream_transfer"])
        # 母公司资金池属于合并资金。子公司还款和利润调拨不进入集团现金两次。
        parent_cash = min(cash_before_distribution, parent_cash + upstream + collection
                          + parent_net_bank_borrowing - repayment - guarantee)
        max_distribution = min(cash_before_distribution, parent_cash, parent_distributable)
        if constrain_dividends:
            cap_per_share = max_distribution * YUAN_PER_YI / shares
            dps = min(dps, floor(cap_per_share * 100) / 100)
        distribution = dps * shares / YUAN_PER_YI
        distributions.append(dps)
        assert distribution <= max_distribution, (i + 1, distribution, cash_before_distribution, parent_cash)
        parent_distributable -= distribution  # 不依赖未宣派的未来独立报表利润增长。
        previous_cash = free_cash
        free_cash = cash_before_distribution - distribution
        parent_cash -= distribution
        assert min(free_cash, parent_cash, end_bank) >= 0
        assert isclose(previous_cash + cash_from_operations + borrowing,
                       free_cash + attributable_maintenance + attributable_expansion
                       + repayment + guarantee + distribution)
        assert isclose(bank + borrowing, end_bank)
        annual.append({"year": i + 1, "core_nopat": core_ebit * tax_fraction, "mine_common_profit": mine_profit,
                       "ordinary_operating_profit_after_interest": owner_profit,
                       "ordinary_cash_before_financing": excess_before_financing,
                       "ordinary_net_investment": attributable_expansion + attributable_maintenance - attributable_depreciation + working_capital,
                       "common_bank_balance": end_bank, "parent_net_bank_borrowing": parent_net_bank_borrowing,
                       "parent_intragroup_receivable_recovery": collection, "parent_discretionary_cash_after_distribution": parent_cash,
                       "cash_after_distribution_above_floor": free_cash, "dividend_yuan_per_share": dps,
                       "convertible_principal_and_redemption_premium": repayment})
        bank = end_bank

    last = annual[-1]
    growth = inputs["growth"]
    assert rate > growth >= 0 and inputs["terminal_roic"] > growth
    terminal_nopat_next = last["core_nopat"] * (1 + growth)
    reinvestment = terminal_nopat_next * growth / inputs["terminal_roic"]
    # 不增加稳态银行贷款来给增长或分红供资。银行存量在永续经营中续作并付息。
    after_tax_interest = bank * inputs["bank_rate"] * tax_fraction
    steady_core_cf = terminal_nopat_next - reinvestment - after_tax_interest
    core_equity_at_y5 = steady_core_cf / (rate - growth)
    mine_years = common["finite_mine_close_after_year"] - len(annual)
    mine_cash = last["mine_common_profit"]  # 矿吨净差已包括维持资本等价成本，另扣关停现金。
    mine_equity_at_y5 = present_value([mine_cash] * mine_years, -common["mine_closure_cost"], rate)
    releasable_cash = free_cash * inputs["cash_release_factor"]
    terminal_equity = core_equity_at_y5 + mine_equity_at_y5 + releasable_cash + inputs["financial_assets_proceeds"]
    share_scale = YUAN_PER_YI / shares
    terminal_per_share = terminal_equity * share_scale
    value = present_value(distributions, terminal_per_share, rate)
    assert isclose(terminal_equity, core_equity_at_y5 + mine_equity_at_y5 + releasable_cash + inputs["financial_assets_proceeds"])
    return {
        "shares": shares, "discount_rate": rate, "current_value_per_share": value, "year5_value_per_share": terminal_per_share,
        "year5_core_equity_yi": core_equity_at_y5, "year5_finite_mine_equity_yi": mine_equity_at_y5,
        "year5_releasable_cash_yi": releasable_cash, "year5_financial_assets_proceeds_yi": inputs["financial_assets_proceeds"],
        "pv_terminal_share": terminal_per_share / (1 + rate) ** len(annual) / value,
        "year6_steady_core_cash_yi": steady_core_cf, "year6_steady_reinvestment_yi": reinvestment,
        "annual": annual,
    }


def solve(data):
    opening = data["opening"]
    common = data["assumptions"]
    paths = data["paths"]
    calculated = {name: reference_path(opening, common, paths[name]) for name in NAMES}
    anchors = [cents(calculated[name]["current_value_per_share"]) for name in NAMES]
    assert 0 <= anchors[0] <= anchors[1] <= anchors[2] <= anchors[3] <= anchors[4]
    low, high = (calculated[name] for name in ("base_low", "base_high"))
    assert low["year5_value_per_share"] < high["year5_value_per_share"]
    dps = common["base_distributions_per_share"]
    price_range = {"currency": "CNY", "low": anchors[2], "high": anchors[3]}
    auxiliary = {}
    sensitivities = {}
    for i, name in enumerate(("base_low", "base_high")):
        flow = calculated[name]
        # 独立采用中周期普通股利润和倍数，沿用本期相同的五年分红、矿权及资金归属。
        alt_core = common["alt_normalized_eps_multiplier"][i] * common["alt_normalized_ex_mine_profit"][i]
        alt_y5 = (alt_core + flow["year5_finite_mine_equity_yi"] + flow["year5_releasable_cash_yi"]
                  + flow["year5_financial_assets_proceeds_yi"]) * YUAN_PER_YI / opening["shares"]
        auxiliary[name] = cents(present_value(dps, alt_y5, flow["discount_rate"]))
        conversion = reference_path(opening, common, paths[name], convert=True)
        gp_stress = deepcopy(paths[name])
        for field in ("regular_unit_gp", "special_unit_gp"):
            gp_stress[field] = [value - 10 for value in gp_stress[field]]
        stressed = reference_path(opening, common, gp_stress)
        permit_stress = deepcopy(paths[name])
        permit_stress["mine_volume"] = [0] * len(dps)
        no_mine = reference_path(opening, common, permit_stress, constrain_dividends=True)
        sensitivities[name] = {"full_conversion_shares": conversion["shares"],
                               "full_conversion_value": cents(conversion["current_value_per_share"]),
                               "both_fertilizer_gp_10_yuan_lower": cents(stressed["current_value_per_share"]),
                               "no_new_mine_benefit_same_spend": cents(no_mine["current_value_per_share"])}
        assert stressed["current_value_per_share"] < flow["current_value_per_share"]
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "value_range": price_range,
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": dps,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": round(low["year5_value_per_share"], 8), "high": round(high["year5_value_per_share"], 8)}
            },
        },
        "scenarios": dict(zip(NAMES, anchors), currency="CNY", horizon_note=HORIZON_NOTE),
        "return_model_note": NOTE,
        "auxiliary_normalized_pe": auxiliary, "sensitivities": sensitivities,
        "ordinary_book_equity_ex_convertible_component_yi": opening["parent_equity"] - opening["convertible_equity_component"],
        "case_results": {
            name: {**{key: round(value, 8) if isinstance(value, float) else value
                       for key, value in path.items() if key != "annual"},
                   "annual": [{key: round(value, 5) if isinstance(value, float) else value
                               for key, value in row.items()} for row in path["annual"]]}
            for name, path in calculated.items()
        },
    }


def main():
    here = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=here.with_name(f"{here.stem}-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    # 以10%折现两年、Y1给付1.10、Y2终值121，手算价值101。
    assert isclose(present_value([1.1, 0], 121, 0.10), 101)
    output = json.dumps(solve(json.loads(args.input.read_text(encoding="utf-8"))), ensure_ascii=False, indent=2) + "\n"
    if args.output is None:
        print(output, end="")
    else:
        args.output.write_text(output, encoding="utf-8")


if __name__ == "__main__":
    main()
