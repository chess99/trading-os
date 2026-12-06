"""南京银行普通股估值，人民币十亿元与十亿股。标准库即可复算。"""
import argparse
import json
import math
from pathlib import Path


def opening_state(facts, bridge):
    paid = facts["paid_2026_interim_per_share"] * facts["shares"]
    coupon = facts["group_q3_at1_face"] * facts["at1_existing_coupon_rate_until_2027"]
    q4_profit = bridge["estimated_2026_group_profit"] - facts["group_q3_ytd_profit"]
    parent_q3_q4_profit = bridge["parent_profit_share_h2"] * (facts["group_q3_profit"] + q4_profit)
    parent_preference = facts["preferred_2026_coupon_paid_in_september"]
    group_common_q3 = facts["group_q3_equity_attributable"] - facts["group_q3_at1_face"]
    group_rwa = facts["group_q3_rwa"] * (1 + bridge["estimated_group_rwa_growth_q4"])
    parent_rwa = group_rwa * facts["parent_h1_rwa"] / facts["group_h1_rwa"]
    parent_assets = (facts["group_q3_asset"] * (1 + bridge["estimated_group_assets_growth_q4"])
                     * facts["parent_h1_asset"] / facts["group_h1_asset"])
    ordinary_shift_parent = parent_q3_q4_profit - parent_preference - coupon - paid
    parent_book = facts["parent_h1_equity"] - facts["parent_h1_preferred_plus_at1_face"] + ordinary_shift_parent
    reserve = bridge["risk_reserve_fraction_of_incremental_parent_rwa"] * (parent_rwa - facts["parent_h1_rwa"])
    fy_ordinary_profit = bridge["estimated_2026_group_profit"] - parent_preference - coupon
    state = {
        "book": group_common_q3 + q4_profit - coupon - paid,
        "group_cet1": facts["group_q3_cet1"] + q4_profit - coupon - paid,
        "group_rwa": group_rwa,
        "parent_cet1": facts["parent_h1_cet1"] + ordinary_shift_parent,
        "parent_rwa": parent_rwa,
        "parent_book": parent_book,
        "parent_assets": parent_assets,
        "parent_liabilities": parent_assets - parent_book - facts["group_q3_at1_face"],
        "parent_legal": facts["parent_h1_legal_unappropriated"] + ordinary_shift_parent - reserve,
        "parent_at1": facts["group_q3_at1_face"],
        "group_at1": facts["group_q3_at1_regulatory"],
        "group_t2": facts["group_q3_t2_regulatory"],
        "parent_t2": facts["group_q3_t2_regulatory"] + facts["parent_h1_t2_regulatory"] - facts["group_h1_t2_regulatory"],
        "pending_final": max(0, fy_ordinary_profit * bridge["estimated_fy_2026_common_payout"] - paid),
        "parent_cash_buffer": parent_assets * facts["parent_h1_cash_equivalent"] / facts["parent_h1_asset"],
    }
    audit = {
        "q3_group_common_book": group_common_q3,
        "fy2026_model_common_profit": fy_ordinary_profit,
        "q4_estimated_group_profit": q4_profit,
        "paid_interim": paid,
        "2026_at1_coupon_estimate": coupon,
        "opening_group_cet1_ratio": state["group_cet1"] / state["group_rwa"],
        "opening_parent_cet1_ratio_estimate": state["parent_cet1"] / state["parent_rwa"],
    }
    return state, audit


def limits(group_cet1, group_rwa, group_at1, group_t2, parent_cet1,
           parent_rwa, parent_at1, parent_t2, config):
    group = [group_cet1, group_cet1 + group_at1, group_cet1 + group_at1 + group_t2]
    parent = [parent_cet1, parent_cet1 + parent_at1, parent_cet1 + parent_at1 + parent_t2]
    keys = ["cet1", "tier1", "total"]
    return {
        **{f"group_{key}": amount - group_rwa * ratio
           for key, amount, ratio in zip(keys, group, config["group_targets"])},
        **{f"parent_{key}": amount - parent_rwa * ratio
           for key, amount, ratio in zip(keys, parent, config["parent_targets"])},
    }


