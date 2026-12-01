"""将海尔智家同周期发行人现金流转换为每股港元。运行入口在同目录写结果。"""
import json
import math
import runpy
from pathlib import Path


def build(data, directory):
    market, ticker = data["issuer_model_symbol"].split(":")
    period = data["report_period"]
    relative = Path("research", "companies", market, ticker, "models")
    issuer_dir = next(parent / relative for parent in directory.parents if (parent / relative).is_dir())
    issuer_inputs = json.loads((issuer_dir / f"{period}-input.json").read_text())
    issuer = runpy.run_path(str(issuer_dir / f"{period}.py"))["build"](issuer_inputs)
    assert (issuer["symbol"], issuer["report_period"], issuer["information_cutoff"]) == (
        data["issuer_model_symbol"], period, data["information_cutoff"])
    assert issuer["value_range"]["currency"] == "CNY"
    ratio = data["security_basis"]["ordinary_shares_per_unit"]
    fx = data["cny_per_hkd"]
    assert fx > 0 and ratio == 1

    def hkd(amount, decimals):
        return round(amount * ratio / fx, decimals)

    anchor_names = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = {key:hkd(issuer["scenarios"][key], 2) for key in anchor_names}
    assert list(anchors.values()) == sorted(anchors.values())
    value = {key:hkd(issuer["value_range"][key], 2) for key in ("low", "high")}
    assert (value["low"], value["high"]) == (anchors["base_low"], anchors["base_high"])
    base = issuer["return_model"]
    distributions = [hkd(amount, 6) for amount in base["base_case_distributions_per_share"]]
    terminals = {horizon:{key:hkd(amount, 6) for key, amount in bounds.items()}
                 for horizon, bounds in base["base_case_terminal_equity_value_range_per_share"].items()}
    rates = issuer_inputs["base_rates"]
    for key in ("low", "high"):
        pv = terminals["year_5"][key]
        for amount in reversed(distributions):
            pv = (pv + amount) / (1 + rates[key])
        assert math.isclose(pv, value[key], abs_tol=.012)
    assert hkd(fx, 6) == 1
    aux = {key:hkd(amount, 2) for key,amount in issuer["auxiliary_book_value"].items()}
    return dict(symbol=data["symbol"], report_period=period, information_cutoff=data["information_cutoff"],
        value_range=dict(currency="HKD", **value),
        return_model={**base,"currency":"HKD","base_case_distributions_per_share":distributions,
                      "base_case_terminal_equity_value_range_per_share":terminals},
        scenarios=dict(currency="HKD", **anchors, horizon_note="按资料日每股港元计。结构受损持续压低利润和资本回报，周期偏弱路径包含前三年周转压力，较乐观路径先投入本地制造。四条路径适用相同的普通股权益、汇率及税前口径。"),
        valuation_note=f"发行人普通股现金折现为主，核心两端年折现率{rates['low']:.1%}、{rates['high']:.1%}；剩余收益法中枢{aux['central']:.2f}港元。人民币每股金额按一股H股对应一股普通股、每港元兑人民币{fx:.5f}元换算。",
        return_model_note="五年分配按H股税前港元列示，受母公司单体现金和可分配储备限制。第五年终值来自第六年起的经济利益。内地个人通过港股通的20%股息税单独作用于现金分红。",
        auxiliary_book_value=aux, share_counts={key:issuer["share_bridge"][key] for key in
            ("registered","diluted","dividend_eligible_now","h_pending","d_pending")}, cny_per_hkd=fx)


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    data = json.loads((folder / "2026-Q3-input.json").read_text())
    out = build(data, folder)
    (folder / "2026-Q3-output.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n")
