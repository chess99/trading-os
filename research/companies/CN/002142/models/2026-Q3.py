"""宁波银行普通股现金流估值。python 2026-Q3.py [输入路径] [输出路径]。"""
import json
import math
import sys
from copy import deepcopy
from pathlib import Path


PATHS = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")


def interpolate(start, end, fraction):
    return start + fraction * (end - start)


def opening_state(facts):
    post_period_payments = (
        facts["interim_common_dps"] * facts["shares_bn"]
        + facts["preferred_payment_bn"]
    )
    book = facts["total_equity_bn"] - facts["minority_equity_bn"] - facts["at1_book_bn"]
    assert math.isclose(book, facts["common_book_bn"], abs_tol=0.00001)
    assert math.isclose(sum(facts["assets_by_type"].values()), facts["assets_bn"], abs_tol=0.001)
    assert math.isclose(sum(facts["rwa_by_type"].values()), facts["rwa_bn"], abs_tol=0.001)
    assets = dict(facts["assets_by_type"])
    assets["other"] -= post_period_payments
    return {
        "assets": assets,
        "deposits": dict(facts["deposits_by_type"]),
        "wholesale": sum(facts["wholesale_by_type"].values()),
        "rwa": dict(facts["rwa_by_type"]),
        "solo_rwa": facts["solo_rwa_bn"],
        "cet1": facts["cet1_bn"] - post_period_payments,
        "solo_cet1": facts["solo_cet1_bn"] - post_period_payments,
        "solo_unallocated": facts["solo_unallocated_bn"] - post_period_payments,
        "book": book - post_period_payments,
        "shares": facts["shares_bn"],
    }


def per_share_present_value(distributions, terminal, rate):
    dividend_pv = sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1))
    terminal_pv = terminal / (1 + rate) ** len(distributions)
    return dividend_pv + terminal_pv, terminal_pv


