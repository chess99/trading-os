"""蜜雪集团H股。运行 python3 2026-H1.py，从同目录输入生成同名期末输出。"""
import json
from math import isclose
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PERIOD = '2026-H1'


def discounted(amounts, rate):
    return sum(value / (1 + rate) ** year for year, value in enumerate(amounts, 1))


def mature_value(stored, next_free, growth, rate, yield_rate, release, new_payout):
    """年末付新现金的一部分及期初现金的一部分，余款留存生息。"""
    assert rate > growth and rate > yield_rate
    stored_factor = release / (rate - yield_rate + release)
    flow_factor = new_payout + (1 - new_payout) * stored_factor
    return stored * stored_factor + next_free * flow_factor / (rate - growth)


def bridge(data):
    f, c = data['facts'], data['common']
    parent_share = f['parent_net_profit'] / f['group_net_profit']
    special = f['special_per_original_share'] * f['common_shares']
    # 先估整个集团的普通股可用现金份额，再全额扣已付给发行人股东的特别股息。
    surplus = (f['time_cash_and_wealth'] - f['restricted_cash'] - c['operating_cash_floor'] - f['bank_debt']) * parent_share - special
    return {
        'parent_share': parent_share, 'special': special, 'surplus': surplus,
        'diluted_shares': f['common_shares'] + f['award_new_shares'],
        'award_proceeds': f['award_new_shares'] * f['award_price_hkd'] * f['cny_per_hkd'],
        'parent_legal_opening': f['parent_reserves_fy25'] - special,
        'ttm_parts': [a - b + d for a, b, d in zip(f['fy25'], f['h125'], f['h126'])],
    }


def project(data, path, rate):
    c, f, b = data['common'], data['facts'], bridge(data)
    parts = b['ttm_parts'][:]
    revenue = sum(parts)
    cash = b['surplus']
    legal = b['parent_legal_opening']
    blended_capital = path['net_fixed_per_revenue'] + path['working_per_revenue']
    ordinary_fraction = b['parent_share']
    history = []
    for y in range(1, 11):
        prior_revenue = revenue
        if y <= 5:
            i = y - 1
            parts[0] *= (1 + path['network_growth'][i]) * (1 + path['goods_per_store_growth'][i])
            parts[1] *= 1 + path['equipment_growth'][i]
            parts[2] *= 1 + path['service_growth'][i]
            revenue = sum(parts)
            growth = revenue / prior_revenue - 1
            margin = path['ebit_margin'][i]
            capital_ratio = blended_capital
            extra = path['extra_maintenance']
        else:
            weight = (y - 5) / 5
            growth = (1 - weight) * history[4]['growth'] + weight * path['terminal_growth']
            revenue *= 1 + growth
            margin = (1 - weight) * path['ebit_margin'][-1] + weight * path['terminal_margin']
            capital_ratio = (1 - weight) * blended_capital + weight * path['mature_capital_per_revenue']
            extra = (1 - weight) * path['extra_maintenance']
        # 缩量时不预设设备、仓租或备货都能快速变现。
        reinvestment = max(0, revenue - prior_revenue) * capital_ratio + extra
        nopat = revenue * margin * (1 - c['tax'])
        free = (nopat - reinvestment) * ordinary_fraction
        if y <= 5:
            # 法定利润与现金分别核算。仅用于限制派息，上划不增加集团现金。
            own_earning = min(f['standalone_profit_fy25'], max(free, 0))
            legal += own_earning + path['upstream_fraction'] * max(free - own_earning, 0)
            dividend = min(legal, free * path['dividend_fraction'][i])
            legal -= dividend
        else:
            # 随业务成熟，经营现金与历年可汇回积余分别转成股利。
            new_payout = (1 - weight) * path['dividend_fraction'][-1] + weight * path['mature_new_cash_payout']
            dividend = new_payout * free + weight * path['mature_stored_cash_payout'] * cash
        subscription = b['award_proceeds'] / 3 if y <= 3 else 0
        previous_cash = cash
        cash += previous_cash * c['cash_yield_after_tax'] + free + subscription - dividend
        assert cash >= 0 and 0 <= dividend <= previous_cash + free + subscription
        assert isclose(cash - previous_cash, previous_cash * c['cash_yield_after_tax'] + free + subscription - dividend)
        history.append(dict(year=y, revenue=revenue, growth=growth, margin=margin, reinvestment=reinvestment,
                            nopat=nopat, free=free, dividend=dividend, cash=cash))
    g = path['terminal_growth']
    next_free = (revenue * (1 + g) * path['terminal_margin'] * (1 - c['tax'])
                 - revenue * g * path['mature_capital_per_revenue']) * ordinary_fraction
    y10_value = mature_value(cash, next_free, g, rate, c['cash_yield_after_tax'],
                             path['mature_stored_cash_payout'], path['mature_new_cash_payout'])
    dividends = [row['dividend'] for row in history]
    conversion = b['diluted_shares'] * f['cny_per_hkd']
    y5 = (discounted(dividends[5:], rate) + y10_value / (1 + rate)**5) / conversion
    dps = [amount / conversion for amount in dividends[:5]]
    value = discounted(dps, rate) + y5 / (1 + rate)**5
    assert isclose(discounted(dividends, rate) + y10_value / (1 + rate)**10, value * conversion)
    return dict(value=value, dps=dps, year5=y5, final_share=y5 / (1 + rate)**5 / value,
                year10_share=y10_value / (1 + rate)**10 / conversion / value, history=history)


