"""招商局港口控股，HKD 百万。python3 2026-H1.py，在脚本同目录生成输出。"""
from copy import deepcopy
import json
from math import isclose
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def cash_value(dividends, terminal, rate):
    """五次期末分配和独立的第五年末普通股价值。"""
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(dividends, 1)) + terminal / (1 + rate) ** len(dividends)


def cash_path(data, case):
    periods = data["periods"]
    b = data["balance"]
    ttm = {k: periods["fy25"][k] + periods["h1_26"][k] - periods["h1_25"][k] for k in periods["fy25"]}
    own_cash = ttm["cash_from_operations"] - ttm["aff_dividends"]
    share_count = data["shares_m"]
    # 子公司资金来源和法定可分配储备分别滚动，母公司既有现金不提前计价。
    parent_cash = 0.0
    parent_reserve = max(0, b["fy_parent_distributable"] - b["fy_final_paid_after_h1"] - b["h1_dividend_paid_after_h1"])
    parent_profit_anchor = 0.75 * b["fy_parent_profit"] + 0.25 * b["prior_parent_profit"]
    available_cash = b["group_cash"] - b["restricted_deposits"] - b["fy_final_paid_after_h1"] - b["h1_dividend_paid_after_h1"]
    shortfall = max(0, b["group_working_cash_floor"] + case["vast_budget"] - available_cash)
    crane_principal = b["crane_debt_cap"] / b["crane_term"]
    loan_outstanding = b["crane_debt_cap"]
    expansion_spent = 0.0
    debt_repaid = 0.0
    years = []
    for i, activity in enumerate(case["local_index"]):
        receipts = ttm["aff_dividends"] * case["aff_remit_factor"][i]
        affiliate_profit = ttm["aff_profit"] * case["aff_earn_factor"][i]
        new_assets_cash = expansion_spent * case["growth_return"]
        direct_cash = own_cash * activity + new_assets_cash
        withholding_delta = 0.07 * (receipts - ttm["aff_dividends"])
        interest = max(0, ttm["cash_interest"] * case["interest_factor"] - debt_repaid * case["legacy_debt_cash_rate"])
        crane_interest = (loan_outstanding - crane_principal / 2) * case["crane_rate"]
        upkeep = case["upkeep"] * 1.015 ** i
        expansion = case["growth_spend"] * 1.015 ** i
        capital_call = 0.0
        if i == 0:
            # 起重机未融资部分及保证金仅支付一次。Vast已单独预留的资金不再扣减。
            capital_call = shortfall + b["crane_cost"] - b["crane_debt_cap"] + b["crane_deposit_rate"] * b["crane_debt_cap"]
        common_cash = (direct_cash + receipts - withholding_delta - interest - crane_interest
                       - ttm["nci_distributions"] * activity - ttm["lease_concession_payments"]
                       - crane_principal - upkeep - expansion - capital_call)
        remitted = max(0, common_cash) * case["upstream_fraction"]
        ordinary_profit = ((ttm["recurrent_ordinary_profit"] - ttm["aff_profit"]) * activity + affiliate_profit
                           + new_assets_cash - (interest - ttm["cash_interest"]) - crane_interest)
        parent_profit = parent_profit_anchor * (0.55 * activity + 0.45 * receipts / ttm["aff_dividends"]) * case["legal_factor"]
        opening_cash, opening_reserve = parent_cash, parent_reserve
        policy_demand = max(0, ordinary_profit * case["payout"])
        payout = min(policy_demand, opening_cash + remitted, opening_reserve + parent_profit)
        parent_cash = opening_cash + remitted - payout
        parent_reserve = opening_reserve + parent_profit - payout
        assert min(parent_cash, parent_reserve) >= -1e-8
        assert isclose(opening_cash + remitted, payout + parent_cash, abs_tol=1e-6)
        assert isclose(opening_reserve + parent_profit, payout + parent_reserve, abs_tol=1e-6)
        local_retention = max(0, common_cash) - remitted
        repayment = min(max(0, b["net_debt_including_leases"] - debt_repaid), local_retention * case["local_debt_repayment_fraction"])
        assert isclose(remitted + repayment + (local_retention - repayment), max(0, common_cash))
        debt_repaid += repayment
        years.append(dict(debt_repaid=debt_repaid, profit=ordinary_profit, cash=common_cash, remitted=remitted, parent_profit=parent_profit,
                          payout=payout, dps=payout/share_count, parent_cash=parent_cash, parent_reserve=parent_reserve,
                          expansion=expansion, invested_to_open=expansion_spent, new_assets_cash=new_assets_cash))
        expansion_spent += expansion
        loan_outstanding -= crane_principal
    return years


def value_case(data, case, endpoint):
    years = cash_path(data, case)
    y5, y6 = years[4:]
    share_count = data["shares_m"]
    k, g = endpoint["ke"], endpoint["terminal_growth"]
    assert 0 <= g < k
    # 第六年可持久提取的上市母公司现金。第六年后的现金不再另加该年末存量。
    mature_dps = min(y6["remitted"], y6["parent_profit"]) / share_count * endpoint["terminal_access"]
    limited_stream = endpoint["expiry_share"]
    tail = mature_dps / (k-g) * (1 - limited_stream * ((1+g)/(1+k))**15)
    retained = max(0, min(y5["parent_cash"], y5["parent_reserve"])) / share_count
    terminal = tail + retained
    dividends = [y["dps"] for y in years[:5]]
    value = cash_value(dividends, terminal, k)
    return dict(value=value, terminal=terminal, dividends=dividends, mature_dps=mature_dps,
                retained=retained, terminal_pv_weight=terminal/(1+k)**5/value, years=years)


