#!/usr/bin/env python3
"""中国人保普通股估值。金额百万元，股数百万股，每股人民币元。"""
import argparse
from copy import deepcopy
import json
from math import floor, isclose
from pathlib import Path


def discounted_value(cash, terminal, rate):
    return sum(amount / (1 + rate) ** year for year, amount in enumerate(cash, 1)) + terminal / (1 + rate) ** len(cash)


def justified_pb(roe, growth, discount):
    assert roe > growth and discount > growth
    return (roe - growth) / (discount - growth)


def project(facts, assumptions, issue=False):
    ledger = facts['q3_common_equity']
    common_book = ledger['total_equity'] - ledger['minority_equity'] - ledger['issuer_senior_equity']
    assert common_book == ledger['common_equity']
    assert common_book == sum(ledger['rollforward'].values())
    shares = (facts['a_shares'] + facts['h_shares'] - facts['treasury_shares']) / 1e6
    gross_proceeds = facts['placement']['gross_proceeds'] if issue else 0
    net_proceeds = gross_proceeds - (facts['placement']['issuance_expenses'] if issue else 0)
    if issue:
        shares += floor(gross_proceeds * 1e6 / facts['placement']['illustrative_price']) / 1e6
    book = common_book + net_proceeds
    statutory_profit = facts['parent_profit_available_q3']
    parent_buffer = facts['parent_initial_dividend_cash_buffer']
    rows = []
    for year, plan in enumerate(assumptions['years'], 1):
        motor = plan['motor_revenue'] * (1 - plan['motor_cor'])
        nonmotor = plan['nonmotor_revenue'] * (1 - plan['nonmotor_cor'])
        pc_investment = plan['pc_investable_assets'] * plan['pc_normal_investment_return']
        pc_profit = (motor + nonmotor + pc_investment) * (1 - assumptions['pc_effective_tax_rate'])
        life_profit = plan['life_profit_before_perpetual_coupon'] - facts['life_perpetual_coupon']
        health_profit = plan['health_profit']
        income = (
            pc_profit * facts['pc_economic_interest']
            + life_profit * facts['life_economic_interest']
            + health_profit * facts['health_economic_interest']
            + plan['other_attributable_net_income']
        )
        segment_profits = (pc_profit, life_profit, health_profit)
        upstream = [
            max(0, min(profit * ratio, profit - required_cash_retention)) * parent_share
            for profit, ratio, required_cash_retention, parent_share in zip(
                segment_profits, assumptions['subsidiary_payout_caps'], plan['sub_retention'],
                facts['direct_share_for_cash'], strict=True,
            )
        ]
        target = plan['dividend_target_per_original_share'] * ((facts['a_shares'] + facts['h_shares']) / 1e6)
        parent_net_cash = sum(upstream) + plan['parent_other_net_cash']
        # Parent forecast uses received/deemed declared upstream cash for the statutory limit.
        # A separate cash balance prevents using legal capacity twice or paying from retained subsidiary capital.
        statutory_profit += parent_net_cash - max(parent_net_cash, 0) * facts['parent_statutory_reserve_rate']
        group_payout_capacity = max(0, income - book * assumptions['required_equity_retention'])
        cash_paid = max(0, min(target, parent_buffer + parent_net_cash, statutory_profit, group_payout_capacity))
        parent_buffer += parent_net_cash - cash_paid
        statutory_profit -= cash_paid
        closing_book = book + income + plan['common_capital_shock'] - cash_paid
        assert cash_paid <= target + 1e-8 and cash_paid <= group_payout_capacity + 1e-8
        assert closing_book > 0 and parent_buffer >= -1e-8 and statutory_profit >= -1e-8
        rows.append({
            'year': year, 'opening_common_book': book, 'motor_underwriting': motor,
            'nonmotor_underwriting': nonmotor, 'pc_normal_investment': pc_investment,
            'common_income': income, 'common_capital_shock': plan['common_capital_shock'],
            'subsidiary_cash_to_parent': upstream, 'parent_net_cash': parent_net_cash,
            'closing_parent_buffer': parent_buffer, 'closing_parent_statutory_profit': statutory_profit,
            'group_payout_capacity': group_payout_capacity, 'common_distributions': cash_paid,
            'closing_common_book': closing_book,
        })
        book = closing_book

    discount = assumptions['discount_rate']
    growth = assumptions['stable_growth']
    assert growth >= assumptions['required_equity_retention']
    normal_income_year_6 = rows[-1]['common_income'] * (1 + growth) * assumptions['terminal_income_realization']
    terminal_roe = normal_income_year_6 / book
    terminal_value = book * justified_pb(terminal_roe, growth, discount) / shares
    cash = [row['common_distributions'] / shares for row in rows]
    value = discounted_value(cash, terminal_value, discount)
    return {
        'fully_diluted_shares_million': shares, 'placement_net_proceeds': net_proceeds,
        'discount_rate': discount, 'stable_growth': growth, 'annual': rows,
        'cash_per_share': cash, 'year_5_common_book_per_share': book / shares,
        'year_6_normal_income': normal_income_year_6, 'terminal_roe': terminal_roe,
        'stable_distributable_share_of_earnings': (normal_income_year_6 - book * growth) / normal_income_year_6,
        'year_5_terminal_per_share': terminal_value, 'value_per_share': value,
        'terminal_pv_share': terminal_value / (1 + discount) ** 5 / value,
    }


