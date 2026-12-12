"""Tests for lease_id concurrency fencing, global A/H dedup, batch commit & rollback, and orchestrator."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_research_flow import AT, LATER, SPEC_REVISION, _result, _write_registry
from trading_os.orchestrator import prepare_batch, verify_batch
from trading_os.research_assets.research_flow import (
    PERIODIC_TRIGGER,
    CompanyRef,
    ResearchFlow,
    ResearchRequest,
    ValidationError,
)


def test_lease_id_prevents_stale_worker_overwrite(tmp_path):
    _write_registry(tmp_path)
    flow = ResearchFlow(tmp_path)
    flow.register_universe([CompanyRef("CN:000001", "示例公司")], at=AT)
    flow.enqueue_research(
        [ResearchRequest("CN:000001", "完成研究")],
        report_period="2026-H1",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    ).enqueued_tasks[0]

    claimed_1 = flow.dispatch_tasks(limit=1, at=AT)[0]
    lease_1 = claimed_1.lease_id
    assert lease_1 is not None and len(lease_1) == 16

    # Interrupt & requeue, then claim by worker 2
    requeued = flow.requeue_task(claimed_1.task_id)
    assert requeued.lease_id is None
    claimed_2 = flow.start_task(claimed_1.task_id, at=LATER)
    assert claimed_2.lease_id is not None and claimed_2.lease_id != lease_1

    # Stale worker 1 tries to submit with old lease_1 -> MUST FAIL
    with pytest.raises(ValidationError, match="stale task lease_id"):
        flow.apply_result(_result("CN:000001"), task_id=claimed_1.task_id, lease_id=lease_1, at=AT)

    # Expected spec revision mismatch -> MUST FAIL
    with pytest.raises(ValidationError, match="spec_revision"):
        flow.apply_result(
            _result("CN:000001"),
            task_id=claimed_2.task_id,
            lease_id=claimed_2.lease_id,
            expected_spec_revision="0" * 40,
            at=LATER,
        )

    # Valid worker 2 succeeds
    state = flow.apply_result(
        _result("CN:000001"),
        task_id=claimed_2.task_id,
        lease_id=claimed_2.lease_id,
        expected_spec_revision=SPEC_REVISION,
        at=LATER,
    )
    assert state["status"] == "covered"


def test_global_ah_bridge_prevents_cross_market_duplicate_off_pool(tmp_path):
    _write_registry(tmp_path)
    bridge = tmp_path / "research/markets/ah-southbound-bridge.json"
    bridge.parent.mkdir(parents=True)
    bridge.write_text(
        json.dumps(
            {"ahPairs": [{"issuer": "CN:600519", "aSymbol": "CN:600519", "hSymbol": "HK:06051"}]}
        ),
        encoding="utf-8",
    )
    cn_flow = ResearchFlow(tmp_path, market="cn-a")
    hk_flow = ResearchFlow(tmp_path, market="hk")
    cn_flow.register_universe([CompanyRef("CN:600519", "茅台A")], at=AT)
    hk_flow.register_universe([CompanyRef("HK:06051", "茅台H")], at=AT)

    cn_flow.enqueue_research(
        [ResearchRequest("CN:600519", "A侧研究")],
        report_period="2026-H1",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    )
    with pytest.raises(ValidationError, match="issuer already has an active task"):
        hk_flow.enqueue_research(
            [
                ResearchRequest(
                    "HK:06051",
                    "H侧研究",
                    financial_basis={
                        "period_end": "2026-06-30",
                        "published_on": "2026-08-05",
                        "source_url": "https://www1.hkexnews.hk/test.pdf",
                    },
                )
            ],
            report_period="2026-H1",
            trigger_kind=PERIODIC_TRIGGER,
            at=AT,
        )


def test_apply_results_batch_atomic_commit_and_rollback(tmp_path):
    _write_registry(tmp_path)
    flow = ResearchFlow(tmp_path)
    flow.register_universe([CompanyRef("CN:000001", "甲"), CompanyRef("CN:000002", "乙")], at=AT)
    flow.enqueue_research(
        [ResearchRequest("CN:000001", "研究甲"), ResearchRequest("CN:000002", "研究乙")],
        report_period="2026-H1",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    )
    tasks = flow.dispatch_tasks(limit=2, at=AT)
    t1, t2 = tasks[0], tasks[1]

    # Trigger rollback if second item has wrong lease
    r1 = _result("CN:000001")
    r2 = replace(_result("CN:000002"), symbol="CN:000002")
    with pytest.raises(ValidationError, match="stale task lease_id"):
        flow.apply_results_batch(
            [(r1, t1.task_id, t1.lease_id), (r2, t2.task_id, "badlease")],
            at=AT,
        )
    assert not (tmp_path / "research/companies/CN/000001/reports/2026-H1.md").exists()
    assert flow.status().running == 2

    # Valid atomic batch commit
    committed = flow.apply_results_batch(
        [(r1, t1.task_id, t1.lease_id), (r2, t2.task_id, t2.lease_id)],
        at=AT,
        expected_spec_revision=SPEC_REV_FROM_TEST(tmp_path),
    )
    assert len(committed) == 2
    assert flow.status().covered == 2
    assert flow.status().running == 0


def test_apply_results_batch_restores_state_on_queue_write_failure(tmp_path, monkeypatch):
    _write_registry(tmp_path)
    flow = ResearchFlow(tmp_path)
    flow.register_universe([CompanyRef("CN:000001", "甲")], at=AT)
    flow.enqueue_research(
        [ResearchRequest("CN:000001", "研究甲")],
        report_period="2026-H1",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    )
    task = flow.dispatch_tasks(limit=1, at=AT)[0]

    # Omitting lease_id in batch must fail closed
    with pytest.raises(ValidationError, match="lease_id"):
        flow.apply_results_batch([(_result("CN:000001"), task.task_id, None)], at=AT)

    # Simulate crash right when writing queue after states & report were written
    orig_write_tasks = flow._write_tasks

    def boom(_tasks):
        raise OSError("simulated disk error")

    monkeypatch.setattr(flow, "_write_tasks", boom)
    with pytest.raises(OSError, match="simulated disk error"):
        flow.apply_results_batch([(_result("CN:000001"), task.task_id, task.lease_id)], at=AT)
    monkeypatch.setattr(flow, "_write_tasks", orig_write_tasks)

    assert not (tmp_path / "research/companies/CN/000001/reports/2026-H1.md").exists()
    assert flow.status().covered == 0
    assert flow.status().running == 1


def SPEC_REV_FROM_TEST(root: Path) -> str:
    reg = json.loads((root / "research/standards/registry.json").read_text(encoding="utf-8"))
    return reg["standards"][0]["spec_revision"]


def test_orchestrator_prepare_and_verify_batch(tmp_path):
    _write_registry(tmp_path)
    (tmp_path / "screening/cn-a/value-quality").mkdir(parents=True)
    (tmp_path / "screening/cn-a/value-quality/pool.json").write_text(
        json.dumps(
            {
                "companies": [
                    {
                        "symbol": "CN:000001",
                        "name": "甲",
                        "tier": "core_moat",
                        "industry_topic": "baijiu",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    work_root = tmp_path / "work"
    manifest = prepare_batch(
        tmp_path,
        market="cn-a",
        period="2026-Q3",
        cutoff="2026-11-27T16:00:00+08:00",
        work_root=work_root,
        vault_dir=tmp_path / "vault",
        symbols=["CN:000001"],
        workers=2,
    )
    assert manifest["company_count"] == 1
    assert "baijiu" in manifest["sector_packs"]
    assert (work_root / "000001/dossier-facts.md").is_file()

    # Verify batch catches incomplete directory cleanly and writes summary
    (work_root / "000001/meta.json").write_text(
        json.dumps({"symbol": "CN:000001", "report_period": "2026-Q3"}), encoding="utf-8"
    )
    vrep = verify_batch(tmp_path, work_root=work_root, market="cn-a", workers=2)
    assert vrep["ok"] is False
    assert vrep["failed"] == 1
    assert (work_root / "batch-ic-summary.md").is_file()


def test_start_task_binds_expected_spec_revision_and_requeue_clears(tmp_path):
    _write_registry(tmp_path)
    flow = ResearchFlow(tmp_path)
    flow.register_universe([CompanyRef("CN:000001", "甲")], at=AT)
    batch = flow.enqueue_research(
        [ResearchRequest("CN:000001", "研究甲")],
        report_period="2026-H1",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    )
    started = flow.start_task(batch.enqueued_tasks[0].task_id, at=AT)
    assert started.expected_spec_revision == SPEC_REV_FROM_TEST(tmp_path)

    # Simulate registry spec_revision drift before completion -> must fail closed even if caller omits arg
    reg_path = tmp_path / "research/standards/registry.json"
    reg = json.loads(reg_path.read_text(encoding="utf-8"))
    reg["standards"][0]["spec_revision"] = "f" * 40
    reg_path.write_text(json.dumps(reg), encoding="utf-8")
    with pytest.raises(ValidationError, match="active spec_revision changed"):
        flow.apply_result(
            _result("CN:000001"),
            task_id=started.task_id,
            lease_id=started.lease_id,
            at=AT,
        )

    requeued = flow.requeue_task(started.task_id)
    assert requeued.expected_spec_revision is None
    restarted = flow.start_task(requeued.task_id, at=LATER)
    assert restarted.expected_spec_revision == "f" * 40
    flow.apply_result(
        _result("CN:000001"),
        task_id=restarted.task_id,
        lease_id=restarted.lease_id,
        at=LATER,
    )
    assert flow.status().covered == 1


def test_dispatch_tasks_and_complete_batch_enforce_expected_spec_revision(tmp_path, capsys):
    _write_registry(tmp_path)
    flow = ResearchFlow(tmp_path)
    flow.register_universe([CompanyRef("CN:000002", "乙")], at=AT)
    flow.enqueue_research(
        [ResearchRequest("CN:000002", "研究乙")],
        report_period="2026-H1",
        trigger_kind=PERIODIC_TRIGGER,
        at=AT,
    )
    dispatched = flow.dispatch_tasks(limit=1, at=AT)[0]
    assert dispatched.expected_spec_revision == SPEC_REV_FROM_TEST(tmp_path)

    # Per-item CLI complete-batch rejects spec_revision drift
    from trading_os.cli import main

    batch_file = tmp_path / "batch.json"
    res = _result("CN:000002")
    batch_file.write_text(
        json.dumps(
            {
                "at": LATER,
                "items": [
                    {
                        "task_id": dispatched.task_id,
                        "lease_id": dispatched.lease_id,
                        "expected_spec_revision": "0" * 40,
                        "result": {
                            "symbol": res.symbol,
                            "name": res.name,
                            "outcome": res.outcome,
                            "summary": res.summary,
                            "key_logic": list(res.key_logic),
                            "risks": list(res.risks),
                            "value_range": {
                                "low": res.value_range.low,
                                "high": res.value_range.high,
                                "currency": res.value_range.currency,
                            },
                            "return_model_note": res.return_model_note,
                            "source_urls": list(res.source_urls),
                            "information_cutoff": res.information_cutoff,
                            "report_period": res.report_period,
                            "report_markdown": res.report_markdown,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    rc = main(["--root", str(tmp_path), "research", "complete-batch", "--input", str(batch_file)])
    assert rc == 1
    assert "active spec_revision changed" in capsys.readouterr().err
