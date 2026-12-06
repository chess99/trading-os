"""同仁堂普通股估值。金额用亿元人民币，股本用亿股。"""

import json
import math
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
PERIOD = '2026-Q3'
PATHS = ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')
CHANNELS = ('parent', 'tech_ex_country', 'country', 'retail', 'tianjin')


def present_value(distributions, terminal, discount):
    return sum(cash / (1 + discount) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal / (1 + discount) ** len(distributions)
    )


def interests(facts):
    share = facts['ownership']
    country_right = share['country_direct'] + share['tech'] * share['country_via_tech']
    return {
        'parent': 1,
        'tech_ex_country': share['tech'],
        'country': country_right,
        'retail': share['retail'],
        'tianjin': share['tianjin'],
    }


def pass_cash(earnings, capital, rates, facts):
    """股东经济归属和实际汇入母公司的现金分别计算。"""
    right = interests(facts)
    owner_profit = sum(earnings[name] * right[name] for name in CHANNELS)
    free = {name: earnings[name] - capital[name] for name in CHANNELS}
    share = facts['ownership']
    country_dividend = min(max(free['country'], 0), earnings['country']) * rates['country']
    amounts = {
        'parent': free['parent'],
        'tech_ex_country': min(max(free['tech_ex_country'], 0), earnings['tech_ex_country'])
        * rates['tech_ex_country'] * share['tech'],
        'country_direct': country_dividend * share['country_direct'],
        'country_via_tech': country_dividend * share['country_via_tech']
        * rates['tech_ex_country'] * share['tech'],
        'retail': min(max(free['retail'], 0), earnings['retail']) * rates['retail'] * share['retail'],
        'tianjin': min(max(free['tianjin'], 0), earnings['tianjin']) * rates['tianjin'] * share['tianjin'],
    }
    assert sum(amounts.values()) <= sum(max(free[name], 0) * right[name] for name in CHANNELS) + 1e-10
    return owner_profit, amounts


def acquisition_cost(deal):
    principal = deal['first_payment'] + deal['second_payment']
    interest = deal['second_payment'] * deal['reference_rate'] * deal['interest_years']
    assert math.isclose(principal, deal['consideration'])
    return principal, interest


def model_path(path, facts, deal):
    shares = facts['shares_100m']
    reporting = facts['parent_h1']
    cash = reporting['cash_funds'] + reporting['structured_deposits'] - reporting['restricted_cash']
    principal, interest = acquisition_cost(deal)
    cash -= reporting['entrusted_loan_reserve'] + principal + interest
    opening_cash = cash
    legal_profit = reporting['retained_earnings']
    rows = []
    for year, target in enumerate(path['dividends'], 1):
        earnings = {name: path['earnings'][name][year - 1] for name in CHANNELS}
        capital = {name: path['net_capital_need'][name][year - 1] for name in CHANNELS}
        owner_profit, receipts = pass_cash(earnings, capital, path['upstream_payout'], facts)
        parentable = sum(receipts.values())
        financing = max(path['liquidity_floor'] - cash, 0) * path['temporary_financing_rate']
        legal_increment = earnings['parent'] + parentable - receipts['parent'] - financing
        legal_profit += legal_increment - max(legal_increment, 0) * reporting['statutory_reserve_rate']
        distribution = target * shares
        available = max(min(cash + parentable - financing - path['liquidity_floor'], legal_profit), 0)
        assert distribution <= available + 1e-10, (year, target, available / shares)
        next_cash = cash + parentable - financing - distribution
        assert math.isclose(next_cash + distribution + financing, cash + parentable, abs_tol=1e-10)
        legal_profit -= distribution
        rows.append({
            'year': year, 'economic_owner_earnings': round(owner_profit, 4),
            'parent_cash_receipts': {name: round(value, 4) for name, value in receipts.items()},
            'parent_cash_before_distribution': round(parentable - financing, 4),
            'liquidity_financing_cost': round(financing, 4),
            'closing_parent_cash': round(next_cash, 4),
            'closing_parent_legal_profit_proxy': round(legal_profit, 4),
        })
        cash = next_cash
    terminal_cash = max(cash - path['liquidity_floor'], 0) * path['surplus_realization'] / shares
    # Y6 按成熟增长单列边际营运资金及维持性资本，股息终值不资本化闲置现金利息。
    steady_earnings = {name: path['earnings'][name][-1] * (1 + path['growth']) for name in CHANNELS}
    _, steady_receipts = pass_cash(steady_earnings, path['steady_net_capital_need'], path['upstream_payout'], facts)
    steady_cash_per_share = sum(steady_receipts.values()) / shares
    terminal = round(steady_cash_per_share / (path['discount'] - path['growth']) + terminal_cash, 4)
    market_check = path['terminal_pe'] * owner_profit / shares + terminal_cash
    value = present_value(path['dividends'], terminal, path['discount'])
    pv_check = present_value(path['dividends'], market_check, path['discount'])
    assert path['discount'] > path['growth'] >= 0
    assert sum(row['closing_parent_cash'] >= path['liquidity_floor'] for row in rows) == 5
    return {
        'discount_rate': path['discount'], 'steady_growth': path['growth'],
        'opening_parent_cash_after_deal_and_debt_reserves': round(opening_cash, 4),
        'distributions_per_share': path['dividends'],
        'annual_bridge_100m': rows,
        'year_6_parentable_cash_per_share': round(steady_cash_per_share, 4),
        'year_5_terminal_retained_cash_per_share': round(terminal_cash, 4),
        'year_5_terminal_equity_per_share': terminal,
        'discounted_value_per_share': round(value, 2),
        'discounted_terminal_fraction': round((terminal / (1 + path['discount']) ** 5) / value, 4),
        'second_method_pe': path['terminal_pe'], 'second_method_value_per_share': round(pv_check, 2),
    }


