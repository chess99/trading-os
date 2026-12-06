"""青岛港 A/H 普通股现金模型。输入以亿元、亿股为单位，只依赖 Python 标准库。"""
import argparse
import json
from math import isclose
from pathlib import Path


def pv(cash, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1))


def owner_value(distributions, terminal, rate):
    return pv(distributions, rate) + terminal / (1 + rate) ** len(distributions)


def equity_bridge(facts, inputs):
    shares = facts["a_shares"] + facts["h_shares"]
    paid = shares * facts["already_paid_h2_dividend_per_share"]
    deposit_and_structured = facts["q3_cash"] - facts["q3_cash_equivalent"] + facts["q3_trading_assets"]
    portfolio = deposit_and_structured - inputs["immediately_unavailable"]
    mother = inputs["parent_cash_equivalent_before_dividend"] - paid
    subsidiaries = facts["q3_cash_equivalent"] - inputs["parent_cash_equivalent_before_dividend"]
    debt = sum(facts[name] for name in (
        "q3_st_borrowings", "q3_current_long_liabilities", "q3_lt_borrowings",
        "q3_leases", "q3_lt_payables",
    ))
    assert isclose(mother + subsidiaries + portfolio + paid + inputs["immediately_unavailable"],
                   facts["q3_cash"] + facts["q3_trading_assets"])
    return shares, paid, mother, subsidiaries, portfolio, debt


def new_dock_profit(facts, inputs, index):
    projects = (
        (facts["southeast_terminal_design_m_teu"], inputs["terminal_teu_util"][index],
         inputs["terminal_teu_unit_contribution"], inputs["teu_net_increment_fraction"],
         inputs["terminal_teu_fixed_cash"], facts["h1_project_budgets"][3]),
        (facts["general_terminal_design_m_tons"], inputs["terminal_ton_util"][index],
         inputs["terminal_ton_unit_contribution"], inputs["ton_net_increment_fraction"],
         inputs["terminal_ton_fixed_cash"], facts["h1_project_budgets"][2]),
    )
    pre_tax = sum(
        capacity * utilization * unit_contribution * net_fraction / 100 - fixed_cash - budget / inputs["new_port_asset_life"]
        for capacity, utilization, unit_contribution, net_fraction, fixed_cash, budget in projects if utilization
    )
    # Project asset life proxy: annual replacement reserve equals depreciation through the ramp.
    return pre_tax * (1 - inputs["tax_rate"])


def subsequent_cash(initial_cash, opening_debt, debt_rate, operating, repayment, benefit_cash, cash_yield, available_portfolio):
    interest = opening_debt * debt_rate * 0.75
    deposit_income = (initial_cash + available_portfolio) * cash_yield
    return operating - repayment - benefit_cash - interest + deposit_income, interest, deposit_income


