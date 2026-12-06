"""杭州银行普通股估值。以十亿元人民币和十亿股复算，仅需标准库。"""
import argparse
import json
import math
from datetime import date
from pathlib import Path


def close(left, right):
    return math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-9)


def present_value(payments, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(payments, 1)) + terminal / (
        1 + rate
    ) ** len(payments)


def opening_state(facts, instruments):
    at1 = sum(bond["face"] for bond in instruments["at1"])
    t2 = sum(bond["face"] for bond in instruments["t2"])
    paid_after_quarter = instruments["at1_november2026_announced_coupon"]
    entities = {}
    for name in ("group", "parent"):
        entity = {key: facts[f"{name}_{key}"] for key in ("rwa", "assets", "cash", "deposits", "other_liabilities")}
        entity["book"] = facts[f"{name}_total_equity"] - at1 - paid_after_quarter
        entity["cet1_offset"] = facts[f"{name}_total_equity"] - at1 - facts[f"{name}_cet1"]
        entity["extra_t2"] = facts[f"{name}_total_capital"] - facts[f"{name}_tier1"] - t2
        entity["assets"] -= paid_after_quarter
        entity["cash"] -= paid_after_quarter
        entity["wholesale"] = entity["assets"] - entity["book"] - at1 - entity["deposits"] - entity["other_liabilities"]
        assert close(facts[f"{name}_tier1"] - at1, facts[f"{name}_cet1"])
        entities[name] = entity
    return {
        **entities,
        "at1": at1,
        "t2": t2,
        "legal": facts["parent_undistributed"] - paid_after_quarter,
    }


def path_value(series, year, default=0):
    return series[year - 1] if year <= len(series) else default


def coupon_cost(bonds, outstanding, forecast_date, refinance_rate):
    fixed = [bond for bond in bonds if date.fromisoformat(bond["first_call"]).year >= forecast_date.year]
    return sum(bond["face"] * bond["coupon"] for bond in fixed) + (
        outstanding - sum(bond["face"] for bond in fixed)
    ) * refinance_rate