def operating_year(state, facts, assumptions, year):
    growth = {
        name: path[year - 1] for name, path in assumptions["asset_growth"].items()
    }
    end_assets = {name: val * (1 + growth[name]) for name, val in state["assets"].items()}
    end_deposits = {
        name: val * (1 + assumptions["deposit_growth"][name][year - 1])
        for name, val in state["deposits"].items()
    }
    avg_assets = {
        name: (val + end_assets[name]) / 2 for name, val in state["assets"].items()
    }
    avg_deposits = {
        name: (val + end_deposits[name]) / 2 for name, val in state["deposits"].items()
    }
    assets_delta = sum(end_assets.values()) - sum(state["assets"].values())
    deposits_delta = sum(end_deposits.values()) - sum(state["deposits"].values())
    # 当年风险资产业务先按年初权益筹资。期末留存及发行抵减批发融资。
    funding_before_retention = state["wholesale"] + assets_delta - deposits_delta
    avg_wholesale = (state["wholesale"] + funding_before_retention) / 2
    share_in_funding = {
        name: val / sum(facts["wholesale_by_type"].values())
        for name, val in facts["wholesale_by_type"].items()
    }
    trend = (year - 1) / 4
    rates = {
        name: interpolate(pair[0], pair[1], trend)
        for name, pair in assumptions["rates"].items()
    }
    asset_interest = sum(
        avg_assets[name] * rates[name] for name in ("corporate", "retail", "bills", "securities", "other")
    )
    deposit_interest = sum(
        avg_deposits[name] * (
            rates[f"{name}_demand_share"] * rates[f"{name}_demand"]
            + (1 - rates[f"{name}_demand_share"]) * rates[f"{name}_term"]
        )
        for name in avg_deposits
    )
    wholesale_interest = avg_wholesale * sum(
        fraction * rates[name] for name, fraction in share_in_funding.items()
    )
    net_interest = asset_interest - deposit_interest - wholesale_interest
    fee = assumptions["fee_year_1_bn"] * (1 + assumptions["fee_growth"]) ** (year - 1)
    trading_and_other_income = avg_assets["trading"] * rates["trading"] + assumptions["other_income_bn"]
    revenue = net_interest + fee + trading_and_other_income
    expenses = revenue * rates["operating_cost_ratio"]
    loan_impairment = sum(
        avg_assets[name] * rates[f"{name}_credit_cost"]
        for name in ("corporate", "retail", "bills")
    )
    other_impairment = (
        avg_assets["securities"] + avg_assets["trading"] + avg_assets["other"]
    ) * rates["nonloan_credit_cost"]
    pretax = revenue - expenses - loan_impairment - other_impairment
    net_income = pretax - max(pretax, 0) * rates["effective_tax"] - assumptions["minority_profit_bn"]
    at1_coupon = assumptions["at1_coupon_bn"]
    common_profit = net_income - at1_coupon

    credit_rwa = state["rwa"]["credit"] + sum(
        (end_assets[name] - state["assets"][name]) * weight
        for name, weight in assumptions["marginal_credit_weights"].items()
    )
    credit_rwa += sum(state["assets"][name] for name in ("corporate", "retail")) * assumptions["credit_rwa_migration"][year - 1]
    end_rwa = {
        "credit": credit_rwa,
        "market": facts["rwa_by_type"]["market"]
        * end_assets["trading"] / facts["assets_by_type"]["trading"]
        * rates["market_rwa_scale"],
        "operational": state["rwa"]["operational"]
        * (1 + assumptions["op_rwa_scale"] * assets_delta / sum(state["assets"].values())),
    }
    solo_rwa = sum(end_rwa.values()) * rates["solo_rwa_share"]
    average_loans = sum(avg_assets[k] for k in ("corporate", "retail", "bills"))
    avg_earning_assets = sum(avg_assets[k] for k in ("corporate", "retail", "bills", "securities", "other"))
    metrics = {
        "assets_bn": sum(end_assets.values()),
        "deposits_bn": sum(end_deposits.values()),
        "average_loans_bn": average_loans,
        "net_interest_bn": net_interest,
        "net_interest_margin": net_interest / avg_earning_assets,
        "deposit_cost": deposit_interest / sum(avg_deposits.values()),
        "net_fee_bn": fee,
        "trading_and_other_income_bn": trading_and_other_income,
        "revenue_bn": revenue,
        "cost_and_tax_surcharge_bn": expenses,
        "loan_impairment_bn": loan_impairment,
        "loan_credit_cost": loan_impairment / average_loans,
        "other_impairment_bn": other_impairment,
        "parent_attributable_profit_bn": net_income,
        "at1_coupon_bn": at1_coupon,
    }
    return end_assets, end_deposits, funding_before_retention, end_rwa, solo_rwa, common_profit, metrics


