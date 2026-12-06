"""用 Decimal 独立核验第五年经营价值、每股权益桥和五条折现路径。"""
from decimal import Decimal
import json
from pathlib import Path


DIRECTORY = Path(__file__).resolve().parent


def read_json(name):
    return json.loads((DIRECTORY / name).read_text(encoding="utf-8"), parse_float=Decimal)


def main():
    inputs = read_json("2026-Q3-input.json")
    result = read_json("2026-Q3-output.json")
    share_count = result["issued_shares_bn"]
    tolerance = Decimal("0.000000001")

    for path in result["paths"].values():
        years = path["distributions_per_share"]
        equity = sum(path["equity_bridge_year5_bn"].values()) / share_count
        exponent = 1 + path["cost_equity"]
        value = equity
        for payment in reversed(years):
            value = (value + payment) / exponent
        assert abs(equity - path["year5_terminal_per_share"]) < tolerance
        assert abs(value - path["value"]) < tolerance

    high = inputs["HIGH"]
    high_path = result["paths"]["base_high"]
    margins = (high["electronics_gm"][-1], high["storage_gm"][-1], high["other_gm"][-1])
    sales = (high["electronics"][-1], high["storage_gwh"][-1] * high["storage_asp"][-1],
             high["other_revenue"][-1])
    profit = (sum(sale * margin for sale, margin in zip(sales, margins))
              - sum(sales) * high["opex"][-1]) * Decimal("0.82")
    assert abs(profit - high_path["nopat_year5_bn"]) < tolerance

    capital = high_path["operating_capital_year1_year5_bn"][-1]
    growth_cash = []
    for growth in high["fade"]:
        extra_profit = profit * growth
        investment = max(extra_profit / high["fade_roic"], capital * growth)
        capital += investment
        profit += extra_profit
        growth_cash.append(profit - investment)
    steady_growth = high["terminal_growth"]
    profit *= 1 + steady_growth
    steady_cash = profit - max(profit * steady_growth / high["terminal_roic"], capital * steady_growth)
    enterprise_value = steady_cash / (high["wacc"] - steady_growth)
    for payment in reversed(growth_cash):
        enterprise_value = (enterprise_value + payment) / (1 + high["wacc"])
    assert abs(enterprise_value - high_path["equity_bridge_year5_bn"]["operating_value"]) < tolerance

    paths = result["paths"]
    assert paths["base_low"]["distributions_per_share"] == paths["base_high"]["distributions_per_share"]
    assert result["extra_warranty_cost_1pct_of_storage_sales_base_cases"][1] < high_path["value"]
    print("五条现金折现、共同分配、第五年经营价值及质保方向核验通过。")


if __name__ == "__main__":
    main()
