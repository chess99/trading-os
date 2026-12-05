"""海螺水泥：python 2026-Q3.py 从同目录输入重建结果。金额为人民币十亿元。"""
import json
from copy import deepcopy
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def historical(row):
    price = sum(row['product_revenue']) * 1000 / row['volume']
    spread = price - row['unit_cost'] + row['unit_depreciation']
    ebitda = row['revenue'] - row['cost'] - row['taxes_selling_admin_rd'] + row['depreciation_amortization']
    residual = ebitda - row['volume'] * spread / 1000
    return dict(net_price=price, cash_spread=spread, ebitda=ebitda, other_net_ebitda=residual)


def bridge(data, p):
    b, s = data['opening'], data['share_basis']
    shares = (s['issued'] - s['a_inventory'] - s['h_inventory_november']) / 1e9
    buyback = (s['h_inventory_november'] - s['h_inventory_september']) * s['post_september_buyback_average_hkd_estimate'] * s['hkd_cny'] / 1e9
    gross = (b['cash'] + b['trading_assets'] + b['near_maturity_deposits'] + b['noncurrent_other']
             - b['nonfinancial_other_H1'] + b['income_certificates_H1'])
    debt = sum(b[key] for key in ['short_debt', 'current_maturities', 'long_debt', 'bonds', 'leases'])
    unrestricted = gross - p['fin_asset_writeoff'] - b['working_cash'] - debt
    common_reserve = unrestricted * (1 - b['ringfenced_cash_share']) - buyback
    return dict(shares_bn=shares, post_q3_buyback_estimate=buyback, gross_financial=gross, debt=debt,
                common_reserve=common_reserve, minority_share_of_net_cash=unrestricted*b['ringfenced_cash_share'])


def operations(p, i, debt, investment):
    margin = p['net_price'][i] - p['cash_unit_cost'][i]
    ebitda = p['volume'][i]*margin/1000 + p['net_other_ebitda'][i]
    ebit = ebitda - p['da'][i]
    tax = max(ebit, 0)*p['cash_tax']
    # 债务本金已在初始储备净除，仅计维持存、贷毛头寸的增量融资成本。
    carry = debt*(p['debt_rate'] - p['liquid_rate']) * (1-p['cash_tax'] if ebit > 0 else 1)
    common_income = (ebit - tax - carry) * p['share_in_ops'] + investment*p['fund_cash_yield']
    cash = common_income + (p['da'][i] - p['capex'][i] - p['working_investment'][i])*p['share_in_ops']
    return dict(spread=margin, ebitda=ebitda, common_income=common_income, cash=cash)


def present_value(dividends, terminal, rate):
    return sum(d/(1+rate)**y for y, d in enumerate(dividends, 1)) + terminal/(1+rate)**len(dividends)


def evaluate(data, p):
    opening = bridge(data, p)
    b = data['opening']
    shares, reserve = opening['shares_bn'], opening['common_reserve']
    investment = (b['equity_investees'] + b['oci_equities'])*p['share_in_ops']
    interest = p['liquid_rate']*(1-p['cash_tax'])
    distributions, cash_path = [], []
    for i in range(5):
        result = operations(p, i, opening['debt'], investment)
        fund_call = b['future_investment_commitment']/2 if i < 2 else 0
        pending_purchase = b['environment_acquisition']*b['conch_environment_ownership'] if i == 0 else 0
        investment += fund_call
        available = reserve*(1+interest) + result['cash'] - fund_call - pending_purchase
        income = result['common_income'] + reserve*interest
        intended = p['dividend_y1_y2'][i]*shares if i < 2 else max(income, 0)*p['operating_payout']
        distribution = min(intended, max(available, 0))
        closing = available-distribution
        assert closing >= 0 and isclose(closing-reserve, reserve*interest + result['cash']-fund_call-pending_purchase-distribution, abs_tol=1e-9)
        cash_path.append(dict(common_fcf=round(result['cash'],4), closing_reserve=round(closing,4), common_income=round(income,4)))
        reserve = closing
        distributions.append(distribution/shares)
    steady = operations(p, 5, opening['debt'], investment)
    # 维持资本、周转与息差已扣。存量可返还资本每年返还期初 alpha 比例，余款产生利息。
    release, rate = p['reserve_release'], p['rate']
    operating_terminal = steady['cash']/rate
    reserve_terminal = reserve*(release+interest)/(rate+release)
    terminal = (operating_terminal+reserve_terminal)/shares
    assert steady['cash'] >= 0 and all(x >= 0 for x in distributions)
    value = present_value(distributions,terminal,rate)
    return dict(pv=value, terminal=terminal, dividends=distributions, terminal_share=terminal/(1+rate)**5/value,
                steady_common_fcf=steady['cash'], terminal_operating=operating_terminal/shares,
                terminal_reserve=reserve_terminal/shares, annual=cash_path, bridge=opening)


