#!/usr/bin/env python3
"""重庆啤酒普通股价值。运行 python 2026-Q3.py [--write]，默认输出 JSON。"""
import argparse
import json
from pathlib import Path
from math import isclose


HERE = Path(__file__).parent
INPUT = HERE / '2026-Q3-input.json'
OUTPUT = HERE / '2026-Q3-output.json'


def present_value(distributions, terminal_equity, discount):
    return sum(cash / (1 + discount) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal_equity / (1 + discount) ** len(distributions)
    )


def allocate(cash, cash_floor, legal_profit, policy):
    return max(0.0, min(cash - cash_floor, *legal_profit, policy))


def annual_path(assumptions, facts, shocks=None):
    """人民币十亿元、百万千升。利润约束与同一层现金约束逐年滚动。"""
    shares = facts['shares'] / 1e9
    owner = facts['listed_share_of_operating_company']
    approved_group, approved_public = facts['approved_group_dividend_bn'], facts['approved_public_dividend_bn']
    group_cash, parent_cash = assumptions['opening_sub_cash'], assumptions['opening_parent_cash']
    sub_standalone, sub_consolidated = facts['sub_standalone_available_bn'], facts['sub_consolidated_available_bn']
    parent_standalone, parent_consolidated = facts['parent_standalone_available_bn'], facts['parent_consolidated_available_bn']
    volume, price = assumptions['volume'], assumptions['net_price']
    variable, fixed = assumptions['variable_cost_per_kl'], assumptions['fixed_cash_cost']
    dep, sustainable_capex = assumptions['depreciation'], assumptions['maintenance']
    ads, admin, license_rate = assumptions['selling_rate'], assumptions['admin_cash_cost'], assumptions['license_rate']
    floor, parent_floor = assumptions['operating_floor'], assumptions['parent_floor']
    prev_trade_wc = facts['opening_normalized_trade_wc_bn']
    wc_ratio = prev_trade_wc / facts['opening_annualized_revenue_bn']
    target_trade_wc = assumptions['trade_wc_ratio']
    rows = []
    operating_assets = facts['opening_operating_net_assets_bn']
    shocks = shocks or {}
    for idx in range(11):
        year = idx + 1
        growth = assumptions['steady_growth']
        if idx:
            explicit = idx <= 4
            volume *= 1 + (assumptions['volume_growth'][idx-1] if explicit else assumptions['steady_volume_growth'])
            price *= 1 + (assumptions['price_growth'][idx-1] if explicit else
                          (1 + growth) / (1 + assumptions['steady_volume_growth']) - 1)
            variable *= 1 + (assumptions['variable_inflation'] if explicit else
                             (1 + growth) / (1 + assumptions['steady_volume_growth']) - 1)
            escalation = assumptions['fixed_inflation'] if explicit else growth
            fixed, dep, admin, sustainable_capex = [x * (1 + escalation) for x in (fixed, dep, admin, sustainable_capex)]
            floor, parent_floor = floor * (1 + escalation), parent_floor * (1 + escalation)
        if idx < 3:
            wc_ratio += (target_trade_wc - (facts['opening_normalized_trade_wc_bn'] / facts['opening_annualized_revenue_bn'])) / 3
        revenue = volume * price / 1000 * (1 + assumptions['other_revenue_rate'])
        cash_variable = volume * variable / 1000
        selling = revenue * ads
        royalty = revenue * license_rate
        pretax = revenue - cash_variable - fixed - dep - selling - royalty - revenue * assumptions['indirect_tax_rate'] - admin
        pretax -= shocks.get('annual_recurring_sub_cost_bn', 0) * (1 + growth) ** idx
        profit = pretax * (1 - assumptions['tax_rate'])
        nested = assumptions['nested_minority_cash_profit'] * (1 + growth) ** idx
        parent_cost = assumptions['parent_cost'] * (1 + growth) ** idx
        listed_profit = (profit - nested) * owner - parent_cost
        trade_wc = revenue * wc_ratio
        wc_investment = trade_wc - prev_trade_wc
        prev_trade_wc = trade_wc
        capex = sustainable_capex + (assumptions['extra_capex'][idx] if idx < len(assumptions['extra_capex']) else 0)
        child_legacy = assumptions['sub_legacy'][idx] if idx < len(assumptions['sub_legacy']) else 0
        parent_legacy = assumptions['parent_legacy'][idx] if idx < len(assumptions['parent_legacy']) else 0
        operating_assets += capex - dep
        sub_fcf = profit - nested + dep - capex - wc_investment - child_legacy
        approved_sub = approved_group if idx == 0 else 0.0
        approved_parent = approved_public if idx == 0 else 0.0
        start_sub, start_parent = group_cash, parent_cash
        sub_cash_available = start_sub + sub_fcf - approved_sub
        sub_consolidated += (profit - nested) - approved_sub
        sub_standalone += (profit - nested) * assumptions['sub_legal_profit_share'] - approved_sub
        policy_sub = max(0, (profit - nested) * assumptions['sub_upstream_policy'] - (approved_sub * assumptions['y1_sub_offset']))
        if idx:
            # 有条件释放已积累余额，保持最低经营现金储备，仍受两张法定利润表约束。
            policy_sub += max(0, start_sub - floor - assumptions['retained_cash_buffer']) * assumptions['cash_sweep_rate']
        ordinary_upstream = allocate(sub_cash_available, floor, (sub_consolidated, sub_standalone), policy_sub)
        upstream = approved_sub + ordinary_upstream
        sub_standalone -= ordinary_upstream
        sub_consolidated -= ordinary_upstream
        group_cash = sub_cash_available - ordinary_upstream
        parent_receipt, direct_minority_receipt = upstream * owner, upstream * (1 - owner)
        parent_standalone += parent_receipt - parent_cost - approved_parent
        parent_consolidated += listed_profit - approved_parent
        parent_cash_available = start_parent + parent_receipt - parent_cost - parent_legacy - approved_parent
        # 普通派息限于法定留存、母现金与常规分配预算，已通过派息另列。
        parent_policy = max(0, parent_receipt * assumptions['parent_distribution_policy'] - approved_parent)
        ordinary_dividend = allocate(parent_cash_available, parent_floor, (parent_standalone, parent_consolidated), parent_policy)
        parent_cash = parent_cash_available - ordinary_dividend
        parent_standalone -= ordinary_dividend
        parent_consolidated -= ordinary_dividend
        public_dividend = approved_parent + ordinary_dividend
        assert min(group_cash, parent_cash, sub_standalone, sub_consolidated, parent_standalone, parent_consolidated) >= -1e-9
        assert isclose(start_sub + sub_fcf, group_cash + parent_receipt + direct_minority_receipt, abs_tol=1e-10)
        assert isclose(start_parent + parent_receipt, parent_cash + parent_cost + parent_legacy + public_dividend, abs_tol=1e-10)
        rows.append({'year': year, 'volume_mn_kl': volume, 'beer_net_price': price, 'revenue_bn': revenue,
                     'pretax_sub_bn': pretax, 'listed_profit_bn': listed_profit, 'depreciation_bn': dep,
                     'maintenance_capex_bn': sustainable_capex, 'total_capex_bn': capex, 'trade_wc_bn': trade_wc,
                     'wc_investment_bn': wc_investment, 'sub_fcf_bn': sub_fcf, 'nested_minority_bn': nested,
                     'sub_legacy_bn': child_legacy, 'parent_legacy_bn': parent_legacy,
                     'net_operating_capital_bn': operating_assets + trade_wc, 'sub_after_tax_profit_bn': profit,
                     'sub_cash_floor_bn': floor,
                     'sub_upstream_bn': upstream, 'listed_receipt_bn': parent_receipt,
                     'direct_minority_receipt_bn': direct_minority_receipt, 'sub_ending_cash_bn': group_cash,
                     'sub_ending_standalone_available_bn': sub_standalone, 'parent_ending_cash_bn': parent_cash,
                     'parent_ending_standalone_available_bn': parent_standalone, 'approved_public_bn': approved_parent,
                     'ordinary_public_bn': ordinary_dividend, 'distribution_per_share': public_dividend / shares})
    return rows