def audit():
    # 无稀释、五年每年1元、期末10元、贴现率10%，严格等于10元。
    assert isclose(discounted_value([1] * 5, 10, 0.10), 10)
    # 稳态ROE恰好覆盖成本时，任何低于成本的增长率下市净率均为1。
    assert isclose(justified_pb(0.10, 0.03, 0.10), 1)


def calculate(data):
    audit()
    facts = data['facts']
    cases = {key: project(facts, case) for key, case in data['cases'].items()}
    values = {key: round(path['value_per_share'], 2) for key, path in cases.items()}
    assert 0 <= values['structural_bear'] <= values['cyclical_bear'] <= values['base_low'] <= values['base_high'] <= values['bull']
    low, high = cases['base_low'], cases['base_high']
    assert all(isclose(left, right) for left, right in zip(low['cash_per_share'], high['cash_per_share'], strict=True))
    cash = [round(amount, 8) for amount in low['cash_per_share']]
    terminal = {key: round(path['year_5_terminal_per_share'], 8) for key, path in [('low', low), ('high', high)]}
    for key, path in [('low', low), ('high', high)]:
        assert round(discounted_value(cash, terminal[key], path['discount_rate']), 2) == round(path['value_per_share'], 2)
    alt = data['book_value_check']
    current_book_per_share = facts['q3_common_equity']['common_equity'] / low['fully_diluted_shares_million']
    cross_check = {
        key: round(current_book_per_share * justified_pb(roe, alt['growth'], alt['discount_rate']), 2)
        for key, roe in alt['normalized_roe_levels'].items()
    }
    stresses = {}
    for key in ('base_low', 'base_high'):
        case = data['cases'][key]
        cor = deepcopy(case)
        yield_down = deepcopy(case)
        smaller_upstream = deepcopy(case)
        less_terminal_income = deepcopy(case)
        for year in cor['years']:
            year['motor_cor'] += 0.01
            year['nonmotor_cor'] += 0.01
        for year in yield_down['years']:
            year['pc_normal_investment_return'] -= 0.005
        smaller_upstream['subsidiary_payout_caps'] = [cap * 0.65 for cap in case['subsidiary_payout_caps']]
        less_terminal_income['terminal_income_realization'] *= 0.85
        stresses[key] = {
            'pc_cor_plus_1pp': round(project(facts, cor)['value_per_share'], 2),
            'pc_investment_yield_minus_50bp': round(project(facts, yield_down)['value_per_share'], 2),
            'subsidiary_payout_caps_minus_35pct': round(project(facts, smaller_upstream)['value_per_share'], 2),
            'terminal_income_realization_minus_15pct': round(project(facts, less_terminal_income)['value_per_share'], 2),
            'conditional_placement': round(project(facts, case, issue=True)['value_per_share'], 2),
        }
    return {
        'symbol': data['symbol'], 'report_period': data['report_period'],
        'value_range': {'low': values['base_low'], 'high': values['base_high'], 'currency': 'CNY'},
        'return_model': {
            'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
            'model_as_of': data['information_cutoff'], 'base_case_distributions_per_share': cash,
            'base_case_terminal_equity_value_range_per_share': {'year_5': terminal},
        },
        'scenarios': {'currency': 'CNY', **values, 'horizon_note': data['horizon_note']},
        'return_model_note': data['return_model_note'],
        'starting_common_book_per_share': current_book_per_share,
        'current_justified_pb_cross_check': cross_check, 'sensitivities': stresses,
        'case_summary': {key: {
            'discount_rate': path['discount_rate'], 'stable_growth': path['stable_growth'],
            'shares_million': path['fully_diluted_shares_million'],
            'gross_cash_per_share': [round(amount, 8) for amount in path['cash_per_share']],
            'initial_common_income_million': round(path['annual'][0]['common_income']),
            'year_5_common_income_million': round(path['annual'][-1]['common_income']),
            'year_5_common_book_per_share': round(path['year_5_common_book_per_share'], 3),
            'terminal_roe': round(path['terminal_roe'], 5),
            'stable_distributable_share_of_earnings': round(path['stable_distributable_share_of_earnings'], 5),
            'year_5_terminal_per_share': round(path['year_5_terminal_per_share'], 4),
            'terminal_pv_share': round(path['terminal_pv_share'], 4),
            'parent_statutory_profit_year_5': round(path['annual'][-1]['closing_parent_statutory_profit']),
            'upstream_million_by_year': [round(sum(row['subsidiary_cash_to_parent'])) for row in path['annual']],
            'parent_net_cash_million_by_year': [round(row['parent_net_cash']) for row in path['annual']],
        } for key, path in cases.items()},
    }


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=here / '2026-Q3-input.json')
    parser.add_argument('--output', type=Path, default=here / '2026-Q3-output.json')
    args = parser.parse_args()
    result = calculate(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    main()
