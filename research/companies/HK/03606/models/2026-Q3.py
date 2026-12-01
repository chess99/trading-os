"""由同周期发行人的源码及输入计算H股每股港元金额，运行 python 2026-Q3.py。"""
import json
import runpy
from pathlib import Path


def hkd(cny, cny_per_hkd, shares_per_unit, digits=2):
    return round(cny * shares_per_unit / cny_per_hkd, digits)


def calculate(folder):
    period = "2026-Q3"
    config = json.loads((folder / f"{period}-input.json").read_text())
    assert config["symbol"] == "HK:03606" and config["issuer_model_symbol"] == "CN:600660"
    assert config["report_period"] == period and config["currency"] == "HKD"
    rate, unit = config["cny_per_hkd"], config["ordinary_shares_per_unit"]
    assert rate > 0 and unit == 1 and hkd(8, .8, 1) == 10
    issuer_folder = folder.parents[2] / "CN" / "600660" / "models"
    inputs = json.loads((issuer_folder / f"{period}-input.json").read_text())
    assert inputs["symbol"] == config["issuer_model_symbol"] and inputs["report_period"] == period
    assert inputs["as_of"] == config["information_cutoff"]
    issuer = runpy.run_path(str(issuer_folder / f"{period}.py"))["calculate"](inputs)
    anchors = {key: hkd(issuer["scenarios"][key], rate, unit)
               for key in ("structural_bear","cyclical_bear","base_low","base_high","bull")}
    assert anchors["base_low"] == hkd(issuer["value_range"]["low"], rate, unit)
    assert anchors["base_high"] == hkd(issuer["value_range"]["high"], rate, unit)
    assert list(anchors.values()) == sorted(anchors.values())
    yuan_return = issuer["return_model"]
    dps = [hkd(cny, rate, unit, 4) for cny in yuan_return["base_case_distributions_per_share"]]
    terminal = {year: {key: hkd(value, rate, unit, 4) for key, value in bounds.items()}
                for year, bounds in yuan_return["base_case_terminal_equity_value_range_per_share"].items()}
    # 港股通税率仅作为独立元数据，税前价值、预测股息与剩余权益均不预扣。
    return {
        "symbol":config["symbol"], "report_period":period,
        "value_range":{"low":anchors["base_low"],"high":anchors["base_high"],"currency":"HKD"},
        "return_model":{**yuan_return, "currency":"HKD", "base_case_distributions_per_share":dps,
                        "base_case_terminal_equity_value_range_per_share":terminal},
        "scenarios":{"currency":"HKD",**anchors,
                     "horizon_note":"截至2026年12月1日每股H股税前港元现值。结构受损时双供和年降持续侵蚀毛利，周期偏弱时前两年需求疲软后恢复，基准由功能升级和新厂爬坡支撑，较乐观情景要求海外良率与排产改善。各路径均以总普通股股本计量五年派息和第六年以后经营价值，按同日中间价换算。"},
        "valuation_note":issuer["valuation_note"] + f"每股H股对应一股普通股，按1港元兑{rate:.5f}元人民币换算。",
        "return_model_note":issuer["return_model_note"] + f"H股预测股息与第五年剩余权益均为税前港元。港股通内地个人{config['southbound_dividend_tax_rate']:.0%}代扣仅作用于实际现金股息。",
        "crosscheck_value_per_share":[hkd(v, rate, unit) for v in issuer["crosscheck_value_per_share"]],
        "southbound_dividend_tax_rate":config["southbound_dividend_tax_rate"],
        "cny_per_hkd":rate
    }


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    output = calculate(folder)
    (folder / f"{output['report_period']}-output.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2) + "\n"
    )
