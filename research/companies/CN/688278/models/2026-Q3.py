"""特宝生物 2026-Q3 普通股现金与终态矩阵，金额为亿元，股数为亿股。

python 2026-Q3.py [--input PATH] [--output PATH]
五个实际现金分红预算后，余额、债务与经营状态继续滚动至 Y10。
"""
from argparse import ArgumentParser
from copy import deepcopy
import json
import math
from pathlib import Path


def present_value(flows, rate):
    return sum(flow / (1 + rate) ** year for year, flow in enumerate(flows, 1))


def opening_balance(facts, assume_conversion=False):
    shares = facts["registered_shares"] - facts["treasury_shares"] + facts["future_award_shares"]
    if assume_conversion:
        shares += facts["convertible_face"] / facts["conversion_price"]
    cash = (facts["cash_equivalents_q3"] + facts["financial_assets_q3"]
            - facts["net_repurchase_paid_after_q3"] + facts["registered_award_cash"])
    return cash, shares


def operate(facts, path, assume_conversion=False):
    cash, shares = opening_balance(facts, assume_conversion)
    bank = facts["bank_and_lease_principal"]
    balance_wc = facts["normalized_working_capital_q3"]
    distributable_profit = facts["parent_h1_undistributed_profit"]
    convert = 0 if assume_conversion else facts["convertible_face"]
    rows = []
    for index, year in enumerate(range(1, 11)):
        core = path["hbv_units"][index] * path["hbv_realization"][index] / 10000
        growth = path["gh_units"][index] * path["gh_realization"][index] / 10000
        pipeline = path["pipeline_sales"][index]
        sales = core + growth + path["other_sales"][index] + pipeline
        ebit = (sales * (path["gross_margin"][index] - path["sga_rate"][index]
                        - path["rd_rate"][index] - facts["other_operating_cost_rate"])
                - pipeline * facts["pipeline_royalty"])
        nopat = ebit - max(0, ebit) * facts["effective_cash_tax"]
        # 里程碑保守全额扣现金。固定资本含必要资本化临床开发支出。
        milestones = path["future_milestones"][index]
        depreciation = path["depreciation"][index]
        capex = path["capex"][index]
        wc = sales * path["working_capital_rate"][index]
        cash_floor = max(facts["minimum_operating_cash"], sales * facts["operating_cash_rate"])
        floor = cash_floor + facts["remaining_project_reserve"][index]
        fcff = nopat + depreciation - capex - (wc - balance_wc) - milestones
        fund_release = path["fund_recovery"] if year == facts["fund_recovery_year"] else 0
        acquisition_payment = facts["remaining_acquisition_payment"] if year == 2 else 0
        award_cash = (facts["future_award_shares"] * facts["award_price"]
                      if year == facts["future_award_year"] else 0)
        repay_bank = min(bank, facts["bank_amortization"][index])
        repay_convert = convert * facts["convertible_redemption"] if year == 6 else 0
        coupon = convert * facts["convertible_coupons"][index]
        bank_interest = bank * path["bank_rate"]
        financing_cost = bank_interest + coupon
        pre_dividend = (cash + fcff + fund_release + award_cash - acquisition_payment
                        - financing_cost - repay_bank - repay_convert)
        if pre_dividend < floor - 1e-8:
            raise ValueError(f"Y{year}现金{pre_dividend:.2f}亿元低于必要资金{floor:.2f}亿元")
        parent_increment = facts["parent_earnings_share"] * (nopat - financing_cost)
        distributable_profit = max(0, distributable_profit + parent_increment)
        if year == facts["future_award_year"]:
            # H1母公司法定公积已至原注册资本的50%，预留新股补提。
            distributable_profit = max(0, distributable_profit - 0.5 * (
                facts["registered_award_shares"] + facts["future_award_shares"]))
        target = path["payout"] * max(0, nopat - financing_cost - milestones)
        dividend = min(target, distributable_profit,
                       facts["parent_cash_availability"] * max(0, pre_dividend - floor))
        cash = pre_dividend - dividend
        bank -= repay_bank
        if year == 6:
            convert = 0
        balance_wc = wc
        distributable_profit -= dividend
        rows.append(dict(year=year, sales=sales, core_sales=core, gh_sales=growth, nopat=nopat,
                         ebit=ebit, cash=cash, floor=floor, cash_floor=cash_floor, wc=wc,
                         capex=capex, depreciation=depreciation, milestones=milestones,
                         fcff=fcff, financing_cost=financing_cost, loan_principal=repay_bank,
                         convert_redemption=repay_convert, net_other=fund_release + award_cash - acquisition_payment,
                         bank_balance=bank, convert_balance=convert, dividend=dividend,
                         parent_distributable_profit=distributable_profit,
                         cash_conservation=(cash - (rows[-1]["cash"] if rows else opening_balance(facts)[0]) - fcff
                                            - fund_release - award_cash + acquisition_payment
                                            + financing_cost + repay_bank + repay_convert + dividend)))
    assert abs(bank) < 1e-8 and abs(convert) < 1e-8
    return rows, shares


