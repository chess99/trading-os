"""由A股同周期源码及输入重算发行人现金，以H股相同权利及当日汇率列示。"""

from math import isclose
from pathlib import Path
import json
import runpy

HERE = Path(__file__).resolve().parent


def hkd_per_unit(amount_cny_per_share, shares_per_unit, cny_per_hkd):
    return amount_cny_per_share * shares_per_unit / cny_per_hkd


def calculate(data):
    period = data["report_period"]
    market, ticker = data["issuer_model_symbol"].split(":")
    relative = Path("research", "companies", market, ticker, "models", period + ".py")
    source = next(parent / relative for parent in HERE.parents if (parent / relative).is_file())
    issuer = runpy.run_path(str(source))
    facts = issuer["DATA"]
    assert facts["symbol"] == data["issuer_model_symbol"]
    assert facts["report_period"] == period
    assert facts["information_cutoff"] == data["information_cutoff"]
    entitled = data["a_shares"] + data["h_shares"] - data["treasury_shares"]
    assert isclose(issuer["SHARES"] * 1e9, entitled, abs_tol=0.5)
    ratio = data["security_basis"]["ordinary_shares_per_unit"]
    fx = data["cny_per_hkd"]
    assert ratio == 1 and fx > 0
    # 一股假设分配人民币八角，每港元兑八角人民币恰得一港元。
    assert hkd_per_unit(0.8, 1, 0.8) == 1.0

    run = issuer["run"]
    paths = {name: run(config["kind"], config["rate"]) for name, config in facts["paths"].items()}
    assert all(path["failure"] is None for path in paths.values())
    central = run()
    auxiliary = run("capital")

    def convert(amount, digits=2):
        return round(hkd_per_unit(amount, ratio, fx), digits)

    scenarios = {name: convert(path["value"]) for name, path in paths.items()}
    assert list(scenarios.values()) == sorted(scenarios.values())
    cash = [convert(d, 6) for d in central["distributions"]]
    terminal = {}
    five_year_pv = {}
    for side in ("low", "high"):
        path = paths["base_" + side]
        rate = path["rate"]
        assert path["distributions"] == central["distributions"]
        terminal[side] = convert(path["terminal_y5"])
        dividend_pv = sum(d / (1 + rate) ** year for year, d in enumerate(cash, 1))
        terminal_pv = hkd_per_unit(path["terminal_y5"], ratio, fx) / (1 + rate) ** 5
        assert abs(dividend_pv + terminal_pv - scenarios["base_" + side]) < 0.01
        five_year_pv[side] = {
            "discount_rate": rate,
            "dividend_pv": round(dividend_pv, 6),
            "terminal_pv": round(terminal_pv, 6),
        }
    valuation_note = (
        f"共享发行人的销量、分业务利润和资本预算，以母公司可向普通股实际支付的现金折现为主，"
        f"生产资本收益率法辅助。每股H股对应一股普通股，按1港元兑{fx:.5f}元人民币折算，两端以10.5%及9.5%折现。"
    )
    return_note = (
        "持有人五年输入为每股税前现金股息与第五年末剩余普通权益。第六年以后可支付股息分别以10.5%及9.5%折至第五年。"
        f"内地个人经港股通现金股息税率{data['southbound_dividend_tax_rate']:.0%}，个税仅在展示层作用于股息。"
    )
    return {
        "symbol": data["symbol"],
        "report_period": period,
        "information_cutoff": data["information_cutoff"],
        "valuation_note": valuation_note,
        "return_model_note": return_note,
        "value_range": {
            "currency": "HKD",
            "low": scenarios["base_low"],
            "high": scenarios["base_high"],
        },
        "return_model": {
            "schema_version": 1,
            "method": "annual_common_equity_irr_v1",
            "currency": "HKD",
            "model_as_of": data["information_cutoff"],
            "base_case_distributions_per_share": cash,
            "base_case_terminal_equity_value_range_per_share": {"year_5": terminal},
        },
        "scenarios": {
            "currency": "HKD",
            **scenarios,
            "horizon_note": "同一基准现金流换算的截止日税前每股港元现值。结构性不利反映长期单位利润、资本周转及母公司上划转弱，周期低谷在第三年后恢复，乐观情景为更快出口承担更多固定资本。",
        },
        "ordinary_shares": entitled,
        "cny_per_hkd": fx,
        "primary_central_hkd": convert(central["value"]),
        "secondary_hkd": convert(auxiliary["value"]),
        "terminal_pv_share": round(central["tail_pv_after_y5"] / central["value"], 4),
        "five_year_pv": five_year_pv,
        "fx_sensitivity": {
            f"{fx * change:.5f}": {
                side: round(hkd_per_unit(paths["base_" + side]["value"], ratio, fx * change), 2)
                for side in ("low", "high")
            }
            for change in (0.95, 1.05)
        },
    }


if __name__ == "__main__":
    config = json.loads((HERE / "2026-Q3-input.json").read_text(encoding="utf-8"))
    result = calculate(config)
    (HERE / "2026-Q3-output.json").write_text(
        json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8"
    )
