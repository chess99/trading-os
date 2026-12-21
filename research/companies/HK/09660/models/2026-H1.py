"""地平线 2026-H1。运行 python 2026-H1.py，在同目录按输入重建简明结果。"""

import json
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve()
sys.path.insert(0, str(next(p for p in HERE.parents if (p / "research/kernels").is_dir())))
from research.kernels.primitives import (  # noqa: E402
    SCENARIO_NAMES,
    audit_discount_rate,
    cents,
    diluted_shares,
    gordon_terminal_value,
    present_value,
)


def operating(units, asp, gm, license_sales, license_gm, expenses, tax, credit=0):
    product = units * asp / 100
    revenue = product + license_sales
    ebit = product * gm + license_sales * license_gm - expenses - revenue * credit
    return revenue, ebit - max(0, ebit) * tax


def finance(open_cash, flows, hurdle):
    """按年末缺口筹入普通股资金，按新股东所需回报倒推其占用的第五年权益。"""
    assert open_cash >= 0
    cash = open_cash
    injections = []
    for flow in flows:
        gap = max(0, -cash - flow)
        injections.append(gap)
        cash += flow + gap
        assert cash >= -1e-9
    required = sum(g * (1 + hurdle) ** i for i, g in enumerate(reversed(injections)))
    assert math.isclose(open_cash + sum(flows) + sum(injections), cash, abs_tol=1e-8)
    return cash, injections, required


def transition(sales, profit, path, common, rate):
    """2031年末经营价值。过渡期利润率逐年收敛，营运资本和净长期投入随新增收入计提。"""
    growth = path["transition_sales_growth"]
    assert len(growth) == 5
    start_sales = sales
    start_profit = max(0, profit)
    start = start_profit / sales
    reinvest = path["nwc"] + common["transition_net_capex_per_incremental_sales"]
    cash_flows = []
    for year, g in enumerate(growth, 1):
        incremental = sales * g
        sales += incremental
        margin = start + (path["margin_2036"] - start) * year / len(growth)
        profit = sales * margin
        cash_flows.append(profit - incremental * reinvest)
    tail = common["tail_growth"]
    steady = gordon_terminal_value(profit * (1 + tail), tail, common["tail_roic"], rate)
    ev_2031 = present_value(cash_flows, steady, rate)
    incremental_capital = (sales - start_sales) * reinvest
    transition_roic = (
        (profit - start_profit) / incremental_capital if incremental_capital > 0 else None
    )
    steady_pv_2031 = steady / ((1 + rate) ** len(growth))
    terminal_pv_share = (steady_pv_2031 / ev_2031) if ev_2031 > 0 else None
    return ev_2031, sales, profit, transition_roic, terminal_pv_share


