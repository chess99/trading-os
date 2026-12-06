"""华利集团普通股价值。金额用人民币亿元、股数用亿股、鞋量用亿双。"""
import argparse
import json
from math import isclose
from pathlib import Path
from statistics import mean, median


def present_value(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def value_from_y5(distributions, terminal, rate):
    return present_value(distributions, rate) + terminal / (1 + rate) ** 5


def continuation(y6_to_end, terminal, rate):
    return present_value(y6_to_end, rate) + terminal / (1 + rate) ** len(y6_to_end)


def ordinary_path(facts, case):
    # 旧应派付和昂纳首笔预留已由起点现金承担，预测股利从未宣告的新权益开始。
    deposits = (facts['q3_money'] - facts['q3_cce'] - facts['restricted_cash_proxy']
                - facts['ipo_notice_redeemed'] - case['post_sept_other_deposits_realized'])
    cash = (facts['q3_cce'] + case['post_sept_other_deposits_realized']
            + facts['q3_trading_assets'] + facts['ipo_notice_redeemed']
            - case['ipo_absorbed_by_capex'] + case['post_sept_net_cash_ex_ipo']
            - facts['q3_old_dividends_payable'] - facts['onet_first_tranche']
            - facts['equipment_payable'] - facts['q3_nci_book_equity'])
    debt = facts['q3_short_debt']
    net_working_capital = facts['q3_core_working_capital']
    productive_assets = facts['q3_productive_assets'] + case['post_sept_book_capex_net']
    parent_cash = case['opening_parent_cash']
    parent_profit = facts['h1_parent_profit_available'] - facts['sept_total_dividend']
    parent_receivable_net = case['opening_parent_receivable_net']
    opening = dict(cash=cash, parent_cash=parent_cash, term_deposits=deposits, debt=debt,
                   parent_legal_profit_proxy=parent_profit, parent_intercompany_receivable_proxy=parent_receivable_net)
    assert cash >= parent_cash >= 0 and deposits >= 0
    rows = []
    last_revenue = None
    for year in range(1, 16):
        previous_cash, previous_debt = cash, debt
        if year <= 5:
            volume, asp, margin, capex, depreciation = case['first_five'][year - 1]
            revenue = volume * asp
        else:
            fade = (year - 5) / 10
            sales_growth = case['near_fade_growth'] * (1 - fade) + case['terminal_growth'] * fade
            revenue = last_revenue * (1 + sales_growth)
            asp = case['first_five'][-1][1] * (1 + case['terminal_growth'] * 0.4) ** (year - 5)
            volume = revenue / asp
            margin = case['first_five'][-1][2] * (1 - fade) + case['terminal_ebit_margin'] * fade
            depreciation = case['first_five'][-1][4] * revenue / (case['first_five'][-1][0] * case['first_five'][-1][1])
            terminal_net_investment = (productive_assets * case['terminal_growth'])
            capex = depreciation + ((case['first_five'][-1][3] - case['first_five'][-1][4]) * (1 - fade)
                                    + terminal_net_investment * fade)
        last_revenue = revenue
        new_working_capital = revenue * case['working_capital_ratio']
        interest_after_tax = debt * case['debt_rate'] * (1 - case['tax_rate'])
        # EBIT 采用已承担租赁经济成本且金融收益已剔除的口径，折旧只加回自有长期资产。
        ordinary_net_income = revenue * margin * (1 - case['tax_rate']) - interest_after_tax - case['nci_profit']
        net_capex = capex - depreciation
        free_cash_equity = ordinary_net_income - net_capex - (new_working_capital - net_working_capital)
        productive_assets += net_capex
        net_working_capital = new_working_capital
        deposit_release = deposits * (case['deposit_release_year1'] if year == 1 else 1.0 if year == 2 else 0.0)
        deposits -= deposit_release
        onet_payment = facts['onet_remaining_tranches'] * case['onet_funding_fraction'] if year == 1 else 0.0
        security_recovery = case['other_financial_realization'] if year == 4 else 0.0
        coupon = case['onet_realized_coupon'] if year == 1 else 0.0
        onet_recovery = case['onet_recovery'] if year == case['onet_recovery_year'] else 0.0
        cash_before_financing = cash + free_cash_equity + deposit_release - onet_payment + coupon + onet_recovery + security_recovery
        operating_floor = max(case['cash_floor'], revenue * case['cash_floor_sales_ratio'])
        # 现金偏紧时先滚存既有借款，只有触及经营底线时才动用额外借款。
        local_floor = operating_floor - case['parent_cash_floor']
        required_balance = max(operating_floor, parent_cash + local_floor)
        repay = min(debt, case['max_annual_repayment'], max(0.0, cash_before_financing - required_balance - 2.0))
        cash_before_financing -= repay
        draw = max(0.0, required_balance - cash_before_financing)
        debt += draw - repay
        assert debt <= case['model_debt_limit'] + 1e-8, (year, debt, '超出情景融资预算')
        cash = cash_before_financing + draw
        # 法定利润和应收股利分开，集团内现金上划只移动归属，预提税和摩擦支付给外部。
        new_declared_net = max(0.0, ordinary_net_income) * case['parent_legal_profit_factor']
        parent_profit += new_declared_net
        collection_factor = case['receivable_collection']['first_two' if year <= 2 else 'later']
        liquid_room = max(0.0, min(cash - operating_floor, cash - parent_cash - local_floor))
        remitted_net = min(parent_receivable_net + new_declared_net,
                           parent_receivable_net * collection_factor + new_declared_net * case['same_year_collection'],
                           liquid_room * (1 - case['remittance_leakage']))
        remittance_cost = remitted_net * case['remittance_leakage'] / (1 - case['remittance_leakage'])
        parent_receivable_net += new_declared_net - remitted_net
        cash -= remittance_cost
        parent_cash += remitted_net
        dividend = max(0.0, min(parent_cash - case['parent_cash_floor'], parent_profit,
                               cash - operating_floor, max(0.0, ordinary_net_income) * case['payout_cap']))
        cash -= dividend
        parent_cash -= dividend
        parent_profit -= dividend
        assert isclose(cash, previous_cash + free_cash_equity + deposit_release - onet_payment + coupon
                       + onet_recovery + security_recovery - repay + draw - remittance_cost - dividend, abs_tol=1e-9)
        assert isclose(debt, previous_debt + draw - repay, abs_tol=1e-9)
        assert cash >= operating_floor - 1e-8 and cash - parent_cash >= local_floor - 1e-8 and parent_cash >= 0 and debt >= 0 and parent_profit >= -1e-8, (year, cash, operating_floor, parent_cash, debt, parent_profit)
        rows.append(dict(year=year, revenue=revenue, volume=volume, asp=asp, ebit_margin=margin,
                         ordinary_net_income=ordinary_net_income, capex=capex, depreciation=depreciation,
                         working_capital=net_working_capital, productive_assets=productive_assets,
                         free_cash_equity=free_cash_equity, term_deposit_release=deposit_release,
                         remitted_net=remitted_net, remittance_cost=remittance_cost, cash=cash,
                         debt=debt, borrowing=draw, repayment=repay, operating_cash_floor=operating_floor,
                         parent_cash=parent_cash, parent_legal_profit_proxy=parent_profit,
                         parent_intercompany_receivable_proxy=parent_receivable_net, dividend=dividend,
                         onet_payment=onet_payment, onet_coupon=coupon, onet_recovery=onet_recovery))
    assert debt < 1e-8 and deposits < 1e-8, '稳态终值以前需清零短债和旧存款'
    assert case['onet_recovery_year'] <= 15
    return opening, rows


def terminal_year_15(rows, case, rate):
    last = rows[-1]
    growth = case['terminal_growth']
    next_sales = last['revenue'] * (1 + growth)
    next_income = next_sales * case['terminal_ebit_margin'] * (1 - case['tax_rate']) - case['nci_profit']
    net_investment = (last['working_capital'] + last['productive_assets'] + last['operating_cash_floor']) * growth
    normalized_cash = min((next_income - net_investment) * case['terminal_cash_conversion'],
                          next_income * case['parent_legal_profit_factor'],
                          next_income * case['payout_cap'])
    recoverable_surplus = max(0.0, last['cash'] - last['operating_cash_floor']) * case['terminal_surplus_recovery']
    assert 0 <= growth < rate and normalized_cash > 0
    return normalized_cash / (rate - growth) + recoverable_surplus / (1 + rate), normalized_cash, recoverable_surplus


def primary(rows, case, rate, shares):
    final_terminal, sustainable_distribution, recoverable_surplus = terminal_year_15(rows, case, rate)
    dividends = [row['dividend'] / shares for row in rows]
    terminal_at_y5 = continuation(dividends[5:], final_terminal / shares, rate)
    total = value_from_y5(dividends[:5], terminal_at_y5, rate)
    assert isclose(total, continuation(dividends, final_terminal / shares, rate), abs_tol=1e-9)
    return dict(value=total, y5=terminal_at_y5, rate=rate, dividends=dividends[:5],
                y15_terminal=final_terminal / shares,
                y5_value_share=terminal_at_y5 / (1 + rate) ** 5 / total,
                y15_value_share=final_terminal / shares / (1 + rate) ** 15 / total,
                steady_ordinary_distribution=sustainable_distribution,
                terminal_eligible_surplus=recoverable_surplus)


def normalized_earning_power(facts, assumption, opening, case):
    # 独立的历史正常化盈利，不引用主法的预测路径。稳态增长须留下 g/ROIIC 对应的现金。
    ebit = assumption['normal_revenue'] * assumption['normal_ebit_margin']
    ebit_after_tax = ebit * (1 - assumption['tax_rate'])
    operating_capitalization = (ebit_after_tax - case['nci_profit']) * (1 + assumption['growth']) * (
        1 - assumption['growth'] / assumption['incremental_return']) * assumption['cash_conversion'] / (
        assumption['rate'] - assumption['growth'])
    cash_bridge = (opening['cash'] + opening['term_deposits'] * assumption['deposit_pv_factor']
                   + case['other_financial_realization'] / (1 + assumption['rate']) ** 4 - case['cash_floor']
                   - opening['debt'])
    onet_bridge = (-facts['onet_remaining_tranches'] * case['onet_funding_fraction'] / (1 + assumption['rate'])
                   + case['onet_realized_coupon'] / (1 + assumption['rate'])
                   + case['onet_recovery'] / (1 + assumption['rate']) ** case['onet_recovery_year'])
    assert 0 <= assumption['growth'] < min(assumption['rate'], assumption['incremental_return'])
    return dict(value=(operating_capitalization + cash_bridge + onet_bridge) / facts['shares'],
                ordinary_operating_value=operating_capitalization, balance_sheet_bridge=cash_bridge,
                onet_bridge=onet_bridge, normal_operating_profit_after_tax=ebit_after_tax)


def compact(number):
    if isinstance(number, float):
        return round(number, 8)
    if isinstance(number, list):
        return [compact(item) for item in number]
    if isinstance(number, dict):
        return {key: compact(value) for key, value in number.items()}
    return number


def run(source):
    facts = source['facts']
    assert isclose(value_from_y5([1, 1, 1, 1, 1], 10, 0.10), 10.0)
    assert isclose(continuation([2, 2], 20, 0.10), 20.0)
    assert isclose(facts['q3_ordinary_book_equity'], facts['fy25_ordinary_book_equity'] + facts['q3_ytd_ordinary_income']
                   + facts['q3_ytd_parent_oci'] - facts['fy25_final_dividend'] - facts['sept_total_dividend'], abs_tol=0.000001)
    valuation = {}
    paths = {}
    for name, assumptions in source['paths'].items():
        opening, observations = ordinary_path(facts, assumptions)
        paths[name] = dict(opening=opening, years=observations[:5],
                           capital_y1_to_y5=(observations[4]['productive_assets'] + observations[4]['working_capital']
                                             - observations[0]['productive_assets'] - observations[0]['working_capital']),
                           year_15=observations[-1],
                           peak_debt=max(opening['debt'], *(row['debt'] for row in observations)))
        for endpoint, rate in assumptions['discount_rates'].items():
            valuation[endpoint] = primary(observations, assumptions, rate, facts['shares'])
    base = source['paths']['base']
    bridge = normalized_earning_power(facts, source['secondary'], paths['base']['opening'], base)
    sensitivity = {}
    for name, change in source['sensitivity'].items():
        case = base | change.get('case', {})
        if 'margin_delta' in change:
            case |= {'first_five': [[qty, asp, margin + change['margin_delta'], capex, depreciation]
                                    for qty, asp, margin, capex, depreciation in base['first_five']],
                     'terminal_ebit_margin': base['terminal_ebit_margin'] + change['margin_delta']}
        _, rows = ordinary_path(facts | change.get('facts', {}), case)
        sensitivity[name] = primary(rows, case, 0.105, facts['shares'])['value']
    scenarios = {name: round(valuation[name]['value'], 2) for name in ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull')}
    assert list(scenarios.values()) == sorted(scenarios.values()) and min(scenarios.values()) >= 0
    low, high = (valuation[side] for side in ('base_low', 'base_high'))
    assert low['dividends'] == high['dividends']
    rounded_dividends = [round(value, 6) for value in low['dividends']]
    y5 = {side: round(endpoint['y5'], 6) for side, endpoint in [('low', low), ('high', high)]}
    for side, endpoint in [('low', low), ('high', high)]:
        assert round(value_from_y5(rounded_dividends, y5[side], endpoint['rate']), 2) == scenarios[f'base_{side}']
    tape = source['liquidity']['daily_turnover_cny_10k']
    amounts = [row[1] / 10_000 for row in tape]
    assert len({row[0] for row in tape}) == len(amounts) == 20 and min(amounts) > 0
    result = dict(symbol=source['symbol'], report_period=source['report_period'], information_cutoff=source['information_cutoff'],
                  value_range={'low': scenarios['base_low'], 'high': scenarios['base_high'], 'currency': 'CNY'},
                  scenarios={'currency': 'CNY', **scenarios, 'horizon_note': source['horizon_note']},
                  valuation_by_endpoint=valuation, ordinary_cash_paths=paths,
                  return_model={'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
                                'model_as_of': source['information_cutoff'],
                                'base_case_distributions_per_share': rounded_dividends,
                                'base_case_terminal_equity_value_range_per_share': {'year_5': y5}},
                  return_model_note=source['return_model_note'],
                  normalized_earning_power=bridge, base_midpoint_sensitivity=sensitivity,
                  liquidity={'sessions': len(tape), 'first': tape[0][0], 'last': tape[-1][0],
                             'mean_turnover_cny_100m': mean(amounts), 'median_turnover_cny_100m': median(amounts),
                             'min_turnover_cny_100m': min(amounts), 'max_turnover_cny_100m': max(amounts)},
                  note='同一基准现金路径，两端仅资本成本不同。短债在现金桥内实际偿还。')
    return compact(result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    folder = Path(__file__).parent
    parser.add_argument('--input', type=Path, default=folder / '2026-Q3-input.json')
    parser.add_argument('--output', type=Path)
    arguments = parser.parse_args()
    result = json.dumps(run(json.loads(arguments.input.read_text())), ensure_ascii=False, indent=2) + '\n'
    if arguments.output:
        arguments.output.write_text(result)
    else:
        print(result, end='')
