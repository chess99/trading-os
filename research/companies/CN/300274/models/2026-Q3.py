"""阳光电源 2026-Q3。使用同目录输入，标准库即可运行。

python 2026-Q3.py --output 2026-Q3-output.json
python 2026-Q3.py --full-output /tmp/sungrow-bridge.json
金额与股数分别为十亿元和十亿股，每股为人民币元。
"""
import argparse
from copy import deepcopy
from datetime import date
import json
from math import isclose
from pathlib import Path


def pv_holder(distributions, terminal, rate):
    """预测年度按期末折现，股利与五年末剩余权益各计一次。"""
    payout_pv = sum(amount / (1 + rate) ** year
                    for year, amount in enumerate(distributions, 1))
    return payout_pv, terminal / (1 + rate) ** len(distributions)


def continuing_value(nopat, capital, wacc, growth_rates, transition_roic, steady_g, steady_roic):
    """第五年末估价。增长所占资本同时满足经营资本和新增资本回报约束。"""
    assert wacc > steady_g and transition_roic > 0 and steady_roic > 0
    value = 0.0
    for year, growth in enumerate(growth_rates, 1):
        profit = nopat * (1 + growth)
        reinvestment = max((profit - nopat) / transition_roic, capital * growth)
        value += (profit - reinvestment) / (1 + wacc) ** year
        capital += reinvestment
        nopat = profit
    next_profit = nopat * (1 + steady_g)
    reinvestment = max(next_profit * steady_g / steady_roic, capital * steady_g)
    steady_pv = (next_profit - reinvestment) / (wacc - steady_g) / (1 + wacc) ** len(growth_rates)
    return value + steady_pv, steady_pv


def trade_capital(receivables, inventory, prepayments, contract_assets, payables, advances):
    return receivables + inventory + prepayments + contract_assets - payables - advances


def average_params(low, high):
    return {key: [(a + b) / 2 for a, b in zip(low[key], high[key])]
            if isinstance(low[key], list) else (low[key] + high[key]) / 2 for key in low}