def calculate(data):
    c, f, b = data['common'], data['facts'], bridge(data)
    p = data['paths']['base']
    low, high = (project(data, p, r) for r in c['base_rates'])
    assert low['dps'] == high['dps']
    r2 = lambda x: round(x, 2)
    anchor = {name: r2(project(data, data['paths'][name], data['paths'][name]['rate'])['value'])
              for name in ('structural_bear', 'cyclical_bear', 'bull')}
    values = [anchor['structural_bear'], anchor['cyclical_bear'], r2(low['value']), r2(high['value']), anchor['bull']]
    assert values == sorted(values) and values[0] >= 0
    # 方法二：前瞻经营利润乘独立正常化倍数；盈余现金按缓慢释放估价。认购款用对应到账日折现。
    secondary = []
    for rate, multiple in zip(c['base_rates'], c['normal_multiple']):
        release = p['mature_stored_cash_payout']
        cash_value = mature_value(b['surplus'], 0, 0, rate, c['cash_yield_after_tax'], release, 0)
        payment = discounted([b['award_proceeds'] / 3] * 3, rate) * release / (rate - c['cash_yield_after_tax'] + release)
        operating = low['history'][0]['nopat'] * b['parent_share'] * multiple
        secondary.append(r2((operating + cash_value + payment) / (b['diluted_shares'] * f['cny_per_hkd'])))
    # 将经营利润率统一减1个百分点并保持其余条件；延后成熟上划单独测试。
    slower = dict(p, mature_stored_cash_payout=p['mature_stored_cash_payout']/2)
    margin_down = dict(p, ebit_margin=[m-0.01 for m in p['ebit_margin']], terminal_margin=p['terminal_margin']-0.01)
    mid_rate = sum(c['base_rates']) / 2
    rows = low['history']
    notes = {
      'horizon': '各情景均为资料日一股H股税前港元现值。结构性受损时店均供货、经营利润率和上划能力长期下降；周期偏弱时承受两年压力再修复；基准与较乐观路径分别反映缓慢企稳与冷链利用率改善。五年后按五年显性过渡及成熟期资本需求计价。',
      'value': '普通股股利与留存现金释放折现为主，基准采用同一经营及分配路径，以10.5%与9.0%折现。正常化经营盈利倍数作校验。集团资金先扣营运底金与已付特别股息，再按流动速度计价。',
      'returns': '首两年不预计常规分配，后三年按归属普通股的经营自由现金的10%、15%、20%预算，受母公司法定利润约束。终值含第六年以后经营股利与积余现金的逐年释放；9月已授奖励全额稀释，11月回购意向无常态净注销。港元值税前，港股通内地个人股息按20%扣缴。'
    }
    return {
        'symbol': data['symbol'], 'report_period': PERIOD,
        'value_range': {'low': values[2], 'high': values[3], 'currency':'HKD'},
        'return_model': {'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency':'HKD', 'model_as_of':data['as_of'],
                         'base_case_distributions_per_share': [round(d, 4) for d in low['dps']],
                         'base_case_terminal_equity_value_range_per_share': {'year_5': {'low': r2(low['year5']), 'high': r2(high['year5'])}}},
        'scenarios': {'currency':'HKD', 'structural_bear':values[0], 'cyclical_bear':values[1], 'base_low':values[2], 'base_high':values[3], 'bull':values[4], 'horizon_note':notes['horizon']},
        'valuation_note':notes['value'], 'return_model_note':notes['returns'],
        'audit': {'opening_bridge': {k:round(v,6) if isinstance(v, float) else v for k,v in b.items()}, 'normal_earnings_check_hkd':secondary,
                  'base_rates_low_high':c['base_rates'], 'year5_terminal_pv_share':[round(v['final_share'],4) for v in (low,high)],
                  'year10_continuation_pv_share':[round(v['year10_share'],4) for v in (low,high)],
                  'years_1_5_base': [{k:round(v,4) for k,v in row.items()} for row in rows[:5]],
                  'incremental_operating_return_y1_to_y5':round((rows[4]['nopat']-rows[0]['nopat']) / sum(row['reinvestment'] for row in rows[1:5]),4),
                  'mid_rate_sensitivity_hkd': {key:r2(project(data, sub, mid_rate)['value']) for key,sub in [('base',p),('margin_minus_1pp',margin_down),('mature_release_halved',slower)]}}
    }


if __name__ == '__main__':
    # 手算：若年初库存现金100、每年付10%，永久经营现金10即生即付，无利息及增长，10%折现，现值50+100。
    assert isclose(mature_value(100, 10, 0, 0.10, 0, 0.10, 1), 150)
    data = json.loads((ROOT / f'{PERIOD}-input.json').read_text())
    (ROOT / f'{PERIOD}-output.json').write_text(json.dumps(calculate(data), ensure_ascii=False, indent=2) + '\n')
