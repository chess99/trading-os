"""中国平安 H 股，使用同一期发行人经营模型计算每股港元价值。"""

import json
import math
from pathlib import Path
import runpy


def per_h_share(rmb, ordinary_per_unit, rmb_per_hkd):
    return rmb * ordinary_per_unit / rmb_per_hkd


def calculate(security, issuer_dir):
    period = security["report_period"]
    issuer = json.loads((issuer_dir / f"{period}-input.json").read_text())
    assert issuer["symbol"] == security["issuer_model_symbol"]
    assert all(
        issuer[key] == security[key] for key in ("report_period", "information_cutoff")
    )
    engine = runpy.run_path(str(issuer_dir / f"{period}.py"))
    base = issuer["opening"] | issuer["base"]
    paths = {name: base | changes for name, changes in issuer["paths"].items()}
    project = engine["projection"]
    cases = {name: project(settings) for name, settings in paths.items()}
    issued = (
        security["issued_a"] + security["issued_h"] - security["treasury_shares"]
    ) / 1e9
    assert math.isclose(issued, base["shares_a"] + base["shares_h"])
    assert len(security["convertible_h_shares"]) == len(base["convertibles_h_shares"])
    for count, billions in zip(
        security["convertible_h_shares"], base["convertibles_h_shares"]
    ):
        assert math.isclose(count / 1e9, billions)

    fx = security["cny_per_hkd"]
    unit = security["security_basis"]["ordinary_shares_per_unit"]
    paid = security["cash_dividend"]
    tax = paid["southbound_personal_tax_rate"]
    assert fx > 0 and unit == 1 and paid["southbound_receipt_currency"] == "CNY"
    assert math.isclose(
        paid["cny_per_share"] * paid["default_hkd_per_cny"],
        paid["default_hkd_per_share"],
        abs_tol=1e-5,
    )
    assert math.isclose(per_h_share(2, 1, 0.8), 2.5)

    def hkd(amount):
        return per_h_share(amount, unit, fx)

    names = ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    anchors = {name: round(hkd(cases[name]["value"]), 2) for name in names}
    assert list(anchors.values()) == sorted(anchors.values())
    gross = [round(hkd(v), 6) for v in cases["base"]["distributions"]]
    terminals = {}
    rates = {}
    auxiliary = {}
    for side in ("low", "high"):
        name = "base_" + side
        case = cases[name]
        rates[side] = paths[name]["cost"]
        terminals[side] = round(hkd(case["tv5"]), 4)
        assert all(
            math.isclose(a, b)
            for a, b in zip(cases["base"]["distributions"], case["distributions"])
        )
        assert (
            abs(engine["present"](gross, rates[side], terminals[side]) - anchors[name])
            < 0.006
        )
        alternate = project(paths[name] | {"ev_emergence": True})
        auxiliary[side] = round(hkd(alternate["value"]), 2)

    value_range = dict(
        low=anchors["base_low"], high=anchors["base_high"], currency="HKD"
    )
    return dict(
        symbol=security["symbol"],
        report_period=period,
        information_cutoff=security["information_cutoff"],
        value_range=value_range,
        return_model=dict(
            schema_version=1,
            method="annual_common_equity_irr_v1",
            currency="HKD",
            model_as_of=security["information_cutoff"],
            base_case_distributions_per_share=gross,
            base_case_terminal_equity_value_range_per_share={"year_5": terminals},
        ),
        scenarios=dict(
            currency="HKD",
            **anchors,
            horizon_note="按同一H股分配权与资料日汇率，将保险、银行资本约束下四条普通股经营路径的现值换为港元。两个不利情景按转债现金回售，基准与乐观按实物转股。",
        ),
        valuation_note=f"以寿险、产险、银行经监管资本及母公司付款约束后可分配的股息折现，五年折现率低端{rates['low']:.0%}、高端{rates['high']:.0%}。一股H股享有一股普通股权益，按1港元兑{fx:.5f}元人民币换算。辅助精算利润法为{auxiliary['low']:.2f}—{auxiliary['high']:.2f}港元。",
        return_model_note=f"五年分配与分配后终值均为税前每股港元。基准含转股摊薄，排除已于10月支付的中期股息。港股通境内个人普通股息按{tax:.0%}代扣，税率仅作用于现金分红。",
        base_discount_rates=rates,
        auxiliary_hkd=auxiliary,
        cny_per_hkd=fx,
        southbound_net_distributions_hkd=[round(d * (1 - tax), 6) for d in gross],
        paid_interim_southbound_net_cny=round(paid["cny_per_share"] * (1 - tax), 4),
        fx_sensitivity={
            key: [
                round(hkd(cases["base_" + side]["value"]) / scale, 2)
                for side in ("low", "high")
            ]
            for key, scale in (
                ("cny_per_hkd_up_5pct", 1.05),
                ("cny_per_hkd_down_5pct", 0.95),
            )
        },
    )


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    inputs = json.loads((folder / "2026-Q3-input.json").read_text())
    market, ticker = inputs["issuer_model_symbol"].split(":")
    relative = Path("research", "companies", market, ticker, "models")
    issuer_dir = next(
        root / relative for root in folder.parents if (root / relative).is_dir()
    )
    result = calculate(inputs, issuer_dir)
    (folder / "2026-Q3-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