def forecast_year(old, opening, config, risk_reserve, existing_at1_rate, year_index):
    planned_rwa = old["group_rwa"] * (1 + config["planned_rwa_growth"][year_index])
    surveyed = config["group_reported_profit_first_two_years"]
    gross_budget = (surveyed[year_index] if year_index < len(surveyed)
                    else old["book"] * config["subsequent_group_profit_before_at1_on_opening_book"][year_index - len(surveyed)])
    oci_hit = config["one_off_oci_hit"] if year_index == 0 else 0.0
    parent_share = config["parent_income_share_before_at1"]

    def before_distribution(rwa):
        scaling = rwa / old["group_rwa"]
        parent_rwa = old["parent_rwa"] * scaling
        group_at1 = max(old["group_at1"], rwa * config["target_at1_to_group_rwa"])
        parent_at1 = old["parent_at1"] + group_at1 - old["group_at1"]
        group_t2 = max(old["group_t2"], rwa * config["target_t2_to_group_rwa"])
        parent_t2 = old["parent_t2"] + group_t2 - old["group_t2"]
        coupon = (old["parent_at1"] + parent_at1) / 2 * config["at1_cost"]
        if year_index == 0:
            coupon += opening["parent_at1"] * (existing_at1_rate - config["at1_cost"])
        incremental_t2_cost = ((old["group_t2"] + group_t2) / 2 - opening["group_t2"]
                               ) * config["incremental_t2_after_tax_cost"]
        gross = gross_budget * (old["group_rwa"] + rwa) / (old["group_rwa"] + planned_rwa) - incremental_t2_cost
        ordinary = gross - coupon
        parent_earnings = gross * parent_share - coupon
        group_capital = old["group_cet1"] + ordinary - oci_hit
        parent_capital = old["parent_cet1"] + parent_earnings - oci_hit
        parent_equity = old["parent_book"] + parent_earnings - oci_hit
        capital_rooms = limits(group_capital, rwa, group_at1, group_t2, parent_capital,
                               parent_rwa, parent_at1, parent_t2, config)
        parent_cash = opening["parent_cash_buffer"] * scaling * (old["group_rwa"] / opening["group_rwa"])
        parent_assets = (opening["parent_assets"] - opening["parent_cash_buffer"]
                         ) * (rwa / opening["group_rwa"]) + parent_cash * config["parent_liquidity_buffer_multiplier"]
        funding = (old["parent_liabilities"] * (1 + config["parent_liability_growth_cap"])
                   + parent_equity + parent_at1 - parent_assets)
        reserve = risk_reserve * max(0, parent_rwa - old["parent_rwa"])
        legal = old["parent_legal"] + parent_earnings - reserve
        rooms = {**capital_rooms, "parent_legal": legal, "parent_funding": funding}
        return {
            "book": old["book"] + ordinary - oci_hit,
            "group_cet1": group_capital, "group_rwa": rwa, "group_at1": group_at1, "group_t2": group_t2,
            "parent_cet1": parent_capital, "parent_rwa": parent_rwa, "parent_book": parent_equity,
            "parent_assets": parent_assets, "parent_at1": parent_at1, "parent_t2": parent_t2,
            "parent_legal": legal, "parent_cash_buffer": parent_cash * config["parent_liquidity_buffer_multiplier"],
            "ordinary_earnings": ordinary, "group_reported_profit_model": gross, "parent_earnings": parent_earnings,
            "oci_hit": oci_hit, "at1_coupon": coupon, "incremental_t2_after_tax_cost": incremental_t2_cost,
            "parent_risk_reserve": reserve, "rooms": rooms,
        }

    projected = before_distribution(planned_rwa)
    if min(projected["rooms"].values()) < 0:
        # Constrain growth before paying any distribution. A severe shock may require a smaller book.
        feasible, infeasible = min(planned_rwa, old["group_rwa"] * 0.75), planned_rwa
        assert min(before_distribution(feasible)["rooms"].values()) >= 0
        for _ in range(60):
            middle = (feasible + infeasible) / 2
            if min(before_distribution(middle)["rooms"].values()) >= 0:
                feasible = middle
            else:
                infeasible = middle
        projected = before_distribution(feasible)

    policy = config["financial_year_payment_policy"][year_index] * max(0, projected["ordinary_earnings"])
    interim_budget = policy * config["interim_fraction_of_policy"]
    paid_total = min(old["pending_final"] + interim_budget, min(projected["rooms"].values()))
    paid_final = min(old["pending_final"], paid_total)
    paid_interim = paid_total - paid_final
    # Discretionary amounts restricted in-year do not survive as arrears on the prior-year final.
    projected["pending_final"] = max(0, policy - interim_budget)
    for key in ("book", "group_cet1", "parent_book", "parent_cet1", "parent_legal"):
        projected[key] -= paid_total
    liabilities = projected["parent_assets"] - projected["parent_book"] - projected["parent_at1"]
    projected.update({
        "year": 2027 + year_index, "distribution": paid_total,
        "paid_prior_final": paid_final, "paid_current_interim": paid_interim,
        "parent_liabilities": liabilities, "parent_funding_growth": liabilities / old["parent_liabilities"] - 1,
        "group_cet1_ratio": projected["group_cet1"] / projected["group_rwa"],
        "parent_cet1_ratio": projected["parent_cet1"] / projected["parent_rwa"],
    })
    assert paid_total >= -1e-9
    assert projected["parent_funding_growth"] <= config["parent_liability_growth_cap"] + 1e-10
    assert math.isclose(projected["book"] - old["book"], projected["ordinary_earnings"] - oci_hit - paid_total)
    assert math.isclose(projected["parent_cet1"] - old["parent_cet1"], projected["parent_earnings"] - oci_hit - paid_total)
    assert math.isclose(projected["parent_legal"] - old["parent_legal"], projected["parent_earnings"] - projected["parent_risk_reserve"] - paid_total)
    return projected


