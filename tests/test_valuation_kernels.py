"""Tests for two-layer composable valuation kernels and isolated parallel verifier."""

from __future__ import annotations

import importlib.util
import json
import math
from pathlib import Path

import pytest

from research.kernels import (
    KERNEL_VERSION,
    assert_scenario_monotonicity,
    audit_discount_rate,
    dispatch_kernel,
    gordon_terminal_value,
    kernel_manifest_sha256,
    present_value,
    reference_discount_rate_band,
    two_stage_terminal_value,
)

ROOT = Path(__file__).resolve().parents[1]


def _base_dcf_input() -> dict:
    def make_path(rev_start: float, margin: float, rate: float, g: float, dps: float) -> dict:
        return {
            "discount_rate": rate,
            "tax_rate": 0.15,
            "revenues": [rev_start * (1.05**i) for i in range(5)],
            "operating_margins": [margin] * 5,
            "depreciation_amortization": [5.0] * 5,
            "maintenance_capex": [5.0] * 5,
            "expansion_capex": [2.0] * 5,
            "working_capital_change": [1.0] * 5,
            "net_borrowing": [0.0] * 5,
            "distributions_per_share": [dps] * 5,
            "terminal_growth": g,
            "terminal_roic": 0.18,
            "cash_release_factor": 1.0,
        }

    return {
        "kernel": "dividend_dcf_v1",
        "symbol": "CN:000001",
        "report_period": "2026-Q3",
        "information_cutoff": "2026-11-27T16:00:00+08:00",
        "currency": "CNY",
        "valuation_note": "采用现金流折现为主，正常化PE为辅。",
        "return_model_note": "五年每股现金分配加独立第五年终值。",
        "opening": {
            "diluted_shares": 100_000_000,
            "unrestricted_cash": 10.0,
            "parent_discretionary_cash": 10.0,
            "parent_retained_earnings": 50.0,
            "interest_bearing_debt": 0.0,
        },
        "assumptions": {
            "operating_cash_floor": 2.0,
            "alt_normalized_profit": 20.0,
            "alt_multiple": 15.0,
        },
        "paths": {
            "structural_bear": make_path(60.0, 0.12, 0.11, 0.01, 0.1),
            "cyclical_bear": make_path(80.0, 0.18, 0.105, 0.02, 0.2),
            "base_low": make_path(100.0, 0.22, 0.10, 0.025, 0.4),
            "base_high": make_path(110.0, 0.24, 0.095, 0.03, 0.4),
            "bull": make_path(125.0, 0.26, 0.09, 0.035, 0.5),
        },
    }


def test_primitives_and_two_stage_terminal_value():
    assert math.isclose(present_value([10.0], 100.0, 0.10), 100.0, rel_tol=1e-9)
    assert math.isclose(gordon_terminal_value(100.0, 0.0, 0.20, 0.10), 1000.0, rel_tol=1e-9)
    stage2 = two_stage_terminal_value(
        base_nopat=100.0,
        transition_growths=[0.10, 0.08, 0.05],
        transition_roics=[0.20, 0.20, 0.20],
        terminal_growth=0.02,
        terminal_roic=0.18,
        discount_rate=0.10,
    )
    assert stage2["terminal_value_at_horizon"] > gordon_terminal_value(102.0, 0.02, 0.18, 0.10)
    assert len(kernel_manifest_sha256()) == 64
    assert KERNEL_VERSION == "1.2.1"


def test_monotonicity_rejects_violations_without_sorting():
    with pytest.raises(ValueError, match="monotonicity"):
        assert_scenario_monotonicity(
            {
                "structural_bear": 10.0,
                "cyclical_bear": 8.0,
                "base_low": 12.0,
                "base_high": 14.0,
                "bull": 18.0,
            }
        )