def capital_year(state, end_rwa, solo_rwa, common_profit, payout, model, assumptions, dps_ceiling=None):
    group_rwa = sum(end_rwa.values())
    # 少数股东及监管扣减项在非并表以外。母行当期留存按其利润分配能力近似。
    solo_profit = common_profit * assumptions["solo_profit_share"]
    group_before_dividend = state["cet1"] + common_profit
    solo_before_dividend = state["solo_cet1"] + solo_profit
    distributable = state["solo_unallocated"] + solo_profit - max(0.0, solo_rwa - state["solo_rwa"]) * model["general_reserve_proxy"]
    raised = 0.0
    issued = 0.0
    minimum_amounts = {}
    for scope, rwa in (("group", group_rwa), ("solo", solo_rwa)):
        at1, tier2 = model["retained_noncommon_capital_bn"][scope]
        minimum_amounts[scope] = max(
            rwa * assumptions[f"{scope}_buffer"],
            rwa * model["regulatory_tier1_floor"] - at1,
            rwa * model["regulatory_total_floor"] - at1 - tier2,
        )
    if min(
        group_before_dividend / group_rwa - model["group_issue_trigger"],
        solo_before_dividend / solo_rwa - model["solo_issue_trigger"],
    ) < 0:
        raised = max(
            minimum_amounts["group"] - group_before_dividend,
            minimum_amounts["solo"] - solo_before_dividend,
        )
        issue_price = (state["book"] + common_profit) / state["shares"] * assumptions["issue_pb"]
        assert raised > 0 and issue_price > 0
        issued = raised / issue_price
        group_before_dividend += raised
        solo_before_dividend += raised
    group_headroom = group_before_dividend - minimum_amounts["group"]
    solo_headroom = solo_before_dividend - minimum_amounts["solo"]
    distribution_budget = common_profit * payout
    if dps_ceiling is not None:
        distribution_budget = min(distribution_budget, dps_ceiling * state["shares"])
    dividend = 0.0 if raised else max(0.0, min(distribution_budget, distributable, group_headroom, solo_headroom))
    new_state = {
        "book": state["book"] + common_profit + raised - dividend,
        "cet1": group_before_dividend - dividend,
        "solo_cet1": solo_before_dividend - dividend,
        "solo_unallocated": distributable - dividend,
        "rwa": end_rwa,
        "solo_rwa": solo_rwa,
        "shares": state["shares"] + issued,
    }
    assert min(new_state["cet1"] / group_rwa, new_state["solo_cet1"] / solo_rwa) >= model["regulatory_cet1_floor"]
    for scope, capital, rwa in (("group", new_state["cet1"], group_rwa), ("solo", new_state["solo_cet1"], solo_rwa)):
        at1, tier2 = model["retained_noncommon_capital_bn"][scope]
        assert (capital + at1) / rwa >= model["regulatory_tier1_floor"]
        assert (capital + at1 + tier2) / rwa >= model["regulatory_total_floor"]
    assert math.isclose(new_state["book"] + dividend, state["book"] + common_profit + raised)
    assert math.isclose(new_state["cet1"] + dividend, state["cet1"] + common_profit + raised)
    assert math.isclose(new_state["solo_cet1"] + dividend, state["solo_cet1"] + solo_profit + raised)
    metrics = {
        "common_profit_bn": common_profit,
        "book_bn": new_state["book"],
        "roe_on_opening_common_book": common_profit / state["book"],
        "rwa_bn": group_rwa,
        "solo_rwa_bn": solo_rwa,
        "cet1_ratio": new_state["cet1"] / group_rwa,
        "solo_cet1_ratio": new_state["solo_cet1"] / solo_rwa,
        "cash_payout_ratio": dividend / common_profit if common_profit > 0 else 0.0,
        "common_dividend_bn": dividend,
        "dps": dividend / new_state["shares"],
        "issue_bn": raised,
        "new_shares_bn": issued,
        "shares_bn": new_state["shares"],
        "solo_distributable_before_dividend_bn": distributable,
    }
    return new_state, metrics