class Model:
    def __init__(self, inputs):
        self.inputs = inputs
        self.facts = f = inputs["FACT"]
        self.policy = q = inputs["policies"]
        self.shares = inputs["SHARES"]
        self.low = inputs["LOW"]
        self.high = inputs["HIGH"]
        self.mid = average_params(self.low, self.high)
        self.payout = inputs["PAYOUT"]
        remaining_buyback = q["buyback_authorized_cap"] - f["buyback_nov_excluding_fees"]
        post_period_purchase = f["buyback_nov_excluding_fees"] - f["buyback_sep_including_fees"]
        # 公告计费口径不同，给资金流保留小额交易费用预算。
        assert post_period_purchase <= q["post_q3_buyback_cash_budget"]
        assert 0 <= remaining_buyback <= q["equivalent_incentive_expense_floor_y1"] <= q["minimum_opex_by_year"][0]
        self.initial_trade = trade_capital(
            f["ar"] + f["notes"] + f["receivable_finance"], f["inventory"], f["prepay"],
            f["contract_assets"] + f["h1_long_contract_assets"], f["payables"] + f["bills"], f["customer_advance"]
        )
        self.initial_fixed = sum(f[k] for k in ("ppe", "construction", "intangibles", "rou"))
        self.initial_debt = sum(f[k] for k in ("short_debt", "long_debt", "current_debt", "lease_debt", "long_payable"))
        self.initial_cash = f["cash_q3"] + q["liquid_investment_budget"] - q["post_q3_buyback_cash_budget"]
        self.initial_parent_cash = (
            f["parent_cash_h1"] - (f["cash_h1"] - f["cash_q3"])
            - q["post_q3_buyback_cash_budget"] - q["initial_parent_buffer"]
        )
        self.initial_parent_retained = f["parent_retained_h1"] - f["interim_paid"]
        self.initial_other_assets = q["trading_and_noncore_recovery_rate"] * (
            f["noncore_equity"] + f["trading_assets_total"] - q["liquid_investment_budget"]
        ) + f["near_maturity_investment"] - f["net_derivative_and_trading_liability"]
        self.reference = self.operations(self.mid, {})

    def operations(self, params, shock):
        q = self.policy
        prior_trade = self.initial_trade
        prior_provisions = self.facts["provisions"]
        prior_required_cash = q["operating_cash_floor"]
        fixed = self.initial_fixed
        rows = []
        for i in range(5):
            storage_gwh = params["storage_gwh"][i] * shock.get("storage_volume_multiplier", [1.] * 5)[i]
            storage = storage_gwh * params["storage_asp"][i]
            electronics = params["electronics"][i] * shock.get("electronics_multiplier", [1.] * 5)[i]
            other = params["other_revenue"][i]
            revenue = electronics + storage + other
            storage_margin = shock.get("storage_margin_override", [None] * 5)[i]
            if storage_margin is None:
                storage_margin = params["storage_gm"][i]
            electronics_margin = shock.get("electronics_margin_override", [None] * 5)[i]
            if electronics_margin is None:
                electronics_margin = params["electronics_gm"][i]
            warranty_surcharge = storage * shock.get("extra_cash_warranty_to_storage_sales", [0.] * 5)[i]
            gross_profit = (
                electronics * electronics_margin + storage * storage_margin
                + other * params["other_gm"][i] - warranty_surcharge
            )
            cogs = revenue - gross_profit
            opex = max(revenue * params["opex"][i], q["minimum_opex_by_year"][i])
            ebit = gross_profit - opex
            nopat = ebit - max(ebit, 0) * q["tax"]
            receivables = revenue * (params["ar_ratio"][i] + shock.get("additional_receivables_to_sales", [0.] * 5)[i])
            inventory = cogs * (params["inventory_cogs"][i] + shock.get("additional_inventory_to_cost", [0.] * 5)[i])
            prepayments = cogs * params["prepay_cogs"][i]
            contract_assets = revenue * (q["base_contract_asset_to_sales"]
                                          + shock.get("additional_contract_asset_to_sales", [0.] * 5)[i])
            payables = cogs * (params["ap_cogs"][i] + shock.get("payables_to_cost_delta", [0.] * 5)[i])
            advances = revenue * (params["advance_revenue"][i] + shock.get("advance_to_sales_delta", [0.] * 5)[i])
            trade = trade_capital(receivables, inventory, prepayments, contract_assets, payables, advances)
            required_cash = max(q["operating_cash_floor"], q["operating_cash_ratio"] * revenue)
            provisions = params["warranty"][i]
            provision_change = provisions - prior_provisions
            # 常规质保计提已含在成本，额外现场修理已作为当年毛利损失扣除。
            warranty_cash = revenue * q["warranty_accrual_to_sales"] - provision_change + warranty_surcharge
            assert warranty_cash >= 0
            capex = params["capex"][i] + shock.get("additional_capex", [0.] * 5)[i]
            depreciation = params["depreciation"][i]
            fcff = (
                nopat + depreciation - capex - (trade - prior_trade)
                + provision_change - (required_cash - prior_required_cash)
            )
            fixed += capex - depreciation
            operating_capital = fixed + trade + required_cash - provisions + q["other_operating_capital"]
            rows.append(dict(year=i+1, revenue=revenue, storage_revenue=storage, storage_gwh=storage_gwh,
                             effective_storage_margin=storage_margin-warranty_surcharge/storage,
                             gross_margin=gross_profit/revenue, opex=opex, ebit=ebit, nopat=nopat,
                             receivables=receivables, inventory=inventory, prepayments=prepayments,
                             contract_assets=contract_assets, payables=payables, advances=advances,
                             trade=trade, provisions=provisions, warranty_cash=warranty_cash,
                             capex=capex, depreciation=depreciation, fixed=fixed, required_cash=required_cash,
                             operating_capital=operating_capital, fcff=fcff))
            prior_trade = trade
            prior_provisions = provisions
            prior_required_cash = required_cash
        return rows

    def run(self, params, shock=None, extra_parent_settlement=0., extra_warranty_to_storage=0.):
        shock = deepcopy(shock or {})
        if extra_warranty_to_storage:
            shock["extra_cash_warranty_to_storage_sales"] = [
                x + extra_warranty_to_storage
                for x in shock.get("extra_cash_warranty_to_storage_sales", [0.] * 5)
            ]
        q = self.policy
        f = self.facts
        rows = self.operations(params, shock)
        debt = self.initial_debt
        extra_parent_debt = 0.0
        extra_group_debt = 0.0
        cash = self.initial_cash
        parent = self.initial_parent_cash - extra_parent_settlement
        retained = self.initial_parent_retained
        other_assets = self.initial_other_assets
        minority = f["minority"]
        maturity_repayment = f["current_debt"] + f["long_payable"]
        parent_floor = q["parent_cash_floor"]
        debt_cap = q["incremental_debt_cap"]
        after_tax_new_rate = q["incremental_debt_rate"] * (1 - q["tax"])
        requested_payout = shock.get("distribution_budget", self.payout)
        for i, row in enumerate(rows):
            repayment = maturity_repayment if i == 0 else 0.
            fund_parent = q["investment_fund_parent"] if i == 0 else 0.
            fund_subsidiary = q["investment_fund_subsidiary"] if i == 0 else 0.
            new_fund = fund_parent + fund_subsidiary
            thaihe = q["potential_third_tranche_cost"] if i == 0 else 0.
            minority_payout = q["minority_cash_budget"][i]
            beginning_required_cash = rows[i-1]["required_cash"] if i else q["operating_cash_floor"]
            interest_income = max(cash - beginning_required_cash, 0) * q["excess_cash_interest_after_tax"]
            old_interest = (debt - extra_parent_debt - extra_group_debt) * q["old_debt_rate"] * (1 - q["tax"])
            parent_extra_interest = extra_parent_debt * after_tax_new_rate
            group_extra_interest = extra_group_debt * after_tax_new_rate

            # 母经营现金已有常规利息口径，新借款利息逐年额外扣减。
            profit_delta = row["nopat"] - self.reference[i]["nopat"]
            parent_operating_cash = q["parent_operating_cash_budget"][i] + profit_delta * q["parent_cash_response_to_profit"]
            parent_profit = q["parent_profit_budget"][i] + profit_delta * q["parent_cash_response_to_profit"]
            remittance = q["parent_funding_budget"][i] + max(-profit_delta, 0) * q["parent_funding_response_to_losses"]
            parent_before = parent + parent_operating_cash - remittance - fund_parent - parent_extra_interest
            group_before = (
                cash + row["fcff"] + interest_income - old_interest - parent_extra_interest
                - group_extra_interest - repayment - new_fund - thaihe - minority_payout
            )

            # 借款覆盖各付款主体底线，并以半年利息近似新提款时间。
            parent_gap = max(parent_floor - parent_before, 0)
            parent_loan = min(parent_gap / (1 - after_tax_new_rate/2),
                              max(debt_cap - extra_parent_debt - extra_group_debt, 0))
            parent_new_interest = parent_loan * after_tax_new_rate / 2
            parent_before += parent_loan - parent_new_interest
            group_before += parent_loan - parent_new_interest
            extra_parent_debt += parent_loan

            group_gap = max(row["required_cash"] - group_before, 0)
            group_loan = min(group_gap / (1 - after_tax_new_rate/2),
                             max(debt_cap - extra_parent_debt - extra_group_debt, 0))
            group_new_interest = group_loan * after_tax_new_rate / 2
            group_before += group_loan - group_new_interest
            extra_group_debt += group_loan
            debt += parent_loan + group_loan - repayment

            subsidiary_floor = row["required_cash"] - parent_floor
            extra_internal_funding = min(max(subsidiary_floor - (group_before - parent_before), 0),
                                         max(parent_before - parent_floor, 0))
            remittance += extra_internal_funding
            parent_before -= extra_internal_funding
            parent_profit -= parent_extra_interest + parent_new_interest
            retained_change = parent_profit - max(parent_profit, 0) * q["parent_legal_current_reserve_rate"]
            retained += retained_change
            allowed = max(min(group_before - row["required_cash"], parent_before - parent_floor, retained), 0)
            distribution = min(requested_payout[i] * self.shares, allowed)
            parent = parent_before - distribution
            retained -= distribution
            cash = group_before - distribution
            interest = old_interest + parent_extra_interest + group_extra_interest + parent_new_interest + group_new_interest
            parent_total_extra_interest = parent_extra_interest + parent_new_interest
            other_assets += q["trading_and_noncore_recovery_rate"] * new_fund
            if i == 0:
                minority -= q["minority_interest_reduction"]
            assert min(cash - row["required_cash"], parent - parent_floor,
                       cash - parent - subsidiary_floor, retained) >= -1e-8, (i, cash, parent, row)
            row.update(cash=cash, parent=parent, debt=debt, retained=retained, distribution=distribution,
                       interest=interest, interest_income=interest_income, repayment=repayment, new_fund=new_fund,
                       minority_payout=minority_payout, thaihe=thaihe, parent_operating_cash=parent_operating_cash,
                       remittance=remittance, retained_change=retained_change, parent_fund=fund_parent,
                       parent_interest=parent_total_extra_interest, parent_loan=parent_loan, group_loan=group_loan,
                       normalized_common_profit_proxy=row["nopat"]+interest_income-interest-minority_payout)

        cash_flows = sum(row["fcff"] + row["interest_income"] - row["interest"] - row["repayment"]
                         - row["new_fund"] - row["thaihe"] - row["minority_payout"] + row["parent_loan"]
                         + row["group_loan"] - row["distribution"] for row in rows)
        parent_flows = sum(row["parent_operating_cash"] - row["remittance"] - row["parent_fund"]
                           - row["parent_interest"] + row["parent_loan"] - row["distribution"] for row in rows)
        debt_flows = sum(row["parent_loan"] + row["group_loan"] - row["repayment"] for row in rows)
        retained_flows = sum(row["retained_change"] - row["distribution"] for row in rows)
        assert isclose(cash, self.initial_cash + cash_flows, abs_tol=1e-8)
        assert isclose(parent, self.initial_parent_cash - extra_parent_settlement + parent_flows, abs_tol=1e-8)
        assert isclose(debt, self.initial_debt + debt_flows, abs_tol=1e-8)
        assert isclose(retained, self.initial_parent_retained + retained_flows, abs_tol=1e-8)

        p = {**params, **shock}
        last = rows[-1]
        ev5, mature_pv = continuing_value(last["nopat"], last["operating_capital"], p["wacc"],
                                         p["fade"], p["fade_roic"], p["terminal_growth"], p["terminal_roic"])
        excess_cash = cash - last["required_cash"]
        subsidiary_excess = max(excess_cash - (parent - parent_floor), 0)
        cash_recovery_cost = subsidiary_excess * q["subsidiary_cash_recovery_cost"]
        bridge = dict(operating_value=ev5, post_distribution_excess_cash=excess_cash,
                      cash_recovery_cost=-cash_recovery_cost, other_financial_assets_net=other_assets,
                      financial_debt=-debt, minority_rights=-minority)
        terminal = sum(bridge.values()) / self.shares
        distributions = [row["distribution"] / self.shares for row in rows]
        payout_pv, terminal_pv = pv_holder(distributions, terminal, p["cost_equity"])
        return dict(value=payout_pv+terminal_pv, terminal=terminal, distributions=distributions,
                    cost_equity=p["cost_equity"], wacc=p["wacc"], payout_pv=payout_pv, terminal_pv=terminal_pv,
                    terminal_mature_fraction=mature_pv/ev5, bridge=bridge, rows=rows)

    def auxiliary(self):
        bridge = (self.initial_cash - self.policy["operating_cash_floor"] + self.initial_other_assets
                  - self.initial_debt - self.facts["minority"])
        return [(nopat / base["wacc"] + bridge) / self.shares
                for nopat, base in zip(self.policy["current_platform_nopat_range"], (self.low, self.high))]