def terminal_matrix(final_row, terminal):
    growth, rate, roic = (terminal[key] for key in ("growth", "rate", "incremental_roic"))
    assert 0 <= growth < min(roic, rate)
    nopat = final_row["nopat"] * (1 + growth)
    # 新增长所需全部资本按增量回报计提，含维持增长所需的营运资金与经营储备。
    reinvestment = nopat * growth / roic
    return (nopat - reinvestment) / (rate - growth)


def value_case(rows, shares, terminal):
    rate = terminal["rate"]
    fifth = rows[4]
    after_fifth = rows[5:]
    floors = [fifth["cash_floor"]] + [row["cash_floor"] for row in after_fifth]
    owner_cash = [
        row["fcff"] - row["financing_cost"] - row["loan_principal"]
        - row["convert_redemption"] + row["net_other"] - (floors[index + 1] - floors[index])
        for index, row in enumerate(after_fifth)
    ]
    mature_value = terminal_matrix(rows[-1], terminal)
    # Y5已经发生的分红在现金余额中扣除。未分配且高于经营资金的现金在剩余权益中只计一次。
    fifth_excess = fifth["cash"] - fifth["floor"]
    y5_equity = fifth_excess + present_value(owner_cash, rate) + mature_value / (1 + rate) ** 5
    distributions = [row["dividend"] / shares for row in rows[:5]]
    value = present_value(distributions, rate) + (y5_equity / shares) / (1 + rate) ** 5
    debt_remaining = present_value([
        row["financing_cost"] + row["loan_principal"] + row["convert_redemption"]
        for row in after_fifth
    ], rate)
    scheduled_other = present_value([row["net_other"] for row in after_fifth], rate)
    # Y5 稳态盈利交叉检验沿用同一期间分红、余额和债务付款。
    aux_y5_equity = (fifth["nopat"] * terminal["auxiliary_nopat_multiple"]
                     + fifth_excess - debt_remaining + scheduled_other)
    return dict(value=value, distributions=distributions, y5=y5_equity / shares,
                mature_value_share=(mature_value / shares) / ((1 + rate) ** 10 * value),
                y5_value_share=(y5_equity / shares) / ((1 + rate) ** 5 * value),
                auxiliary=present_value(distributions, rate) + (aux_y5_equity / shares) / (1 + rate) ** 5,
                residual_debt_pv_at_y5=debt_remaining, y5_excess=fifth_excess,
                mature_value=mature_value, discount_rate=rate)