def forecast_year(old, origin, instruments, budget, case, year, cutoff_year):
    group = old["group"]
    parent = old["parent"]
    gp, pp = origin["group"], origin["parent"]
    growth_path = case.get("rwa_path", budget["rwa_path"])
    phase = min(max(year - 5, 0) / (budget["transition_end_year"] - 5), 1)
    planned = path_value(growth_path, year, growth_path[-1] + phase * (case["growth"] - growth_path[-1]))
    nim = case["initial_nim"] + phase * (case["tail_nim"] - case["initial_nim"])
    nim += path_value(case.get("nim_shock", []), year)
    loan_cost = case["loan_cost"] + path_value(case.get("loan_shock", []), year)
    funding_premium = path_value(case.get("funding_shock", []), year)
    funding_haircut = path_value(case.get("funding_buffer_shock", []), year)
    deposit_shortfall = funding_haircut * budget["shock_deposit_multiplier"]
    forecast_date = date(cutoff_year + year, 12, 6)

    def before_distribution(growth):
        rwa = group["rwa"] * (1 + growth)
        avg = (rwa + group["rwa"]) / 2
        scale = rwa / gp["rwa"]
        at1 = max(origin["at1"], origin["at1"] * scale)
        t2 = max(origin["t2"], origin["t2"] * scale)
        at1_cost = coupon_cost(instruments["at1"], (old["at1"] + at1) / 2, forecast_date, case["at1_refi"])
        t2_cost = coupon_cost(instruments["t2"], (old["t2"] + t2) / 2, forecast_date, case["t2_refi"])
        nii = avg * budget["earning_assets_to_rwa"] * nim
        # 息差预算已含原二级债和同业融资成本，单列偏离原成本的增量。
        embedded_t2_cost = avg / gp["rwa"] * budget["embedded_t2_annual_coupon"]
        extra_funding_cost = funding_premium * (group["wholesale"] - old["t2"]) + t2_cost - embedded_t2_cost
        revenue = nii + avg * (budget["fee_to_rwa"] + budget["other_income_to_rwa"])
        credit_loss = avg * (
            budget["loan_to_rwa"] * loan_cost + budget["investment_to_rwa"] * case["investment_cost"]
            + budget["commitments_to_rwa"] * case["commitment_cost"]
        )
        operating_profit = revenue * (1 - case["cost_income"]) - credit_loss - extra_funding_cost
        surplus = max(0, group["book"] - case["group_targets"][0] * group["rwa"] - gp["cet1_offset"] * group["rwa"] / gp["rwa"])
        pre_tax = operating_profit - avg * budget["small_expenses_to_rwa"] + budget["excess_capital_return"] * surplus
        before_at1 = pre_tax - max(0, pre_tax) * case["tax"]
        ordinary = before_at1 - at1_cost
        parent_profit = before_at1 * budget["parent_income_share"] - at1_cost
        sub_profit = ordinary - parent_profit
        sub_book = group["book"] - parent["book"]
        sub_capital_new = budget["sub_capital_to_group_rwa"] * rwa
        sub_capital_old = budget["sub_capital_to_group_rwa"] * group["rwa"]
        upstream = 0.0
        if year > 5:
            upstream = max(0, min(
                sub_book + sub_profit - sub_capital_new,
                sub_profit - (sub_capital_new - sub_capital_old)
                + budget["capital_return_speed"] * max(0, sub_book - sub_capital_old),
            ))
        legal_budget = max(0, parent_profit) * budget["legal_reserve_profit_share"] + (
            max(0, rwa - group["rwa"]) * budget["loan_to_rwa"] * budget["risk_reserve_on_new_loans"]
        )
        legal = old["legal"] + parent_profit + upstream - legal_budget
        books = {"group": group["book"] + ordinary, "parent": parent["book"] + parent_profit + upstream}
        forecast = {}
        limits = {"parent_legal": legal}
        for name, start in (("group", gp), ("parent", pp)):
            end_rwa = start["rwa"] * scale
            cet1 = books[name] - start["cet1_offset"] * scale
            tier1 = cet1 + at1
            total = tier1 + t2 + start["extra_t2"] * scale
            for key, capital, target in zip(("cet1", "tier1", "total"), (cet1, tier1, total), case[f"{name}_targets"]):
                limits[f"{name}_{key}"] = capital - end_rwa * target
            # 给当年的负债筹措设上限，再反推付完分配能否留下最低现金。
            # 备用融资额度和存款缺口由情景决定，不以现金缺口反推无上限融资。
            deposits = start["deposits"] * scale * (1 - deposit_shortfall)
            other_liabilities = start["other_liabilities"] * scale
            non_cash_assets = (start["assets"] - start["cash"]) * scale
            cash = max(start["cash"] / start["rwa"], budget[f"{name}_cash_floor_to_rwa"]) * end_rwa
            cash *= 1 + funding_haircut
            wholesale_limit = start["wholesale"] * scale + (budget["base_wholesale_to_rwa_extra"] - funding_haircut) * end_rwa
            limits[f"{name}_funding"] = (
                books[name] + at1 + deposits + other_liabilities + wholesale_limit - non_cash_assets - cash
            )
            forecast[name] = {
                "book": books[name],
                "assets": non_cash_assets + cash,
                "cash": cash,
                "deposits": deposits,
                "other_liabilities": other_liabilities,
                "rwa": end_rwa,
                "cet1": cet1,
                "tier1": tier1,
                "total": total,
                "wholesale_limit": wholesale_limit,
                "previous": old[name],
            }
        return forecast, limits, ordinary, parent_profit, at1, t2, at1_cost, t2_cost, upstream, credit_loss, legal

    result = before_distribution(planned)
    if min(result[1].values()) < 0:
        low, high = budget["minimum_rwa_growth"], planned
        assert min(before_distribution(low)[1].values()) >= -1e-8, (case["name"], year)
        for _ in range(48):
            middle = (low + high) / 2
            if min(before_distribution(middle)[1].values()) >= 0:
                low = middle
            else:
                high = middle
        result = before_distribution(low)
    forecast, limits, ordinary, parent_profit, at1, t2, at1_cost, t2_cost, upstream, losses, legal = result
    if year <= 5:
        desired = max(0, ordinary) * case.get("payout_path", budget["payout_path"])[year - 1]
    else:
        new_rwa = forecast["group"]["rwa"] - group["rwa"]
        common_need = case["group_targets"][0] + gp["cet1_offset"] / gp["rwa"]
        excess = max(0, group["book"] - common_need * group["rwa"])
        desired = max(0, ordinary - common_need * new_rwa + budget["capital_return_speed"] * excess)
        desired = min(desired, max(0, ordinary) * case.get("payout_ceiling", 1.0))
    dividend = max(0, min(desired, *limits.values()))
    for name, entity in forecast.items():
        prior = entity.pop("previous")
        for key in ("book", "cet1", "tier1", "total"):
            entity[key] -= dividend
        entity["wholesale"] = (
            entity["assets"] - entity["book"] - at1 - entity["deposits"] - entity["other_liabilities"]
        )
        assert 0 <= entity["wholesale"] <= entity["wholesale_limit"] + 1e-7
        earnings = ordinary if name == "group" else parent_profit + upstream
        cash_sources = earnings + (entity["deposits"] - prior["deposits"]) + (
            entity["other_liabilities"] - prior["other_liabilities"]
        ) + (entity["wholesale"] - prior["wholesale"]) + (at1 - old["at1"])
        operating_cash_use = (entity["assets"] - entity["cash"]) - (prior["assets"] - prior["cash"])
        assert close(cash_sources, dividend + operating_cash_use + entity["cash"] - prior["cash"])
        assert close(entity["book"], prior["book"] + earnings - dividend)
        for key, target in zip(("cet1", "tier1", "total"), case[f"{name}_targets"]):
            assert entity[key] / entity["rwa"] >= target - 1e-8
    legal -= dividend
    assert legal >= -1e-8
    row = {
        **forecast,
        "at1": at1,
        "t2": t2,
        "legal": legal,
        "year": year,
        "profit": ordinary,
        "parent_profit": parent_profit,
        "dividend": dividend,
        "credit_loss": losses,
        "at1_coupon": at1_cost,
        "t2_coupon": t2_cost,
        "upstream": upstream,
        "nim": nim,
        "growth": forecast["group"]["rwa"] / group["rwa"] - 1,
        "binding_before_dividend": min(limits, key=limits.get),
        "limits_before_dividend": limits,
    }
    return row


