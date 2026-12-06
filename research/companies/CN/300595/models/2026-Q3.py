"""欧普康视普通股价值。金额用百万元，股数用百万股，结果用元/股。"""

import argparse
import json
from copy import deepcopy
from math import isclose
from pathlib import Path
from statistics import mean, median


HERE = Path(__file__).parent
PERIOD = '2026-Q3'
SCENARIOS = ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')


def present_value(distributions, terminal, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal / (1 + rate) ** len(distributions)
    )


def opening_equity(facts):
    liquid = facts['cash_and_equivalents'] + facts['trading_assets'] + facts['other_wealth_budget']
    starting_payment = facts['acquisition_price'] * facts['economic_share'] * facts['upfront_share']
    instalment = facts['acquisition_price'] * facts['economic_share'] * facts['annual_installment_share']
    assert isclose(starting_payment + 5 * instalment, facts['acquisition_price'] * facts['economic_share'])
    deductions = {
        'earmarked_funding': facts['earmarked_funding_h1'],
        'bank_and_trading_debt': facts['short_debt'] + facts['long_debt'] + facts['trading_liabilities'],
        'subsidiary_cash_reserve': facts['subsidiary_cash_reserve'],
        'operating_cash_floor': facts['operating_cash_floor'],
        'previous_acquisition_payables': facts['legacy_acquisition_payables_h1'],
        'restricted_stock_refund_budget': facts['restricted_stock_refund_budget'],
        'october_dividend': facts['october_dividend'],
        'hengyi_upfront': starting_payment,
    }
    assert 0 < facts['other_wealth_budget'] < facts['other_current_assets']
    assert 0 < facts['cash_and_equivalents'] <= facts['reported_cash']
    starting_assets = liquid - sum(deductions.values())
    assert starting_assets > 0
    return {'liquid_asset_budget_m': liquid, 'deductions_m': deductions,
            'opening_excess_cash_m': starting_assets, 'acquisition_installment_m': instalment}


def annual_operating(previous, volume_growth, net_price_growth, other_growth, hard_margin, other_margin,
                     opex, tax, minority_rate, acquired_profit, net_maintenance, growth_capital_ratio,
                     extra_investment):
    hard_before, other_before = previous
    hard = hard_before * (1 + volume_growth) * (1 + net_price_growth)
    other = other_before * (1 + other_growth)
    revenue = hard + other
    after_tax = (hard * hard_margin + other * other_margin - revenue * opex) * (1 - tax)
    parent_profit = after_tax * (1 - minority_rate) + acquired_profit
    growth_investment = max(0, revenue - hard_before - other_before) * growth_capital_ratio
    net_investment = net_maintenance + growth_investment + extra_investment
    return {'hard_revenue_m': hard, 'other_organic_revenue_m': other, 'owner_operating_profit_m': parent_profit,
            'minority_profit_m': after_tax * minority_rate, 'incremental_capital_m': growth_investment + extra_investment,
            'net_investment_m': net_investment, 'owner_operating_cash_m': parent_profit - net_investment}


def scenario(assumptions, data, bridge, shares, fixed_payout=None):
    origin = data['opening_revenue_m']
    previous = (origin['hard_contact_lenses'], origin['other_organic'])
    capital = bridge['opening_excess_cash_m']
    planned_payout = assumptions['payout_per_share'] if fixed_payout is None else fixed_payout
    rate = assumptions['discount_rate']
    tax = data['operating_tax_rate']
    instalment = bridge['acquisition_installment_m']
    unavailable_cash_share = (1 - assumptions['parent_access_ratio']) * assumptions['subsidiary_cash_haircut']
    rows = []
    for step in range(5):
        row = annual_operating(previous, assumptions['hard_volume_growth'][step],
                               assumptions['hard_net_price_growth'][step], assumptions['other_growth'][step],
                               assumptions['hard_margin'][step], assumptions['other_margin'][step],
                               assumptions['opex_share'][step], tax, assumptions['minority_share'],
                               assumptions['acquisition_parent_operating_profit_m'][step],
                               assumptions['net_maintenance_m'], assumptions['growth_capital_per_incremental_revenue'],
                               assumptions['extra_investment_m'][step])
        dollar_payout = planned_payout[step] * shares
        upstream_loss = max(0, row['owner_operating_cash_m']) * unavailable_cash_share
        available = row['owner_operating_cash_m'] - upstream_loss - instalment
        parent_cash_capacity = max(0, row['owner_operating_cash_m'] * assumptions['parent_access_ratio'] - instalment)
        payout = min(dollar_payout, parent_cash_capacity)
        # 剩余现金全部留存至 Y5。按零收益滚存，经营利润不再计入理财收益。
        ending_capital = capital + available - payout
        assert ending_capital >= 0 and isclose(ending_capital + payout - capital, available)
        row.update({'year': 2027 + step, 'acquisition_cash_payment_m': instalment, 'parent_cash_capacity_m': parent_cash_capacity,
                    'cash_dividend_per_share': payout / shares, 'upstream_haircut_m': upstream_loss,
                    'ending_excess_cash_m': ending_capital})
        rows.append(row)
        previous = (row['hard_revenue_m'], row['other_organic_revenue_m'])
        capital = ending_capital

    growth = assumptions['terminal_growth']
    assert rate > growth
    year6 = annual_operating(previous, growth, 0, growth, assumptions['hard_margin'][-1],
                            assumptions['other_margin'][-1], assumptions['opex_share'][-1], tax,
                            assumptions['minority_share'], assumptions['acquisition_parent_operating_profit_m'][-1] * (1 + growth),
                            assumptions['net_maintenance_m'] * (1 + growth),
                            assumptions['growth_capital_per_incremental_revenue'], 0)
    year6_owner_cash = year6['owner_operating_cash_m'] * (1 - unavailable_cash_share)
    terminal_operations = year6_owner_cash / (rate - growth)
    terminal = (terminal_operations + capital) / shares
    # 辅助法资本化近日可重现的税后经营获利，不依赖 Y5 累积资金或永续增长。
    check_cash_earnings = (rows[0]['owner_operating_profit_m'] - assumptions['net_maintenance_m']) * (1 - unavailable_cash_share)
    check_net_assets = bridge['opening_excess_cash_m'] - present_value([instalment] * 5, 0, rate)
    check_value = (check_cash_earnings * assumptions['check_earnings_multiple'] + check_net_assets) / shares
    payouts = [row['cash_dividend_per_share'] for row in rows]
    current = present_value(payouts, terminal, rate)
    assert isclose(current * (1 + rate) ** 5 - sum(p * (1 + rate) ** (5-i) for i, p in enumerate(payouts, 1)), terminal)
    return {'distribution_per_share': payouts, 'discount_rate': rate, 'terminal_growth': growth,
            'terminal_year_6_operating_cash_m': year6_owner_cash,
            'terminal_year_5_equity_per_share': terminal, 'terminal_pv_share': terminal / (1 + rate) ** 5 / current,
            'value_per_share': current, 'check_cash_earnings_m': check_cash_earnings, 'check_value_per_share': check_value,
            'years': rows}