def stable_distribution(last, config, assumptions, risk_reserve):
    """从2036运营资本与母行资金产生2037年股息，之后基础业务同速增长。"""
    g = assumptions["terminal_growth"]
    group_earnings = last["book"] * assumptions["terminal_common_roe"]
    at1_coupon = last["parent_at1"] * (1 + g / 2) * config["at1_cost"]
    parent_earnings = (group_earnings + at1_coupon) * config["parent_income_share_before_at1"] - at1_coupon
    capital_levels = limits(last["group_cet1"], last["group_rwa"], last["group_at1"], last["group_t2"],
                            last["parent_cet1"], last["parent_rwa"], last["parent_at1"], last["parent_t2"], config)
    assert min(capital_levels.values()) >= -1e-8

    # Preserve each existing capital buffer, the operating cash share and legal reserves per unit of RWA.
    # Any surplus retained in the group under a tighter parent cap gets no additional distribution value.
    parent_reserve = risk_reserve * g * last["parent_rwa"]
    cap = {
        "group_ordinary_book": group_earnings - g * max(last["book"], last["group_cet1"]),
        "mature_payout_policy": group_earnings * config["terminal_payment_policy_cap"],
        "parent_core_capital": parent_earnings - g * last["parent_cet1"],
        "parent_legal_reserve": parent_earnings - parent_reserve,
        "parent_funding": parent_earnings - g * last["parent_book"],
    }
    if config["parent_liability_growth_cap"] < g:
        cap["parent_funding"] -= (g - config["parent_liability_growth_cap"]) * last["parent_liabilities"]
    assert min(cap.values()) > 0
    dividend = min(cap.values())

    next_group = last["group_cet1"] + group_earnings - dividend
    next_parent = last["parent_cet1"] + parent_earnings - dividend
    assert next_group >= last["group_cet1"] * (1 + g) - 1e-8
    assert next_parent >= last["parent_cet1"] * (1 + g) - 1e-8
    assert last["parent_legal"] + parent_earnings - parent_reserve - dividend >= last["parent_legal"] - 1e-8
    assert math.isclose((group_earnings - dividend) / last["book"], (1 - dividend / group_earnings) * assumptions["terminal_common_roe"])
    # RWA, assets, baseline AT1 and T2 all grow at g. Surplus equity
    # over the required retained amount improves the buffers and earns no added distribution.
    group_cet1, parent_cet1 = last["group_cet1"], last["parent_cet1"]
    parent_book, legal, liabilities = last["parent_book"], last["parent_legal"], last["parent_liabilities"]
    for year_index in range(30):
        scale = (1 + g) ** year_index
        group_cet1 += (group_earnings - dividend) * scale
        parent_cet1 += (parent_earnings - dividend) * scale
        parent_book += (parent_earnings - dividend) * scale
        legal += (parent_earnings - parent_reserve - dividend) * scale
        end_scale = scale * (1 + g)
        liabilities_end = (last["parent_assets"] - last["parent_at1"]) * end_scale - parent_book
        assert 0 < liabilities_end <= liabilities * (1 + config["parent_liability_growth_cap"]) + 1e-8
        liabilities = liabilities_end
        steady_rooms = limits(group_cet1, last["group_rwa"] * end_scale, last["group_at1"] * end_scale,
                             last["group_t2"] * end_scale, parent_cet1, last["parent_rwa"] * end_scale,
                             last["parent_at1"] * end_scale, last["parent_t2"] * end_scale, config)
        assert min(legal, *steady_rooms.values()) >= -1e-8
    return {
        "first_dividend": dividend, "ordinary_earnings": group_earnings, "parent_earnings": parent_earnings,
        "first_payout": dividend / group_earnings, "binding_room": min(cap, key=cap.get),
        "rooms": cap,
    }