def main(inputs):
    assert math.isclose(present_value([0, 0, 0, 0, 1], 10, .1), 11 / 1.1**5)
    facts, deal = inputs['facts'], inputs['acquisition']
    bridge = facts['consolidated_q3']
    assert math.isclose(bridge['assets'] - bridge['liabilities'] - bridge['minority_equity'], bridge['common_equity'], abs_tol=1e-7)
    paths = {key: model_path(inputs['scenarios'][key], facts, deal) for key in PATHS}
    values = [paths[key]['discounted_value_per_share'] for key in PATHS]
    assert 0 <= values[0] and values == sorted(values)
    low, high = paths['base_low'], paths['base_high']
    assert low['distributions_per_share'] == high['distributions_per_share']
    core = {'low': values[2], 'high': values[3], 'currency': 'CNY'}
    adjustments = {}
    for label, changes in {
        'discount_plus_100bp': {'discount': inputs['scenarios']['base_low']['discount'] + .01},
        'growth_minus_100bp': {'growth': inputs['scenarios']['base_low']['growth'] - .01},
        'tianjin_upstream_20_points_less': {
            'upstream_payout': {**inputs['scenarios']['base_low']['upstream_payout'], 'tianjin': .40},
        },
    }.items():
        test_path = {**inputs['scenarios']['base_low'], **changes}
        adjustments[label] = model_path(test_path, facts, deal)['discounted_value_per_share']
    lower = inputs['scenarios']['base_low']
    higher_parent_tax = {**lower['earnings'], 'parent': [earnings * .75 / .85 for earnings in lower['earnings']['parent']]}
    adjustments['parent_tax_25_instead_of_15_pct'] = model_path({**lower, 'earnings': higher_parent_tax}, facts, deal)['discounted_value_per_share']
    principal, interest = acquisition_cost(deal)
    return {
        'symbol': inputs['symbol'], 'report_period': PERIOD,
        'value_range': core,
        'return_model': {
            'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
            'model_as_of': inputs['model_as_of'],
            'base_case_distributions_per_share': low['distributions_per_share'],
            'base_case_terminal_equity_value_range_per_share': {
                'year_5': {'low': low['year_5_terminal_equity_per_share'], 'high': high['year_5_terminal_equity_per_share']},
            },
        },
        'scenarios': {'currency': 'CNY', **dict(zip(PATHS, values)), 'horizon_note': inputs['horizon_note']},
        'return_model_note': inputs['return_model_note'],
        'acquisition_payment_100m': {'principal': principal, 'second_installment_interest_budget': round(interest, 4)},
        'reported_common_equity_bridge_100m': bridge,
        'economic_ownership': interests(facts),
        'path_details': paths,
        'base_low_sensitivity': adjustments,
    }


if __name__ == '__main__':
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / f'{PERIOD}-input.json'
    payload = main(json.loads(source.read_text()))
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + '\n'
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(encoded)
    else:
        sys.stdout.write(encoded)
