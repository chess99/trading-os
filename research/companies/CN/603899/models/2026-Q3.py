#!/usr/bin/env python3
"""复算晨光股份三季报的普通股价值与五年持有人现金。金额为人民币亿元。"""
import argparse
from copy import deepcopy
import json
from math import isclose
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE / '2026-Q3'))
import baseline as engine

HORIZON_NOTE = (
    '四种情景均按各自2027—2031年可付现金与第五年末普通股权益折现。基准两端共享同一组五年现金，'
    '按各端普通股成本折现，2032—2036年经营随风险成本及稳态增长过渡。'
    '结构受损与周期偏弱分别体现长期账期恶化和两年结算压力。乐观路径承担开店资本，要求毛利和周转改善。'
    '分拆发行完成前采用现有持股。'
)


def update_cash(data):
    inputs = deepcopy(data['financial_inputs'])
    buyback = data['buyback_update']
    q3 = inputs['history']['q3']
    cumulative = buyback['cumulative_spent_cny'] / 1e8
    fees = buyback['post_quarter_fee_budget_cny'] / 1e8
    increment_since_proxy = cumulative - q3['buyback_spend_oct15']

    assert buyback['cumulative_shares'] == buyback['october_cumulative_shares'] + buyback['november_shares']
    assert abs(buyback['cumulative_spent_cny'] - buyback['october_cumulative_spent_cny']
               - buyback['november_spent_cny']) <= 100  # 三个披露中心相加有万元两位的舍入差
    assert cumulative >= q3['buyback_spend_sep']
    assert increment_since_proxy >= 0 and fees >= 0
    # 历史引擎沿用最早回购更新日期作为键名。这里提供同一项的最新累计值。
    q3['buyback_spend_oct15'] = cumulative
    q3['cash'] -= fees
    inputs['opening']['parent_liquid_proxy'] -= increment_since_proxy + fees
    return inputs


def holder_cash_value(distributions, terminal, rate):
    assert len(distributions) == 5 and rate > 0
    dividend_pv = sum(distribution / (1 + rate) ** year
                      for year, distribution in enumerate(distributions, start=1))
    terminal_pv = terminal / (1 + rate) ** len(distributions)
    present_value = dividend_pv + terminal_pv
    return {
        'ordinary_equity_discount_rate': rate,
        'dividend_present_value_per_share': dividend_pv,
        'terminal_present_value_per_share': terminal_pv,
        'holder_present_value_per_share': present_value,
        'holder_terminal_pv_fraction': terminal_pv / present_value if present_value else None,
    }


def holder_endpoints(inputs, cases, rates):
    base = cases['base']
    ledger = base['holder_ledger']
    shares = inputs['shares']
    rows = ledger['ledger']
    distributions = [entry['payment_gate']['paid'] / shares for entry in rows]
    assert len(distributions) == 5 and distributions == ledger['distributions_per_share']
    assert isclose(rows[-1]['payment_gate']['group_cash_after'], ledger['end_group_free'])
    endpoints = {}
    for side in ('low', 'high'):
        config = deepcopy(base['config'])
        endpoint_config = cases[f'core_{side}']['config']
        for key in ('discount', 'terminal_growth'):
            config[key] = endpoint_config[key]
        operating_rows = engine.operating_path(inputs, config)
        assert operating_rows[:5] == base['operating_rows'][:5]
        future_operating_value = engine.operating_value_at(operating_rows, config, 5)['total']
        retained_cash = ledger['end_group_free']
        other_assets = base['opening_bridge']['other_nonoperating_investments_value']
        terminal = (future_operating_value + retained_cash + other_assets) / shares
        endpoints[side] = {
            'terminal_per_share': terminal,
            'year5_operating_equity_100m': future_operating_value,
            'year5_excess_cash_after_paid_dividend_100m': retained_cash,
            'other_investments_100m': other_assets,
            **holder_cash_value(distributions, terminal, rates[side]),
        }
    assert endpoints['low']['terminal_per_share'] <= base['year5_equity_per_share'] <= endpoints['high']['terminal_per_share']
    return distributions, endpoints


def summarize_case(case, rate):
    bridge = case['opening_bridge']
    ledger = case['holder_ledger']
    distributions = ledger['distributions_per_share']
    terminal = case['year5_equity_per_share']
    return {
        'operating_asset_value_per_share': case['current_value_per_share'],
        'distributions_per_share': distributions,
        'case_terminal_per_share': terminal,
        'holder_cash_value': holder_cash_value(distributions, terminal, rate),
        'near_year_common_profit_budget_100m': [row['common_accounting_profit_budget'] for row in ledger['ledger'][:2]],
        'opening_excess_net_financial_assets_100m': bridge['opening_excess_net_financial_assets'],
        'opening_minority_financial_rights_100m': bridge['noncommon_financial_assets_estimate'],
        'opening_parent_free_liquidity_proxy_100m': bridge['parent_free_liquidity_proxy'],
        'operating_pv_100m': case['current_operating_value']['total'],
        'other_investments_100m': bridge['other_nonoperating_investments_value'],
        'remaining_employee_buyback_pv_100m': case['remaining_buyback_pv'],
        'group_year5_free_cash_100m': ledger['end_group_free'],
        'parent_year5_free_cash_100m': ledger['end_parent_free'],
        'terminal_pv_fraction_of_operating_asset_valuation': case['current_terminal_pv_fraction'],
    }


