"""艾德生物普通股模型，使用同周期经营模块和最新资本桥。"""
import copy
import json
import math
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "2026-Q3"))
import baseline


def calculate(data):
    base = copy.deepcopy(baseline.INPUT)
    base['opening_cash'][0] -= data['post_q3_repurchase_cny_m']
    shares = data['post_cancellation_shares_m']
    base.update(external_shares=shares, parent_registered=shares, parent_paid=shares)
    baseline.SHARES = shares
    checks = baseline.tests()
    baseline.SHARES = shares
    common = baseline.simulate(base)
    low = baseline.value(common, base, .095, .02, .29, .85, 18)
    high = baseline.value(common, base, .085, .025, .31, .75, 22)
    center = baseline.value(common, base)
    dividends = [row['distribution'] / shares for row in common]
    for path, rate in ((low, .095), (high, .085)):
        present = sum(cash / (1 + rate) ** year for year, cash in enumerate(dividends, 1))
        assert math.isclose(path['per_share'], present + path['terminal_per_share'] / (1 + rate) ** 5, abs_tol=1e-8)
    cases = {}
    for name, change, rate in (('structural_bear','structural',.105), ('cyclical_bear','cyclical',.10), ('bull','upside',.085)):
        scenario = base | baseline.CHANGES[change]
        result = baseline.value(baseline.simulate(scenario), scenario, rate)
        cases[name] = {'current':result['per_share'],'terminal_y5':result['terminal_per_share'],'discount_rate':rate}
    anchors = {'structural_bear':round(cases['structural_bear']['current'],2),
               'cyclical_bear':round(cases['cyclical_bear']['current'],2),
               'base_low':round(low['per_share'],2), 'base_high':round(high['per_share'],2), 'bull':round(cases['bull']['current'],2)}
    assert list(anchors.values()) == sorted(anchors.values())
    return {
        'symbol':data['symbol'], 'report_period':data['period'], 'information_cutoff':data['as_of'],
        'value_range':{'currency':'CNY','low':anchors['base_low'],'high':anchors['base_high']},
        'scenarios':{'currency':'CNY',**anchors,'horizon_note':data['horizon_note']},
        'return_model':{'currency':'CNY','schema_version':1,'method':'annual_common_equity_irr_v1','model_as_of':data['as_of'],
            'base_case_distributions_per_share':dividends,
            'base_case_terminal_equity_value_range_per_share':{'year_5':{'low':low['terminal_per_share'],'high':high['terminal_per_share']}}},
        'return_model_note':data['return_model_note'], 'valuation_note':data['valuation_note'],
        'base_center':center['per_share'],'endpoints':{'low':low['method2'],'high':high['method2']},
        'scenario_diagnostics':cases,'checks':checks,
    }


if __name__ == '__main__':
    data = json.loads((HERE / '2026-Q3-input.json').read_text(encoding='utf-8'))
    print(json.dumps(calculate(data),ensure_ascii=False,allow_nan=False,indent=2))