def test_all_four_framework_runners():
    # 1. dividend_dcf_v1
    dcf_out = dispatch_kernel(_base_dcf_input())
    assert dcf_out["value_range"]["low"] < dcf_out["value_range"]["high"]
    assert dcf_out["diagnostics"]["hand_check_passed"] is True

    # 2. buyback_total_yield
    bb_in = {
        "kernel": "buyback_total_yield",
        "symbol": "HK:00700",
        "report_period": "2026-Q3",
        "information_cutoff": "2026-11-27T16:00:00+08:00",
        "currency": "HKD",
        "valuation_note": "净回购注销叠加现金股息总回报。",
        "return_model_note": "扣除SBC稀释后的净注销股本贡献。",
        "opening": {"diluted_shares": 100_000_000, "net_cash_and_investments": 20.0},
        "paths": {
            k: {
                "discount_rate": r,
                "owner_fcf": [v] * 5,
                "assumed_buyback_prices": [p] * 5,
                "terminal_growth": 0.03,
            }
            for k, r, v, p in [
                ("structural_bear", 0.11, 8.0, 120.0),
                ("cyclical_bear", 0.105, 11.0, 150.0),
                ("base_low", 0.10, 14.0, 180.0),
                ("base_high", 0.095, 16.0, 200.0),
                ("bull", 0.09, 20.0, 220.0),
            ]
        },
    }
    bb_out = dispatch_kernel(bb_in)
    assert bb_out["capital_return_profile"]["annual_net_buyback_per_share"] > 0

    # 3. growth_terminal_matrix
    gr_in = {
        "kernel": "growth_terminal_matrix",
        "symbol": "CN:688001",
        "report_period": "2026-Q3",
        "information_cutoff": "2026-11-27T16:00:00+08:00",
        "currency": "CNY",
        "valuation_note": "5年终态盈利能力矩阵折现。",
        "return_model_note": "处于重投扩产期，不构造五年现金分红表。",
        "opening": {"diluted_shares": 100_000_000, "net_cash": 5.0},
        "assumptions": {"emit_return_model": False},
        "paths": {
            k: {
                "discount_rate": r,
                "terminal_revenue": rev,
                "terminal_net_margin": m,
                "terminal_pe": pe,
                "cumulative_dilution_factor": 1.05,
                "cumulative_reinvestment_cash_deficit": 2.0,
            }
            for k, r, rev, m, pe in [
                ("structural_bear", 0.12, 40.0, 0.08, 12.0),
                ("cyclical_bear", 0.11, 60.0, 0.12, 16.0),
                ("base_low", 0.10, 80.0, 0.15, 20.0),
                ("base_high", 0.095, 95.0, 0.17, 22.0),
                ("bull", 0.09, 120.0, 0.20, 25.0),
            ]
        },
    }
    gr_out = dispatch_kernel(gr_in)
    assert gr_out["return_model"] is None
    assert gr_out["scenarios"]["bull"] > gr_out["value_range"]["high"]

    # 4. cyclical_cost_curve
    cyc_in = {
        "kernel": "cyclical_cost_curve",
        "symbol": "CN:601088",
        "report_period": "2026-Q3",
        "information_cutoff": "2026-11-27T16:00:00+08:00",
        "currency": "CNY",
        "valuation_note": "全周期成本曲线分位与有限资源折现。",
        "return_model_note": "按中枢商品价格下的自由现金流分红。",
        "opening": {
            "diluted_shares": 100_000_000,
            "net_cash": 10.0,
            "decommissioning_liability": 2.0,
        },
        "paths": {
            k: {
                "discount_rate": 0.10,
                "volumes": [10.0] * 5,
                "mid_cycle_prices": [p] * 5,
                "all_in_costs": [5.0] * 5,
                "sustaining_capex": [2.0] * 5,
                "remaining_resource_years": 10,
            }
            for k, p in [
                ("structural_bear", 6.5),
                ("cyclical_bear", 8.0),
                ("base_low", 10.0),
                ("base_high", 11.5),
                ("bull", 13.5),
            ]
        },
    }
    cyc_out = dispatch_kernel(cyc_in)
    assert cyc_out["value_range"]["low"] > 0


