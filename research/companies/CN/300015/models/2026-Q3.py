"""爱尔眼科普通股估值。金额为人民币亿元，股数为亿股，每股为元。"""

import argparse
import json
import math
from pathlib import Path


SCENARIOS = ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')


def present_value(distributions, terminal, discount):
    return sum(cash / (1 + discount) ** year for year, cash in enumerate(distributions, 1)) + (
        terminal / (1 + discount) ** len(distributions)
    )


def operating_budget(revenue, opening_revenue, economics, brazil_share, tail=False):
    domestic = sum(revenue['domestic'].values())
    increase = sum(max(0, sales - opening_revenue['domestic'][line]) for line, sales in revenue['domestic'].items())
    mature, mature_margin, ramp_margin, overhead = economics['domestic_margin']
    domestic_profit = domestic * (mature * mature_margin + (1 - mature) * ramp_margin - overhead)
    domestic_profit *= (1 - economics['domestic_tax']) * economics['domestic_parent_share']
    legacy = revenue['overseas'] * economics['legacy_margin'] * (1 - economics['international_tax']) * economics['legacy_parent_share']
    brazil = revenue['brazil'] * economics['brazil_margin'] * (1 - economics['international_tax']) * brazil_share
    total_revenue = domestic + revenue['overseas'] + revenue['brazil']
    foreign_increase = sum(max(0, revenue[k] - opening_revenue[k]) for k in ('overseas', 'brazil'))
    depreciation = total_revenue * economics['depreciation_ratio']
    maintenance = depreciation + total_revenue * economics['maintenance_gap_ratio']
    capital = increase * economics['domestic_incremental_capital'] + foreign_increase * economics['foreign_incremental_capital']
    reinvestment = capital + (0 if tail else economics['domestic_churn_capital'])
    remittance_cost = (legacy + brazil) * economics['international_cash_friction']
    operating_profit = domestic_profit + legacy + brazil
    return {'revenue': total_revenue, 'domestic_revenue': domestic, 'overseas_revenue': revenue['overseas'],
            'brazil_revenue': revenue['brazil'], 'domestic_parent_profit': domestic_profit,
            'legacy_parent_profit': legacy, 'brazil_parent_profit': brazil, 'parent_operating_profit': operating_profit,
            'foreign_cash_friction': remittance_cost, 'parent_depreciation': depreciation, 'parent_maintenance': maintenance, 'incremental_capital': reinvestment,
            'operating_owner_cash': operating_profit + depreciation - maintenance - reinvestment - remittance_cost}


def grow_revenue(previous, growth, overseas_growth, brazil_growth):
    return {'domestic': {name: value * (1 + growth[name]) for name, value in previous['domestic'].items()},
            'overseas': previous['overseas'] * (1 + overseas_growth),
            'brazil': previous['brazil'] * (1 + brazil_growth)}