def run_path(facts, inputs):
    shares, paid, mother, subsidiaries, portfolio, total_debt = equity_bridge(facts, inputs)
    parent_portfolio = portfolio * inputs["parent_portfolio_share"]
    subsidiary_portfolio = portfolio - parent_portfolio
    original_parent_debt = inputs["parent_open_debt"]
    original_sub_debt = total_debt - original_parent_debt
    parent_debt, sub_debt = original_parent_debt, original_sub_debt
    parent_benefit = facts["h1_parent_employee_provision"]
    sub_benefit = facts["q3_employee_provision"] - parent_benefit
    project_payable = inputs["opening_project_payable"]
    deferred_rent = facts["q3_deferred_rent_proxy"]
    facility = 0.0
    retained = max(facts["h1_parent_retained_earnings"] - paid, 0)
    nci_book = facts["q3_nci_book"]
    book = facts["q3_common_book"]
    maturity = 1.0
    acquired_share = facts["dongkuang_added_equity_share"] if inputs["include_dongkuang"] else 0.0
    acquired_finance = acquired_share * sum(facts[key] for key in (
        "dongkuang_bank_principal", "dongkuang_sale_leaseback", "dongkuang_lease_liabilities",
    ))
    debt_paydown = acquired_finance * (1 - inputs["dongkuang_debt_refinanced_fraction"])
    assert isclose(sum(inputs["dongkuang_debt_payment_weights"]), 1.0)
    rows = []
    for index, invoices in enumerate([*inputs["group_project_invoices"], 0]):
        opening_cash = mother + subsidiaries + parent_portfolio + subsidiary_portfolio
        maturity *= 1 + inputs["mature_growth"][index]
        mature_profit_multiplier = maturity * inputs["mature_shock"][index]
        mom_profit = inputs["parent_mature_cash_earnings"] * mature_profit_multiplier
        sub_profit = inputs["subsidiary_mature_cash_earnings"] * mature_profit_multiplier
        nci_income = inputs["nci_profit"] * mature_profit_multiplier
        docks = new_dock_profit(facts, inputs, index)
        purchase = facts["minor_associate_subscription"] if index == 0 else 0
        if acquired_share and index == 0:
            purchase += facts["dongkuang_bid"] + acquired_share * facts["dongkuang_legacy_unpaid_dividends"]
        target_principal_paid = debt_paydown * inputs["dongkuang_debt_payment_weights"][index]
        other = inputs["other_project_profit"][index]
        if acquired_share:
            other += inputs["dongkuang_extra_cash_and_profit"][index]
        parent_before_finance = mom_profit + docks + other
        jv_cash = inputs["jv_received"][index]
        jv_accrual = inputs["jv_earnings"][index]
        jv_to_mom = jv_cash * inputs["parent_jv_cash_fraction"]
        next_payable = invoices * inputs["engineering_credit_share"]
        project_paid = invoices + project_payable - next_payable
        assert isclose(project_paid + next_payable, invoices + project_payable)
        project_payable = next_payable
        parent_share = inputs["parent_project_share"]
        recognized_rent = min(deferred_rent, inputs["annual_deferred_rent_recognition"])
        deferred_rent -= recognized_rent
        unlevered_parent_cash = parent_before_finance + maturity * (inputs["parent_mature_da"] - inputs["parent_maint"]) - 0.35 * inputs["sustaining_wc"] + jv_to_mom - recognized_rent
        unlevered_sub_cash = sub_profit + maturity * (inputs["subsidiary_mature_da"] - inputs["subsidiary_maint"]) - 0.65 * inputs["sustaining_wc"] + jv_cash - jv_to_mom
        p_repay = min(parent_debt, original_parent_debt / inputs["old_debt_years"])
        s_repay = min(sub_debt, original_sub_debt / inputs["old_debt_years"])
        p_benefit = min(parent_benefit, facts["h1_parent_employee_provision"] * inputs["legacy_benefit_pay_share"])
        s_benefit = min(sub_benefit, (facts["q3_employee_provision"] - facts["h1_parent_employee_provision"]) * inputs["legacy_benefit_pay_share"])
        p_net, p_interest, p_yield = subsequent_cash(
            mother, parent_debt, inputs["old_debt_cost"], unlevered_parent_cash, p_repay, p_benefit,
            inputs["cash_yield"], parent_portfolio,
        )
        s_net, s_interest, s_yield = subsequent_cash(
            subsidiaries, sub_debt, inputs["old_debt_cost"], unlevered_sub_cash, s_repay, s_benefit,
            inputs["cash_yield"], subsidiary_portfolio,
        )
        parent_debt -= p_repay
        sub_debt -= s_repay
        parent_benefit -= p_benefit
        sub_benefit -= s_benefit
        release = inputs["portfolio_unlock"][index] if index < 8 else 0
        p_release, s_release = parent_portfolio * release, subsidiary_portfolio * release
        parent_portfolio -= p_release
        subsidiary_portfolio -= s_release

        nci_dividend = min(nci_income * inputs["nci_paid_fraction"], max(0, s_net + s_release + subsidiaries - inputs["subsidiary_floor"]))
        nci_book += nci_income - nci_dividend
        sub_available = subsidiaries + s_net + s_release - nci_dividend - project_paid * (1 - parent_share)
        upstream = min(max(sub_available - inputs["subsidiary_floor"], 0),
                       max(s_net - nci_dividend, 0) * inputs["subsidiary_upstream_fraction"])
        subsidiaries = sub_available - upstream

        facility_interest = facility * inputs["facility_rate"] * (1 - inputs["tax_rate"])
        mother += p_net + p_release + upstream - project_paid * parent_share - purchase - target_principal_paid - facility_interest
        floor = inputs["parent_floor"]
        new_debt = min(max(floor - mother, 0), inputs["facility_limit"] - facility)
        # 先给定有成本的融资额度，支付后只用现金盈余归还，再决定普通股分红。
        facility_repayment = min(facility, max(0, mother - floor - inputs["facility_repayment_buffer"]))
        facility += new_debt - facility_repayment
        mother += new_debt - facility_repayment
        common_profit = parent_before_finance + sub_profit - nci_income + jv_accrual - p_interest - s_interest - facility_interest + p_yield + s_yield
        # 以母公司可分配余额作法律上限。上划现金和直接合营收益仅进入母体一次。
        parent_profit_proxy = parent_before_finance - p_interest - facility_interest + p_yield + upstream + jv_accrual * inputs["parent_jv_cash_fraction"]
        retained = max(0, retained + parent_profit_proxy)
        dividend_target = common_profit * inputs["distributions_target"]
        dividend = max(0, min(dividend_target, retained, mother - floor))
        mother -= dividend
        retained -= dividend
        book += common_profit - dividend
        expected_cash = opening_cash + p_net + s_net - nci_dividend - project_paid - purchase - target_principal_paid - facility_interest + new_debt - facility_repayment - dividend
        assert isclose(mother + subsidiaries + parent_portfolio + subsidiary_portfolio,
                       expected_cash, abs_tol=1e-8)
        assert nci_book > 0 and min(parent_portfolio, subsidiary_portfolio, parent_debt, sub_debt) >= -1e-9
        rows.append({
            "year": index + 1, "common_profit": common_profit, "common_book": book,
            "dividend": dividend, "dividend_target": dividend_target, "parent_legal_retained_budget": retained,
            "project_invoices": invoices, "project_paid": project_paid, "project_payable": project_payable,
            "acquired_target_principal_paid": target_principal_paid,
            "parent_cash": mother, "subsidiary_cash": subsidiaries, "parent_portfolio": parent_portfolio,
            "subsidiary_portfolio": subsidiary_portfolio, "old_debt": parent_debt + sub_debt,
            "facility": facility, "facility_interest": facility_interest, "nci_book": nci_book,
            "outstanding_legacy_benefits": parent_benefit + sub_benefit,
            "floor_shortage": max(0, floor - mother) + max(0, inputs["subsidiary_floor"] - subsidiaries),
            "nci_paid": nci_dividend, "jv_received": jv_cash, "upstream": upstream,
            "new_dock_after_tax": docks, "other_project_and_acquisition_profit": other,
            "mature_increment": mom_profit + sub_profit - inputs["parent_mature_cash_earnings"] - inputs["subsidiary_mature_cash_earnings"],
            "normalized_common_cash": unlevered_parent_cash + unlevered_sub_cash - nci_income,
            "normalized_common_profit": parent_before_finance + sub_profit + jv_accrual - nci_income,
        })

    # 第九期仅提供稳态业务流，不纳入第八期后的金融本金释放，也不消费第九期模拟分红。
    end, normalized = rows[7], rows[8]
    rate, growth = inputs["equity_cost"], inputs["terminal_growth"]
    reserve_for_growth = normalized["normalized_common_profit"] * growth / inputs["terminal_growth_roic"]
    common_cash_nine = normalized["normalized_common_cash"] - reserve_for_growth
    excess_from_parent = end["parent_cash"] + end["parent_portfolio"] - inputs["parent_floor"]
    excess_from_sub = max(0, end["subsidiary_cash"] + end["subsidiary_portfolio"] - inputs["subsidiary_floor"])
    distributable_reserve = excess_from_parent + excess_from_sub * inputs["subsidiary_excess_common_share"]
    assert distributable_reserve >= 0, "现金压力路径需单列资金不足"
    principal_release = pv([distributable_reserve / inputs["post_transition_release_years"]] * inputs["post_transition_release_years"], rate)
    # 董矿现金以扣利息后的普通股口径进入；保留的融资按同条件续作。
    # 其净偿本已逐年进入现金，剩余本金的滚动由扣除财务成本的稳态收益定价。
    debt_and_legacy = end["old_debt"] + end["facility"] + end["outstanding_legacy_benefits"] + end["project_payable"]
    y8_continuing = common_cash_nine / (rate - growth)
    y8_terminal = y8_continuing + principal_release - debt_and_legacy
    distributions = [round(row["dividend"] / shares, 8) for row in rows[:5]]
    next_distributions = [row["dividend"] for row in rows[5:8]]
    terminal_y5 = round(owner_value(next_distributions, y8_terminal, rate) / shares, 8)
    present = owner_value(distributions, terminal_y5, rate)

    # 辅法：净资产加上超额盈利现值。稳态以归母利润和净资产增长所需留存约束。
    preceding_book = facts["q3_common_book"]
    excess_earnings = []
    for row in rows[:8]:
        excess_earnings.append(row["common_profit"] - rate * preceding_book)
        preceding_book = row["common_book"]
    residual_steady_profit = normalized["normalized_common_profit"]
    residual_terminal = (residual_steady_profit - rate * preceding_book) / (rate - growth)
    residual_value = (facts["q3_common_book"] + owner_value(excess_earnings, residual_terminal, rate)) / shares
    return {
        "value": present, "rate": rate, "y5_terminal": terminal_y5, "residual_income_value": residual_value,
        "annual_distributions_per_share": distributions, "legacy_and_finance_claims_y8": debt_and_legacy,
        "paid_pre_start": paid, "book_per_share": facts["q3_common_book"] / shares,
        "project_paid_total": sum(row["project_paid"] for row in rows[:8]),
        "dongkuang_incremental_debt_service_through_y8": debt_paydown,
        "terminal_y8_continuing_value_share": y8_continuing / ((1 + rate) ** 8 * present * shares),
        "terminal_y8": y8_terminal / shares, "cash_principal_release_pv_y8": principal_release,
        "steady_common_cash": common_cash_nine, "steady_reinvestment": reserve_for_growth,
        "steady_common_profit": residual_steady_profit, "rows": rows,
    }


