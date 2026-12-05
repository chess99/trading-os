"""重算当前采用的普通股模型；完整轨迹通过 --full-output 另存工作目录。"""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
spec = importlib.util.spec_from_file_location("research_model_io", ROOT / "research/model_io.py")
model_io = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model_io)

SELECTORS = {'low': {'path': ['value_range', 'low']}, 'high': {'path': ['value_range', 'high']}, 'distributions': {'path': ['holder', 'base_case_distributions_per_share'], 'take': 5}, 'terminal_low': {'path': ['holder', 'base_case_terminal_equity_value_range_per_share', 'year_5', 'low']}, 'terminal_high': {'path': ['holder', 'base_case_terminal_equity_value_range_per_share', 'year_5', 'high']}}
METADATA = {'symbol': 'CN:000333', 'report_period': '2026-Q3', 'information_cutoff': '2026-10-30T02:30:00+00:00', 'valuation_note': '分业务估计经营利润和增长所需资本，按母公司实际可分现金折现，中枢为每股 78.97 元。以 345 亿元正常税后经营利润和 18% 增量资本回报独立复算，得 72.57 元。', 'return_model_note': '未来五年为税前现金分配，首年约 4.03 元含已批准的中期股息 0.50 元。第五年末继承现金、债务、可分利润及稀释股数，按 9% 与 8% 的必要回报率续算。'}

if __name__ == "__main__":
    raise SystemExit(model_io.main(__file__, SELECTORS, METADATA, source_file='stdout.json'))