def parameters(data, name):
    p=deepcopy(data['base_low'])
    for key,value in data['variants'].get(name, {}).items():
        if key.endswith('_terminal'):
            p[key.removesuffix('_terminal')][-1] = value
        else:
            p[key]=value
    return p


def build(data):
    names=['structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull']
    paths={name:evaluate(data,parameters(data,name)) for name in names}
    values=[paths[name]['pv'] for name in names]
    assert values == sorted(values)
    low, high = paths['base_low'], paths['base_high']
    assert low['dividends'] == high['dividends']
    assert isclose(present_value([1]*5,10,.1),10,abs_tol=1e-12)
    # 经同一经营函数手算：1亿吨×60元/吨=60亿元EBITDA；折旧=维护20亿元，税25%，普通股得30亿元。
    p=parameters(data,'base_low')
    for key,value in {'volume':100,'net_price':210,'cash_unit_cost':150,'net_other_ebitda':0,'da':2,'capex':2,'working_investment':0}.items():
        p[key][0]=value
    p['share_in_ops']=1
    assert isclose(operations(p,0,0,0)['cash'],3)
    checks={}
    for key,r,roe in zip(['low','high'],[parameters(data,s)['rate'] for s in ('base_low','base_high')],data['check_roe']):
        bvps=(data['opening']['common_equity']-low['bridge']['post_q3_buyback_estimate'])/low['bridge']['shares_bn']
        checks[key]=bvps*roe/r
    sensitivity={}
    for label,mod in [('steady_spread_minus_5', 'price'),('release_half','release'),('plan_rejected','dividend')]:
        p=parameters(data,'base_low')
        if mod=='price': p['net_price'][-1]-=5
        elif mod=='release': p['reserve_release']/=2
        else: p['dividend_y1_y2']=[0.40,0.40]
        sensitivity[label]=round(evaluate(data,p)['pv'],4)
    scenarios={'currency':'CNY',**{key:round(paths[key]['pv'],2) for key in names},'horizon_note':data['horizon_note']}
    interval=dict(currency='CNY',low=scenarios['base_low'],high=scenarios['base_high'])
    return_model=dict(schema_version=1,method='annual_common_equity_irr_v1',currency='CNY',model_as_of=data['cutoff'],
        base_case_distributions_per_share=[round(x,6) for x in low['dividends']],
        base_case_terminal_equity_value_range_per_share={'year_5':{'low':round(low['terminal'],6),'high':round(high['terminal'],6)}})
    for key,r in [('low',.10),('high',.09)]:
        assert abs(present_value(return_model['base_case_distributions_per_share'],return_model['base_case_terminal_equity_value_range_per_share']['year_5'][key],r)-interval[key])<.006
    return dict(symbol=data['symbol'],report_period=data['report_period'],information_cutoff=data['cutoff'],value_range=interval,
        return_model=return_model,scenarios=scenarios,
        valuation_note='主法从水泥熟料自产吨现金制造价差推算必要资本后的普通股现金，分年处理既有储备。基准两端普通股折现率10%和9%。辅助采用正常化ROE与人民币普通股账面价值，单独检验。',
        return_model_note='前两年的现金按2026—2027财年分红修订议案获批且满足分配条件估计，首个年度包含2026末期和下一次中期。后续按盈利、资本开支和可用资金预算。第五年末将稳定经营现金与尚未分配储备的未来返还折现，持续持有人现金不含库存购回。',
        historical_bridge={k:historical(v) for k,v in data['history'].items()},
        opening_bridge=low['bridge'],pb_roe_check=checks,sensitivity_low=sensitivity,
        paths={k:{'terminal_share':round(v['terminal_share'],4),'steady_common_fcf':round(v['steady_common_fcf'],4),
                  'terminal_operating':round(v['terminal_operating'],4),'terminal_reserve':round(v['terminal_reserve'],4),
                  'annual':v['annual']} for k,v in paths.items()})


if __name__=='__main__':
    data=json.loads((HERE/'2026-Q3-input.json').read_text())
    (HERE/'2026-Q3-output.json').write_text(json.dumps(build(data),ensure_ascii=False,indent=2)+'\n')
