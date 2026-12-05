"""按当期发行人源码和输入复算未舍入的每股权益，再换算为港元。"""
import argparse
import json
import math
from pathlib import Path
import runpy


def to_hkd(cny, ordinary_shares_per_unit, cny_per_hkd):
    return cny * ordinary_shares_per_unit / cny_per_hkd


def build(inputs, issuer_dir):
    p = inputs['report_period']
    issuer_inputs = json.loads((issuer_dir / f'{p}-input.json').read_text())
    assert issuer_inputs['symbol'] == inputs['issuer_model_symbol']
    assert issuer_inputs['report_period'] == p and issuer_inputs['information_cutoff'] == inputs['information_cutoff']
    issuer = runpy.run_path(str(issuer_dir / f'{p}.py'))
    adopted = issuer['build_output'](issuer_inputs)
    shares = inputs['issued_a'] + inputs['issued_h'] + inputs['h_plan_max_shares']
    f = issuer_inputs['facts']
    assert shares == round((f['legal_shares_yi'] + f['h_plan_max_yi']) * 1e8)
    unit = inputs['security_basis']['ordinary_shares_per_unit']
    fx = inputs['cny_per_hkd']
    assert fx > 0 and unit > 0 and math.isclose(to_hkd(8, 1, .8), 10)

    def translate(value):
        return to_hkd(value, unit, fx)

    paths = dict(issuer_inputs['paths'])
    for name, parameter in issuer_inputs['base_endpoints'].items():
        paths[name] = {**paths['base'], **parameter}
    anchors = {}
    base = {}
    for name in ('structural_bear','cyclical_bear','base_low','base_high','bull'):
        result = issuer['main_path'](issuer_inputs, paths[name])
        assert round(result['value'],2) == adopted['scenarios'][name]
        anchors[name] = round(translate(result['value']),2)
        if name in ('base_low','base_high'):
            base[name] = result
    assert list(anchors.values()) == sorted(anchors.values())
    assert base['base_low']['dps'] == base['base_high']['dps']
    gross = [round(translate(v),6) for v in base['base_low']['dps']]
    terminals = {s:round(translate(base['base_'+s]['terminal5']),6) for s in ('low','high')}
    for s,end in terminals.items():
        case = 'base_'+s
        assert round(issuer['present_value'](gross,end,base[case]['rate']),2) == anchors[case]
    secondary = {s:round(translate(issuer['secondary'](issuer_inputs, q, paths['base'])),2) for s,q in issuer_inputs['secondary'].items()}
    tax = inputs['tax_rate']
    payment = {**adopted['return_model'], 'currency':'HKD','base_case_distributions_per_share':gross,
               'base_case_terminal_equity_value_range_per_share':{'year_5':terminals}}
    return dict(symbol=inputs['symbol'],report_period=p,information_cutoff=inputs['information_cutoff'],
                value_range=dict(low=anchors['base_low'],high=anchors['base_high'],currency='HKD'),
                scenarios=dict(currency='HKD',**anchors,horizon_note='采用与A股一致的药品销售、许可收款和研发路径，以资料日中间价换算一股H股权益。结构性不利包含研发回报下滑，周期性弱保留新品入院恢复，基准两端共用同组五年分配。'),
                return_model=payment,
                valuation_note=f"主方法折现发行人普通股分配和留存资金，基准两端采用10.3%和9.3%。辅助方法核对第五年税后经营盈利与新增资本回报，折合{secondary['low']:.2f}—{secondary['high']:.2f}港元。每港元折{fx}元人民币。",
                return_model_note='每股股息及第五年末普通股终值均为税前港元金额。前五年股息从集团现金扣除，未来终值含其后分配和逐步释放的留存资金。港股通内地个人只对实际股息扣20%红利税。',
                secondary_hkd=secondary,discounts={s:base['base_'+s]['rate'] for s in ('low','high')},
                southbound_net_distributions_hkd=[round(v*(1-tax),6) for v in gross],southbound_dividend_tax_rate=tax,
                historic_net_dividend_hkd=round(inputs['last_dividend_hkd']*(1-tax),6),fully_diluted_shares=shares,
                fx_sensitivity={name:[round(translate(base['base_'+side]['value'])/change,2) for side in ('low','high')]
                                for name,change in [('cny_per_hkd_up_5pct',1.05),('cny_per_hkd_down_5pct',.95)]})


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input',type=Path,default=here/'2026-Q3-input.json')
    parser.add_argument('--output',type=Path,default=here/'2026-Q3-output.json')
    args = parser.parse_args()
    inputs = json.loads(args.input.read_text())
    market,ticker = inputs['issuer_model_symbol'].split(':')
    relative = Path('research','companies',market,ticker,'models')
    for parent in here.parents:
        directory = parent / relative
        if (directory / (inputs['report_period']+'.py')).is_file():
            break
    else:
        raise FileNotFoundError(f"需要同周期发行人源码和输入：{relative}")
    args.output.write_text(json.dumps(build(inputs,directory),ensure_ascii=False,indent=2,allow_nan=False)+'\n')


if __name__ == '__main__':
    main()