def model(data):
    facts, paths, endpoints = (data[key] for key in ("facts", "paths", "endpoints"))
    cases = {}
    for name, terminal in endpoints.items():
        rows, shares = operate(facts, paths[terminal["path"]])
        cases[name] = value_case(rows, shares, terminal)
        assert all(abs(row["cash_conservation"]) < 1e-8 for row in rows)
    order = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    anchors = [cases[name]["value"] for name in order]
    assert 0 <= min(anchors) and anchors == sorted(anchors)
    low, high = cases["base_low"], cases["base_high"]
    assert low["distributions"] == high["distributions"]
    distributions = [round(amount, 8) for amount in low["distributions"]]
    for case in (low, high):
        replay = present_value(distributions, case["discount_rate"])
        replay += round(case["y5"], 8) / (1 + case["discount_rate"]) ** 5
        assert abs(replay - case["value"]) < 1e-7
    scenarios = dict(currency="CNY", **dict(zip(order, map(lambda x: round(x, 2), anchors))),
                     horizon_note=data["horizon_note"])
    row_keys = ("sales", "core_sales", "gh_sales", "nopat", "fcff", "capex", "depreciation",
                "wc", "cash", "floor", "dividend", "milestones", "financing_cost", "bank_balance",
                "convert_balance", "parent_distributable_profit")
    scenario_years = {}
    for name in paths:
        rows, _ = operate(facts, paths[name])
        scenario_years[name] = [
            {"year": row["year"], **{key: round(row[key], 5) for key in row_keys}}
            for row in rows if row["year"] in (1, 2, 3, 4, 5, 6, 10)
        ]
    sensitivity_paths = {}
    for name in ("core_price_minus_10pct", "gh_volume_minus_20pct", "no_pipeline_sales"):
        adjusted = deepcopy(paths["base"])
        if name == "core_price_minus_10pct":
            adjusted["hbv_realization"] = [price * .90 for price in adjusted["hbv_realization"]]
        elif name == "gh_volume_minus_20pct":
            adjusted["gh_units"] = [units * .80 for units in adjusted["gh_units"]]
        else:
            adjusted["pipeline_sales"] = [0] * 10
        rows, shares = operate(facts, adjusted)
        sensitivity_paths[name] = round(value_case(rows, shares, endpoints["base_low"])["value"], 3)
    converted_rows, converted_shares = operate(facts, paths["base"], assume_conversion=True)
    sensitivity_paths["all_converted_low"] = round(
        value_case(converted_rows, converted_shares, endpoints["base_low"])["value"], 3)
    cash, diluted_shares = opening_balance(facts)
    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": dict(low=scenarios["base_low"], high=scenarios["base_high"], currency="CNY"),
        "valuation_note": data["valuation_note"], "return_model_note": data["return_model_note"],
        "scenarios": scenarios,
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": round(low["y5"], 8), "high": round(high["y5"], 8)}
            }
        },
        "opening_bridge": {"cash_after_known_events": cash, "diluted_shares": diluted_shares,
                           "convertible_face": facts["convertible_face"],
                           "bank_and_lease_principal": facts["bank_and_lease_principal"],
                           "full_conversion_additional_shares": converted_shares - diluted_shares},
        "endpoints": {name: {key: round(value, 7) for key, value in case.items()
                             if key != "distributions"} for name, case in cases.items()},
        "scenario_years": scenario_years, "sensitivities_at_base_low": sensitivity_paths,
    }


def self_check():
    annual = {"nopat": 1.0, "cash": 0.0, "floor": 0.0, "cash_floor": 0.0,
              "dividend": 1.0, "fcff": 1.0, "financing_cost": 0.0, "loan_principal": 0.0,
              "convert_redemption": 0.0, "net_other": 0.0}
    endpoint = dict(rate=.10, growth=0.0, incremental_roic=.20, auxiliary_nopat_multiple=10)
    result = value_case([annual] * 10, 1.0, endpoint)
    # 每年一元、零增长、10%成本的永续，任何年份价值都是十元。
    assert math.isclose(result["y5"], 10.0) and math.isclose(result["value"], 10.0)
    assert math.isclose(result["auxiliary"], 10.0)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    self_check()
    payload = model(json.loads(args.input.read_text()))
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(rendered)
    else:
        print(rendered, end="")
