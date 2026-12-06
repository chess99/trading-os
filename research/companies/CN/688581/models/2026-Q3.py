"""安杰思普通股估值。金额为人民币百万元，股数为百万股。

运行 python 2026-Q3.py > 2026-Q3-output.json。
"""

import json
import math
from copy import deepcopy
from pathlib import Path


CASE_NAMES = ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')


def present_value(dividends, exit_value, rate):
    return sum(payment / (1 + rate) ** year for year, payment in enumerate(dividends, 1)) + (
        exit_value / (1 + rate) ** len(dividends)
    )


def cash_bridge(facts):
    financial_assets = sum(facts['financial_assets'].values())
    deductions = {
        'margin_collateral': facts['cash_excluded_from_cashflow_cash'],
        'interest_bearing_debt': facts['short_term_bank_debt'] + facts['lease_debt'],
        'derivative_liability': facts['derivative_liability'],
        'minority_equity': facts['minority_equity'],
        'post_q3_buyback_paid': facts['post_q3_buyback_paid'],
        'operating_cash_floor': facts['operating_cash_floor'],
    }
    net = financial_assets - sum(deductions.values())
    restricted = facts['ipo_cash_proxy_before_buyback'] - facts['post_q3_buyback_paid']
    assert 0 <= restricted < net
    return {
        'gross_financial_assets': financial_assets,
        'deductions': deductions,
        'net_cash_allocated': net,
        'ipo_cash_after_buyback': restricted,
        'other_net_cash': net - restricted,
    }


def operating_value(last_profit, rate, growth, reinvestment_return):
    next_profit = last_profit * (1 + growth)
    reinvestment = next_profit * growth / reinvestment_return
    assert rate > growth and reinvestment_return > growth
    return (next_profit - reinvestment) / (rate - growth)


def model_case(data, case, dividends):
    facts = data['facts']
    bridge = cash_bridge(facts)
    restricted = bridge['ipo_cash_after_buyback']
    ordinary_cash = bridge['other_net_cash']
    shares = facts['fully_diluted_million_shares']
    opening = data['forecast_opening']
    sales_domestic, sales_export = opening['domestic'], opening['export']
    working_capital = opening['normalized_working_capital']
    invested = opening['operating_invested_capital']
    parent_reserve = facts['parent_retained_earnings_h1']
    years = []
    for i, dividend_per_share in enumerate(dividends):
        opening_cash = restricted + ordinary_cash
        sales_domestic *= (1 + case['domestic_unit_growth'][i]) * (1 + case['domestic_net_price_mix'][i])
        sales_export *= (1 + case['export_unit_growth'][i]) * (1 + case['export_net_price_mix'][i])
        revenue = sales_domestic + sales_export + opening['other_revenue'] + case['equipment_revenue'][i]
        operating_common_profit = revenue * case['after_tax_common_operating_margin'][i]
        capex = sum(case[key][i] for key in ('maintenance_capex', 'thai_capex', 'equipment_capex', 'other_growth_capex'))
        depreciation = case['depreciation'][i]
        next_working_capital = revenue * case['operating_working_capital_ratio']
        working_capital_investment = next_working_capital - working_capital
        common_free_cash = operating_common_profit + depreciation - capex - working_capital_investment
        interest_after_tax = opening_cash * case['retained_cash_yield']
        other_buyback = case['remaining_buyback'][i]
        reserved_project_payments = case['thai_capex'][i] + other_buyback
        dividend = dividend_per_share * shares
        assert reserved_project_payments <= restricted
        restricted -= reserved_project_payments
        parent_reserve += operating_common_profit * case['parent_profit_retention_fraction']
        parent_cash_after_commitments = ordinary_cash + common_free_cash + interest_after_tax + case['thai_capex'][i]
        liquidity_cap = max(0, parent_cash_after_commitments * case['parent_cash_availability_fraction'])
        assert dividend <= min(parent_reserve, liquidity_cap, case['annual_payout_budget'][i])
        ordinary_cash = parent_cash_after_commitments - dividend
        parent_reserve -= dividend
        assert math.isclose(
            restricted + ordinary_cash, opening_cash + common_free_cash + interest_after_tax - other_buyback - dividend,
            abs_tol=1e-8,
        )
        working_capital = next_working_capital
        invested += capex - depreciation + working_capital_investment
        years.append({
            'year': 2027 + i,
            'domestic_revenue': sales_domestic,
            'export_revenue': sales_export,
            'revenue': revenue,
            'common_operating_profit': operating_common_profit,
            'common_profit_including_cash_yield': operating_common_profit + interest_after_tax,
            'capex': capex,
            'depreciation': depreciation,
            'working_capital_investment': working_capital_investment,
            'common_free_cash_before_cash_yield': common_free_cash,
            'cash_distributed': dividend,
            'remaining_ipo_cash': restricted,
            'remaining_other_net_cash': ordinary_cash,
            'modeled_parent_earnings_available_after_dividend': parent_reserve,
            'operating_invested_capital': invested,
        })

    discounted_ipo_cash = restricted * case['terminal_ipo_cash_recovery_fraction']
    rate = case['equity_discount_rate']
    supported_ordinary_cash = min(parent_reserve, ordinary_cash * case['parent_cash_availability_fraction'])
    recoverable_ordinary_cash = (
        supported_ordinary_cash / (1 + rate) ** case['supported_cash_release_years']
        + (ordinary_cash - supported_ordinary_cash) / (1 + rate) ** case['other_cash_release_years']
    )
    terminal_net_cash = recoverable_ordinary_cash + discounted_ipo_cash
    terminal_operating_equity = operating_value(
        operating_common_profit, case['equity_discount_rate'], case['terminal_growth'], case['terminal_incremental_return']
    )
    exit_value = (terminal_operating_equity + terminal_net_cash) / shares
    matrix_exit = (operating_common_profit * case['normalized_earnings_multiple'] + terminal_net_cash) / shares
    value = present_value(dividends, exit_value, rate)
    invested_change = years[-1]['operating_invested_capital'] - years[0]['operating_invested_capital']
    profit_change = years[-1]['common_operating_profit'] - years[0]['common_operating_profit']
    return {
        'equity_discount_rate': rate,
        'distributions_per_share': dividends,
        'year_5_equity_per_share': exit_value,
        'year_5_operating_equity': terminal_operating_equity,
        'year_5_net_cash_recognised': terminal_net_cash,
        'year_5_ordinary_cash_supported_by_parent_budget': supported_ordinary_cash,
        'year_5_discounted_ordinary_cash': recoverable_ordinary_cash,
        'year_5_discounted_ipo_cash': discounted_ipo_cash,
        'year_5_terminal_share_of_present_value': (exit_value / (1 + rate) ** 5) / value,
        'present_value_per_share': value,
        'matrix_present_value_per_share': present_value(dividends, matrix_exit, rate),
        'y1_to_y5_incremental_operating_return': profit_change / invested_change if invested_change > 0 else None,
        'opening_to_y5_incremental_operating_return': (
            (operating_common_profit - opening['normalized_common_operating_profit'])
            / (invested - opening['operating_invested_capital'])
        ),
        'years': years,
    }


