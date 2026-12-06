"""拓普集团普通股现值。与同目录 2026-Q3-input.json 配合，仅依赖标准库。"""

import argparse
from copy import deepcopy
import json
from math import isclose
from pathlib import Path


HERE = Path(__file__).resolve().parent


def discounted(flows, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(flows, 1))


def holder_value(dividends, terminal, rate):
    flows = dividends[:-1] + [dividends[-1] + terminal]
    return discounted(flows, rate)


def terminal_dcf(revenue, tax, growth, margins, return_on_new_capital, steady, wacc):
    flows = []
    for annual_growth, margin in zip(growth, margins, strict=True):
        revenue *= 1 + annual_growth
        nopat = revenue * margin * (1 - tax)
        flows.append(nopat * (1 - annual_growth / return_on_new_capital))
    growth_next = steady['growth']
    assert 0 <= growth_next < min(wacc, steady['return_on_new_capital'])
    steady_nopat = revenue * (1 + growth_next) * margins[-1] * (1 - tax)
    steady_fcff = steady_nopat * (1 - growth_next / steady['return_on_new_capital'])
    mature_value = steady_fcff / (wacc - growth_next)
    value = discounted(flows, wacc) + mature_value / (1 + wacc) ** len(flows)
    return value, mature_value / (1 + wacc) ** len(flows), flows


def historic_bridge(facts):
    assets = facts['q3_balance']
    liquid = assets['cash_equivalents'] - assets['minimum_project_cash_in_equivalents']
    industrial_investments = assets['noncurrent_financial_assets'] + assets['equity_accounted_assets']
    debt = (assets['short_borrowings'] + assets['long_borrowings']
            + assets['current_portion_long_debt_and_leases'] - assets['current_lease_proxy_from_h1'])
    working_assets = sum(assets[k] for k in ('notes_receivable', 'accounts_receivable',
                                           'receivables_financing', 'inventory', 'prepayments'))
    working_liabilities = sum(assets[k] for k in ('accounts_payable', 'notes_payable', 'contract_liabilities'))
    working = working_assets - working_liabilities
    capital = sum(assets[k] for k in ('net_ppe', 'construction_in_progress', 'intangibles')) + working
    q3 = facts['q3_cash_flow']
    h1 = facts['h1_cash_flow']
    left = facts['q3_balance']['parent_equity'] - facts['fy25']['parent_equity']
    right = q3['parent_profit'] + q3['parent_oci'] - facts['fy25']['dividend_paid_in_2026']
    assert isclose(left, right, abs_tol=1e-7)
    assert isclose(assets['cash_equivalents'], q3['opening_cash'] + q3['operating'] + q3['investing']
                   + q3['financing'] + q3['exchange'], abs_tol=1e-7)
    return {
        'shares_hundred_million': (facts['shares'] - facts['treasury_shares']
                                   + facts['dilutive_awards_and_bonds']) / 1e8,
        'opening_unearmarked_cash': liquid,
        'opening_project_cash': assets['minimum_project_cash_in_equivalents'] + assets['trading_financial_assets'],
        'interest_bearing_debt_ex_leases': debt,
        'minority_equity': assets['minority_equity'],
        'industrial_nonoperating_assets': industrial_investments,
        'opening_operating_working_capital': working,
        'opening_operating_invested_capital': capital,
        'q3_standalone_cfo': q3['operating'] - h1['operating'],
        'q3_standalone_capex': q3['capex'] - h1['capex'],
        'q3_ytd_cfo_less_capex': q3['operating'] - q3['capex'],
        'q3_standalone_cfo_less_capex': q3['operating'] - h1['operating'] - q3['capex'] + h1['capex'],
    }