def compact_path(path):
    rows = path["rows"]
    value = path["value"]
    return dict(value=value, year5_terminal_per_share=path["terminal"],
                distributions_per_share=path["distributions"], cost_equity=path["cost_equity"],
                wacc=path["wacc"], distribution_pv_per_share=path["payout_pv"],
                terminal_pv_per_share=path["terminal_pv"], terminal_pv_share=path["terminal_pv"]/value,
                steady_share_of_terminal_ev=path["terminal_mature_fraction"],
                equity_bridge_year5_bn=path["bridge"],
                normalized_common_profit_proxy_year1_year2_bn=[r["normalized_common_profit_proxy"] for r in rows[:2]],
                revenue_year5_bn=rows[-1]["revenue"], nopat_year5_bn=rows[-1]["nopat"],
                operating_capital_year1_year5_bn=[rows[i]["operating_capital"] for i in (0, 4)],
                nopat_year1_year5_bn=[rows[i]["nopat"] for i in (0, 4)],
                storage_gwh_year5=rows[-1]["storage_gwh"], storage_margin_year5=rows[-1]["effective_storage_margin"],
                trade_capital_year5_bn=rows[-1]["trade"], capex_sum_bn=sum(r["capex"] for r in rows),
                parent_cash_year5_bn=rows[-1]["parent"], retained_year5_bn=rows[-1]["retained"],
                new_debt_sum_bn=sum(r["parent_loan"]+r["group_loan"] for r in rows),
                fcff_bn=[r["fcff"] for r in rows])