def main():
    data = json.loads((ROOT / "2026-H1-input.json").read_text())
    assert isclose(cash_value([1]*5, 10, .10), 10)
    cases = data["cases"]
    base = cases["base"]
    results = {name: value_case(data, cases[name], cases[name]) for name in ("structural", "cycle", "bull")}
    for side in ("low", "high"):
        results[side] = value_case(data, base, base["endpoint_"+side])
    assert results["low"]["dividends"] == results["high"]["dividends"]
    numbers = [round(results[n]["value"], 2) for n in ("structural", "cycle", "low", "high", "bull")]
    assert numbers == sorted(numbers) and min(numbers) >= 0
    low, high = results["low"], results["high"]
    dividends = [round(x, 4) for x in low["dividends"]]
    terminal = {"year_5": {"low": round(low["terminal"], 4), "high": round(high["terminal"], 4)}}
    for side in ("low", "high"):
        assert abs(cash_value(dividends, terminal["year_5"][side], base["endpoint_"+side]["ke"]) - results[side]["value"]) < .001
    p = data["periods"]
    b = data["balance"]
    # 拟派中期股息仍在六月权益内；前一财年末股息已经确认为应付。
    ex_book = b["ordinary_equity"] - b["h1_dividend_paid_after_h1"]
    rec_profit = p["fy25"]["recurrent_ordinary_profit"]+p["h1_26"]["recurrent_ordinary_profit"]-p["h1_25"]["recurrent_ordinary_profit"]
    roe = rec_profit / ((b["fy_ordinary_equity"] + ex_book) / 2)
    secondary = {}
    for side in ("low", "high"):
        k = data["secondary"][side+"_ke"]
        g = data["secondary"][side+"_growth"]
        secondary[side] = round(ex_book / data["shares_m"] * (roe-g)/(k-g), 2)
    sensitivity = {}
    for tag in ("affiliate_cash_minus_20pct", "annual_upkeep_plus_500", "parent_profit_minus_20pct", "upstream_minus_10pt"):
        stress = deepcopy(base)
        if tag == "affiliate_cash_minus_20pct":
            stress["aff_remit_factor"] = [x * .8 for x in stress["aff_remit_factor"]]
        elif tag == "annual_upkeep_plus_500":
            stress["upkeep"] += 500
        elif tag == "parent_profit_minus_20pct":
            stress["legal_factor"] *= .8
        else:
            stress["upstream_fraction"] -= .10
        sensitivity[tag] = [round(value_case(data, stress, base["endpoint_"+side])["value"], 2) for side in ("low","high")]
    scenarios = dict(zip(("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"), numbers))
    scenarios.update(currency="HKD", horizon_note="均为资料日每股港元现值。四条经营路径分别改变港区利用、联营汇款、扩建回报、融资与上划能力。低、高基准共享五年股息，第五年终值另计可持续母公司分配、有限经营权及此前真正留在母公司的可付余款。")
    fields = dict(symbol=data["symbol"], report_period=data["report_period"],
                  value_range={"low":numbers[2], "high":numbers[3], "currency":"HKD"},
                  valuation_note="主方法将可派普通股股息和独立第五年终值折现。预算先扣维护、更换设备、债务利息、租约及少数股东现金，再受上市母公司上划资金和法定储备约束。辅助方法用普通股净资产与可持续净资产收益率交叉检验。",
                  return_model=dict(schema_version=1, method="annual_common_equity_irr_v1", currency="HKD", model_as_of=data["as_of"],
                                    base_case_distributions_per_share=dividends, base_case_terminal_equity_value_range_per_share=terminal),
                  return_model_note="未来五个持有年度的税前港元现金股息只纳入资料日以后的分配。按41.9801亿股摊算，以上市母公司实际可收现金、可分配储备及盈利分配目标三者约束。第六年起单独估计长期提取额，一部分港口经营权在2030至2040年代届满。第五年末另计头五年母公司留存中有现金及法定储备共同支持的余额；港股通个人红利税仅作用于股息。",
                  scenarios=scenarios, secondary_pb_roe={"roe":round(roe,5),"values_hkd":secondary},
                  sensitivity_values_hkd=sensitivity)
    fields["audit"] = {
        name: dict(y1_group_free_cash_m=round(r["years"][0]["cash"]), y1_parent_cash_in_m=round(r["years"][0]["remitted"]),
                   y5_debt_paid_m=round(r["years"][4]["debt_repaid"]), y1_parent_profit_m=round(r["years"][0]["parent_profit"]), y5_retained_per_share=round(r["retained"],3),
                   y6_mature_dps=round(r["mature_dps"],4), y5_terminal_hkd=round(r["terminal"],4),
                   terminal_pv_fraction=round(r["terminal_pv_weight"],4))
        for name,r in results.items()
    }
    fields["base_reinvestment"] = {
        "y1_to_y5_incremental_capital_m":round(low["years"][4]["invested_to_open"]-low["years"][0]["invested_to_open"],1),
        "y1_to_y5_incremental_cash_from_new_assets_m":round(low["years"][4]["new_assets_cash"]-low["years"][0]["new_assets_cash"],1)
    }
    (ROOT/"2026-H1-output.json").write_text(json.dumps(fields, ensure_ascii=False, indent=2)+"\n")


if __name__ == "__main__":
    main()
