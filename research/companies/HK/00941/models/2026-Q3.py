"""用同周期中国移动人民币经营模型计算每股港元结果。按仓库目录布局运行本文件。"""

import json
import runpy
from pathlib import Path


def calculate(folder):
    config = json.loads((folder / "2026-Q3-input.json").read_text())
    period = config["report_period"]
    assert config["issuer_model_symbol"] == "CN:600941" and period == "2026-Q3"
    assert config["ordinary_shares_per_unit"] == 1 and config["currency"] == "HKD"
    issuer_folder = folder.parents[2] / "CN" / "600941" / "models"
    inputs = json.loads((issuer_folder / f"{period}-input.json").read_text())
    assert inputs["symbol"] == config["issuer_model_symbol"]
    assert config["information_cutoff"] == inputs["information_cutoff"]
    assert config["hkd_cny"] == inputs["shares"]["hkd_cny"]
    inputs["symbol"] = config["symbol"]
    result = runpy.run_path(str(issuer_folder / f"{period}.py"))["calculate"](inputs)
    # 持有人合同全部使用税前股息。按两级预扣只记录税率，供下游计算现金到账。
    net_fraction = (1 - config["issuer_withholding"]) * (
        1 - config["personal_withholding_on_balance"]
    )
    result["southbound_dividend_tax_rate"] = round(1 - net_fraction, 4)
    return result


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    result = calculate(folder)
    (folder / "2026-Q3-output.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    )
