"""Tests for hybrid report compiler, local preflight gate, and candidate packing."""

from __future__ import annotations

import json
from pathlib import Path

from trading_os.delivery import run_preflight
from trading_os.research_assets.research_flow import (
    PERIODIC_TRIGGER,
    CompanyRef,
    ResearchFlow,
    ResearchRequest,
)

AT = "2026-11-27T16:00:00+08:00"
SPEC_REV = "baa121150c79c5f26a7e44116f21d65898eca901"


def _setup_repo(root: Path) -> tuple[ResearchFlow, str, str | None]:
    reg = root / "research/standards/registry.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "active_standard": "owner-value-1.1",
                "standards": [
                    {"id": "owner-value-1.1", "status": "released", "spec_revision": SPEC_REV}
                ],
            }
        ),
        encoding="utf-8",
    )
    import shutil

    src_kernels = Path(__file__).resolve().parents[1] / "research/kernels"
    shutil.copytree(src_kernels, root / "research/kernels")

    flow = ResearchFlow(root)
    flow.register_universe([CompanyRef("CN:000001", "示例制造")], at=AT)
    batch = flow.enqueue_research(
        [ResearchRequest("CN:000001", "完成Q3研究")],
        report_period="2026-Q3",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    )
    task = flow.start_task(batch.enqueued_tasks[0].task_id, at=AT)
    return flow, task.task_id, task.lease_id