def issuance_sensitivity(assumptions, equity_midpoint, shares):
    base_fraction = assumptions["base_new_fraction_of_post_issue_shares"]
    base_new = shares * base_fraction / (1 - base_fraction)
    max_new = base_new * (1 + assumptions["overallotment_fraction_of_base_issue"])
    return dict(base_new_shares_bn=base_new, max_new_shares_bn=max_new, max_post_shares_bn=shares+max_new,
                max_new_fraction_of_post_issue_shares=max_new/(shares+max_new),
                standalone_equity_value_per_share=equity_midpoint,
                value_by_net_proceeds_ratio=[
                    dict(net_proceeds_vs_standalone=ratio, net_proceeds_bn=max_new*equity_midpoint*ratio,
                         post_value_per_share=(shares*equity_midpoint+max_new*equity_midpoint*ratio)/(shares+max_new))
                    for ratio in assumptions["illustrative_net_proceeds_per_new_share_vs_standalone_value"]
                ])


def compute(inputs):
    model = Model(inputs)
    shock = inputs["shocks"]
    paths = {
        "structural_bear": model.run(model.mid, shock["structural_bear"]),
        "cyclical_bear": model.run(model.low, shock["cyclical_bear"]),
        "base_low": model.run(model.low),
        "base_high": model.run(model.high),
        "bull": model.run(model.high, shock["bull"]),
    }
    for path in paths.values():
        assert isclose(sum(path["bridge"].values()), path["terminal"] * model.shares, abs_tol=1e-8)
        assert isclose(sum(pv_holder(path["distributions"], path["terminal"], path["cost_equity"])),
                       path["value"], abs_tol=1e-10)
    values = [p["value"] for p in paths.values()]
    assert sorted(values) == values and values[0] >= 0, values
    low, high = paths["base_low"], paths["base_high"]
    assert all(isclose(model.payout[i], p["distributions"][i], abs_tol=1e-10)
               for p in (low, high) for i in range(5))
    assert isclose(continuing_value(10., 40., .10, [0.] * 5, .12, 0., .10)[0], 100.)
    assert isclose(continuing_value(10., 100., .10, [], .12, .02, .10)[0], 102.)
    assert isclose(sum(pv_holder([10.], 100., .10)), 100.)

    sessions = inputs["liquidity"]["sessions"]
    dates = [date.fromisoformat(d) for d, _ in sessions]
    assert len(set(dates)) == 20 and dates == sorted(dates) and all(d.weekday() < 5 for d in dates)
    assert all(amount > 0 for _, amount in sessions)
    assert all((dates[i] - dates[i-1]).days == (3 if dates[i].weekday() == 0 else 1)
               for i in range(1, len(dates)))
    liquidity = dict(source=inputs["liquidity"]["source"], first_date=sessions[0][0], last_date=sessions[-1][0],
                     sessions=len(sessions), average_cny_100m=sum(amount for _, amount in sessions)/len(sessions))
    pub = inputs["public_expectations"]
    nowcast = [model.facts["ytd_parent_profit"] + revenue * rate for revenue, rate
               in zip(pub["own_q4_revenue_range_bn"], pub["own_q4_parent_profit_margin"])]
    scenario_anchors = {name: round(p["value"], 2) for name, p in paths.items()}
    return_model = dict(
        schema_version=1, method="annual_common_equity_irr_v1", currency="CNY",
        model_as_of=inputs["metadata"]["information_cutoff"], base_case_distributions_per_share=model.payout,
        base_case_terminal_equity_value_range_per_share={"year_5":{"low":round(low["terminal"], 4),
                                                                   "high":round(high["terminal"], 4)}})
    policy = model.policy
    output = {
        **inputs["metadata"], "issued_shares_bn":model.shares,
        "value_range":{"currency":"CNY","low":scenario_anchors["base_low"],"high":scenario_anchors["base_high"]},
        "scenarios": {"currency": "CNY", **scenario_anchors, "horizon_note": '以同一20.732亿普通股测算人民币税前现值。短周期路径在第五年恢复基准低端经营能力，结构性路径持续承受份额、质保与账期恶化。各情景均独立推算第五年末剩余权益，基准两端共享五年现金分配。'},
        "return_model":return_model,
        "return_model_note": '五个完整年度每股税前分配为1.00／1.10／1.20／1.30／1.40元，基准两端分配相同。第五年末价值56.10—114.33元，按继续经营价值加分配后额外现金和金融投资净回收，扣跨境回收成本、金融债务和少数权利。分配受集团与母公司现金、法定留存和正常内部结算约束，承接半年末单体结构，起点母现金187.71亿元为估计。中期已付股利未重复计入，员工激励用途回购不构成净注销。',
        "valuation_note": '主方法将五年股东现金和第五年普通股权益折现，第6—10年继续投入相应固定资本与营运资本，再收敛至1.5%—2%的名义增长。基准低高端普通股折现率10.5%与9.5%，第五年税后经营利润约94与156亿元。辅助方法按现有平台80—100亿元正常税后经营利润资本化，约42.58—57.58元。高端要求储能扩量和毛利修复同时兑现。',
        "paths":{name:compact_path(p) for name, p in paths.items()},
        "opening_bridge_bn":dict(
            cash_and_liquid_assets=model.initial_cash, parent_cash=model.initial_parent_cash,
            parent_retained=model.initial_parent_retained, financial_debt=model.initial_debt,
            minority=model.facts["minority"], other_financial_assets_net=model.initial_other_assets,
            trade_capital=model.initial_trade, fixed_assets=model.initial_fixed),
        "crosscheck_value_per_share":model.auxiliary(),
        "issuance_sensitivity":issuance_sensitivity(inputs["issuance_sensitivity"], (low["value"]+high["value"])/2, model.shares),
        "extra_warranty_cost_1pct_of_storage_sales_base_cases":[
            model.run(p, extra_warranty_to_storage=policy["extra_warranty_sensitivity_of_storage_sales"])["value"]
            for p in (model.low, model.high)],
        "extra_parent_settlement_8bn_mid_distributions":model.run(
            model.mid, extra_parent_settlement=policy["extra_parent_settlement_case"]
        )["distributions"],
        "own_fy2026_profit_nowcast_bn":nowcast, "liquidity":liquidity,
        "check":"cash, debt, legal reserves, scenario order and hand-calculated cases passed",
    }
    return output, paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path(__file__).with_name("2026-Q3-input.json"))
    parser.add_argument("--output",type=Path)
    parser.add_argument("--full-output",type=Path,help="可选：保存含逐年现金流的审计明细")
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    output, detail = compute(data)
    if args.full_output:
        args.full_output.write_text(json.dumps(detail, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    result = json.dumps(output, ensure_ascii=False, indent=2)+"\n"
    if args.output:
        args.output.write_text(result, encoding="utf-8")
    else:
        print(result, end="")


if __name__ == "__main__":
    main()