def project(origin, inputs, case, shared=()):
    rows = list(shared)
    for year in range(len(rows) + 1, inputs["annual"]["years"] + 1):
        rows.append(forecast_year(
            rows[-1] if rows else origin, origin, inputs["instruments"], inputs["annual"], case, year,
            date.fromisoformat(inputs["information_cutoff"][:10]).year,
        ))
    return rows


def valuation(rows, origin, shares, rate, growth):
    distributions = [row["dividend"] / shares for row in rows]
    book = [origin["group"]["book"]] + [row["group"]["book"] for row in rows]
    assert close(book[-1] / book[-2] - 1, growth), (book[-1] / book[-2], growth)
    tail = rows[-1]["dividend"] * (1 + growth) / (rate - growth) / shares
    tail_roe = rows[-1]["profit"] / book[-2]
    tail_payout = rows[-1]["dividend"] / rows[-1]["profit"]
    assert close((1 - tail_payout) * tail_roe, growth)
    assert close(tail, book[-1] / shares * (tail_roe - growth) / (rate - growth))
    after_five = present_value(distributions[5:], tail, rate)
    after_thirteen = present_value(distributions[13:], tail, rate)
    value = present_value(distributions[:5], after_five, rate)
    assert close(value, present_value(distributions, tail, rate))
    # 以剩余收益独立计算第5年末价值。远端只使用普通账面、增长与ROE。
    tail_residual = book[-1] / shares * (tail_roe - rate) / (rate - growth)
    residual = [
        (row["profit"] - rate * beginning) / shares for beginning, row in zip(book, rows)
    ]
    ri_terminal = book[5] / shares + present_value(residual[5:], tail_residual, rate)
    ri_value = book[0] / shares + present_value(residual[:5], ri_terminal - book[5] / shares, rate)
    assert close(after_five, ri_terminal) and close(value, ri_value)
    return {
        "value": value,
        "secondary_value": ri_value,
        "terminal_year_5": after_five,
        "secondary_terminal_year_5": ri_terminal,
        "payable_per_share": distributions[:5],
        "tail_roe": tail_roe,
        "tail_payout": tail_payout,
        "tail_pb": (tail_roe - growth) / (rate - growth),
        "fifth_year_pv_weight": after_five / (1 + rate) ** 5 / value,
        "post_year_13_pv_weight": after_thirteen / (1 + rate) ** 13 / value,
        "rate": rate,
    }