def operate(path, facts, bridge, policy):
    shares = bridge['shares_hundred_million']
    cash = bridge['opening_unearmarked_cash']
    project_cash = bridge['opening_project_cash']
    debt = bridge['interest_bearing_debt_ex_leases']
    working = bridge['opening_operating_working_capital']
    capital = bridge['opening_operating_invested_capital']
    parent_profit_capacity = facts['h1_parent']['retained_profit']
    rows = []
    for i, (auto, robot, cooling, margin, da, total_capex, nwc, interest, paydown, mandatory,
            parent_cash_before_dividend, target_dps) in enumerate(zip(
                path['automotive_and_other_revenue'], path['robotics_revenue'], path['liquid_cooling_revenue'],
                path['ebit_margin'], path['d_and_a'], path['capex'], path['nwc_ratio'], path['borrowing_rate'],
                path['planned_net_debt_repayment'], path['project_cash_capex_eligible'],
                path['parent_dividend_budget'], path['distribution_cap_per_share'], strict=True), 1):
        revenue = auto + robot + cooling
        fixed_net_investment = total_capex - da
        nwc_end = revenue * nwc
        delta_working = nwc_end - working
        cap_end = capital + fixed_net_investment + delta_working
        end_debt = debt - paydown
        assert end_debt >= 0 and total_capex >= mandatory >= 0
        net_interest = (debt + end_debt) / 2 * interest
        operating_profit = revenue * margin
        nopat = operating_profit * (1 - path['cash_tax'])
        # Static minority balance is deducted from Y5 value. This is the annual minority profit leakage.
        income = (operating_profit - net_interest) * (1 - path['cash_tax']) - policy['annual_minority_profit']
        fcff = nopat + da - total_capex - delta_working
        fcfe = fcff - net_interest * (1 - path['cash_tax']) - policy['annual_minority_profit'] - paydown
        project_funding = min(project_cash, mandatory)
        cash_before_distribution = cash + fcfe + project_funding
        project_cash_end = project_cash - project_funding
        parent_cash = min(parent_profit_capacity, parent_cash_before_dividend)
        possible = min(max(cash_before_distribution - path['operating_cash_floor'], 0), parent_cash,
                       target_dps * shares)
        # Floor to whole cents per share so that the disclosed small cash flows never exceed the constraints.
        distribution_per_share = int((possible / shares + 1e-10) * 100) / 100
        distribution = distribution_per_share * shares
        end_cash = cash_before_distribution - distribution
        assert end_cash >= path['operating_cash_floor'] - 1e-8, (i, end_cash, path['operating_cash_floor'])
        assert isclose(end_cash + project_cash_end,
                       cash + project_cash + fcfe - distribution, abs_tol=1e-8)
        assert isclose(cap_end - capital, total_capex - da + nwc_end - working, abs_tol=1e-8)
        assert distribution <= parent_cash + 1e-8
        parent_profit_capacity -= distribution
        rows.append({'year': i, 'revenue': revenue, 'robot_revenue': robot, 'cooling_revenue': cooling,
                     'ebit': operating_profit, 'nopat': nopat, 'common_income': income, 'capex': total_capex,
                     'd_and_a': da, 'incremental_working_capital': delta_working, 'working_capital': nwc_end,
                     'invested_capital': cap_end, 'fcff': fcff, 'fcfe_before_dividends': fcfe,
                     'eligible_project_cash_used': project_funding, 'project_cash_remaining': project_cash_end,
                     'retained_unearmarked_cash': end_cash, 'debt': end_debt,
                     'net_interest': net_interest, 'parent_cash_available_for_dividend': parent_cash,
                     'distribution_per_share': distribution_per_share})
        cash, project_cash, debt, working, capital = end_cash, project_cash_end, end_debt, nwc_end, cap_end
    return rows


def evaluate(path, facts, bridge, policy):
    rows = operate(path, facts, bridge, policy)
    assert len(rows) == 5
    share_count = bridge['shares_hundred_million']
    last = rows[-1]
    ev, mature_pv_y5, transition_flows = terminal_dcf(
        last['revenue'], path['cash_tax'], path['transition_growth'], path['transition_margin'],
        path['transition_return_on_new_capital'], path['steady'], path['terminal_wacc'])
    financial_assets = bridge['industrial_nonoperating_assets'] * path['realizable_industrial_financial_assets']
    excess_cash_y5 = last['retained_unearmarked_cash'] - path['operating_cash_floor']
    other_claim = path['additional_y5_claim']
    equity_y5 = ev + financial_assets + excess_cash_y5 - last['debt'] - bridge['minority_equity'] - other_claim
    distributions = [row['distribution_per_share'] for row in rows]
    value = holder_value(distributions, equity_y5 / share_count, path['cost_of_equity'])
    terminal_pv = discounted([0] * 4 + [equity_y5 / share_count], path['cost_of_equity'])
    # Y5 ordinary income already includes interest and minority profit attribution.
    terminal_pe = (last['common_income'] * path['cross_check_pe'] + financial_assets + excess_cash_y5
                   - other_claim) / share_count
    cross_check = holder_value(distributions, terminal_pe, path['cost_of_equity'])
    cap_change = last['invested_capital'] - rows[0]['invested_capital']
    nopat_change = last['nopat'] - rows[0]['nopat']
    return {'equity_value_per_share': value, 'cross_check_value_per_share': cross_check,
            'terminal_equity_per_share_y5': equity_y5 / share_count, 'terminal_y5_pv_share': terminal_pv / value,
            'perpetuity_pv_share_in_y5_ev': mature_pv_y5 / ev, 'equity_discount_rate': path['cost_of_equity'],
            'terminal_wacc': path['terminal_wacc'], 'distributions_per_share': distributions,
            'terminal_operating_ev_y5': ev, 'terminal_excess_cash_y5': excess_cash_y5,
            'terminal_debt_y5': last['debt'], 'terminal_minority_equity_y5': bridge['minority_equity'],
            'terminal_other_claim_y5': other_claim, 'terminal_realisable_financial_assets_y5': financial_assets,
            'incremental_capital_y1_to_y5': cap_change, 'incremental_nopat_y1_to_y5': nopat_change,
            'implied_incremental_return_y1_to_y5': nopat_change / cap_change if cap_change > 0 else None,
            'transition_fcff_y6_to_y10': transition_flows, 'forecast': rows}