def test_ah_fx_adapter_and_parallel_isolated_verifier(tmp_path):
    # Setup isolated repo shape with A-share kernel model and HK ah_fx_adapter model
    period = "2026-Q3"
    a_models = tmp_path / "research/companies/CN/000333/models"
    h_models = tmp_path / "research/companies/HK/00300/models"
    a_reports = tmp_path / "research/companies/CN/000333/reports"
    h_reports = tmp_path / "research/companies/HK/00300/reports"
    for d in (a_models, h_models, a_reports, h_reports):
        d.mkdir(parents=True)

    bridge = tmp_path / "research/markets/ah-southbound-bridge.json"
    bridge.parent.mkdir(parents=True)
    bridge.write_text(
        json.dumps(
            {
                "ahPairs": [
                    {
                        "issuer": "CN:000333",
                        "aSymbol": "CN:000333",
                        "hSymbol": "HK:00300",
                        "sharesRatio": 1.0,
                        "southboundDividendTaxRate": 0.2,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    a_in = _base_dcf_input()
    a_in["symbol"] = "CN:000333"
    a_out = dispatch_kernel(a_in)
    (a_models / f"{period}-input.json").write_text(json.dumps(a_in), encoding="utf-8")
    (a_models / f"{period}-output.json").write_text(json.dumps(a_out), encoding="utf-8")
    thin_entry = (
        "from pathlib import Path\n"
        "from research.kernels import run_kernel_cli\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(run_kernel_cli(Path(__file__)))\n"
    )
    (a_models / f"{period}.py").write_text(thin_entry, encoding="utf-8")
    (a_reports / f"{period}.md").write_text("# A股报告\n", encoding="utf-8")

    # Copy kernels to tmp_path so local dispatch_kernel finds them during setup
    import shutil

    shutil.copytree(ROOT / "research/kernels", tmp_path / "research/kernels")

    h_in = {
        "kernel": "ah_fx_adapter",
        "symbol": "HK:00300",
        "issuer_model_symbol": "CN:000333",
        "report_period": period,
        "information_cutoff": a_in["information_cutoff"],
        "cny_per_hkd": 0.92,
        "currency": "HKD",
    }
    h_out = dispatch_kernel(h_in, root=tmp_path)
    assert math.isclose(
        h_out["value_range"]["low"], round(a_out["value_range"]["low"] / 0.92, 2), abs_tol=0.02
    )
    (h_models / f"{period}-input.json").write_text(json.dumps(h_in), encoding="utf-8")
    (h_models / f"{period}-output.json").write_text(json.dumps(h_out), encoding="utf-8")
    (h_models / f"{period}.py").write_text(thin_entry, encoding="utf-8")
    (h_reports / f"{period}.md").write_text("# H股报告\n", encoding="utf-8")

    cn_state = tmp_path / "coverage/cn-a/research_state.jsonl"
    hk_state = tmp_path / "coverage/hk/research_state.jsonl"
    cn_state.parent.mkdir(parents=True)
    hk_state.parent.mkdir(parents=True)
    cn_state.write_text(
        json.dumps(
            {
                "symbol": "CN:000333",
                "report_period": period,
                "basis_report_path": f"research/companies/CN/000333/reports/{period}.md",
                "value_range": a_out["value_range"],
                "return_model": a_out["return_model"],
                "return_model_note": a_out["return_model_note"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    hk_state.write_text(
        json.dumps(
            {
                "symbol": "HK:00300",
                "report_period": period,
                "basis_report_path": f"research/companies/HK/00300/reports/{period}.md",
                "value_range": h_out["value_range"],
                "return_model": h_out["return_model"],
                "return_model_note": h_out["return_model_note"],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    spec = importlib.util.spec_from_file_location(
        "parallel_verifier", ROOT / "scripts/verify-models.py"
    )
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    res = verifier.verify(tmp_path, period, recompute=True, workers=2)
    assert res["contract_checked"] == 2
    assert res["numeric_recomputed"] == 2
    assert res["failures"] == 0

    # Mismatched A/H information_cutoff must fail closed
    h_in["information_cutoff"] = "2026-12-01T16:00:00+08:00"
    with pytest.raises(ValueError, match="信息截止"):
        dispatch_kernel(h_in, root=tmp_path)


def test_growth_cash_is_retained_until_exit_and_distributions_are_paid_once():
    data = {
        "kernel": "growth_terminal_matrix",
        "symbol": "HK:09660",
        "report_period": "2026-H1",
        "information_cutoff": "2026-12-21T16:00:00+08:00",
        "currency": "HKD",
        "valuation_note": "test",
        "return_model_note": "test",
        "opening": {"diluted_shares": 160_000_000, "net_cash": 10},
        "assumptions": {"emit_return_model": True},
        "paths": {
            key: {
                "discount_rate": 0.10,
                "terminal_revenue": revenue,
                "terminal_net_margin": 0.20,
                "terminal_pe": 10,
                "cumulative_dilution_factor": 1.25,
                "cumulative_reinvestment_cash_deficit": 4,
                "distributions_per_share": [0, 0, 0, 1, 1],
            }
            for key, revenue in zip(
                ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"),
                (1, 5, 9, 11, 13),
                strict=True,
            )
        },
    }
    # 2 亿股，剩余净现金 10 - 4 - 2 × 2 = 2 亿元，经营价值 18 或 22 亿元。
    result = dispatch_kernel(data)
    rm = result["return_model"]
    assert rm["base_case_terminal_equity_value_range_per_share"]["year_5"] == {
        "low": 10,
        "high": 12,
    }
    for key, terminal in (("low", 10), ("high", 12)):
        assert result["value_range"][key] == round(1 / 1.1**4 + (1 + terminal) / 1.1**5, 2)
    assert result["diagnostics"]["owner_earnings_audit"]["y5_owner_earnings_per_share"] is None

    data["paths"]["base_low"]["terminal_excess_cash"] = 2
    with pytest.raises(ValueError, match="terminal_excess_cash"):
        dispatch_kernel(data)
    del data["opening"]["net_cash"]
    for path in data["paths"].values():
        del path["cumulative_reinvestment_cash_deficit"]
        path["terminal_excess_cash"] = 2
    assert dispatch_kernel(data)["return_model"] == rm
    data["paths"]["base_high"]["distributions_per_share"] = [0, 0, 0, 0, 1]
    with pytest.raises(ValueError, match="same distributions_per_share"):
        dispatch_kernel(data)


def test_kernel_rejects_unfunded_cash_deficit_and_horizon_mismatch():
    bad_dcf = _base_dcf_input()
    bad_dcf["paths"]["base_low"]["expansion_capex"] = [500.0] * 5
    with pytest.raises(ValueError, match="unfunded cash deficit"):
        dispatch_kernel(bad_dcf)

    bad_growth = {
        "kernel": "growth_terminal_matrix",
        "symbol": "CN:688001",
        "report_period": "2026-Q3",
        "information_cutoff": "2026-11-27T16:00:00+08:00",
        "currency": "CNY",
        "valuation_note": "test",
        "return_model_note": "test",
        "opening": {"diluted_shares": 100_000_000},
        "assumptions": {"emit_return_model": True},
        "paths": {
            k: {
                "terminal_year": 3,
                "discount_rate": 0.10,
                "terminal_revenue": r,
                "terminal_net_margin": 0.15,
                "terminal_pe": 20.0,
                "distributions_per_share": [0.0] * 5,
            }
            for k, r in [
                ("structural_bear", 40.0),
                ("cyclical_bear", 60.0),
                ("base_low", 80.0),
                ("base_high", 95.0),
                ("bull", 120.0),
            ]
        },
    }
    with pytest.raises(ValueError, match="terminal_year == 5"):
        dispatch_kernel(bad_growth)


def test_discount_rate_reference_band_and_audit():
    cny_a_low = reference_discount_rate_band("CNY", "A", "low")
    hkd_a_low = reference_discount_rate_band("HKD", "A", "low")
    assert cny_a_low["rf_anchor"] == 0.025
    assert hkd_a_low["rf_anchor"] == 0.040
    assert cny_a_low["low"] == 0.07 and cny_a_low["high"] == 0.08
    assert hkd_a_low["low"] == 0.085 and hkd_a_low["high"] == 0.095

    # Financial leverage floor applies even when business_quality == "A"
    bank_a_low = reference_discount_rate_band("CNY", "A", "low", industry_topic="banking")
    assert bank_a_low["leverage_adjusted"] is True
    assert bank_a_low["low"] == 0.085 and bank_a_low["high"] == 0.10

    within = audit_discount_rate(0.085, 0.095, currency="CNY", business_quality="A", downside_risk="low")
    assert within["status"] == "within_band"
    assert within["deviation_bps"] <= 150.0

    outside = audit_discount_rate(0.115, 0.125, currency="CNY", business_quality="A", downside_risk="low")
    assert outside["status"] == "outside_band"
    assert outside["deviation_bps"] == 450.0

    explained = audit_discount_rate(
        0.115,
        0.125,
        currency="CNY",
        business_quality="A",
        downside_risk="low",
        discount_rate_note="境外高利率负债与扩张资本成本较高。",
    )
    assert explained["status"] == "explained_deviation"
    assert explained["deviation_bps"] == 450.0

    unclassified = audit_discount_rate(0.09, 0.10, currency="CNY")
    assert unclassified["status"] == "unclassified"
    assert unclassified["currency"] == "CNY"

    # Non-finite discount rates must fail closed, and unrounded 150.49 bps must exceed 150 bps band
    with pytest.raises(ValueError, match="finite"):
        audit_discount_rate(float("nan"), 0.10, currency="CNY", business_quality="A", downside_risk="low")
    edge_out = audit_discount_rate(
        0.08, 0.095049, currency="CNY", business_quality="A", downside_risk="low"
    )
    assert edge_out["status"] == "outside_band"
    assert edge_out["deviation_bps"] > 150.0


def test_parent_retained_earnings_rollover_and_owner_earnings_audit(tmp_path):
    # Explicit tight opening parent_retained_earnings (0.5) should roll in annual profits after statutory reserve
    dcf = _base_dcf_input()
    dcf["opening"]["parent_retained_earnings"] = 0.5
    dcf["opening"]["unrestricted_cash"] = 30.0
    dcf["opening"]["parent_discretionary_cash"] = 30.0
    dcf["assumptions"]["statutory_reserve_rate"] = 0.10
    dcf["assumptions"]["parent_profit_share"] = 1.0
    dcf["discount_rate_context"] = {
        "business_quality": "A",
        "downside_risk": "low",
        "industry_topic": "machinery-automation-services",
    }
    for k in ("base_low", "base_high"):
        dcf["paths"][k]["distributions_per_share"] = [0.15] * 5
    out = dispatch_kernel(dcf)
    # 5 years * 0.15 * 1e8 / 1e8 = 0.75 > 0.5 opening, only possible because annual profit rolls in
    assert sum(out["return_model"]["base_case_distributions_per_share"]) > 0.5
    oe = out["diagnostics"]["owner_earnings_audit"]
    assert oe["y1_owner_earnings_per_share"] > oe["y1_fcff_per_share"]
    assert math.isclose(oe["growth_capex_share"], 10.0 / 35.0, abs_tol=1e-4)
    assert out["diagnostics"]["discount_rate_audit"]["status"] == "outside_band"

    # Buyback runner with explicit expansion_capex split
    bb_in = {
        "kernel": "buyback_total_yield",
        "symbol": "HK:00700",
        "report_period": "2026-Q3",
        "information_cutoff": "2026-11-27T16:00:00+08:00",
        "currency": "HKD",
        "valuation_note": "净回购叠加分红",
        "return_model_note": "扣SBC净注销",
        "discount_rate_context": {"business_quality": "A", "downside_risk": "medium"},
        "opening": {"diluted_shares": 100_000_000, "net_cash_and_investments": 20.0},
        "paths": {
            k: {
                "discount_rate": r,
                "owner_fcf": [v] * 5,
                "maintenance_capex": [2.0] * 5,
                "expansion_capex": [6.0] * 5,
                "assumed_buyback_prices": [p] * 5,
                "terminal_growth": 0.03,
            }
            for k, r, v, p in [
                ("structural_bear", 0.115, 8.0, 120.0),
                ("cyclical_bear", 0.11, 11.0, 150.0),
                ("base_low", 0.105, 14.0, 180.0),
                ("base_high", 0.095, 16.0, 200.0),
                ("bull", 0.09, 20.0, 220.0),
            ]
        },
    }
    bb_out = dispatch_kernel(bb_in)
    assert bb_out["diagnostics"]["owner_earnings_audit"]["y1_owner_earnings_per_share"] == 20.0
    assert bb_out["diagnostics"]["owner_earnings_audit"]["growth_capex_share"] == 0.75
    assert bb_out["diagnostics"]["discount_rate_audit"]["status"] == "within_band"


def test_parent_cumulative_deficit_blocks_dividends_until_recovered():
    dcf = _base_dcf_input()
    dcf["opening"]["parent_retained_earnings"] = -3.0
    dcf["opening"]["unrestricted_cash"] = 30.0
    dcf["opening"]["parent_discretionary_cash"] = 30.0
    for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"):
        dcf["paths"][k]["revenues"] = [10.0] * 5
        dcf["paths"][k]["operating_margins"] = [0.15] * 5  # ~1.275/yr after 15% tax -> takes >2 yrs to cover -3.0
        dcf["paths"][k]["depreciation_amortization"] = [2.0] * 5
        dcf["paths"][k]["maintenance_capex"] = [1.0] * 5
        dcf["paths"][k]["expansion_capex"] = [0.0] * 5
        dcf["paths"][k]["working_capital_change"] = [0.0] * 5
        dcf["paths"][k]["distributions_per_share"] = [0.02] * 5
    out = dispatch_kernel(dcf)
    dists = out["return_model"]["base_case_distributions_per_share"]
    assert dists[0] == 0.0 and dists[1] == 0.0 and dists[2] > 0.0

    # Loss year must reduce positive retained earnings rather than being ignored
    dcf2 = _base_dcf_input()
    dcf2["opening"]["parent_retained_earnings"] = 2.0
    dcf2["opening"]["unrestricted_cash"] = 50.0
    dcf2["opening"]["parent_discretionary_cash"] = 50.0
    for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"):
        dcf2["paths"][k]["revenues"] = [20.0, 20.0, 20.0, 20.0, 20.0]
        dcf2["paths"][k]["operating_margins"] = [-0.075, 0.05, 0.05, 0.05, 0.05]  # Y1 profit = -1.5 -> retained 0.5
        dcf2["paths"][k]["depreciation_amortization"] = [5.0] * 5
        dcf2["paths"][k]["maintenance_capex"] = [1.0] * 5
        dcf2["paths"][k]["expansion_capex"] = [0.0] * 5
        dcf2["paths"][k]["working_capital_change"] = [0.0] * 5
        dcf2["paths"][k]["distributions_per_share"] = [1.0] * 5  # requires 1.0/yr with 1.0*unit_mult shares
    out2 = dispatch_kernel(dcf2)
    # In Y1, ebit = -1.5 -> owner_profit = -1.5 * (1 - 0.15) = -1.275 -> retained = 2.0 - 1.275 = 0.725
    assert math.isclose(out2["return_model"]["base_case_distributions_per_share"][0], 0.725, abs_tol=1e-4)
