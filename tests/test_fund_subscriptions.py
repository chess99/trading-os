import datetime as dt
import importlib.util
import json
from pathlib import Path

import pytest


def load_reader():
    path = Path(__file__).resolve().parents[1] / "dashboard/scripts/fund_subscriptions.py"
    spec = importlib.util.spec_from_file_location("fund_subscriptions", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_exchange_creation_flag_takes_priority_over_quotas(monkeypatch):
    reader = load_reader()
    now = dt.datetime.fromisoformat("2026-12-01T16:00:00+08:00")
    row = {"TRADE_CODE": "513100", "TRADING_DAY": "20261201", "CREATION_REDEMPTION": "仅允许赎回",
           "CREATION_LIMIT": "2500000", "NET_CREATION_LIMIT": "-", "CREATION_LIMIT_PER_ACCT": "500000",
           "NET_CREATION_LIMIT_PER_ACCT": "-"}
    monkeypatch.setattr(reader, "read_pcf", lambda *args: json.dumps({"result": [row]}).encode())
    observed = reader.current_subscription("513100", now)
    assert observed["status"] == "suspended" and "limit" not in observed
    row["CREATION_REDEMPTION"] = "申购和赎回皆允许"
    assert reader.current_subscription("513100", now)["limit"] == "基金累计 2,500,000 份 / 单户累计 500,000 份"
    row["TRADING_DAY"] = "20261130"
    assert reader.current_subscription("513100", now) is None


def test_current_limits_are_not_confused_with_missing_evidence():
    reader = load_reader()
    now = dt.datetime.fromisoformat("2026-12-01T16:00:00+08:00")
    assert reader.subscription("是", [("单户净申购", "不设上限")], reader.GF, now)["status"] == "open"
    assert reader.subscription("是", [("单户净申购", "0份")], reader.GF, now)["status"] == "limited"
    with pytest.raises(ValueError, match="未识别"):
        reader.subscription("未知", [], reader.GF, now)