def hand_checks():
    # 五年每股0.50元，第五年20元，10%折现。等价于0.50元普通五年年金加20元零息债券。
    assert isclose(holder_value([0.5] * 5, 20, 0.1), 5 * (1 - 1 / 1.1 ** 5) + 20 / 1.1 ** 5)
    # 100元收入、10%营业利润率，零增长，无边际再投资，10%折现，运营永续价值手算为100元。
    ev, _, flows = terminal_dcf(100, 0, [0] * 5, [0.1] * 5, 0.2,
                               {'growth': 0, 'return_on_new_capital': 0.2}, 0.1)
    assert isclose(ev, 100) and flows == [10] * 5


def build(data):
    hand_checks()
    facts = data['facts']
    policy = data['policy']
    bridge = historic_bridge(facts)
    paths = data['paths']
    results = {k: evaluate(v, facts, bridge, policy) for k, v in paths.items()}
    order = ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')
    values = [round(results[k]['equity_value_per_share'], 2) for k in order]
    assert list(values) == sorted(values) and all(v >= 0 for v in values)
    low, high = (results[k] for k in ('base_low', 'base_high'))
    dividends = low['distributions_per_share']
    assert dividends == high['distributions_per_share']
    terminal_range = {side: round(results[f'base_{side}']['terminal_equity_per_share_y5'], 10)
                      for side in ('low', 'high')}
    for side, value in zip(('low', 'high'), values[2:4], strict=True):
        assert round(holder_value(dividends, terminal_range[side], results[f'base_{side}']['equity_discount_rate']), 2) == value

    sensitivity = {}
    for name, discount_shift, margin_shift in [('equity_rate_plus_1pp', 0.01, 0),
                                                ('operating_margin_minus_1pp', 0, -0.01)]:
        sensitivity[name] = {}
        for key in ('base_low', 'base_high'):
            variant = deepcopy(paths[key])
            variant['cost_of_equity'] += discount_shift
            variant['ebit_margin'] = [margin + margin_shift for margin in variant['ebit_margin']]
            variant['transition_margin'] = [margin + margin_shift for margin in variant['transition_margin']]
            sensitivity[name][key] = round(evaluate(variant, facts, bridge, policy)['equity_value_per_share'], 2)
    issuance = facts['h_share_issuance']
    issuance_per_existing_share = {}
    for issue_price in issuance['illustrative_net_issue_prices']:
        updated_shares = bridge['shares_hundred_million'] + issuance['maximum_new_shares'] / 1e8
        issuance_per_existing_share[str(issue_price)] = {
            key: round((results[key]['equity_value_per_share'] * bridge['shares_hundred_million']
                        + (issuance['maximum_new_shares'] / 1e8) * issue_price) / updated_shares, 2)
            for key in ('base_low', 'base_high')
        }
    return {'symbol': data['symbol'], 'report_period': data['report_period'],
            'value_range': {'low': values[2], 'high': values[3], 'currency': 'CNY'},
            'return_model': {'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
                             'model_as_of': data['information_cutoff'],
                             'base_case_distributions_per_share': dividends,
                             'base_case_terminal_equity_value_range_per_share': {'year_5': terminal_range}},
            'scenarios': {'currency': 'CNY', **dict(zip(order, values, strict=True)),
                          'horizon_note': data['horizon_note']},
            'return_model_note': data['return_model_note'], 'historical_equity_and_cash_bridge': bridge,
            'diagnostics': {'paths': results, 'base_sensitivities': sensitivity,
                            'hypothetical_max_h_shares_at_net_proceeds_per_share': issuance_per_existing_share}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=HERE / '2026-Q3-input.json')
    parser.add_argument('--output', type=Path, help='写入路径。省略时输出到标准输出。')
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding='utf-8'))
    result = json.dumps(build(data), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if args.output:
        args.output.write_text(result, encoding='utf-8')
    else:
        print(result, end='')


if __name__ == '__main__':
    main()