def run(d, path, convert=False, discount_shift=0):
    c, f = d["common"], d["facts"]
    rate = d["discount_rate"] + discount_shift
    assert f["a"] + f["b"] == f["h1_total"] + f["cariad_new"]
    assert int(f["cb_face_usd"] * 1e8 * f["cb_fx"] / f["cb_strike"]) == f["cb_shares"]
    shares = (
        diluted_shares(
            f["a"] + f["b"],
            f["treasury"],
            option_net_shares=f["new_awards"],
            convertible_shares=f["cb_shares"] if convert else 0,
        )
        / 1e8
    )
    scale = shares * f["cny_per_hkd"]
    funds = (
        f["cash"]
        + f["term"]
        - f["loans"]
        - f["jv_due"]
        + (f["cb_proceeds_usd"] - f["cariad_paid_usd"] - (0 if convert else f["cb_face_usd"]))
        * f["cny_per_usd"]
    )
    h2_sales, h2_op = operating(
        c["h2_units"],
        c["h2_asp"],
        c["h2_product_margin"],
        c["h2_license"],
        c["h2_license_margin"],
        c["h2_expense"],
        c["tax"],
    )
    h2_flow = h2_op - c["h2_net_capex"] - c["h2_nwc"]
    available = funds + h2_flow - c["reserve"]
    last_sales = c["h1_sales"] + h2_sales
    revenue, profits, wc, flows = [], [], [], []
    for i in range(5):
        sales, nopat = operating(
            path["units"][i],
            path["asp"][i],
            path["gm"][i],
            path["license"][i],
            path["license_gm"],
            path["rd"][i] + path["sga"][i],
            c["tax"],
            path["credit"],
        )
        # 仅为增量销售备货、垫资。旧项目退坡时不默认回收既有款项。
        wc.append(max(0, sales - last_sales) * path["nwc"])
        flows.append(nopat - path["net_capex"][i] - wc[i])
        revenue.append(sales)
        profits.append(nopat)
        last_sales = sales
    assert c["maintenance"][0] + path["net_capex"][0] >= f["contracted_capex"]
    assert path["rd"][0] > f["contracted_opex"]
    # 上市及非上市组合分别于第一、三年末按情景净价出售，之后不再列入终值。
    net = flows.copy()
    net[0] += f["listed"] * path["listed_recovery"]
    net[2] += f["private"] * path["private_recovery"]
    cash, issues, claim = finance(available, net, path["financing"])
    released = cash * c["cash_release_factor"] * c["upstream_transfer_ratio"]
    operating_value = max(0, profits[-1]) * path["multiple"]
    equity = operating_value + released + path.get("associate_net_exit", 0)
    retained = max(0, equity - claim)
    fraction = retained / equity if equity > 0 else 0
    if fraction:
        assert math.isclose(equity / (shares / fraction), retained / shares)
    # 辅法固定相同的模拟增发股数及售资回款，以相同股份口径检验经营终值。
    alt, sales_2036, profit_2036, transition_roic, terminal_pv_share = transition(
        revenue[-1], profits[-1], path, c, rate
    )
    secondary_equity_y5 = alt + released + path.get("associate_net_exit", 0)
    secondary = secondary_equity_y5 * fraction / scale
    post_2036_equity_share = (
        (terminal_pv_share * alt / secondary_equity_y5)
        if terminal_pv_share is not None and secondary_equity_y5 > 0
        else None
    )
    y5 = retained / scale
    return {
        "pv": present_value([0] * 5, y5, rate),
        "y5": y5,
        "secondary_pv": present_value([0] * 5, secondary, rate),
        "secondary_ev": alt,
        "secondary_multiple": alt / profits[-1] if profits[-1] > 0 else None,
        "sales_2036": sales_2036,
        "nopat_2036": profit_2036,
        "transition_incremental_roic": transition_roic,
        "tail_roic": c["tail_roic"],
        "post_2036_terminal_pv_share": terminal_pv_share,
        "post_2036_in_equity_pv_share": post_2036_equity_share,
        "existing_shares_100m": shares,
        "funds_before_h2": funds,
        "h2_flow": h2_flow,
        "available": available,
        "sales": revenue,
        "nopat": profits,
        "wc_add": wc,
        "fcf": flows,
        "issues": issues,
        "funding_claim": claim,
        "equity_y5": equity,
        "retained_fraction": fraction,
        "released": released,
        "post_financing_shares_100m": shares / fraction if fraction else None,
        "y1_oe": flows[0] / scale,
        "y5_oe": flows[-1] / scale,
    }