def evaluate_path(rows, rate, growth):
    assert rate > growth
    ordinary_distributions = [round(row['distribution_per_share'], 6) for row in rows[:5]]
    years_6_to_10 = [row['distribution_per_share'] for row in rows[5:10]]
    year_11 = rows[10]['distribution_per_share']
    terminal_y10 = year_11 / (rate - growth)
    terminal_y5 = round(present_value(years_6_to_10, terminal_y10, rate), 2)
    value = round(present_value(ordinary_distributions, terminal_y5, rate), 2)
    return {'value': value, 'rate': rate, 'year_5_equity': terminal_y5,
            'year_5_pv_share': round(terminal_y5 / (1 + rate)**5 / value, 4),
            'year_11_distribution': round(year_11, 4), 'distributions': ordinary_distributions}


def normalized_earnings_power(inputs, facts):
    """滚动利润重置的一段式零增长收益能力，独立于销量路径。"""
    trailing = facts['q3_group_pretax_ytd_bn'] + facts['fy25_group_pretax_bn'] - facts['q3_25_group_pretax_ytd_bn']
    pretax_normalized = trailing - inputs['excluded_recurring_assessment_bn'] + inputs['normalized_absorption_bn']
    normalized_cash = (pretax_normalized * (1 - inputs['tax_rate']) - inputs['normalized_nested_bn'] +
                       inputs['depreciation_bn'] - inputs['maintenance_bn'])
    listed = normalized_cash * facts['listed_share_of_operating_company'] - inputs['parent_cash_cost_bn']
    shares_bn = facts['shares'] / 1e9
    return {'normalized_cash_bn': round(listed, 4), 'normalized_pretax_bn': round(pretax_normalized, 4),
            'value_low': round(listed / inputs['rate_high'] / shares_bn, 2),
            'value_high': round(listed / inputs['rate_low'] / shares_bn, 2)}


