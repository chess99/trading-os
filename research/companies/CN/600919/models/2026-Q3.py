"""江苏银行普通股估值。通过同目录 2026-Q3-input.json 生成简明结果。"""

import argparse
from math import isclose
import json
from pathlib import Path


EXPLICIT_YEARS = 26
NAMES = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
VALUATION_NOTE = (
    "主法为资本约束普通股现金分配折现。基准两端使用同一经营和分配路径，"
    "权益成本10.75%与9.75%，第6至26年继续收敛，长期名义增长2.75%。"
    "辅助采用独立的零增长正常化普通股盈利能力，母行现金兑现和资本约束折让后资本化，"
    "不与主法平均。估值使用人民币及18,351,324,463股普通股。"
)
RETURN_NOTE = (
    "五项现金分配对应自2026年12月6日起的五个持有年度，均为税前现金预算，"
    "2026年已支付的2025年度普通股股利、优先股赎回本息均不计入。未取得已宣派的2026年普通股中期股利，"
    "第一窗按合计额度预测。年末折现近似期中支付。第五年末终值由同一基准第6至26年分配及其后"
    "成熟态现金计算，含付息、监管资本和母行法定分配门槛。高于历史中枢的成熟支付依赖扩表降速及资本工具续作。"
)
HORIZON_NOTE = (
    "各情景从同一截止权益、股数与已完成资本工具置换起步。结构弱持续较高负债和信用成本，"
    "提高资本目标并收缩风险资产。周期弱前三年受损后逐步修复。上行需要存款重定价与信用回收共同改善。"
)


def shift(value, i):
    """标量持续影响全期，列表逐年衰减。"""
    return value[i] if isinstance(value, list) and i < len(value) else (
        0 if isinstance(value, list) else value
    )


def pv(flows, rate):
    return sum(flow / (1 + rate) ** year for year, flow in enumerate(flows, 1))


def dividend_value(flows, next_dividend, ke, growth):
    assert ke > growth
    terminal = next_dividend / (ke - growth)
    return pv(flows, ke) + terminal / (1 + ke) ** len(flows), terminal


def opening(data):
    f = data["facts"]
    s = data["opening_estimates"]
    q3_common = (
        f["q3_shareholders_equity"] - f["q3_minority_equity"]
        - f["q3_preference_book"] - f["q3_perpetual_book"]
    )
    net_event_cash = f["new_perpetual"] - f["preference_redemption"] - f["preference_final_coupon"]
    event_common = f["q3_preference_book"] - f["preference_redemption"] - f["preference_final_coupon"]
    event_at1 = f["new_perpetual"] - f["q3_preference_book"]
    assert isclose(event_common + event_at1, net_event_cash, abs_tol=1e-9)
    stub_profit = s["q4_parent_profit"] * s["elapsed_days"] / s["q4_days"]
    scale = (1 + s["stub_annual_growth"]) ** (s["elapsed_days"] / 365)
    unappropriated_gap = f["h1_group_unappropriated"] - f["h1_mother_unappropriated"]
    mother_common_gap = f["h1_group_common_equity"] - f["h1_mother_common_equity"]
    mother_rwa_proxy_share = f["h1_mother_assets"] / f["h1_group_assets"]
    return {
        "q3_common_equity": q3_common,
        "q3_bv_per_share": q3_common / f["shares"],
        "at1_transaction_net_cash": net_event_cash,
        "at1_transaction_common_equity_effect": event_common,
        "at1_transaction_regulatory_at1_effect": event_at1,
        "stub_parent_profit_budget": stub_profit,
        "opening_common": q3_common + event_common + stub_profit,
        "opening_cet1": f["q3_cet1"] + event_common + stub_profit,
        "opening_at1": f["q3_at1"] + event_at1,
        "opening_tier2": f["q3_tier2"],
        "opening_rwa": f["q3_rwa"] * scale,
        "opening_loans": f["q3_loans"] * scale,
        "opening_ea": s["q3_earning_assets_proxy"] * scale,
        "opening_mother_unappropriated": (
            f["q3_unappropriated"] - unappropriated_gap + 0.94 * stub_profit + event_common
        ),
        "opening_mother_rwa_proxy": f["q3_rwa"] * scale * mother_rwa_proxy_share,
        "opening_mother_cet1_proxy": (
            q3_common - mother_common_gap - f["h1_mother_long_equity_investments"]
            - 0.11 + stub_profit * 0.94 + event_common
        ),
        "mother_rwa_proxy_share": mother_rwa_proxy_share,
        "opening_reg_cet1_over_common": (
            (f["q3_cet1"] - q3_common) / (f["q3_rwa"] * scale)
        ),
    }