def model_path(inputs, scenario):
    shares = inputs['ordinary_shares']['fully_diluted_100m']
    revenue = inputs['revenue_reference_2026_100m'].copy()
    opening = inputs['opening_100m']
    cash = opening['cash_equivalents'] + opening['trading_financial_assets'] + opening['other_debt_investments']
    cash -= opening['unavailable_and_minority_cash_reserve'] + opening['minimum_operating_liquidity']
    debt = opening['interest_bearing_debt_excluding_leases']
    cash_opening, debt_opening = cash, debt
    parent_cash = opening['parent_available_cash_budget']
    parent_profit_to_distribute = opening['parent_distributable_profit_budget']
    assert 0 <= parent_cash <= cash
    brazil_share = scenario['brazil_initial_share']
    years = []
    for year in range(5):
        next_revenue = grow_revenue(revenue, {k: v[year] for k, v in scenario['domestic_growth'].items()},
                                    scenario['legacy_growth'][year], scenario['brazil_growth'][year])
        if year == 0:
            next_revenue['brazil'] = scenario['brazil_first_full_year_revenue']
        economics = dict(scenario, domestic_margin=scenario['domestic_margins'][year], brazil_margin=scenario['brazil_margins'][year])
        operating = operating_budget(next_revenue, revenue, economics, brazil_share)
        debt_payment = min(debt, scenario['principal_repayments'][year])
        debt_end = debt - debt_payment
        interest = (debt + debt_end) / 2 * scenario['funding_rate'] * (1 - scenario['domestic_tax'])
        profit_after_interest = operating['parent_operating_profit'] - interest
        acquisition = scenario['acquisition_and_integration_cash'][year]
        prior_contracts = scenario['prior_contractual_payments'][year]
        available_flow = operating['operating_owner_cash'] - interest - debt_payment - acquisition - prior_contracts
        cash_before_distribution = cash + available_flow
        upstreamed_flow = available_flow * scenario['distribution_to_parent_fraction'] if available_flow >= 0 else available_flow
        parent_cash_before_distribution = parent_cash + upstreamed_flow
        parent_profit_to_distribute += max(0, upstreamed_flow) * (1 - opening['conservative_annual_legal_reserve_rate'])
        policy_distribution = scenario['distributions_per_share'][year] * shares
        assert policy_distribution >= 0 and cash_before_distribution >= policy_distribution
        payout = min(policy_distribution, profit_after_interest, parent_cash_before_distribution, parent_profit_to_distribute)
        assert 0 <= payout <= policy_distribution
        cash_end = cash_before_distribution - payout
        parent_cash = parent_cash_before_distribution - payout
        parent_profit_to_distribute -= payout
        assert 0 <= parent_cash <= cash_end + 1e-8
        assert math.isclose(cash + operating['operating_owner_cash'], cash_end + interest + debt_payment + acquisition + prior_contracts + payout, abs_tol=1e-8)
        years.append(dict(operating, year=2027 + year, parent_normalized_profit=profit_after_interest,
                          financing_interest=interest, debt_repayment=debt_payment, closing_debt=debt_end,
                          acquisition_cash=acquisition, conditional_payments=prior_contracts, distribution=payout,
                          closing_available_cash=cash_end, parent_available_cash=parent_cash,
                          parent_distributable_profit=parent_profit_to_distribute))
        if year == scenario['brazil_step_up_after_year_index']:
            brazil_share = scenario['brazil_final_share']
        revenue, debt, cash = next_revenue, debt_end, cash_end

    discount = scenario['discount_rate']
    terminal_growth = scenario['terminal_growth']
    assert 0 <= terminal_growth < discount
    transition = []
    ongoing_domestic = {key: rates[-1] for key, rates in scenario['domestic_growth'].items()}
    for step in range(1, 7):
        weight = min(1, step / 5)
        domestic_growth = {key: rate + (terminal_growth - rate) * weight for key, rate in ongoing_domestic.items()}
        overseas_growth = scenario['legacy_growth'][-1] + (terminal_growth - scenario['legacy_growth'][-1]) * weight
        brazil_growth = scenario['brazil_growth'][-1] + (terminal_growth - scenario['brazil_growth'][-1]) * weight
        future = grow_revenue(revenue, domestic_growth, overseas_growth, brazil_growth)
        operating = operating_budget(future, revenue, economics, brazil_share, tail=True)
        transition.append(operating['operating_owner_cash'])
        revenue = future
    assert math.isclose(transition[-1], transition[-2] * (1 + terminal_growth), abs_tol=1e-8)
    subsidiary_cash_friction = (cash - parent_cash) * scenario['subsidiary_cash_value_haircut']
    cash_to_equity = cash - debt - subsidiary_cash_friction
    perpetuity = transition[-1] / (discount - terminal_growth)
    ongoing_at_y5 = present_value(transition[:5], perpetuity, discount)
    terminal = (ongoing_at_y5 + cash_to_equity) / shares
    distributions = [round(row['distribution'] / shares, 8) for row in years]
    value = present_value(distributions, terminal, discount)
    matrix_terminal = (years[-1]['parent_operating_profit'] * scenario['normal_profit_exit_multiple'] + cash_to_equity) / shares
    matrix_value = present_value(distributions, matrix_terminal, discount)
    assert cash_end >= 0
    return {'value': value, 'comparison_value': matrix_value, 'discount_rate': discount,
            'five_distributions': distributions, 'year_5_equity_per_share': terminal,
            'year_5_operating_value_100m': ongoing_at_y5, 'year_5_subsidiary_cash_friction_100m': subsidiary_cash_friction, 'year_5_cash_less_debt_100m': cash_to_equity,
            'total_y5_pv_share': terminal / (1 + discount) ** 5 / value,
            'perpetuity_pv_share': perpetuity / (1 + discount) ** 10 / shares / value,
            'year_6_to_10_operating_cash_100m': transition[:5], 'year_11_operating_cash_100m': transition[-1],
            'opening_excess_cash_100m': cash_opening, 'opening_debt_100m': debt_opening,
            'years_1_to_5': years}