def calculate(inputs):
    facts = inputs['facts']
    base = inputs['base']
    paths = {name: base | edits for name, edits in inputs['scenario_overrides'].items()}
    paths['base_low'] = base | {'discount': inputs['base_rates']['high']}
    paths['base_high'] = base | {'discount': inputs['base_rates']['low']}
    rows = {name: annual_path(path, facts) for name, path in paths.items()}
    results = {name: evaluate_path(rows[name], path['discount'], path['steady_growth']) for name, path in paths.items()}
    ordered = ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')
    anchors = [results[name]['value'] for name in ordered]
    assert min(anchors) >= 0 and anchors == sorted(anchors)
    lo, hi = results['base_low'], results['base_high']
    assert rows['base_low'] == rows['base_high'] and lo['distributions'] == hi['distributions']
    assert isclose(lo['value'], present_value(lo['distributions'], lo['year_5_equity'], lo['rate']), abs_tol=0.005)
    assert isclose(hi['value'], present_value(hi['distributions'], hi['year_5_equity'], hi['rate']), abs_tol=0.005)
    assert isclose(allocate(10, 1, (7, 8), 9), 7)
    # 手算特例 11 元 / 1.1 加 12.1 元 / 1.1²，现值 20 元。
    assert isclose(present_value([11.0, 0], 12.1, 0.1), 20.0)
    shocks = {}
    for label, change in inputs['sensitivities']['base_overrides'].items():
        changed = base | change
        shocks[label] = evaluate_path(annual_path(changed, facts), base['discount'], changed['steady_growth'])['value']
    shocks['license_plus_100m'] = evaluate_path(annual_path(base, facts, {'annual_recurring_sub_cost_bn': 0.1}),
                                               base['discount'], base['steady_growth'])['value']
    mid = evaluate_path(rows['base_low'], base['discount'], base['steady_growth'])['value']
    audit_years = (0, 1, 2, 3, 4, 5, 9, 10)
    first, fifth = rows['base_low'][0], rows['base_low'][4]
    capital_delta = fifth['net_operating_capital_bn'] - first['net_operating_capital_bn']
    profit_delta = fifth['sub_after_tax_profit_bn'] - first['sub_after_tax_profit_bn']
    return {
        'symbol': inputs['symbol'], 'report_period': inputs['report_period'],
        'value_range': {'low': lo['value'], 'high': hi['value'], 'currency': 'CNY'},
        'return_model': {'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
                         'model_as_of': inputs['cutoff'], 'base_case_distributions_per_share': lo['distributions'],
                         'base_case_terminal_equity_value_range_per_share': {'year_5': {'low': lo['year_5_equity'], 'high': hi['year_5_equity']}}},
        'scenarios': {'currency': 'CNY', **dict(zip(ordered, anchors)), 'horizon_note': inputs['horizon_note']},
        'return_model_note': inputs['return_model_note'],
        'base_case': {'midpoint_at_central_rate': mid, 'first_five': lo['distributions'],
                      'y1_to_y5_incremental_after_tax_profit_bn': round(profit_delta, 5),
                      'y1_to_y5_incremental_operating_capital_bn': round(capital_delta, 5),
                      'rows': [{k: round(v, 5) for k,v in rows['base_low'][i].items()} for i in audit_years]},
        'scenario_diagnostics': {name: {**results[name],
                                  'y1_profit_bn': round(rows[name][0]['listed_profit_bn'], 4),
                                  'y5_profit_bn': round(rows[name][4]['listed_profit_bn'], 4),
                                  'y5_volume_mn_kl': round(rows[name][4]['volume_mn_kl'], 4),
                                  'y5_price': round(rows[name][4]['beer_net_price'], 1),
                                  'y1_capex_bn': round(rows[name][0]['total_capex_bn'], 4),
                                  'y5_capex_bn': round(rows[name][4]['total_capex_bn'], 4),
                                  'y5_cash_bn': round(rows[name][4]['sub_ending_cash_bn'], 4)}
                                 for name in ordered},
        'normalized_earnings_power': normalized_earnings_power(inputs['earnings_power'], facts),
        'sensitivities': shocks,
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='更新同目录的精简结果')
    args = parser.parse_args()
    result = json.dumps(calculate(json.loads(INPUT.read_text())), ensure_ascii=False, indent=2) + '\n'
    if args.write:
        OUTPUT.write_text(result)
    else:
        print(result, end='')