def build(d):
    assert operating(2, 500, 0.4, 10, 0.8, 2, 0.2) == (20, 8)
    # 手算期初1，首年支出3后补2，次年收4，新增股东所占终值为2.2。
    assert finance(1, [-3, 4], 0.1) == (4, [2, 0], 2.2)
    # 零增长、每年10亿元经营现金流，折现率10%，第五年末经营价值100亿元。
    flat = dict(transition_sales_growth=[0] * 5, margin_2036=0.1, nwc=0)
    no_growth = dict(d["common"], tail_growth=0)
    assert math.isclose(transition(100, 10, flat, no_growth, 0.1)[0], 100)
    cases = d["cases"]
    paths = {k: run(d, cases[k]) for k in SCENARIO_NAMES}
    scenario = {k: cents(p["pv"]) for k, p in paths.items()}
    assert list(scenario.values()) == sorted(scenario.values())
    assert min(scenario.values()) >= 0
    lower, upper = paths["base_low"], paths["base_high"]
    assert 0 < lower["y5"] <= upper["y5"]
    assert lower["secondary_pv"] <= upper["secondary_pv"]
    assert d["common"]["tail_roic"] <= 0.25
    for key in ("base_low", "base_high"):
        share = paths[key]["post_2036_terminal_pv_share"]
        assert share is not None and 0 <= share <= 1
    # 额外条件用于展示复用程度和成熟时间的影响，不参与基准加权。
    conditional = {}
    for name, path in d["conditional"].items():
        result = run(d, path)
        conditional[name] = {
            key: result[key]
            for key in (
                "sales",
                "nopat",
                "fcf",
                "released",
                "funding_claim",
                "pv",
                "secondary_multiple",
                "secondary_pv",
                "sales_2036",
                "nopat_2036",
                "transition_incremental_roic",
                "tail_roic",
                "post_2036_terminal_pv_share",
                "post_2036_in_equity_pv_share",
            )
        }
    early = d["conditional"]["early_scale"]
    stress = d["platform_multiple_stress"]
    platform = run(d, dict(early, multiple=stress))
    conditional["platform_multiple_only_hkd"] = platform["pv"]
    # 固定收入和投入，现金流对终点利润率为线性关系，求支撑远期倍数的必要利润率。
    m0 = early["margin_2036"]
    k0 = platform["secondary_multiple"]
    k1 = run(d, dict(early, margin_2036=m0 + 0.01))["secondary_multiple"]
    required = m0 + (stress - k0) * 0.01 / (k1 - k0)
    assert math.isclose(run(d, dict(early, margin_2036=required))["secondary_multiple"], stress)
    conditional["platform_required_margin_2036"] = required
    rating = audit_discount_rate(
        d["discount_rate"], d["discount_rate"], **d["discount_rate_context"]
    )
    sensitivity = {}
    for key in ["base_low", "base_high"]:
        p = cases[key]
        sensitivity[key] = {
            "prior_multiple": run(d, dict(p, multiple=d["prior_multiples"][key]))["pv"],
            "d_robotics_exit_y5": run(
                d, dict(p, associate_net_exit=d["facts"]["d_robotics_deconsolidation_fv"])
            )["pv"],
            "flat_product_yield": run(d, dict(p, asp=[417] * 5))["pv"],
            "units_minus_20pct": run(d, dict(p, units=[s * 0.8 for s in p["units"]]))["pv"],
            "all_convert": run(d, p, True)["pv"],
            "license_minus_15pct": run(d, dict(p, license=[s * 0.85 for s in p["license"]]))["pv"],
            "rd_plus_10pct": run(d, dict(p, rd=[s * 1.1 for s in p["rd"]]))["pv"],
            "nwc_50pct": run(d, dict(p, nwc=0.5))["pv"],
            "gm_minus_3pp": run(d, dict(p, gm=[s - 0.03 for s in p["gm"]]))["pv"],
            "gm_plus_3pp": run(d, dict(p, gm=[s + 0.03 for s in p["gm"]]))["pv"],
            "license_plus_15pct": run(d, dict(p, license=[s * 1.15 for s in p["license"]]))["pv"],
            "rate_plus_1pp": run(d, p, discount_shift=0.01)["pv"],
            "no_private_sale": run(d, dict(p, private_recovery=0))["pv"],
        }
    return {
        "symbol": d["symbol"],
        "report_period": d["report_period"],
        "information_cutoff": d["information_cutoff"],
        "return_model_note": d["return_model_note"],
        "valuation_note": d["valuation_note"],
        "capital_return_profile": d["capital_return_profile"],
        "value_range": {
            "low": scenario["base_low"],
            "high": scenario["base_high"],
            "currency": "HKD",
        },
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "HKD",
            "model_as_of": d["information_cutoff"],
            "base_case_distributions_per_share": [0] * 5,
            "base_case_terminal_equity_value_range_per_share": {
                "year_5": {"low": cents(lower["y5"]), "high": cents(upper["y5"])}
            },
        },
        "scenarios": dict(
            scenario,
            currency="HKD",
            horizon_note="按2031年税后经营利润、净现金与增资后老股东份额估算，统一折回资料截止日。",
        ),
        "diagnostics": {
            "discount_rate_audit": rating,
            "owner_earnings_audit": {
                "currency": "HKD",
                "basis": "基准下沿，未确认可分拆扩产，按全部投入计。",
                "y1_owner_earnings_per_share": lower["y1_oe"],
                "y5_owner_earnings_per_share": lower["y5_oe"],
                "y1_fcff_per_share": lower["y1_oe"],
                "y1_dps": 0,
                "growth_capex_share": 0,
                "distributable_vs_owner_earnings_ratio": None,
            },
            "cash_release_audit": {
                "cash_release_factor": d["common"]["cash_release_factor"],
                "upstream_transfer_ratio": d["common"]["upstream_transfer_ratio"],
                "note": d["common"]["cash_release_note"],
            },
            "paths": paths,
            "conditional": conditional,
            "sensitivity_hkd": sensitivity,
            "note": (
                "所有者盈余按既有摊薄股本列示，以现金等价薪酬计新授激励。"
                "新股东要求的终值若超过全部权益，旧股残余按零截断，无法依该条件续资。"
            ),
        },
    }


if __name__ == "__main__":
    result = build(
        json.loads(HERE.with_name(HERE.stem + "-input.json").read_text(encoding="utf-8"))
    )
    HERE.with_name(HERE.stem + "-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
