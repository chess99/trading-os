"""海天 H 股。运行 python 2026-Q3.py，输出港元/普通股。发行人源码与输入位于同周期 A 股目录。"""
import json
import math
import runpy
from pathlib import Path


def to_hkd(cny_per_share, shares_per_unit, cny_per_hkd):
    return cny_per_share * shares_per_unit / cny_per_hkd


def calculate(data, issuer_dir):
    period = data["report_period"]
    issuer_inputs = json.loads((issuer_dir / f"{period}-input.json").read_text(encoding="utf-8"))
    assert issuer_inputs["symbol"] == data["issuer_model_symbol"]
    for key in ("report_period", "information_cutoff"):
        assert issuer_inputs[key] == data[key]
    issuer = runpy.run_path(str(issuer_dir / f"{period}.py"))
    result = issuer["calculate"](issuer_inputs)
    fx = data["cny_per_hkd"]
    unit = data["security_basis"]["ordinary_shares_per_unit"]
    tax = data["southbound_dividend_tax_rate"]
    assert fx > 0 and unit == 1 and 0 <= tax < 1
    assert math.isclose(to_hkd(2, 1, .8), 2.5)

    def convert(amount):
        return round(to_hkd(amount, unit, fx), 6)

    keys = ("structural_bear", "cyclical_bear", "base_low", "base_high", "bull")
    anchors = {k:convert(result["scenarios"][k]) for k in keys}
    assert list(anchors.values()) == sorted(anchors.values())
    holder = result["return_model"]
    gross = [convert(d) for d in holder["base_case_distributions_per_share"]]
    terminals = {k:convert(v) for k,v in holder["base_case_terminal_equity_value_range_per_share"]["year_5"].items()}
    rates = {k:result["path_summary"]["base_"+k]["rate"] for k in ("low","high")}
    for k,rate in rates.items():
        assert abs(issuer["holder_value"](gross,terminals[k],rate) - anchors["base_"+k]) < .0001
    vr = dict(low=anchors["base_low"],high=anchors["base_high"],currency="HKD")
    scenarios = dict(currency="HKD",**anchors,horizon_note="沿用品类利润、投资及母子分配四条发行人路径。五年以后所有可付股息形成第五年末终值，按资料日汇率折算一股H股。")
    payment = dict(schema_version=1,method=holder["method"],currency="HKD",model_as_of=data["information_cutoff"],
                   base_case_distributions_per_share=gross,base_case_terminal_equity_value_range_per_share={"year_5":terminals})
    aux = [convert(v) for v in result["secondary_range"]]
    historic = data["last_dividend"]
    paid = historic["hkd_per_ten_shares"]/10
    assert math.isclose(paid, historic["cny_per_ten_shares"]/10*historic["hkd_per_cny"],abs_tol=1e-6)
    return dict(symbol=data["symbol"],report_period=period,value_range=vr,return_model=payment,scenarios=scenarios,
                valuation_note=(f"一股H股对应一股普通股，每港元折{fx}元人民币。品类现金分配折现为主，"
                                f"低、高端分别采用{rates['low']:.0%}和{rates['high']:.0%}；经销产出与正常盈利资本化为辅，每股{aux[0]:.2f}—{aux[1]:.2f}港元。"),
                return_model_note="实付股息预算受购建投入、上划、母公司法定利润及经营现金约束，回购资金和享权股数同步更新。五笔分配及其后独立终值均为税前港元。港股通内地个人现金股息扣20%，第五年末权益不扣股息税。",
                secondary_range_hkd=aux,base_discount_rates=rates,fx_cny_per_hkd=fx,
                southbound_dividend_tax_rate=tax,southbound_net_dividends_hkd=[round(d*(1-tax),6) for d in gross],
                last_dividend_net_hkd=round(paid*(1-tax),6),
                fx_sensitivity={k:[round(vr[side]/factor,3) for side in ("low","high")]
                                for k,factor in (("cny_per_hkd_up_5pct",1.05),("cny_per_hkd_down_5pct",.95))})


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    inputs = json.loads((here/"2026-Q3-input.json").read_text(encoding="utf-8"))
    market, ticker = inputs["issuer_model_symbol"].split(":")
    relative = Path("research", "companies", market, ticker, "models")
    issuer_path = next(parent/relative for parent in here.parents if (parent/relative).is_dir())
    print(json.dumps(calculate(inputs,issuer_path),ensure_ascii=False,allow_nan=False,indent=2))
