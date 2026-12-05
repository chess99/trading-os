"""按同一期青岛啤酒发行人模型换算H股；运行本文件生成相邻的估值结果。"""
import argparse
import json
import math
from pathlib import Path
from runpy import run_path


def calculate(directory):
    config=json.loads((directory/"2026-Q3-input.json").read_text())
    period=config["report_period"]
    market,ticker=config["issuer_model_symbol"].split(":")
    relative=Path("research","companies",market,ticker,"models")
    issuer=next(p/relative for p in directory.parents if (p/relative/(period+".py")).is_file())
    inputs=json.loads((issuer/(period+"-input.json")).read_text())
    raw=run_path(str(issuer/(period+".py")))["run"](inputs)
    assert raw["symbol"] == config["issuer_model_symbol"]
    assert all(raw[k]==config[k] for k in ("report_period","information_cutoff"))
    count=config["issued_a"]+config["issued_h"]-config["treasury_shares"]
    assert count==round(inputs["facts"]["shares_billion"]*1e9)
    fx=config["cny_per_hkd"]
    ordinary_units=config["security_basis"]["ordinary_shares_per_unit"]
    assert fx>0 and ordinary_units==1 and 0<=config["southbound_dividend_tax_rate"]<1

    def hkd(cny, places):
        return round(cny*ordinary_units/fx,places)

    assert hkd(fx,6)==1
    names=("structural_bear","cyclical_bear","base_low","base_high","bull")
    cases=raw["diagnostics"]
    anchors={name:hkd(cases[name]["value"],2) for name in names}
    assert list(anchors.values())==sorted(anchors.values())
    assert all(abs(anchors[k]*fx-raw["scenarios"][k])<=0.011 for k in names)
    ds=[hkd(d,6) for d in raw["return_model"]["base_case_distributions_per_share"]]
    terms={s:hkd(cases["base_"+s]["terminal"],6) for s in ("low","high")}
    rates=dict(zip(("low","high"),inputs["core_discount_rates"]))
    for s,r in rates.items():
        pv=sum(d/(1+r)**i for i,d in enumerate(ds,1))+terms[s]/(1+r)**5
        assert math.isclose(pv,anchors["base_"+s],abs_tol=0.0051)
    note="每股H股享有一股普通股权益。把发行人主法的五年税前分红与其后母公司可付现金按1港元兑0.85603元人民币换算，基准低、高端分别按9.5%、8.5%折现。辅助法独立估计正常化经营自由现金和超额理财本金的缓慢返还。"
    rm_note="税前港元等值沿用2027—2031年普通股预计分红及第五年末剩余权益。股数为13.64195亿股。港股通境内个人按股息扣税20%，第五年终值保留全额；实际现金按每次分派的汇率和登记安排结算。"
    model={**raw["return_model"],"currency":"HKD","base_case_distributions_per_share":ds,
           "base_case_terminal_equity_value_range_per_share":{"year_5":terms}}
    return {"symbol":config["symbol"],"report_period":period,"information_cutoff":config["information_cutoff"],
            "value_range":{"low":anchors["base_low"],"high":anchors["base_high"],"currency":"HKD"},
            "scenarios":dict(currency="HKD",**anchors,horizon_note="四条路径共用A/H股本和汇率。结构性弱势持续消耗单位利润，周期偏弱路径预计终端需求部分恢复，基准和较乐观路径均计入渠道与设备投资。"),
            "return_model":model,"valuation_note":note,"return_model_note":rm_note,
            "issuer_model_symbol":raw["symbol"],"eligible_shares":count,"discount_rates":rates,"cny_per_hkd":fx,
            "southbound_dividend_tax_rate":config["southbound_dividend_tax_rate"],
            "base_midpoint_hkd":hkd(cases["base"]["value"],4),"owner_earnings_hkd":hkd(raw["owner_earnings"]["value"],4),
            "channel_cost_sensitivity_hkd":hkd(raw["sensitivity"]["channel_extra_50_per_kl"],4),
            "capex_sensitivity_hkd":hkd(raw["sensitivity"]["net_invest_extra_0_5bn"],4),
            "terminal_pv_fractions":{s:cases["base_"+s]["terminal_pv_share"] for s in ("low","high")},
            "fx_sensitivity":{"cny_per_hkd_up_5pct":{s:round(cases["base_"+s]["value"]/(1.05*fx),2) for s in rates},
                              "cny_per_hkd_down_5pct":{s:round(cases["base_"+s]["value"]/(0.95*fx),2) for s in rates}}}


if __name__=="__main__":
    folder=Path(__file__).resolve().parent
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=folder/"2026-Q3-output.json")
    args=parser.parse_args()
    args.output.write_text(json.dumps(calculate(folder),ensure_ascii=False,indent=2)+"\n")