def calculate_path(facts, model, assumptions, dps_budget=None):
    state = opening_state(facts)
    yearly = []
    for year in range(1, 6):
        assets, deposits, funding, rwa, solo_rwa, profit, operations = operating_year(
            state, facts, assumptions, year
        )
        new_state, capital = capital_year(
            state, rwa, solo_rwa, profit, assumptions["payout"][year - 1], model, assumptions,
            dps_ceiling=dps_budget[year - 1] if dps_budget is not None else None,
        )
        new_state.update({
            "assets": assets,
            "deposits": deposits,
            "wholesale": funding - (new_state["book"] - state["book"]),
        })
        balance_delta = (
            new_state["wholesale"] - state["wholesale"]
            + sum(deposits.values()) - sum(state["deposits"].values())
            + new_state["book"] - state["book"]
        )
        assert math.isclose(balance_delta, sum(assets.values()) - sum(state["assets"].values()))
        assert new_state["wholesale"] > 0
        yearly.append({"year": year, **operations, **capital})
        state = new_state

    discount = assumptions["discount_rate"]
    growth = assumptions["steady_growth"]
    steady_roe = assumptions["steady_roe"]
    matched_payout = 1 - growth / steady_roe
    steady_payout = min(matched_payout, assumptions.get("mature_payout_cap", 1))
    surplus_yield = assumptions.get("surplus_yield", 0)
    productive_book = state["book"]
    surplus = 0.0
    transition = []
    mature_solo_share = assumptions["mature_solo_profit_share"]
    year_5_payout = yearly[-1]["cash_payout_ratio"]
    for year in range(6, 11):
        fraction = (year - 5) / 5
        roe = interpolate(yearly[-1]["roe_on_opening_common_book"], steady_roe, fraction)
        rwa_growth = interpolate(
            yearly[-1]["rwa_bn"] / yearly[-2]["rwa_bn"] - 1, growth, fraction
        )
        rwa = {key: value * (1 + rwa_growth) for key, value in state["rwa"].items()}
        payout = interpolate(year_5_payout, steady_payout, fraction)
        transition_capital = {**assumptions, "solo_profit_share": interpolate(
            assumptions["solo_profit_share"], mature_solo_share, fraction
        )}
        profit = productive_book * roe + surplus * surplus_yield
        state, capital = capital_year(
            state, rwa, state["solo_rwa"] * (1 + rwa_growth), profit,
            payout, model, transition_capital
        )
        if steady_payout < matched_payout:
            matched_transition_payout = interpolate(year_5_payout, matched_payout, fraction)
            productive_book *= 1 + (1 - matched_transition_payout) * roe
            surplus = state["book"] - productive_book
            assert surplus >= -1e-8
        else:
            productive_book = state["book"]
        assert capital["issue_bn"] == 0
        transition.append({"year": year, "rwa_growth": rwa_growth, **capital})
    steady_profit = productive_book * steady_roe + surplus * surplus_yield
    stable_cet1 = state["cet1"] + growth * state["book"]
    stable_solo = state["solo_cet1"] + steady_profit * mature_solo_share - steady_profit * steady_payout
    assert steady_roe > growth and discount > growth
    assert transition[-1]["cash_payout_ratio"] >= steady_payout - 1e-9
    assert stable_cet1 / (sum(state["rwa"].values()) * (1 + growth)) >= assumptions["group_buffer"]
    assert state["book"] / sum(state["rwa"].values()) >= assumptions["group_buffer"]
    # 母行利润份额在第五年后提高至可长期承载的水平，检验无限期递推的下界。
    solo_cet1_increment = stable_solo - state["solo_cet1"]
    solo_rwa_next = state["solo_rwa"] * (1 + growth)
    assert stable_solo / solo_rwa_next >= assumptions["solo_buffer"]
    assert solo_cet1_increment / (state["solo_rwa"] * growth) >= assumptions["solo_buffer"]
    if steady_payout < matched_payout:
        # 常态分配低于经济增长匹配比例。额外金融资产的部分收益转为未来普通股股息。
        surplus_multiple = steady_payout * surplus_yield / (discount - (1 - steady_payout) * surplus_yield)
        productive_multiple = (
            steady_payout * steady_roe + surplus_multiple * ((1 - steady_payout) * steady_roe - growth)
        ) / (discount - growth)
        terminal_10 = (productive_multiple * productive_book + surplus_multiple * surplus) / state["shares"]
    else:
        terminal_10 = steady_profit * steady_payout / (state["shares"] * (discount - growth))
    dps = [row["dps"] for row in yearly]
    transition_dps = [row["dps"] for row in transition]
    year_5_value, _ = per_share_present_value(transition_dps, terminal_10, discount)
    value, terminal_pv = per_share_present_value(dps, year_5_value, discount)
    checks = per_share_present_value(dps + transition_dps, terminal_10, discount)
    assert math.isclose(value, checks[0])
    return {
        "value": value, "discount_rate": discount, "terminal_5": year_5_value,
        "year_5_terminal_pv_share": terminal_pv / value,
        "terminal_10": terminal_10, "steady_roe": steady_roe, "steady_growth": growth,
        "steady_payout": steady_payout, "steady_year_11_dps": steady_profit * steady_payout / state["shares"],
        "years_1_to_5": yearly, "transition_6_to_10": transition,
    }


def rounded(value):
    return round(value, 6)


def compact_path(path):
    return {
        key: rounded(value) if isinstance(value, float) else [
            {name: rounded(val) for name, val in row.items()} for row in value
        ]
        for key, value in path.items()
    }