def present_value(distributions, cost, tail_dividend, growth):
    """同一现金列上折现十年、并单独求第五年末以后持有权益。"""
    assert len(distributions) == 10 and cost > growth
    terminal_10 = tail_dividend / (cost - growth)
    terminal_5 = (sum(cash / (1 + cost) ** t for t, cash in enumerate(distributions[5:], 1))
                  + terminal_10 / (1 + cost) ** 5)
    explicit_pv = sum(cash / (1 + cost) ** t for t, cash in enumerate(distributions, 1))
    value = explicit_pv + terminal_10 / (1 + cost) ** 10
    assert math.isclose(value, sum(c / (1 + cost) ** t for t, c in enumerate(distributions[:5], 1))
                        + terminal_5 / (1 + cost) ** 5, abs_tol=1e-11)
    return {"present_value": value, "terminal_y5": terminal_5, "terminal_y10": terminal_10,
            "terminal_y10_pv_share": terminal_10 / (1 + cost) ** 10 / value}


def compute(data):
    facts, controls = data["facts"], data["bridge"]
    shares = facts["shares"]
    opening, bridge_audit = opening_state(facts, controls)
    reserve = controls["risk_reserve_fraction_of_incremental_parent_rwa"]
    specs = {"base": data["base"], **{key: data["base"] | override for key, override in data["operating_paths"].items()}}
    paths = {}
    for key, config in specs.items():
        previous = opening
        years = []
        for index in range(10):
            previous = forecast_year(previous, opening, config, reserve,
                                     facts["at1_existing_coupon_rate_until_2027"], index)
            years.append(previous)
        assert years[1]["parent_at1"] - opening["parent_at1"] <= facts["pending_2026_at1_issuance_approved_max"]
        paths[key] = years

    results = {}
    for key, assumptions in data["valuation"].items():
        path = paths[assumptions["path"]]
        terminal = stable_distribution(path[-1], specs[assumptions["path"]], assumptions, reserve)
        distributions = [row["distribution"] / shares for row in path]
        values = present_value(distributions, assumptions["cost"], terminal["first_dividend"] / shares,
                               assumptions["terminal_growth"])
        book_y10 = path[-1]["book"] / shares
        # Clean-surplus residual income is an arithmetic cross-check using identical cash and book.
        previous_book = opening["book"]
        residual = previous_book / shares
        for index, row in enumerate(path, 1):
            residual += ((row["ordinary_earnings"] - row["oci_hit"] - assumptions["cost"] * previous_book)
                         / shares / (1 + assumptions["cost"]) ** index)
            previous_book = row["book"]
        residual += (values["terminal_y10"] - book_y10) / (1 + assumptions["cost"]) ** 10
        assert math.isclose(residual, values["present_value"], abs_tol=1e-10)
        results[key] = {
            **values, **assumptions, "cash_per_share": distributions,
            "terminal": terminal, "terminal_y10_book_per_share": book_y10,
            "first_year_group_reported_profit": path[0]["group_reported_profit_model"],
            "second_year_group_reported_profit": path[1]["group_reported_profit_model"],
            "first_year_parent_cet1": path[0]["parent_cet1_ratio"],
            "first_year_group_cet1": path[0]["group_cet1_ratio"],
            "first_year_rwa_growth": path[0]["group_rwa"] / opening["group_rwa"] - 1,
        }
    scenarios = {key: round(results[key]["present_value"], 2) for key in data["valuation"]}
    assert list(scenarios.values()) == sorted(scenarios.values())
    assert scenarios["structural_bear"] >= 0
    low, high = results["base_low"], results["base_high"]
    assert low["cash_per_share"] == high["cash_per_share"]
    hand = present_value([10.0] * 10, 0.10, 10.0, 0.0)
    assert all(math.isclose(hand[key], 100.0) for key in ("present_value", "terminal_y5", "terminal_y10"))
    return_model = {
        "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
        "model_as_of": data["information_cutoff"], "base_case_distributions_per_share": low["cash_per_share"][:5],
        "base_case_terminal_equity_value_range_per_share": {"year_5": {"low": low["terminal_y5"], "high": high["terminal_y5"]}},
    }
    base_terminal = {"cost": 0.105, "terminal_common_roe": 0.109, "terminal_growth": 0.0285}
    year10 = paths["base"][-1]
    sensitivity = {}
    for key, overrides in (
        ("midpoint", {}), ("equity_cost_up_100bps", {"cost": 0.115}),
        ("terminal_roe_down_100bps", {"terminal_common_roe": 0.099}),
    ):
        assumptions = base_terminal | overrides
        terminal = stable_distribution(year10, specs["base"], assumptions, reserve)
        sensitivity[key] = present_value(low["cash_per_share"], assumptions["cost"],
                                         terminal["first_dividend"] / shares,
                                         assumptions["terminal_growth"])["present_value"]
    aux = data["auxiliary"]
    aux_low = aux["ordinary_normalized_profit_low"] / shares / low["cost"]
    aux_high = aux["ordinary_normalized_profit_high"] / shares / high["cost"]
    valuation_note = (
        f"主法为十年普通股股利折现，集团与母行资本、法定利润和付款资金共同约束现金。"
        f"基准权益成本10.1%—10.9%，成熟期普通股回报率10.4%—11.4%，业务增长2.7%—3.0%，"
        f"核心{scenarios['base_low']:.2f}—{scenarios['base_high']:.2f}元。辅助法按零增长普通股收益能力"
        f"得{aux_low:.2f}—{aux_high:.2f}元。"
    )
    cash_text = "、".join(f"{cash:.3f}" for cash in low["cash_per_share"][:5])
    return_model_note = (
        f"未来五个年度共同现金为{cash_text}元/股，包含预测的2026末期分红与2027中期分红，"
        f"已于2026年11月25日支付的0.33122元剔除。第五年末每股价值{low['terminal_y5']:.2f}—"
        f"{high['terminal_y5']:.2f}元，由第6—10年现金及成熟期母行可付股息折回。普通股股数12,363,567,245，"
        "扣除少数权益和永续债权益归属，模型中已计永续债票息及增量资本融资成本。"
    )
    return {
        "symbol": data["symbol"], "report_period": data["report_period"], "information_cutoff": data["information_cutoff"],
        "value_range": {"currency": "CNY", "low": scenarios["base_low"], "high": scenarios["base_high"]},
        "scenarios": {"currency": "CNY", **scenarios, "horizon_note": data["scenarios_horizon_note"]},
        "return_model": return_model, "valuation_note": valuation_note, "return_model_note": return_model_note,
        "opening": {**opening, **bridge_audit, "shares": shares},
        "valuation_details": results,
        "auxiliary_zero_growth": {"low": aux_low, "high": aux_high}, "sensitivity": sensitivity,
        "base_years": paths["base"], "hand_check": hand,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = compute(json.loads(args.input.read_text(encoding="utf-8")))
    rendered = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