def calculate(inputs):
    assert math.isclose(present_value([1, 1, 1, 1, 1], 10, 0.1), 10, abs_tol=1e-10)
    shares = inputs['ordinary_shares']
    assert shares['q3_issued'] - shares['october_cancelled'] == shares['december_registered']
    assert shares['q3_buyback_inventory'] - shares['october_cancelled'] == shares['remaining_inventory']
    assert math.isclose(shares['fully_diluted_100m'] * 1e8, shares['december_registered'], abs_tol=1e-5)
    paths = {name: model_path(inputs, inputs['scenarios'][name]) for name in SCENARIOS}
    raw_values = [paths[name]['value'] for name in SCENARIOS]
    assert raw_values == sorted(raw_values) and raw_values[0] >= 0
    amounts = {name: round(paths[name]['value'], 2) for name in SCENARIOS}
    low, high = paths['base_low'], paths['base_high']
    assert low['five_distributions'] == high['five_distributions'] == inputs['scenarios']['base_low']['distributions_per_share']
    low_terminal, high_terminal = [round(path['year_5_equity_per_share'], 6) for path in (low, high)]
    for raw, term, rate in [(low['value'], low_terminal, low['discount_rate']), (high['value'], high_terminal, high['discount_rate'])]:
        assert abs(present_value(low['five_distributions'], term, rate) - raw) < 0.000001
    comparison_difference = abs((low['comparison_value'] + high['comparison_value']) / (low['value'] + high['value']) - 1)
    shock = dict(inputs['scenarios']['base_low'])
    shock['domestic_margins'] = [[row[0], row[1] - .01 / row[0], *row[2:]] for row in shock['domestic_margins']]
    stressed = model_path(inputs, shock)['value']
    higher_rate = dict(inputs['scenarios']['base_low'], discount_rate=low['discount_rate'] + .01)
    no_foreign_friction = dict(inputs['scenarios']['base_low'], international_cash_friction=0)
    capital_intensive = dict(inputs['scenarios']['base_low'], domestic_incremental_capital=.70,
                             foreign_incremental_capital=.60, terminal_growth=.015, discount_rate=.105)
    haircut = {'domestic_margin_minus_one_point': round(stressed - low['value'], 4),
               'discount_rate_plus_one_point': round(model_path(inputs, higher_rate)['value'] - low['value'], 4),
               'no_foreign_cash_friction': round(model_path(inputs, no_foreign_friction)['value'] - low['value'], 4),
               'higher_capital_and_slower_terminal_growth_value': round(model_path(inputs, capital_intensive)['value'], 2)}
    return {'symbol': inputs['symbol'], 'report_period': inputs['report_period'],
            'value_range': {'low': amounts['base_low'], 'high': amounts['base_high'], 'currency': 'CNY'},
            'return_model': {'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
                             'model_as_of': inputs['information_cutoff'], 'base_case_distributions_per_share': low['five_distributions'],
                             'base_case_terminal_equity_value_range_per_share': {'year_5': {'low': low_terminal, 'high': high_terminal}}},
            'scenarios': dict(amounts, currency='CNY', horizon_note=inputs['horizon_note']),
            'return_model_note': inputs['return_model_note'], 'comparison_middle_difference': comparison_difference,
            'base_low_value_sensitivity_per_share': haircut, 'path_audit': paths}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    default_input = Path(__file__).with_name('2026-Q3-input.json')
    parser.add_argument('--input', type=Path, default=default_input)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding='utf-8'))
    output = json.dumps(calculate(data), ensure_ascii=False, indent=2) + '\n'
    if args.output:
        args.output.write_text(output, encoding='utf-8')
    else:
        print(output, end='')


if __name__ == '__main__':
    main()