def build(data):
    facts = data["facts"]
    model = data["model"]
    paths = {key: calculate_path(facts, model, data["paths"][key]) for key in PATHS}
    base_keys = ("base_low", "base_high")
    # 先在各自法定及资本范围内计算股息，再取两条基准路径都可支付的预算。
    # 向下截到六位小数后把同一组股息带回正式模型，逐年重算留存、融资和终值。
    shared_dps = [
        math.floor(min(paths[key]["years_1_to_5"][i]["dps"] for key in base_keys) * 1_000_000) / 1_000_000
        for i in range(5)
    ]
    for key in base_keys:
        paths[key] = calculate_path(facts, model, data["paths"][key], shared_dps)
        assert [rounded(row["dps"]) for row in paths[key]["years_1_to_5"]] == shared_dps
    values = {key: round(paths[key]["value"], 2) for key in PATHS}
    assert 0 <= values[PATHS[0]] <= values[PATHS[1]] <= values[PATHS[2]] <= values[PATHS[3]] <= values[PATHS[4]]
    assert any(row["new_shares_bn"] > 0 for row in paths["structural_bear"]["years_1_to_5"])
    assert all(
        row["issue_bn"] == 0
        for key in PATHS[1:] for row in paths[key]["years_1_to_5"]
    )
    low = paths["base_low"]
    high = paths["base_high"]
    terminal_5 = {"low": rounded(low["terminal_5"]), "high": rounded(high["terminal_5"])}
    for label, path in zip(("low", "high"), (low, high)):
        present_value, _ = per_share_present_value(shared_dps, terminal_5[label], path["discount_rate"])
        assert round(present_value, 2) == values[f"base_{label}"]
    book_per_share = opening_state(facts)["book"] / facts["shares_bn"]
    comparables = data["pb_cross_check"]
    pbs = {
        key: (item["roe"] - item["growth"]) / (item["discount_rate"] - item["growth"])
        for key, item in comparables.items()
    }
    sensitivities = {}
    for label, changed_rates, terminal_roe_change in data["sensitivities"]:
        work = deepcopy(data["paths"]["base_low"])
        for rate, diff in changed_rates.items():
            work["rates"][rate] = [p + diff for p in work["rates"][rate]]
        work["steady_roe"] += terminal_roe_change
        stressed = calculate_path(facts, model, work, shared_dps)
        sensitivities[label] = {"value": round(stressed["value"], 2), "delta": round(stressed["value"] - low["value"], 2)}

    limited = deepcopy(data["paths"]["base_low"])
    limited.update(data["payout_sensitivity"])
    limited_path = calculate_path(facts, model, limited, shared_dps)
    sensitivities["长期实际派息停在50%，超出经营需要的留存收益2%"] = {
        "value": round(limited_path["value"], 2),
        "delta": round(limited_path["value"] - low["value"], 2),
    }

    return {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": values["base_low"], "high": values["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": shared_dps,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": terminal_5,
            },
        },
        "scenarios": {"currency": "CNY", **values, "horizon_note": data["horizon_note"]},
        "valuation_note": data["valuation_note"],
        "return_model_note": data["return_model_note"],
        "opening_common_book_bn": rounded(book_per_share * facts["shares_bn"]),
        "pb_cross_check": {
            key: {"pb": rounded(pb), "value": round(book_per_share * pb, 2)} for key, pb in pbs.items()
        },
        "sensitivities": sensitivities,
        "paths": {key: compact_path(value) for key, value in paths.items()},
    }


def verify_hand_example():
    # 两个年度各收1元，第二年末另收121元，10%折现。
    total, exit_pv = per_share_present_value([1.0, 1.0], 121.0, 0.10)
    assert math.isclose(exit_pv, 100.0)
    assert math.isclose(total, 101.73553719008265)


if __name__ == "__main__":
    here = Path(__file__).resolve()
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else here.with_name(f"{here.stem}-input.json")
    output = Path(sys.argv[2]) if len(sys.argv) > 2 else here.with_name(f"{here.stem}-output.json")
    verify_hand_example()
    result = build(json.loads(source.read_text(encoding="utf-8")))
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
