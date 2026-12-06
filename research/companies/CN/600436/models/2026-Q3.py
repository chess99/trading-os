"""片仔癀普通股权益模型。python 2026-Q3.py [--output 路径]。金额用人民币亿元。"""

import argparse
from copy import deepcopy
from json import dumps, loads
from math import floor, isclose
from pathlib import Path


def discounted(cash, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1)) + (
        terminal / (1 + rate) ** len(cash)
    )


def shareholder_cash(profit, growth, return_on_incremental_capital, cash_friction):
    next_profit = profit * (1 + growth)
    investment = (next_profit - profit) / return_on_incremental_capital
    return next_profit, next_profit - investment - cash_friction


def mature_equity(profit, convergence_growth, perpetual_growth, incremental_roc, friction, rate):
    cash_path = []
    for growth in convergence_growth:
        profit, distributable = shareholder_cash(profit, growth, incremental_roc, friction)
        cash_path.append(distributable)
    # Y10 的维持性现金摩擦按稳态增长率增长；Y11 现金从此按长期增速增长。
    _, next_cash = shareholder_cash(profit, perpetual_growth, incremental_roc, friction * (1 + perpetual_growth))
    return discounted(cash_path, next_cash / (rate - perpetual_growth), rate)


def opening_finance(facts, reference, scenario):
    return (
        facts["q3_parent_cash"]
        + facts["q3_maturing_assets"]
        - facts["q3_payable_common_dividend_paid_oct"]
        - reference["parent_cash_restriction_and_cutoff_reserve"]
        - reference["parent_operating_cash_floor"]
        - scenario["op_cash_extra"]
    )


