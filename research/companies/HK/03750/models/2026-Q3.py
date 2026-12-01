"""宁德时代H股每股估值。运行 python 2026-Q3.py，以同季发行人源码及输入重算。"""
import json
import runpy
from pathlib import Path


def to_hkd(cny, cny_per_hkd, share_ratio, precision=2):
    return round(cny * share_ratio / cny_per_hkd, precision)


def calculate(folder):
    period = "2026-Q3"
    config = json.loads((folder / f"{period}-input.json").read_text(encoding="utf-8"))
    assert config["issuer_model_symbol"] == "CN:300750" and config["symbol"] == "HK:03750"
    issuer_folder = folder.parents[2] / "CN" / "300750" / "models"
    source = json.loads((issuer_folder / f"{period}-input.json").read_text(encoding="utf-8"))
    assert source["symbol"] == config["issuer_model_symbol"]
    assert source["report_period"] == config["report_period"] == period
    assert source["information_cutoff"] == config["information_cutoff"]
    issuer = runpy.run_path(str(issuer_folder / f"{period}.py"))["calculate"](source)
    rate, unit = config["cny_per_hkd"], config["security_basis"]["ordinary_shares_per_unit"]
    assert rate > 0 and unit == 1 and to_hkd(8, .8, 1) == 10
    anchors = {key: to_hkd(issuer["scenarios"][key], rate, unit) for key in (
        "structural_bear", "cyclical_bear", "base_low", "base_high", "bull")}
    assert list(anchors.values()) == sorted(anchors.values())
    cny_returns = issuer["return_model"]
    dividends = [to_hkd(value, rate, unit, 4) for value in cny_returns["base_case_distributions_per_share"]]
    terminal = {key: to_hkd(value, rate, unit, 4)
                for key, value in cny_returns["base_case_terminal_equity_value_range_per_share"]["year_5"].items()}
    assert all(anchors["base_" + key] == to_hkd(issuer["value_range"][key], rate, unit) for key in terminal)
    for key in terminal:
        discount = source["paths"]["base_" + key]["discount_rate"]
        current = sum(d / (1+discount)**t for t, d in enumerate(dividends, 1)) + terminal[key] / (1+discount)**5
        assert abs(current-anchors["base_"+key]) <= .015
    return dict(
        symbol=config["symbol"], report_period=period, information_cutoff=config["information_cutoff"],
        value_range={"currency": "HKD", "low": anchors["base_low"], "high": anchors["base_high"]},
        valuation_note=issuer["valuation_note"] + f"一股H股分享一股普通股经济权益，按1港元兑人民币{rate:.5f}元换算。",
        return_model={**cny_returns, "currency": "HKD", "base_case_distributions_per_share": dividends,
                      "base_case_terminal_equity_value_range_per_share": {"year_5": terminal}},
        return_model_note="未来五年股息为扣除再投资、受母公司现金与法定支付能力约束的预计分配。H股每股税前分配与第五年剩余权益按同日中间价折算港元。内地个人港股通20%代扣仅作用于实际现金股利。",
        scenarios={"currency": "HKD", **anchors, "horizon_note": "均为2026年12月1日每股H股税前港元现值。结构性受损路径降低长期份额与单位利润；周期性弱路径为两年提货延后和现金占用；基准折现同一销量、资本与分配路径；较乐观路径要求海外认证、利用率与相应建设投入同步上升。每个情景共用发行人稀释普通股数和同日汇率。"},
        cny_per_hkd=rate, diluted_shares=issuer["diluted_shares"], southbound_dividend_tax_rate=config["southbound_dividend_tax_rate"],
        auxiliary_range_hkd=[to_hkd(v, rate, unit) for v in issuer["paths"]["base"]["auxiliary"]],
        fx_sensitivity={label:{bound:to_hkd(issuer["value_range"][bound], rate * factor, unit) for bound in ("low","high")}
                        for label, factor in (("hkd_up_5pct_vs_cny", 1.05),("hkd_down_5pct_vs_cny", .95))})


if __name__ == "__main__":
    print(json.dumps(calculate(Path(__file__).resolve().parent), ensure_ascii=False, indent=2, allow_nan=False))