def forecast(data, o, case):
    f = data["facts"]
    c = data["common"]
    b = data["base"]
    change = data["scenario_changes"][case]
    growth_path = change.get("rwa_growth", b["rwa_growth"])
    growth_terminal = change.get("end_growth", c["end_growth"])
    refinance = change.get("base_refinance_coupon", c["base_refinance_coupon"])
    shares = f["shares"]
    tranches = f["legacy_perpetual_tranches"] + [[f["new_perpetual"], f["new_perpetual_coupon"], 5]]
    known_at1 = sum(t[0] for t in tranches)
    minority_at1 = o["opening_at1"] - known_at1
    rwa, ea, loans = o["opening_rwa"], o["opening_ea"], o["opening_loans"]
    balance = o["opening_common"]
    statutory = o["opening_mother_unappropriated"]
    at1_book = known_at1
    allowance = f["q3_allowance"] * o["opening_rwa"] / f["q3_rwa"]
    portfolio_rwa_anchor = None
    rows = []
    for idx, growth in enumerate(growth_path + [growth_terminal] * (EXPLICIT_YEARS - len(growth_path) + 2)):
        year = idx + 1
        params = {
            k: b[k][min(idx, len(growth_path) - 1)] + shift(change.get(k + "_change", 0), idx)
            for k in ("loan_yield", "other_asset_yield", "deposit_cost", "wholesale_cost", "loan_credit_cost")
        }
        prev_rwa, prev_ea, prev_loans = rwa, ea, loans
        rwa, ea, loans = prev_rwa * (1 + growth), prev_ea * (1 + growth), prev_loans * (1 + growth)
        avg_rwa, avg_ea, avg_loans = (prev_rwa + rwa) / 2, (prev_ea + ea) / 2, (prev_loans + loans) / 2
        loan_weight = c["effective_loan_share_of_ea"]
        spread = (
            loan_weight * params["loan_yield"] + (1 - loan_weight) * params["other_asset_yield"]
            - c["deposit_share_of_ea"] * params["deposit_cost"]
            - c["nondeposit_interest_funding_share_of_ea"] * params["wholesale_cost"]
        )
        nii = avg_ea * spread
        loan_ecl = avg_loans * params["loan_credit_cost"]
        next_allowance = loans * c["loan_allowance_target"]
        net_chargeoffs = loan_ecl - (next_allowance - allowance)
        assert net_chargeoffs >= 0
        allowance = next_allowance
        other_ecl = avg_ea * (c["nonloan_ecl_over_ea"] + shift(change.get("other_credit_change", 0), idx))
        fees = avg_ea * (c["fee_over_ea"] + shift(change.get("fee_income_change", 0), idx))
        other_income = avg_ea * c["investment_and_other_income_over_ea"]
        expenses = avg_ea * (c["opex_over_ea"] + shift(change.get("operating_cost_change", 0), idx))
        pretax = nii + fees + other_income - expenses - loan_ecl - other_ecl
        parent_profit = pretax * (1 - c["income_tax"]) - avg_ea * c["minority_profit_over_ea"]
        core_at1_coupon = sum(principal * (coupon if year <= reset else refinance) for principal, coupon, reset in tranches)
        if year == 9:
            portfolio_rwa_anchor = prev_rwa
        asset_scale = change.get("at1_scale", c["at1_scale"])
        rolled_scale = known_at1 / portfolio_rwa_anchor if portfolio_rwa_anchor else 0
        extra_at1 = max(known_at1, rwa * max(asset_scale, rolled_scale))
        avg_at1 = max(known_at1, avg_rwa * max(asset_scale, rolled_scale))
        at1_coupon = core_at1_coupon + (avg_at1 - known_at1) * refinance
        own_profit = parent_profit - at1_coupon
        offset = rwa * o["opening_reg_cet1_over_common"]
        at1 = extra_at1 + minority_at1 * rwa / o["opening_rwa"]
        tier2 = (c["tier2_scale"] - shift(change.get("t2_ratio_haircut", 0), idx)) * rwa
        target_add = shift(change.get("group_capital_targets_addon", 0), idx)
        group_cet1, group_t1, group_total = [target + target_add for target in c["group_capital_targets"]]

        # 母行资本的预测来自半年报范围代理。采用一项额外扣减解决尚未披露的法人资本缺口，
        # 母行三道目标使用同一组管理缓冲和同一 AT1/T2 续作预算。
        mother_rwa = rwa * o["mother_rwa_proxy_share"]
        mother_cet1_deduction = (o["opening_common"] - o["opening_mother_cet1_proxy"]) * rwa / o["opening_rwa"]
        mother_cet1_target = c["mother_cet1_targets"][min(idx, len(c["mother_cet1_targets"]) - 1)]
        mother_t1_target = c["mother_tier1_target"]
        mother_total_target = c["mother_total_target"]
        mother_at1 = extra_at1
        mother_tier2 = tier2 * o["mother_rwa_proxy_share"] * 0.95
        group_requirements = [group_cet1 * rwa - offset, group_t1 * rwa - offset - at1,
                              group_total * rwa - offset - at1 - tier2]
        mother_requirements = [
            (mother_cet1_target + target_add) * mother_rwa + mother_cet1_deduction,
            (mother_t1_target + target_add) * mother_rwa + mother_cet1_deduction - mother_at1,
            (mother_total_target + target_add) * mother_rwa + mother_cet1_deduction - mother_at1 - mother_tier2,
        ]
        requirement = max(group_requirements + mother_requirements)
        regulatory = c["group_regulatory_floor"]
        minimum = max(regulatory[0] * rwa - offset, regulatory[1] * rwa - offset - at1,
                      regulatory[2] * rwa - offset - at1 - tier2,
                      regulatory[0] * mother_rwa + mother_cet1_deduction,
                      regulatory[1] * mother_rwa + mother_cet1_deduction - mother_at1,
                      regulatory[2] * mother_rwa + mother_cet1_deduction - mother_at1 - mother_tier2)
        opening_book = balance
        pre_dividend_equity = opening_book + own_profit
        assert pre_dividend_equity >= minimum, (case, year, pre_dividend_equity, minimum)
        parent_legal_profit = c["mother_profit_share_before_at1"] * parent_profit - at1_coupon
        appropriation = max(0, parent_legal_profit) * (
            c["fiscal_and_statutory_reserve_share"]
            + (c["discretionary_reserve_share_early"] if year <= 2 else 0)
        ) + max(0, rwa - prev_rwa) * c["risk_reserve_per_added_rwa"]
        statutory += parent_legal_profit - appropriation
        capital_room = max(0, pre_dividend_equity - requirement)
        discretionary = max(0, own_profit * c["payout_policy"][min(idx, len(growth_path) - 1)])
        # 对母行存款支付义务先保留窗口内可取得的资金。备用融资只用于弥补流动性缺口。
        scale = rwa / f["q3_rwa"]
        deposits = f["q3_deposits"] * scale
        unrestricted_basket = (
            f["q3_liquid_basket"] * f["h1_mother_liquid_basket"] / f["h1_group_liquid_basket"] * scale
            - f["h1_mother_restricted_liquidity"] * deposits / f["h1_group_deposits"]
            + o["at1_transaction_net_cash"] * scale
        )
        immediate = min(unrestricted_basket, f["h1_mother_immediately_available"] * scale)
        liquidity_window = c["liquid_payment_window_fraction"] - shift(change.get("liquid_window_haircut", 0), idx)
        available_liquidity = immediate + (unrestricted_basket - immediate) * liquidity_window
        deposit_runoff = deposits * shift(change.get("deposit_runoff", 0), idx)
        required_liquidity = c["liquidity_buffer_of_deposits"] * deposits + at1_coupon + deposit_runoff
        standby_financing = max(0, required_liquidity - available_liquidity)
        assert standby_financing <= c["contingent_funding_capacity_of_deposits"] * deposits
        cash_room = max(0, available_liquidity - required_liquidity)
        payment = min(capital_room, discretionary, cash_room, max(0, statutory),
                      max(0, parent_legal_profit - appropriation))
        balance = pre_dividend_equity - payment
        statutory -= payment
        assert isclose(balance, opening_book + own_profit - payment, abs_tol=1e-9)
        assert balance >= minimum and statutory >= 0 and payment >= 0
        rows.append({
            "year": year, "rwa": rwa, "ea": ea, "loans": loans,
            "accounting_nim": spread, "loan_credit_cost": params["loan_credit_cost"],
            "deposit_cost": params["deposit_cost"], "nii": nii, "fees": fees,
            "other_income": other_income, "expense": expenses, "loan_ecl": loan_ecl, "other_ecl": other_ecl,
            "net_chargeoffs": net_chargeoffs, "loan_allowance": allowance,
            "parent_profit_before_at1": parent_profit, "at1_coupon": at1_coupon, "common_profit": own_profit,
            "mother_legal_profit_after_reserves": parent_legal_profit - appropriation,
            "mother_unappropriated": statutory, "mother_cet1_ratio_proxy": (balance - mother_cet1_deduction) / mother_rwa,
            "rwa_growth": growth, "opening_common": opening_book, "closing_common": balance,
            "common_roe_on_open": own_profit / opening_book, "group_cet1_ratio": (balance + offset) / rwa,
            "group_tier1_ratio": (balance + offset + at1) / rwa,
            "group_total_capital_ratio": (balance + offset + at1 + tier2) / rwa, "at1": at1, "tier2": tier2,
            "new_at1_funding": extra_at1 - at1_book, "model_required_common": requirement,
            "capital_room": capital_room, "cash_room": cash_room, "standby_financing": standby_financing,
            "distribution": payment, "distribution_per_share": payment / shares,
        })
        at1_book = extra_at1

    end_idx = EXPLICIT_YEARS
    visible = rows[:end_idx]
    end_book = visible[-1]["closing_common"]
    mature, second_mature = rows[end_idx:]
    # 终态在资本约束达到比例稳定后使用 Gordon。未来资本工具均按
    # 同一规模增长；未到续作比例的存量面值保留其现金成本。
    assert mature["distribution"] > 0 and second_mature["distribution"] > 0
    mature_end_book = mature["closing_common"]
    assert isclose(mature_end_book / end_book - 1, growth_terminal, abs_tol=1e-9), (
        case, end_book, mature_end_book, mature["model_required_common"], mature["distribution"]
    )
    assert isclose(
        mature["distribution"] / mature["common_profit"],
        1 - growth_terminal / mature["common_roe_on_open"], abs_tol=1e-9
    )
    assert isclose(second_mature["distribution"] / mature["distribution"] - 1, growth_terminal, abs_tol=1e-9), (case, mature["distribution"], second_mature["distribution"])
    ke = change["ke"]
    distributions = [row["distribution_per_share"] for row in visible]
    next_cash = mature["distribution_per_share"]
    value, terminal = dividend_value(distributions, next_cash, ke, growth_terminal)
    terminal_y5, _ = dividend_value(distributions[5:], next_cash, ke, growth_terminal)
    residual = [(row["common_profit"] - ke * row["opening_common"]) / shares for row in visible]
    ri_terminal = (mature["common_profit"] - ke * end_book) / shares / (ke - growth_terminal)
    residual_value = o["opening_common"] / shares + pv(residual, ke) + ri_terminal / (1 + ke) ** end_idx
    assert isclose(value, residual_value, abs_tol=1e-9)
    assert isclose(value, pv(distributions[:5], ke) + terminal_y5 / (1 + ke) ** 5, abs_tol=1e-12)
    return {
        "ke": ke, "growth_terminal": growth_terminal, "value": value,
        "terminal_y5": terminal_y5, "terminal_y26": terminal, "mature": mature, "rows": visible,
        "terminal_y26_pv_share": terminal / (1 + ke) ** end_idx / value,
        "terminal_y5_pv_share": terminal_y5 / (1 + ke) ** 5 / value,
        "residual_income_cross_check": residual_value,
    }


