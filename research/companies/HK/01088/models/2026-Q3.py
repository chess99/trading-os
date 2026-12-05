"""运行 python 2026-Q3.py，按同周期 A 股经营模型重算每股 H 股税前港元价值。"""
import argparse
import json
from math import isclose
from pathlib import Path
from runpy import run_path


def build(folder):
    config = json.loads((folder / "2026-Q3-input.json").read_text())
    market, ticker = config["issuer_model_symbol"].split(":")
    period = config["report_period"]
    relative = Path("research", "companies", market, ticker, "models")
    issuer_dir = next(parent / relative for parent in folder.parents if (parent / relative / (period + ".py")).is_file())
    inputs = json.loads((issuer_dir / (period + "-input.json")).read_text())
    model = run_path(str(issuer_dir / (period + ".py")))
    issuer = model["result"](inputs)
    for key in ("report_period", "information_cutoff"):
        assert config[key] == issuer[key]
    assert issuer["symbol"] == config["issuer_model_symbol"]
    fx = config["cny_per_hkd"]
    unit = config["security_basis"]["ordinary_shares_per_unit"]
    assert fx == inputs["facts"]["cny_per_hkd"] and fx > 0 and unit == 1

    def hkd(value, precision=2):
        return round(value * unit / fx, precision)

    assert hkd(fx) == 1
    # 对逐年经营现金先换算再舍入；避免人民币端已取分位造成第二次舍入。
    budget = inputs["budget"]
    cases = {key: model["cash_path"](inputs["facts"], budget, spec)
             for key, spec in budget["scenarios"].items()}
    anchors = {key: hkd(case["value"]) for key, case in cases.items()}
    assert list(anchors.values()) == sorted(anchors.values())
    for key, value in anchors.items():
        assert abs(value * fx - issuer["scenarios"][key]) < 0.01

    dividend = [hkd(value, 6) for value in cases["base_low"]["dps"]]
    terminal = {side: hkd(cases["base_" + side]["terminal"], 6) for side in ("low", "high")}
    for side, rate in issuer["discount_rates"].items():
        discounted = model["present_value"](dividend, rate) + terminal[side] / (1 + rate)**5
        assert isclose(discounted, anchors["base_" + side], abs_tol=.0051)
    result = {
        "symbol": config["symbol"], "report_period": period, "information_cutoff": config["information_cutoff"],
        "value_range": {"low": anchors["base_low"], "high": anchors["base_high"], "currency": "HKD"},
        "return_model": {**issuer["return_model"], "currency": "HKD",
                         "base_case_distributions_per_share": dividend,
                         "base_case_terminal_equity_value_range_per_share": {"year_5": terminal}},
        "scenarios": {"currency": "HKD", **anchors,
                      "horizon_note": "一股H股对应一股普通股。各路径采用同一煤价、矿路港寿命、工程付款和母子资金预算，按签约配售交割后的股本、截止日汇率显示税前港元价值。"},
        "valuation_note": "发行人全周期成本与有限寿命股东现金折现为主，低、高端折现率8.5%、7.5%。按1港元合人民币0.85603元转换，A/H每单位均为一股普通股。以普通股账面资本及有限期超额ROE交叉核对。",
        "return_model_note": "五年股息以税前港元等值表示，每股第五年终值由第六年后支付与净清算折现。签约配售及煤制气新增权益已并入发行人现金，港股通20%现金股息税仅用于持有人到账测算。",
        "discount_rates": issuer["discount_rates"], "cny_per_hkd": fx,
        "fully_diluted_issuer_shares_bn": issuer["ordinary_equity_inputs"]["shares"],
        "southbound_dividend_tax_rate": config["southbound_dividend_tax_rate"],
        "pb_roe_check_hkd": {key: hkd(value) for key, value in issuer["pb_roe_check"].items()},
        "sensitivity_hkd": {key: hkd(value) for key, value in issuer["sensitivity_cny"].items()},
        "terminal_pv_fractions": issuer["terminal_pv_fractions"]
    }
    return result


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=folder / "2026-Q3-output.json")
    args = parser.parse_args()
    args.output.write_text(json.dumps(build(folder), ensure_ascii=False, indent=2, allow_nan=False) + "\n")
