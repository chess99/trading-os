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
    dispatch_kernel,
    gordon_terminal_value,
    kernel_manifest_sha256,
    present_value,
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
    assert KERNEL_VERSION == "1.0.0"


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