def build_path(facts, reference, scenario, common_cash_per_share=None):
    shares = facts["shares"]
    free_finance = opening_finance(facts, reference, scenario)
    opening_balance = free_finance
    prior_inventory = facts["q3_group_inventory"]
    prior_other_nwc = facts["q3_group_ar_notes_prepay_less_trade_credit"]
    book_operating_capital = prior_inventory + prior_other_nwc + facts["q3_group_ppe_cip_intangibles"]
    legal_proxy = facts["q3_parent_undistributed_profit"]
    owner_fraction = reference["owner_capital_fraction"]
    core_volume_index = realization_index = 1.0
    commitment_spent = 0.0
    yearly = []

    for i in range(5):
        year = i + 1
        core_volume_index *= 1 + scenario["volume_growth"][i]
        realization_index *= 1 + scenario["realization_growth"][i]
        core = reference["core_revenue"] * core_volume_index * realization_index
        liver_other = reference["other_liver_revenue"] * (1 + scenario["other_liver_growth"]) ** year
        flow = reference["flow_revenue"] * (1 + scenario["flow_growth"]) ** year
        cosmetics = reference["cosmetics_revenue"] * (1 + scenario["cosmetics_growth"]) ** year
        other = reference["other_revenue"] * (1 + scenario["other_growth"]) ** year
        revenue = core + liver_other + flow + cosmetics + other
        gross_profit = (
            core * scenario["core_margin"][i]
            + liver_other * reference["other_liver_margin"]
            + flow * scenario["flow_margin"]
            + cosmetics * scenario["cosmetics_margin"]
            + other * reference["other_margin"]
        )
        pre_tax = gross_profit - revenue * scenario["opex_levy_ratio"][i]
        pre_tax -= reference["regular_finance_cost"] + scenario["finance_cost_addon"]
        pre_tax -= scenario["related_park_new_cash_rent"][i]
        owner_profit = pre_tax * (1 - reference["tax_rate"]) - scenario["minority_profit"][i]
        inventory = scenario["inventory"][i]
        other_nwc = revenue * scenario["other_nwc_revenue_ratio"]
        nwc_use = inventory - prior_inventory + other_nwc - prior_other_nwc
        net_capex = scenario["capex"][i] - scenario["depreciation"][i]
        financing_use = scenario["owner_financing_cash_use"][i]
        funding_call = facts["h1_unfunded_investment_commitment"] * reference["investment_call_schedule"][i]
        commitment_spent += funding_call
        owner_fcf = owner_profit - (nwc_use + net_capex) * owner_fraction - financing_use
        owner_fcf -= funding_call + scenario["distribution_business_support"][i]
        # 法定上限以 Q3 母公司未分配利润和未来归母利润的 85% 作保守代理。
        parent_earnings_proxy = owner_profit * reference["parent_legal_profit_proxy_fraction"]
        legal_proxy += parent_earnings_proxy
        limit = max(0.0, min(legal_proxy, owner_fcf + free_finance * reference["cash_payout_headroom_fraction"]))
        if common_cash_per_share is None:
            target_per_share = max(0.0, min(limit, owner_profit * scenario["payout"][i])) / shares
            payable_per_share = min(round(target_per_share, 3), floor(limit / shares * 1000) / 1000)
            distribution = payable_per_share * shares
        else:
            distribution = common_cash_per_share[i] * shares
            assert distribution <= limit + 1e-9

        free_finance += owner_fcf - distribution
        legal_proxy -= distribution
        book_operating_capital += nwc_use + net_capex
        assert free_finance >= -1e-9 and legal_proxy >= 0.0
        yearly.append({
            "year": year,
            "core_volume_index": core_volume_index,
            "realization_index": realization_index,
            "core_revenue": core,
            "liver_category_revenue": core + liver_other,
            "total_revenue": revenue,
            "ordinary_operating_profit": owner_profit,
            "group_inventory": inventory,
            "group_other_nwc": other_nwc,
            "group_capex": scenario["capex"][i],
            "group_book_operating_capital_proxy": book_operating_capital,
            "ordinary_fcf": owner_fcf,
            "external_investment_call": funding_call,
            "ordinary_dividend": distribution,
            "ordinary_free_finance": free_finance,
        })
        prior_inventory = inventory
        prior_other_nwc = other_nwc

    last_profit = yearly[-1]["ordinary_operating_profit"]
    recoverable_investments = facts["q3_investments_book"] * scenario["investment_recovery_fraction"]
    assert isclose(commitment_spent, facts["h1_unfunded_investment_commitment"])
    new_investment_recovery = commitment_spent * scenario["new_capital_commitment_recovery"]
    finance_bridge = free_finance + recoverable_investments + new_investment_recovery
    shares_cash = [round(row["ordinary_dividend"] / shares, 3) for row in yearly]
    assert isclose(free_finance, opening_balance + sum(
        row["ordinary_fcf"] - row["ordinary_dividend"] for row in yearly
    ), abs_tol=1e-9)
    if common_cash_per_share is not None:
        assert shares_cash == common_cash_per_share

    rate = scenario["differential_cost_of_equity"]
    assert rate > scenario["long_growth"] >= 0
    primary_operating = mature_equity(
        last_profit, scenario["convergence_growth"], scenario["long_growth"], scenario["incremental_roc"],
        scenario["recurring_mature_cash_use"], rate
    )
    secondary_operating = last_profit * scenario["terminal_pe"]
    primary_terminal = round((primary_operating + finance_bridge) / shares, 3)
    secondary_terminal = round((secondary_operating + finance_bridge) / shares, 3)
    current = discounted(shares_cash, primary_terminal, rate)
    second_current = discounted(shares_cash, secondary_terminal, rate)
    increment_in_capital = (yearly[-1]["group_book_operating_capital_proxy"]
                            - yearly[0]["group_book_operating_capital_proxy"]) * owner_fraction
    increase_in_profit = last_profit - yearly[0]["ordinary_operating_profit"]
    return {
        "discount_rate": rate,
        "opening_parent_free_finance": round(opening_balance, 3),
        "annual_ordinary_cash_per_share": shares_cash,
        "year_5_operating_per_share_primary": round(primary_operating / shares, 3),
        "year_5_free_finance_per_share": round(free_finance / shares, 3),
        "year_5_recoverable_investments_per_share": round((recoverable_investments + new_investment_recovery) / shares, 3),
        "year_5_terminal_per_share": primary_terminal,
        "year_5_secondary_terminal_per_share": secondary_terminal,
        "current_value": round(current, 2),
        "secondary_current_value": round(second_current, 2),
        "terminal_pv_fraction": round(primary_terminal / (1 + rate) ** 5 / current, 4),
        "y1_to_y5_owner_capital_added": round(increment_in_capital, 3),
        "y1_to_y5_ordinary_operating_profit_added": round(increase_in_profit, 3),
        "years": [{name: round(value, 3) for name, value in row.items()} for row in yearly],
    }


