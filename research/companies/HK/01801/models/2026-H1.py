"""信达生物。直接运行本文件，从同目录读取输入并生成当期每股结果。"""

import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def equity_bridge(facts, common):
    bank = facts["h1_cash_equivalents"] + facts["h1_longer_deposits"] + facts["h1_restricted"]
    june_liquidity = bank + facts["h1_investment_notes"] + facts["h1_structured"]
    assert isclose(june_liquidity, 26.871114, abs_tol=0.00001)
    deferred = (facts["current_contract_liability"] + facts["long_contract_liability"]
                + facts["pfizer_upfront_usd"] * facts["cny_per_usd"])
    deductions = (
        facts["h1_restricted"] + facts["borrowings"] + facts["leases"] + facts["financial_liabilities"]
        + facts["tax_payable"] + facts["capex_and_intangible_payable"] + facts["private_equity_commitment"]
        + facts["h1_investment_notes"] * common["notes_haircut"]
        + facts["h1_structured"] * common["structured_haircut"]
        + common["operating_cash_floor"] + common["unreported_h2_cash_buffer"]
    )
    opening_free = facts["july_reported_broad_liquidity"] - deductions - deferred
    assert isclose(opening_free + deductions + deferred, facts["july_reported_broad_liquidity"])
    shares = (facts["oct_issued"] - facts["oct_treasury"] + sum(facts["oct_options"])
              + sum(facts["h1_unvested_rs"]) + facts["sep_new_rs"] + facts["h1_newly_vested_unissued_proxy"])
    return {"june_liquidity": june_liquidity, "reserved_for_performance": deferred,
            "other_bridge_deductions": deductions, "opening_free_cash": opening_free, "diluted_shares": shares}


def future_to_current(operating_earnings, multiple, retained, shares_bn, fx, hurdle, years):
    terminal = (operating_earnings * multiple + retained) / shares_bn / fx
    return terminal, terminal / (1 + hurdle) ** years


def project(case, common, bridge, fx):
    product_start = common["product_2026_estimate"]
    growth = (case["product_y5"] / product_start) ** 0.2 - 1
    prior_product = product_start
    cash = bridge["opening_free_cash"]
    reserves = bridge["reserved_for_performance"]
    release_total = 0.0
    cumulative_investment = 0.0
    cumulative_rd = 0.0
    for year, weight in enumerate(common["legacy_release_weights"], start=1):
        progress = year / 5
        product = product_start * (1 + growth) ** year

        def glide(start, finish):
            return common[start] + progress * (case[finish] - common[start])

        gross = glide("starting_product_gross_margin", "gross")
        selling = glide("starting_selling", "selling")
        royalty = glide("starting_royalties", "royalty")
        rd = product * glide("starting_rd", "rd")
        admin = glide("starting_admin", "admin")
        new_receipts = glide("starting_new_collaboration_receipts", "new_collab_y5")
        operating_profit = product * (gross - selling - royalty - admin) - rd + new_receipts
        earning = operating_profit - max(0, operating_profit) * common["tax"]
        investment = ((product - prior_product) * (case["net_fixed_per_sales_growth"] + case["working_per_sales_growth"])
                      + product * case["extra_investment_rate"])
        # 未收过的项目收入走经营利润。既有预收专款拨回留存现金，研发已在上方扣除。
        release = reserves * case["release_fraction"] * weight
        assert 0 <= release <= rd
        cash = (cash * (1 + common["cash_yield_after_tax"]) + earning - investment
                + release * (1 - common["release_residual_tax"]))
        release_total += release
        cumulative_investment += investment
        cumulative_rd += rd
        prior_product = product
    assert isclose(release_total, reserves * case["release_fraction"])
    assert cash >= 0 and isclose(product, case["product_y5"])
    shares_bn = bridge["diluted_shares"] / 1e9
    terminal, today = future_to_current(earning, case["pe"], cash, shares_bn, fx, case["discount"], 5)
    return {"product_cagr": growth, "year5_operating_after_tax": earning, "year5_cash": cash,
            "year5_earnings_margin": earning / (product + new_receipts), "five_year_rd": cumulative_rd,
            "five_year_incremental_capital": cumulative_investment, "legacy_release_gross": release_total,
            "year5_escrow_excluded": reserves - release_total, "revenue_y4": product / (1 + growth),
            "operating_terminal_fraction": earning * case["pe"] / (earning * case["pe"] + cash),
            "terminal_hkd": terminal, "current_hkd": today}


def transition_value(result, case, transition, shares_bn, fx):
    """以新增资本回报率约束增长；第五年后将可用现金视作所有者现金流。"""
    hurdle = case["discount"]
    profit = result["year5_operating_after_tax"]
    operating = 0.0
    for year, growth in enumerate(transition["growth"], start=1):
        next_profit = profit * (1 + growth)
        capital = (next_profit - profit) / transition["incremental_roic"]
        operating += (next_profit - capital) / (1 + hurdle) ** year
        profit = next_profit
    growth = transition["stable_growth"]
    steady_cash = profit * (1 + growth) - profit * growth / transition["stable_roic"]
    operating += steady_cash / (hurdle - growth) / (1 + hurdle) ** len(transition["growth"])
    return (result["year5_cash"] + operating) / shares_bn / fx / (1 + hurdle) ** 5


def main():
    data = json.loads((HERE / "2026-H1-input.json").read_text(encoding="utf-8"))
    facts, common = data["facts"], data["common"]
    fx = facts["cny_per_hkd"]
    bridge = equity_bridge(facts, common)
    records = {key: project(case, common, bridge, fx) for key, case in data["cases"].items()}
    anchors = {key: round(row["current_hkd"], 2) for key, row in records.items()}
    assert list(anchors.values()) == sorted(anchors.values())
    # 手算：经营收益2×10倍，留存现金2，2股，人民币/港元1，下一年折现10%，得到11、10。
    terminal, current = future_to_current(2, 10, 2, 2, 1, 0.10, 1)
    assert (terminal, current) == (11, 10)
    secondary = {k: round(transition_value(records[k], data["cases"][k], transition,
                                          bridge["diluted_shares"] / 1e9, fx), 2)
                 for k, transition in data["transition"].items()}
    terminal_range = {side: round(records["base_" + side]["terminal_hkd"], 2) for side in ("low", "high")}
    output = {
        "symbol": data["symbol"], "report_period": data["report_period"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "HKD"},
        "valuation_note": "主估值以第五年已上市药品扩销和新增合作回款形成的税后经营收益乘17—19倍，加上五年留存现金，按10%—10.5%折现。预收款分期覆盖研发，未达成的合同最高金额不计入基准。以第六至十年逐步减速的自由现金流复核。",
        "return_model": {"schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "HKD",
                         "model_as_of": data["model_as_of"], "base_case_distributions_per_share": [0.0] * 5,
                         "base_case_terminal_equity_value_range_per_share": {"year_5": terminal_range}},
        "return_model_note": "公司拟将大部分或全部资金投入经营与研发，五年现金股息均取零。第五年末按持续经营收益与留存净现金估计普通股权益，扣除履约、资本开支及周转资金，统一采用摊薄股本和2026年12月1日汇率。",
        "scenarios": {"currency": "HKD", **anchors, "horizon_note": common["horizon_note"]},
        "bridge_rmb_bn": bridge, "method_two_hkd": secondary,
        "paths": {key: {name: round(value, 4) for name, value in result.items()} for key, result in records.items()}
    }
    (HERE / "2026-H1-output.json").write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