def concise_row(row):
    portfolio = {}
    for name in ("group", "parent"):
        source = row[name]
        portfolio[name] = {
            **{field: source[field] for field in ("book", "rwa", "cash", "deposits", "wholesale", "wholesale_limit")},
            **{f"{field}_ratio": source[field] / source["rwa"] for field in ("cet1", "tier1", "total")},
        }
    return {
        **portfolio,
        **{field: row[field] for field in (
            "year", "profit", "parent_profit", "legal", "dividend", "credit_loss", "at1_coupon", "t2_coupon",
            "upstream", "growth", "binding_before_dividend",
        )},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("2026-Q3-output.json"))
    args = parser.parse_args()
    inputs = json.loads(args.input.read_text())
    facts = inputs["q3"]
    shares = facts["shares"]
    origin = opening_state(facts, inputs["instruments"])
    assert close(present_value([10] * 5, 100, .10), 100)
    assert close(coupon_cost([{"face": 10, "coupon": .02, "first_call": "2030-01-01"}], 12, date(2029, 1, 1), .03), .26)
    model = inputs["normal"]
    base_rows = project(origin, inputs, model)
    cases = {}
    definitions = {"normal": model}
    for name in ("core_low", "core_high", "cyclical", "structural", "bull"):
        definitions[name] = {**model, **inputs[name]}
    sensitivity = inputs["sensitivity"]
    definitions["cost_up"] = {**model, "equity_cost": model["equity_cost"] + sensitivity["cost_increment"]}
    definitions["credit_weaker"] = {**model, "loan_cost": model["loan_cost"] + sensitivity["loan_cost_increment"]}
    definitions["payout_sticky"] = {**model, "payout_ceiling": sensitivity["policy_payout_ceiling"]}
    for name, case in definitions.items():
        if name in ("normal", "cost_up"):
            rows = base_rows
        else:
            rows = project(origin, inputs, case, base_rows[:5] if name in ("core_low", "core_high") else ())
        cases[name] = valuation(rows, origin, shares, case["equity_cost"], case["growth"])
        cases[name]["first_year"] = concise_row(rows[0])
    low, high = cases["core_low"], cases["core_high"]
    assert low["payable_per_share"] == high["payable_per_share"] == cases["normal"]["payable_per_share"]
    for bound in (low, high):
        assert close(
            bound["value"], present_value(bound["payable_per_share"], bound["terminal_year_5"], bound["rate"]),
        )
    values = {
        name: round(cases[model_name]["value"], 2) for name, model_name in
        (("structural_bear", "structural"), ("cyclical_bear", "cyclical"), ("base_low", "core_low"),
         ("base_high", "core_high"), ("bull", "bull"))
    }
    assert list(values.values()) == sorted(values.values()) and values["structural_bear"] >= 0
    values = dict(
        currency="CNY", **values,
        horizon_note=inputs["notes"]["horizon_note"],
    )
    range_5 = {side: round(result["terminal_year_5"], 8) for side, result in (("low", low), ("high", high))}
    distributions = [round(value, 8) for value in cases["normal"]["payable_per_share"]]
    q3_paid = sum(facts["common_dividends_paid_per_share_ytd"]) * shares
    timeline = inputs["trading"]["observations"]
    assert len(timeline) == len({day for day, _ in timeline}) == 20
    output = {
        "schema": "trading_os_research_result_v1",
        "symbol": inputs["symbol"],
        "report_period": inputs["report_period"],
        "information_cutoff": inputs["information_cutoff"],
        "valuation_note": inputs["notes"]["valuation_note"],
        "return_model_note": inputs["notes"]["return_model_note"],
        "value_range": {"currency": "CNY", "low": values["base_low"], "high": values["base_high"]},
        "scenarios": values,
        "return_model": {
            "schema_version": 1, "method": "annual_common_equity_irr_v1", "currency": "CNY",
            "model_as_of": inputs["information_cutoff"],
            "base_case_distributions_per_share": distributions,
            "base_case_terminal_equity_value_range_per_share": {"year_5": range_5},
        },
        "five_year_forecast": [concise_row(row) for row in base_rows[:5]],
        "valuation_checks": cases,
        "opening_common_equity_and_cash": origin,
        "reported_cash_bridge": {
            "ordinary_dividends_paid_before_q3_end": q3_paid,
            "november_at1_coupon_cash_budget": inputs["instruments"]["at1_november2026_announced_coupon"],
            "reported_group_net_operating_interest_and_fee_receipts": facts["operating_receipt_ytd"] - facts["operating_payment_ytd"],
            "financing_paid_other_after_common_and_at1": facts["financing_paid_dividends_and_interest_ytd"] - q3_paid - facts["at1_paid_ytd"],
            "net_loan_deployment_minus_gross_book_change": facts["loan_cash_deployment_ytd"] - (facts["loan_gross_q3"] - facts["loan_gross_fy"]),
            "mean_daily_turnover_100m": sum(amount for _, amount in timeline) / (len(timeline) * 10_000),
        },
    }
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