def _write_hybrid_work_dir(
    work: Path, *, url: str = "https://static.cninfo.com.cn/q3.pdf", extra_prose: str = ""
) -> None:
    work.mkdir(parents=True, exist_ok=True)
    (work / "dossier-facts.json").write_text(
        json.dumps({"registered_urls": ["https://static.cninfo.com.cn/q3.pdf"]}),
        encoding="utf-8",
    )

    def make_path(rev: float, margin: float, rate: float, g: float, dps: float) -> dict:
        return {
            "discount_rate": rate,
            "tax_rate": 0.15,
            "revenues": [rev * (1.05**i) for i in range(5)],
            "operating_margins": [margin] * 5,
            "depreciation_amortization": [5.0] * 5,
            "maintenance_capex": [5.0] * 5,
            "expansion_capex": [2.0] * 5,
            "working_capital_change": [1.0] * 5,
            "net_borrowing": [0.0] * 5,
            "distributions_per_share": [dps] * 5,
            "terminal_growth": g,
            "terminal_roic": 0.18,
        }

    (work / "2026-Q3-input.json").write_text(
        json.dumps(
            {
                "kernel": "dividend_dcf_v1",
                "symbol": "CN:000001",
                "report_period": "2026-Q3",
                "information_cutoff": AT,
                "currency": "CNY",
                "valuation_note": "方法一现金流折现为主，方法二正常化PE为辅。",
                "return_model_note": "五年分红及独立第五年终值。",
                "opening": {"diluted_shares": 100_000_000, "unrestricted_cash": 10.0},
                "paths": {
                    "structural_bear": make_path(60.0, 0.12, 0.11, 0.01, 0.1),
                    "cyclical_bear": make_path(80.0, 0.18, 0.105, 0.02, 0.2),
                    "base_low": make_path(100.0, 0.22, 0.10, 0.025, 0.4),
                    "base_high": make_path(110.0, 0.24, 0.095, 0.03, 0.4),
                    "bull": make_path(125.0, 0.26, 0.09, 0.035, 0.5),
                },
            }
        ),
        encoding="utf-8",
    )

    (work / "meta.json").write_text(
        json.dumps(
            {
                "symbol": "CN:000001",
                "name": "示例制造",
                "outcome": "covered",
                "report_period": "2026-Q3",
                "information_cutoff": AT,
                "summary": "客户粘性与良率优势支撑长期回报。",
                "key_logic": ["工艺良率领先同行3个百分点"],
                "risks": ["扩产资本开支超预算"],
                "decision_profile": {
                    "track": "compounder",
                    "valuation_framework": "dividend_dcf_v1",
                    "industry_topic": "machinery-automation-services",
                    "business_quality": "A",
                    "capital_allocation": "high",
                    "predictability": "medium",
                    "downside_risk": "low",
                    "exposure_tags": ["制造出海"],
                    "thesis_breakers": ["连续两个季度毛利率低于15%"],
                    "variant_view": "市场担心折旧拖累，实际新品爬坡对冲了成本。",
                },
                "capital_return_profile": {
                    "annual_net_buyback_per_share": 0.0,
                    "southbound_dividend_tax_rate": None,
                    "note": "A股满一年股息免税。",
                },
                "source_urls": [url],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    (work / "narrative.md").write_text(
        "# 示例制造：工艺复用支撑长期回报\n\n"
        "{{meta:header}}\n\n"
        "## 一句话结论\n\n"
        "公司依靠工艺良率留住核心客户。{{value_range_phrase}}。\n\n"
        "## 财务质量与季报承接\n\n"
        "Q3 承接半年报已核实资产与权益结构，经营现金流与利润匹配。\n\n"
        f"{extra_prose}\n\n"
        "## 估值与四情景\n\n"
        "方法一为自由现金流折现，作为核心方法；方法二为正常化盈利倍数，作为辅助检验。\n\n"
        "{{table:scenarios}}\n\n"
        "### 基准持有人回报模型输入\n\n"
        "{{table:return_model}}\n\n"
        "## 风险\n\n"
        "行业扩产导致产能利用率下滑。\n\n"
        "## 来源\n\n"
        "{{table:sources}}\n",
        encoding="utf-8",
    )


def test_hybrid_compile_preflight_pack_and_flow_accept(tmp_path):
    flow, task_id, lease_id = _setup_repo(tmp_path)
    work = tmp_path / "work/000001"
    _write_hybrid_work_dir(work)

    report = run_preflight(
        tmp_path,
        work,
        task_id=task_id,
        lease_id=lease_id,
        at=AT,
        pack=True,
        strict_urls=True,
    )
    assert report["ok"] is True, report["errors"]
    assert (work / "2026-Q3.py").is_file()
    assert (work / "2026-Q3-output.json").is_file()
    assert (work / "ic-packet.md").is_file()
    assert "首次覆盖" in (work / "ic-packet.md").read_text()
    assert (work / "candidate.json").is_file()

    cand = json.loads((work / "candidate.json").read_text(encoding="utf-8"))
    assert cand["lease_id"] == lease_id
    # Feed packed candidate directly through official CLI complete
    from trading_os.cli import main

    exit_code = main(
        ["--root", str(tmp_path), "research", "complete", "--input", str(work / "candidate.json")]
    )
    assert exit_code == 0
    assert flow.status().covered == 1


def test_preflight_catches_unregistered_urls_and_pseudo_precision(tmp_path):
    _setup_repo(tmp_path)
    work = tmp_path / "work/000001"
    _write_hybrid_work_dir(
        work,
        url="https://fake-hallucinated-url.example.com/nope.pdf",
        extra_prose="测算单件成本为 12.3456789 元。",
    )
    report = run_preflight(tmp_path, work, pack=True, strict_urls=True)
    assert report["ok"] is False
    assert any("Vault 登记" in e for e in report["errors"])
    assert any("伪精确" in w for w in report["warnings"])
    assert not (work / "candidate.json").exists()


def test_preflight_clears_stale_candidate_and_rejects_missing_model_files(tmp_path):
    _setup_repo(tmp_path)
    work = tmp_path / "work/000001"
    _write_hybrid_work_dir(work)
    # First run succeeds and writes candidate.json
    ok_rep = run_preflight(tmp_path, work, pack=True, strict_urls=True)
    assert ok_rep["ok"] is True
    assert (work / "candidate.json").is_file()

    # Remove model files and try to inject value_range via meta.json -> MUST FAIL & delete stale candidate
    (work / "2026-Q3.py").unlink()
    (work / "2026-Q3-input.json").unlink()
    (work / "2026-Q3-output.json").unlink()
    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    meta["value_range"] = {"low": 10.0, "high": 14.0, "currency": "CNY"}
    (work / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    fail_rep = run_preflight(tmp_path, work, pack=True, strict_urls=True)
    assert fail_rep["ok"] is False
    assert not (work / "candidate.json").exists()


def test_preflight_checks_standalone_model_before_meta_merge(tmp_path):
    _setup_repo(tmp_path)
    work = tmp_path / "work/000001"
    _write_hybrid_work_dir(work)
    assert run_preflight(tmp_path, work, pack=True)["ok"]
    meta_file = work / "meta.json"
    meta = json.loads(meta_file.read_text())
    meta["return_model_note"] = "仅写在元数据中的说明"
    meta_file.write_text(json.dumps(meta))
    output = work / "2026-Q3-output.json"
    saved = json.loads(output.read_text())
    saved.update(symbol="CN:000002", report_period="2026-H1")
    del saved["return_model_note"], saved["return_model"]
    output.write_text(json.dumps(saved))
    result = run_preflight(tmp_path, work, pack=True, recompute=False)
    assert not result["ok"] and not (work / "candidate.json").exists()
    for key in ("symbol", "report_period", "return_model_note", "return_model，"):
        assert any(key in e for e in result["errors"])


def test_preflight_1_2_governance_warnings_owner_earnings_table_and_spec_rev(tmp_path):
    _flow, task_id, lease_id = _setup_repo(tmp_path)
    work = tmp_path / "work/000001"
    _write_hybrid_work_dir(
        work,
        extra_prose="### 所有者盈余对照\n\n{{table:owner_earnings}}\n",
    )
    (work / "task.json").write_text(
        json.dumps(
            {
                "task_id": task_id,
                "lease_id": lease_id,
                "expected_spec_revision": SPEC_REV,
            }
        ),
        encoding="utf-8",
    )
    # Trigger all 3 governance warnings:
    # 1) Discount rate outside CNY A+low band (0.07..0.08 + 150bps -> >0.095, use 0.12)
    # 2) growth_capex_share >= 0.40 on dividend_dcf_v1 + net buyback > 25% y1_dps
    # 3) cash_release_factor < 0.85 on capital_allocation == "high" without cash_release_note
    inp = json.loads((work / "2026-Q3-input.json").read_text(encoding="utf-8"))
    inp["opening"]["unrestricted_cash"] = 30.0
    for k in ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull"):
        inp["paths"][k]["discount_rate"] = 0.12
        inp["paths"][k]["expansion_capex"] = [4.5] * 5
        inp["paths"][k]["cash_release_factor"] = 0.65
    (work / "2026-Q3-input.json").write_text(json.dumps(inp), encoding="utf-8")

    meta = json.loads((work / "meta.json").read_text(encoding="utf-8"))
    meta["capital_return_profile"]["annual_net_buyback_per_share"] = 0.3
    (work / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    rep = run_preflight(tmp_path, work, pack=True, strict_urls=True)
    assert rep["ok"] is True, rep["errors"]
    assert any("折现率偏离参考带" in w for w in rep["warnings"])
    assert any("扩张性Capex占总资本支出比例" in w for w in rep["warnings"])
    assert any("净注销回购占首年分红25%以上" in w for w in rep["warnings"])
    assert any("cash_release_note" in w for w in rep["warnings"])

    report_md = (work / "report.md").read_text(encoding="utf-8")
    assert "第 1 年正常化所有者盈余" in report_md
    assert "5 年扩张性 Capex 占比" in report_md

    ic_md = (work / "ic-packet.md").read_text(encoding="utf-8")
    assert "折现率审计" in ic_md
    assert "所有者盈余" in ic_md
    assert "现金回收折价" in ic_md

    cand = json.loads((work / "candidate.json").read_text(encoding="utf-8"))
    assert cand["expected_spec_revision"] == SPEC_REV

    # Adding discount_rate_note and cash_release_note silences those two warnings
    inp["discount_rate_note"] = "海外项目高折现要求。"
    inp["cash_release_note"] = "子公司跨境资金存在两年审批期。"
    (work / "2026-Q3-input.json").write_text(json.dumps(inp), encoding="utf-8")
    rep2 = run_preflight(tmp_path, work, pack=True, strict_urls=True, refresh_model=True)
    assert rep2["ok"] is True
    assert not any("折现率偏离参考带" in w for w in rep2["warnings"])
    assert not any("cash_release_note" in w for w in rep2["warnings"])


def test_preflight_legacy_diagnostics_compat_and_compiler_null_safety(tmp_path):
    from trading_os.delivery.compiler import build_ic_packet, compile_report

    # Compiler handles null/empty optional diagnostics without crashing
    meta = {"symbol": "CN:000001", "name": "样本", "report_period": "2026-Q3", "information_cutoff": AT}
    bad_diag_out = {
        "diagnostics": {
            "discount_rate_audit": {"actual_low": None, "actual_high": ""},
            "owner_earnings_audit": {"y1_owner_earnings_per_share": "", "y1_dps": None},
            "cash_release_audit": {"cash_release_factor": None, "upstream_transfer_ratio": ""},
        }
    }
    compiled = compile_report("# Title\n\n{{table:owner_earnings}}\n", meta, bad_diag_out)
    assert "第 1 年正常化所有者盈余" in compiled
    ic = build_ic_packet(meta, bad_diag_out)
    assert "IC Review Packet" in ic
    notes = {"unlock_or_overhang_note": "转债明年到期"}
    meta["decision_profile"] = {"execution_notes": notes}
    assert "- **交易摩擦**: 转债明年到期" in build_ic_packet(meta, bad_diag_out).splitlines()

    # Legacy 1.0 output JSON lacking 1.2 diagnostics keys passes isolated recompute cleanly
    _setup_repo(tmp_path)
    work = tmp_path / "work/000001"
    _write_hybrid_work_dir(work)
    rep = run_preflight(tmp_path, work, pack=False, strict_urls=True)
    assert rep["ok"] is True
    out_path = work / "2026-Q3-output.json"
    saved = json.loads(out_path.read_text(encoding="utf-8"))
    saved["diagnostics"] = {
        k: v
        for k, v in saved["diagnostics"].items()
        if k not in {"discount_rate_audit", "owner_earnings_audit", "cash_release_audit"}
    }
    out_path.write_text(json.dumps(saved), encoding="utf-8")
    rep_legacy = run_preflight(tmp_path, work, pack=False, strict_urls=True, refresh_model=False)
    assert rep_legacy["ok"] is True, rep_legacy["errors"]