def build(data):
    o = opening(data)
    results = {name: forecast(data, o, name) for name in NAMES}
    a, b = results["base_low"], results["base_high"]
    amounts = [round(results[name]["value"], 2) for name in NAMES]
    assert 0 <= amounts[0] and amounts == sorted(amounts)
    distributions = [row["distribution_per_share"] for row in a["rows"][:5]]
    assert distributions == [row["distribution_per_share"] for row in b["rows"][:5]]
    f = data["facts"]
    c = data["common"]
    # 基准首窗贷款收益银行层级不因敏感性发生变化。用独立、稳态零增长的
    # 全周期归母收益先付工具成本并扣母行现金兑现折让，再按使用的 Ke 资本化。
    coupon = sum(principal * rate for principal, rate, _ in f["legacy_perpetual_tranches"])
    coupon += f["new_perpetual"] * f["new_perpetual_coupon"]
    segment_pretax = sum(assets * roa for assets, roa in c["segment_normalized_pre_tax_roa"])
    zero_growth_parent_profit = (
        segment_pretax * (1 - c["income_tax"]) - o["opening_ea"] * c["minority_profit_over_ea"]
    )
    zero_growth_cash = (
        zero_growth_parent_profit * c["mother_profit_share_before_at1"] - coupon
    ) * (1 - c["fiscal_and_statutory_reserve_share"])
    result = {
        "symbol": data["symbol"],
        "report_period": data["report_period"],
        "value_range": {"low": amounts[2], "high": amounts[3], "currency": "CNY"},
        "scenarios": dict(zip(NAMES, amounts)) | {"currency": "CNY", "horizon_note": HORIZON_NOTE},
        "valuation_note": VALUATION_NOTE,
        "return_model_note": RETURN_NOTE,
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": data["cutoff"], "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": a["terminal_y5"], "high": b["terminal_y5"]}
            },
        },
        "opening_bridge": o,
        "base_five_year_rows": a["rows"][:5],
        "base_y6_to_y26_distributions": [row["distribution_per_share"] for row in a["rows"][5:]],
        "paths": {
            name: {k: value for k, value in outcome.items() if k not in {"rows", "mature"}} | {
                "y1_cash": outcome["rows"][0]["distribution_per_share"],
                "y5_cash": outcome["rows"][4]["distribution_per_share"],
                "y5_common": outcome["rows"][4]["closing_common"],
                "mature_cash": outcome["mature"]["distribution_per_share"],
                "mature_roe": outcome["mature"]["common_roe_on_open"],
                "mature_payout": outcome["mature"]["distribution"] / outcome["mature"]["common_profit"],
            }
            for name, outcome in results.items()
        },
        "secondary_zero_growth": {
            "profit_before_at1": zero_growth_parent_profit,
            "captured_cash": zero_growth_cash,
            "range": [zero_growth_cash / f["shares"] / rate for rate in (a["ke"], b["ke"])],
        },
    }
    return result


def check_special_case():
    # 100期初普通权益，分配后每年保留2%，Y1利润10，分配8。
    # Y2分配8.16，8.16/(10%-2%)=102，折现得到(8+102)/1.10=100。
    value, terminal = dividend_value([8.0], 8.16, 0.10, 0.02)
    assert isclose(terminal, 102.0, abs_tol=1e-12)
    assert isclose(value, 100.0, abs_tol=1e-12)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("2026-Q3-output.json"))
    args = parser.parse_args()
    check_special_case()
    data = json.loads(args.input.read_text())
    results = build(data)
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
