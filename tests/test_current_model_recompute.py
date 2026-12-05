"""Current plain adapters must work with only current source and model inputs."""

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("symbol", ["CN:000063", "CN:000333"])
def test_plain_model_recomputes_in_repository_shaped_isolated_source(symbol, tmp_path):
    # A later completed period must not invalidate this retained model's portability.
    period = "2026-Q3"
    company = Path("research/companies/CN") / symbol.split(":", 1)[1]
    original = ROOT / company / "models"
    destination = tmp_path / company / "models"
    destination.mkdir(parents=True)
    for source in original.rglob("*"):
        relative = source.relative_to(original)
        if (
            source.is_file()
            and "__pycache__" not in relative.parts
            and relative.parts[0].startswith(period)
        ):
            copied = destination / relative
            copied.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, copied)
    shutil.copyfile(ROOT / "research/model_io.py", tmp_path / "research/model_io.py")
    report = company / "reports" / f"{period}.md"
    (tmp_path / report).parent.mkdir(parents=True)
    shutil.copyfile(ROOT / report, tmp_path / report)
    published = json.loads((original / f"{period}-output.json").read_text(encoding="utf-8"))
    contract = {
        "symbol": symbol,
        "report_period": period,
        "basis_report_path": report.as_posix(),
        "value_range": published["value_range"],
        "return_model": published["return_model"],
    }
    state = tmp_path / "coverage/cn-a/research_state.jsonl"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps(contract) + "\n", encoding="utf-8")
    assert not (tmp_path / ".git").exists()
    path = ROOT / "scripts/verify-models.py"
    spec = importlib.util.spec_from_file_location("current_publication_verifier", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.verify(tmp_path, "2026-Q3", symbols=[symbol], recompute=True)
    assert result["contract_checked"] == result["numeric_recomputed"] == 1
    assert result["numeric_unavailable"] == 0


def test_hk_model_uses_only_its_registered_mainland_issuer(tmp_path):
    spec = importlib.util.spec_from_file_location("issuer_verifier", ROOT / "scripts/verify-models.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    period = "2026-Q3"
    hk = Path("research/companies/HK/00941/models")
    cn = Path("research/companies/CN/600941/models")
    for relative, names in [(hk, [f"{period}.py", f"{period}-input.json", f"{period}-output.json"]),
                            (cn, [f"{period}.py", f"{period}-input.json"])]:
        (tmp_path / relative).mkdir(parents=True)
        for name in names:
            shutil.copyfile(ROOT / relative / name, tmp_path / relative / name)
    bridge = tmp_path / "research/markets/ah-southbound-bridge.json"
    bridge.parent.mkdir()
    bridge.write_text(json.dumps({"ahPairs": [{"hSymbol": "HK:00941", "aSymbol": "CN:600941"}]}))
    report = hk.parent / "reports" / f"{period}.md"
    (tmp_path / report.parent).mkdir()
    (tmp_path / report).write_text("# 同一发行人")
    output = json.loads((tmp_path / hk / f"{period}-output.json").read_text())
    row = {key: output[key] for key in ("symbol", "report_period", "value_range", "return_model")}
    row["basis_report_path"] = report.as_posix()
    state = tmp_path / "coverage/hk/research_state.jsonl"
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps(row) + "\n")
    assert verifier.verify(tmp_path, period, recompute=True)["numeric_recomputed"] == 1
    bridge.write_text(json.dumps({"ahPairs": []}))
    with pytest.raises(ValueError, match="同一发行人"):
        verifier.verify(tmp_path, period, recompute=True)


def test_legacy_issuer_engine_is_bound_to_pair_and_period(tmp_path):
    spec = importlib.util.spec_from_file_location("legacy_issuer_verifier", ROOT / "scripts/verify-models.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)
    root = tmp_path / "repo"
    name = "research/companies/CN/000333/models/2026-Q3-engine.py"
    source = root / name
    source.parent.mkdir(parents=True)
    source.write_text("CURRENCY = 'CNY'\n")
    bridge = root / "research/markets/ah-southbound-bridge.json"
    bridge.parent.mkdir()
    bridge.write_text(json.dumps({"ahPairs": [{"aSymbol": "CN:000333", "hSymbol": "HK:00300"}]}))
    isolated = tmp_path / "isolated"
    target = isolated / "research/companies/HK/00300/models"
    target.mkdir(parents=True)
    config = target / "2026-Q3-input.json"
    config.write_text(json.dumps({"issuer_engine": name}))
    verifier.copy_issuer_inputs(root, isolated, "HK:00300", "2026-Q3", target)
    assert (isolated / name).read_bytes() == source.read_bytes()
    config.write_text(json.dumps({"issuer_engine": name.replace("2026-Q3", "2026-H1")}))
    with pytest.raises(ValueError, match="同一期"):
        verifier.copy_issuer_inputs(root, isolated, "HK:00300", "2026-Q3", target)