def short_values(rows):
    return [round(row['value_per_share'], 2) for row in rows]


def run(data):
    test()
    bridge = opening_equity(data['equity_bridge'])
    shares = (data['registered_shares'] + data['unregistered_dilution_budget_shares']) / 1_000_000
    estimates = {}
    for name in SCENARIOS:
        fixed = data['base_payout_per_share'] if name.startswith('base_') else None
        estimates[name] = scenario(data['cases'][name], data, bridge, shares, fixed_payout=fixed)
    values = short_values([estimates[name] for name in SCENARIOS])
    assert 0 <= values[0] <= values[1] <= values[2] <= values[3] <= values[4]
    low, high = (estimates[name] for name in ('base_low', 'base_high'))
    fixed_returns = [round(p, 8) for p in low['distribution_per_share']]
    assert all(isclose(p, q, abs_tol=1e-10) for p, q in zip(fixed_returns, high['distribution_per_share']))
    assert fixed_returns == data['base_payout_per_share']
    terminal = {'low': round(low['terminal_year_5_equity_per_share'], 8),
                'high': round(high['terminal_year_5_equity_per_share'], 8)}
    for name, case, value in (('low', low, values[2]), ('high', high, values[3])):
        assert round(present_value(fixed_returns, terminal[name], case['discount_rate']), 2) == value
    sensitivities = {}
    base_case_names = ('base_low', 'base_high')
    for label, parameter, change in (('hard_net_price_minus_1pp_each_year', 'hard_net_price_growth', -0.01),
                                     ('other_gross_margin_minus_3pp', 'other_margin', -0.03)):
        sensitivity_cases = []
        for name in base_case_names:
            assumptions = deepcopy(data['cases'][name])
            assumptions[parameter] = [value + change for value in assumptions[parameter]]
            sensitivity_cases.append(scenario(assumptions, data, bridge, shares, fixed_returns))
        sensitivities[label] = short_values(sensitivity_cases)
    sensitivity_bridge = dict(bridge, opening_excess_cash_m=bridge['opening_excess_cash_m'] - 300)
    sensitivities['opening_cash_minus_300m'] = short_values([
        scenario(data['cases'][name], data, sensitivity_bridge, shares, fixed_returns) for name in base_case_names
    ])
    tape = data['turnover_evidence']
    assert len(tape['amount_10k_cny']) == 20 and all(amount > 0 for amount in tape['amount_10k_cny'].values())
    dates = sorted(tape['amount_10k_cny'])
    amounts = list(tape['amount_10k_cny'].values())
    return {
        'symbol': data['symbol'], 'report_period': data['report_period'], 'information_cutoff': data['information_cutoff'],
        'value_range': {'low': values[2], 'high': values[3], 'currency': 'CNY'},
        'return_model': {'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
                         'model_as_of': data['information_cutoff'], 'base_case_distributions_per_share': fixed_returns,
                         'base_case_terminal_equity_value_range_per_share': {'year_5': terminal}},
        'scenarios': {'currency': 'CNY', **dict(zip(SCENARIOS, values)), 'horizon_note': data['horizon_note']},
        'return_model_note': data['return_model_note'],
        'fully_diluted_shares': round(shares * 1_000_000), 'opening_equity_bridge_m': bridge,
        'assumption_sensitivities_per_share': sensitivities,
        'turnover': {'last_twenty_sessions': [dates[0], dates[-1]], 'average_10k_cny': mean(amounts),
                     'median_10k_cny': median(amounts), 'lowest_10k_cny': min(amounts), 'highest_10k_cny': max(amounts)},
        'scenarios_detail': estimates,
    }


def test():
    assert isclose(present_value([2.0] * 5, 20.0, 0.1), 20.0)
    row = annual_operating((100, 0), 0, 0, 0, 0.8, 0, 0.3, 0.2, 0.25, 4, 3, 0.4, 2)
    # 100×(80%-30%)×(1-20%)×(1-25%) + 4 - 3 - 2 = 29。
    assert isclose(row['owner_operating_cash_m'], 29.0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=HERE / f'{PERIOD}-input.json')
    parser.add_argument('--output', type=Path, default=HERE / f'{PERIOD}-output.json')
    args = parser.parse_args()
    source = json.loads(args.input.read_text(encoding='utf-8'))
    args.output.write_text(json.dumps(run(source), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