def calculate(config):
    # 正式现值函数的手算例为一份立即以 100 买入的 10% 年息单年面值券。
    assert isclose(owner_value([10], 100, 0.1), 100)
    assert isclose(pv([11, 12.1], 0.1), 20)
    facts, base = config["facts"], config["base"]
    paths = {name: run_path(facts, base | changes) for name, changes in config["scenarios"].items()}
    low, high = paths["base_low"], paths["base_high"]
    assert low["annual_distributions_per_share"] == high["annual_distributions_per_share"]
    anchors = {name: round(values["value"], 2) for name, values in paths.items()}
    assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0
    assert all(row["floor_shortage"] < 1e-8 for path in paths.values() for row in path["rows"][:8])
    for endpoint in (low, high):
        assert isclose(owner_value(endpoint["annual_distributions_per_share"], endpoint["y5_terminal"], endpoint["rate"]), endpoint["value"])
    neutral = run_path(facts, base | {"equity_cost": 0.0935})
    structural_without_credit = run_path(facts, base | config["scenarios"]["structural_bear"] | {"facility_limit": 0})
    sensitivity = {
        "base_mid": neutral["value"],
        "no_dongkuang": run_path(facts, base | {"equity_cost": 0.0935, "include_dongkuang": False})["value"],
        "shorter_vendor_credit": run_path(facts, base | {"equity_cost": 0.0935, "engineering_credit_share": 0.08})["value"],
        "weaker_upstream": run_path(facts, base | {"equity_cost": 0.0935, "subsidiary_upstream_fraction": 0.55, "facility_limit": 42})["value"],
    }
    path_summary = {}
    for name, path in paths.items():
        rows = path["rows"][:8]
        path_summary[name] = {key: value for key, value in path.items() if key != "rows"}
        path_summary[name].update({
            "parent_cash_min": min(row["parent_cash"] for row in rows),
            "facility_peak": max(row["facility"] for row in rows),
            "project_payable_peak": max(row["project_payable"] for row in rows),
            "year_5_new_dock_profit": rows[4]["new_dock_after_tax"],
        })
    assert facts["q3_deferred_rent_proxy"] <= 8 * base["annual_deferred_rent_recognition"]
    return {
        "symbol": config["symbol"], "report_period": config["report_period"],
        "value_range": {"currency": "CNY", "low": anchors["base_low"], "high": anchors["base_high"]},
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": config["model_as_of"], "base_case_distributions_per_share": low["annual_distributions_per_share"],
            "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": low["y5_terminal"], "high": high["y5_terminal"]}},
        },
        "scenarios": {
            "currency": "CNY", **anchors,
            "horizon_note": "四档均为折至资料截止日的人民币普通股价值。结构性不利同时反映持久分流、低单位贡献及融资上行，周期性弱至第五期恢复；基准两端共用一套普通股现金预算和工程路径，仅改变权益成本；较乐观要求货源、项目净新增贡献及上划均改善。",
        },
        "return_model_note": "未来五个完整十二个月现金年度自2026年12月7日起，使用64.911亿股A/H普通股及同一套税前实发分配预算。2026年中期每股0.1399元在起点现金中扣一次，期末归母权益已反映宣派。基准两端使用9.80%及8.90%权益成本，分别以同折现率将第五年末权益价值及五笔分配折至资料日。第五年末价值覆盖其后3年现金、稳态经营、配套投入、融资和旧福利索偿以及分期释放的普通股金融本金。普通股未纳入未实施回购，也不将子公司少数权益、权益法利润或拟议授信上限当作可分现金。",
        "diagnostics": {
            "financial_bridge": dict(zip(("shares", "paid_before_opening", "parent_open_cash", "subsidiary_open_cash",
                                            "admitted_portfolio", "old_borrowings_leases_and_payables"), equity_bridge(facts, base))),
            "h1_gross_budget_remaining_reference": sum(b * (1 - used) for b, used in zip(facts["h1_project_budgets"], facts["h1_project_spent_share"])),
            "base_middle_auxiliary_residual_income": neutral["residual_income_value"],
            "sensitivity_per_share": sensitivity,
            "structural_parent_floor_shortage_without_new_facility": max(row["floor_shortage"] for row in structural_without_credit["rows"][:8]),
            "paths": path_summary,
            "base_cash_years": [{key: row[key] for key in (
                "year", "common_profit", "dividend", "project_paid", "project_payable", "parent_cash", "subsidiary_cash",
                "old_debt", "facility", "nci_paid", "jv_received", "upstream", "new_dock_after_tax", "acquired_target_principal_paid",
            )} for row in neutral["rows"][:8]],
        },
    }


def main():
    path = Path(__file__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=path.with_name(path.stem + "-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text(encoding="utf-8")))
    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")


if __name__ == "__main__":
    main()