def hand_checks():
    # 零增长且零额外支出时，年现金10、资本成本10%的永续企业值100。
    assert isclose(mature_equity(10, [0, 0, 0, 0, 0], 0, 0.2, 0, 0.1), 100)
    # 五年内每年派10，末年期末值100，同样给出100。
    assert isclose(discounted([10] * 5, 100, 0.1), 100)


def model(data):
    facts, reference = data["facts"], data["reference"]
    hand_checks()
    params = data["scenarios"]
    base_low = build_path(facts, reference, params["base_low"])
    distributions = base_low["annual_ordinary_cash_per_share"]
    paths = {}
    for key, scenario in params.items():
        if key == "base_low":
            paths[key] = base_low
        else:
            shared_cash = distributions if key == "base_high" else None
            paths[key] = build_path(facts, reference, scenario, shared_cash)
    base_high = paths["base_high"]
    anchors = {key: case["current_value"] for key, case in paths.items()}
    assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0
    assert all(
        a < b for a, b in zip(base_low["annual_ordinary_cash_per_share"], paths["bull"]["annual_ordinary_cash_per_share"])
    )
    assert base_low["annual_ordinary_cash_per_share"] == base_high["annual_ordinary_cash_per_share"]
    for endpoint, case in (("base_low", base_low), ("base_high", base_high)):
        assert round(discounted(distributions, case["year_5_terminal_per_share"], case["discount_rate"]), 2) == anchors[endpoint]

    low = params["base_low"]
    sensitivity = {}
    for name, key, shift in (
        ("core_gross_margin_minus_3pp", "core_margin", -0.03),
        ("core_realization_minus_1pp_each_year", "realization_growth", -0.01),
        ("equity_rate_plus_1pp", "differential_cost_of_equity", 0.01),
        ("capex_plus_1bn_in_y1", "capex", 10.0),
    ):
        changed = deepcopy(low)
        if key == "capex":
            changed[key][0] += shift
        elif isinstance(changed[key], list):
            changed[key] = [v + shift for v in changed[key]]
        else:
            changed[key] += shift
        sensitivity[name] = build_path(facts, reference, changed)["current_value"]

    return {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "CNY"},
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "CNY",
            "model_as_of": data["as_of"],
            "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": base_low["year_5_terminal_per_share"], "high": base_high["year_5_terminal_per_share"]}
            },
        },
        "scenarios": {
            "currency": "CNY",
            **anchors,
            "horizon_note": "以五笔普通股现金和第五年末权益折现。结构损伤压低核心锭剂等高价组的出货和净实现价，维持库存与最低资本开支并提高资金成本。周期弱情景允许量恢复但先去库存。基准两端共享偏低端可支付的五笔现金，终值分别从各自经营与资产路径重建。乐观计入复购、折让改善及新采购成本传导，亦计入较高备货和扩建。",
        },
        "return_model_note": "以6.0331721亿股计算人民币每股，Y1–Y5按年末列现金普通股分红，基准两端采用同一支付序列。Y5终值分别折现Y6–Y10及稳态普通股可分配现金，加回Y5保留的母公司可核金融余额和可回收非经营投资；经营现金已扣少数权益、研发、增量库存、工程、注资合同和融资现金需要。2026年10月已派的中期股利已从现金桥扣除。",
        "scenario_results": paths,
        "sensitivity_base_low_value": sensitivity,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path)
    opts = cli.parse_args()
    source = Path(__file__).with_name("2026-Q3-input.json")
    result = dumps(model(loads(source.read_text())), ensure_ascii=False, indent=2) + "\n"
    if opts.output:
        opts.output.write_text(result)
    else:
        print(result, end="")
