"""复算同周期发行人模型，再将每股现金和剩余权益换算为港元。"""

import json
import math
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
data = json.loads((HERE / "2026-Q3-input.json").read_text(encoding="utf-8"))
market, ticker = data["issuer_model_symbol"].split(":")
period = data["report_period"]
relative_entry = Path("research", "companies", market, ticker, "models", f"{period}.py")
entry = next(parent / relative_entry for parent in HERE.parents if (parent / relative_entry).is_file())
run = subprocess.run(
    [sys.executable, "-B", str(entry)], cwd=entry.parent, text=True, capture_output=True, check=True
)
issuer = json.loads(run.stdout)
assert issuer["symbol"] == data["issuer_model_symbol"] and issuer["report_period"] == period
assert issuer["issued_ordinary_shares"] == data["shanghai_shares"] + data["hong_kong_shares"]
assert issuer["return_model"]["model_as_of"] == data["information_cutoff"]


def to_hkd(value, cny_per_hkd):
    return value * data["ordinary_shares_per_unit"] / cny_per_hkd


def holder_pv(distributions, year_five, rate):
    return (
        sum(cash / (1 + rate) ** i for i, cash in enumerate(distributions, 1))
        + year_five / (1 + rate) ** 5
    )


assert math.isclose(to_hkd(8, 0.8), 10)
assert math.isclose(holder_pv([1] * 5, 10, 0.10), 10)
fx = data["cny_per_hkd"]
net_fraction = (1 - data["issuer_withholding"]) * (1 - data["clearing_withholding"])
paths = {}
for name, path in issuer["paths"].items():
    dividends = [to_hkd(v, fx) for v in path["distributions"]]
    terminal = to_hkd(path["year5"], fx)
    rate = path["discount"]
    value = holder_pv(dividends, terminal, rate)
    # Reconcile against the published renminbi anchor at its disclosed precision.
    assert round(value * fx / data["ordinary_shares_per_unit"], 2) == issuer["scenarios"][name]
    paths[name] = dict(
        dividends_hkd=[round(v, 6) for v in dividends],
        year5_hkd=round(terminal, 6),
        discount=rate,
        value_hkd=round(value, 2),
        terminal_pv_share=path["terminal_pv_share"],
    )

anchors = {name: value["value_hkd"] for name, value in paths.items()}
assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0
low, high = paths["base_low"], paths["base_high"]
assert low["dividends_hkd"] == high["dividends_hkd"]
payment = dict(
    schema_version=1,
    method="annual_common_equity_irr_v1",
    currency="HKD",
    model_as_of=data["information_cutoff"],
    base_case_distributions_per_share=low["dividends_hkd"],
    base_case_terminal_equity_value_range_per_share={
        "year_5": {"low": low["year5_hkd"], "high": high["year5_hkd"]}
    },
)
result = dict(
    symbol="HK:00883",
    report_period=period,
    value_range=dict(low=anchors["base_low"], high=anchors["base_high"], currency="HKD"),
    scenarios=anchors | dict(currency="HKD", horizon_note=data["horizon_note"]),
    return_model=payment,
    valuation_note=data["valuation_note"],
    return_model_note=data["return_model_note"],
    paths_hkd=paths,
    auxiliary_hkd={
        side: round(to_hkd(value["value"], fx), 2)
        for side, value in issuer["normal_cash_crosscheck"].items()
    },
    southbound_dividend_tax_rate=round(1 - net_fraction, 2),
    historical_net_dividend_hkd=round(data["dividend_hkd"] * net_fraction, 4),
    southbound_dividends_hkd=[round(value * net_fraction, 6) for value in low["dividends_hkd"]],
    fx_sensitivity_hkd={
        name: [
            round(holder_pv(path["dividends_hkd"], path["year5_hkd"], path["discount"]) / factor, 2)
            for path in (low, high)
        ]
        for name, factor in [("cny_per_hkd_up_5pct", 1.05), ("cny_per_hkd_down_5pct", 0.95)]
    },
)
print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