def ipo_sensitivity(terms, shares):
    old_total = terms['total_existing_shares']
    parent = terms['parent_existing_shares']
    old_stake = parent / old_total
    new_fraction = terms['new_issue_fraction_cap']
    issued = old_total * new_fraction / (1 - new_fraction)
    overallotment = issued * terms['overallotment_fraction_cap']
    pre_money = terms['illustrative_pre_money_equity_100m']

    def common_change_per_share(issue_price_factor):
        proceeds = pre_money * issue_price_factor * issued / old_total
        return (parent / (old_total + issued) * (pre_money + proceeds) - old_stake * pre_money) / shares

    assert isclose(common_change_per_share(1), 0, abs_tol=1e-10)
    return {
        'current_economic_stake': old_stake,
        'stake_at_maximum_initial_issue': parent / (old_total + issued),
        'stake_with_maximum_initial_issue_and_overallotment': parent / (old_total + issued + overallotment),
        'illustrative_pre_money_equity_100m': pre_money,
        'value_change_per_share_at_half_fair_issue_price': common_change_per_share(0.5),
        'value_change_per_share_at_fair_issue_price': common_change_per_share(1),
    }


def calculate(data):
    inputs = update_cash(data)
    engine.hand_cases()
    assert isclose(holder_cash_value([1] * 5, 10, 0.10)['holder_present_value_per_share'], 10)
    cases = {name: engine.run_case(inputs, name) for name in inputs['cases']}
    assert all(case['holder_ledger']['feasible'] for case in cases.values())
    rates = data['holder_discount_rates']
    distributions, endpoints = holder_endpoints(inputs, cases, rates['common_base_endpoints'])
    case_bridge = {name: summarize_case(case, rates['cases'].get(name, case['config']['discount']['core']))
                   for name, case in cases.items()}
    scenario_values = {
        'structural_bear': case_bridge['structural_adverse']['holder_cash_value']['holder_present_value_per_share'],
        'cyclical_bear': case_bridge['cyclical_weak']['holder_cash_value']['holder_present_value_per_share'],
        'base_low': endpoints['low']['holder_present_value_per_share'],
        'base_high': endpoints['high']['holder_present_value_per_share'],
        'bull': case_bridge['optimistic']['holder_cash_value']['holder_present_value_per_share'],
    }
    anchors = list(scenario_values.values())
    assert anchors[0] >= 0 and anchors == sorted(anchors)
    base_holder_value = case_bridge['base']['holder_cash_value']['holder_present_value_per_share']
    assert scenario_values['base_low'] <= base_holder_value <= scenario_values['base_high']
    aux = engine.auxiliary(inputs, cases)
    base = cases['base']
    operating_reference = {side: cases[f'core_{side}']['current_value_per_share'] for side in ('low', 'high')}
    for case in cases.values():
        bridge = case['opening_bridge']
        assert isclose(bridge['known_post_q3_treasury_purchase'] + bridge['remaining_employee_buyback'],
                       case['config']['buyback_total_plan'] - inputs['history']['q3']['buyback_spend_sep'])
    result = {
        'schema': 'trading_os_research_result_v1',
        'symbol': data['symbol'],
        'report_period': data['report_period'],
        'information_cutoff': data['information_cutoff'],
        'value_range': {'low': scenario_values['base_low'], 'high': scenario_values['base_high'], 'currency': 'CNY'},
        'scenarios': {'currency': 'CNY', **scenario_values, 'horizon_note': HORIZON_NOTE},
        'return_model': {
            'schema_version': 1,
            'method': 'annual_common_equity_irr_v1',
            'currency': 'CNY',
            'model_as_of': data['information_cutoff'],
            'base_case_distributions_per_share': distributions,
            'base_case_terminal_equity_value_range_per_share': {
                'year_5': {side: values['terminal_per_share'] for side, values in endpoints.items()},
            },
        },
        'valuation_note': (
            '主方法将五年可付普通股现金与付款后第五年末权益折现，基准两端使用'
            f'{endpoints["low"]["ordinary_equity_discount_rate"]:.1%}及'
            f'{endpoints["high"]["ordinary_equity_discount_rate"]:.1%}普通股成本，'
            f'第五年末权益的现值占比为{endpoints["low"]["holder_terminal_pv_fraction"]:.1%}—'
            f'{endpoints["high"]["holder_terminal_pv_fraction"]:.1%}。'
            f'经营资产法把可归属净金融资产计入期初，交叉参考为{operating_reference["low"]:.2f}—'
            f'{operating_reference["high"]:.2f}元，维持性收益参考为{aux["low"]["per_share"]:.2f}—'
            f'{aux["high"]["per_share"]:.2f}元。'
        ),
        'return_model_note': (
            '2027—2031年每股现金分配由约70%正常化普通股利润预算，逐年受母体可用现金、法定可分配利润及集团资金约束。'
            '第五年同一基准付款后，以第六年起经营现金、剩余普通股金融资产和其他投资计算终值。'
            '两端共享五年付款与留存资产。终值随第五年后的业务风险成本及稳态增速变化，再以各端普通股成本折现。'
            '采用9.158亿股，员工库存股按交付预算计入完整分母。'
        ),
        'case_bridge': case_bridge,
        'holder_endpoints': endpoints,
        'operating_asset_reference_range': operating_reference,
        'auxiliary_range': {side: values['per_share'] for side, values in aux.items()},
        'base_opening_cash_bridge': base['opening_bridge'],
        'base_capital_checks': base['capital_checks'],
        'base_segment_operating_values_100m': {segment: values['value'] for segment, values in base['current_operating_value']['segments'].items()},
        'ipo_sensitivity': ipo_sensitivity(data['colipu_ipo_terms'], inputs['shares']),
    }
    return result, cases


def main():
    if not __debug__:
        raise RuntimeError('复算需要启用数学断言')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--details', type=Path, help='将完整现金轨迹写入指定临时文件')
    args = parser.parse_args()
    data = json.loads((HERE / '2026-Q3-input.json').read_text(encoding='utf-8'))
    result, cases = calculate(data)
    if args.details:
        args.details.write_text(json.dumps(cases, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