def calculate(data):
    results = {
        name: model_case(data, data['cases'][name], data['base_distributions_per_share'] if name.startswith('base') else data['cases'][name]['distributions_per_share'])
        for name in CASE_NAMES
    }
    values = {name: round(results[name]['present_value_per_share'], 2) for name in CASE_NAMES}
    assert list(values.values()) == sorted(values.values()) and values['structural_bear'] >= 0
    for name in ('base_low', 'base_high'):
        case = results[name]
        assert math.isclose(
            case['present_value_per_share'],
            present_value(data['base_distributions_per_share'], case['year_5_equity_per_share'], case['equity_discount_rate']),
        )
    lower_terminal = round(results['base_low']['year_5_equity_per_share'], 6)
    upper_terminal = round(results['base_high']['year_5_equity_per_share'], 6)
    assert lower_terminal <= upper_terminal
    sensitivity = {}
    for change, field, delta in (
        ('export_net_price_three_points_below_each_year', 'export_net_price_mix', -0.03),
        ('common_operating_margin_three_points_lower', 'after_tax_common_operating_margin', -0.03),
    ):
        case = deepcopy(data['cases']['base_low'])
        case[field] = [value + delta for value in case[field]]
        sensitivity[change] = round(model_case(data, case, data['base_distributions_per_share'])['present_value_per_share'], 2)
    case = deepcopy(data['cases']['base_low'])
    case['equipment_capex'][1] += 50
    sensitivity['equipment_capex_extra_50m_in_y2_no_extra_revenue'] = round(
        model_case(data, case, data['base_distributions_per_share'])['present_value_per_share'], 2
    )
    case = deepcopy(data['cases']['base_low'])
    case['terminal_ipo_cash_recovery_fraction'] = 0
    sensitivity['remaining_ipo_cash_has_no_y5_value'] = round(
        model_case(data, case, data['base_distributions_per_share'])['present_value_per_share'], 2
    )
    case = {**data['cases']['base_low'], **data['slow_export_counterfactual']}
    slow_export = model_case(data, case, data['base_distributions_per_share'])
    return {
        'symbol': data['symbol'],
        'report_period': data['report_period'],
        'information_cutoff': data['information_cutoff'],
        'value_range': {'low': values['base_low'], 'high': values['base_high'], 'currency': 'CNY'},
        'return_model': {
            'schema_version': 1,
            'method': 'annual_common_equity_irr_v1',
            'currency': 'CNY',
            'model_as_of': data['information_cutoff'],
            'base_case_distributions_per_share': data['base_distributions_per_share'],
            'base_case_terminal_equity_value_range_per_share': {'year_5': {'low': lower_terminal, 'high': upper_terminal}},
        },
        'scenarios': {'currency': 'CNY', **values, 'horizon_note': data['horizon_note']},
        'return_model_note': data['return_model_note'],
        'cash_bridge_cny_mn': cash_bridge(data['facts']),
        'operating_case_summary_cny_mn': results,
        'base_low_sensitivity_cny_per_share': sensitivity,
        'same_cash_bridge_slow_export_and_terminal_return': {
            'present_value_per_share': slow_export['present_value_per_share'],
            'year_1_export_revenue': slow_export['years'][0]['export_revenue'],
            'year_5_export_revenue': slow_export['years'][-1]['export_revenue'],
            'year_5_common_operating_profit': slow_export['years'][-1]['common_operating_profit'],
            'year_5_equity_per_share': slow_export['year_5_equity_per_share'],
        },
    }


if __name__ == '__main__':
    # 一个直观现金流与永续特例复用正式估值公式、检查期末现金分配只计一次。
    assert math.isclose(present_value([1.0] * 5, 10.0, 0.10), 10.0)
    assert math.isclose(operating_value(10.0, 0.10, 0.0, 0.25), 100.0)
    inputs = Path(__file__).with_name('2026-Q3-input.json')
    print(json.dumps(calculate(json.loads(inputs.read_text())), ensure_ascii=False, indent=2))
