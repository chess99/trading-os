#!/usr/bin/env python3
"""金诚信矿服及有限矿山寿命权益估值。人民币十亿元、百万股、千吨，除非另注。"""

import argparse
import json
import math
from pathlib import Path


HERE = Path(__file__).resolve().parent
FIRST = 2027
HORIZON = 2031


def pv(values, rate):
    return math.fsum(value / (1 + rate) ** year for year, value in enumerate(values, 1))


def per_share(billions, million_shares):
    return billions * 1000 / million_shares


def tax(profit, rate):
    return max(profit, 0) * rate


def mine_year(mine, case, index, usd_copper, fx):
    volume = case['kt'][index] if index < len(case['kt']) else 0
    development = case['development'].get(str(index + FIRST), 0)
    closure = case['closure'].get(str(index + FIRST), 0)
    ownership = case.get('ownership', mine['ownership'])
    revenue = volume * mine['payable'] * usd_copper * fx / 1e6
    royalties = revenue * mine['royalty']
    operating_cost = volume * case['cost_usd_per_t'] * fx / 1e6
    sustaining = volume * mine['sustaining_usd_per_t'] * case.get('sustaining_scale', 1) * fx / 1e6
    ebit = revenue - royalties - operating_cost - sustaining
    nopat = (ebit - tax(ebit, mine['income_tax'])) * ownership
    fcf = nopat - (development + closure) * ownership
    return dict(kt=volume, equity_kt=volume * ownership, nopat=nopat, fcf=fcf,
                owner_expansion=development * ownership, owner_closure=closure * ownership,
                working_capital=revenue * mine.get('working_capital_ratio', 0) * ownership)


def starting_balance(facts, case):
    balance = facts['opening']
    old = facts['old_note']
    new = facts['new_note']
    gross_debt = math.fsum(balance['q3_financing_debt_lines'].values())
    bank_and_lease = gross_debt - balance['old_book_proxy'] - balance['new_book'] - balance['emr_book_proxy']
    cash = (balance['cash_equivalents'] + balance['trading_financial_assets']
            - balance['financial_assets_haircut'] - balance['operating_cash_floor']
            - case['offshore_cash_haircut'] - balance['completed_buyback_cash'])
    all_redeemed = case.get('old_redeemed_share', 0)
    old_maturity_payment = old['face_after_q3'] * all_redeemed * old['maturity_multiple']
    shares = (balance['issued_at_dec02_m']
              + old['face_after_q3'] * (1 - all_redeemed) * 1000 / old['strike'])
    treasury = balance['treasury_m']
    cash -= old_maturity_payment
    return dict(cash=cash, debt=bank_and_lease, old_maturity_payment=old_maturity_payment,
                outstanding_at_cutoff=balance['issued_at_dec02_m'] - treasury,
                share_count=shares, net_financial_cash=cash-bank_and_lease,
                maximum_diluted_shares=shares + new['face_after_q3'] * 1000 / new['strike'])


def operation_path(facts, case):
    assumptions = facts['operating']
    service_wc = assumptions['service_open_net_working_capital'] - case['working_capital_impairment']
    mine_wc = {name: mine.get('opening_working_capital', 0)
               for name, mine in assumptions['mines'].items()}
    revenue = case['service_open_revenue']
    last_mine_year = max([FIRST + len(mine['kt']) - 1 for mine in case['mines'].values()] + [
        int(year) for mine in case['mines'].values() for year in [*mine['closure'], *mine['development']]
    ])
    results = []
    for year in range(FIRST, last_mine_year + 2):
        i = year - FIRST
        price = case['copper_usd_per_t'][i] if i < 5 else case['normalized_copper_usd_per_t']
        project_flows = {name: mine_year(assumptions['mines'][name], mine, i, price, case['fx'])
                         for name, mine in case['mines'].items()}
        for name, project in project_flows.items():
            project['working_capital_change'] = project['working_capital'] - mine_wc[name]
            project['fcf'] -= project['working_capital_change']
            mine_wc[name] = project['working_capital']
        if i < 5:
            revenue *= 1 + case['service_growth'][i]
            operating_profit = revenue * (case['service_ebitda_margin'][i] - case['service_sustain_ratio'])
            service_profit = operating_profit - tax(operating_profit, assumptions['service_tax'])
            required_wc = revenue * case['service_wc_ratio'][i]
            change_wc = required_wc - service_wc
            service_wc = required_wc
            service_fcf = service_profit - change_wc - case['service_growth_capex'][i]
        else:
            operating_profit = revenue * (case['service_terminal_margin'] - case['service_sustain_ratio'])
            service_profit = operating_profit - tax(operating_profit, assumptions['service_tax'])
            change_wc = 0
            service_fcf = service_profit
        phosphate_fcf = case['phosphate_fcf'][i] if i < 5 else (case['phosphate_tail'] if year <= 2042 else 0)
        # 保留一个企业层实际现金口径的其他净支出，单独计入EMR对价。
        emr_payment = case['emr_payment'].get(str(year), 0)
        central_cost = case['holding_cost']
        mine_fcf = math.fsum(mine['fcf'] for mine in project_flows.values())
        owner_fcf = service_fcf + mine_fcf + phosphate_fcf - central_cost - emr_payment
        owner_profit = (service_profit + math.fsum(mine['nopat'] for mine in project_flows.values())
                        + phosphate_fcf - central_cost)
        results.append(dict(year=year, copper_usd_per_t=price, service_revenue=revenue,
                            service_profit=service_profit, service_fcf=service_fcf, service_change_wc=change_wc,
                            owner_fcf=owner_fcf, owner_profit=owner_profit, phosphate_fcf=phosphate_fcf,
                            emr_payment=emr_payment, holding_cost=central_cost, projects=project_flows))
    return results


def holder_year(cash, debt, owner_fcf, note_cash, dividend_cap, case):
    bank_interest = debt * case['bank_after_tax_rate']
    cash_interest = cash * case['cash_after_tax_rate']
    before_dividend = cash + owner_fcf - bank_interest + cash_interest - note_cash
    # 现金为超过运营缓冲的余额。出现缺口先融资。有剩余时兼顾还债及母公司分配预算。
    debt_draw = max(0, -before_dividend)
    repayment = min(debt, max(0, before_dividend - dividend_cap - case['extra_cash_reserve']),
                    case['annual_bank_amortization'])
    dividend = max(0, min(dividend_cap, before_dividend - repayment))
    end_cash = before_dividend + debt_draw - repayment - dividend
    end_debt = debt + debt_draw - repayment
    assert math.isclose(end_cash - end_debt, cash - debt + owner_fcf - bank_interest
                        + cash_interest - note_cash - dividend)
    return dict(cash=end_cash, debt=end_debt, bank_interest=bank_interest, cash_interest=cash_interest,
                dividend=dividend, debt_draw=debt_draw, repayment=repayment, note_cash=note_cash)


def operating_terminal(path, case):
    tail = path[5:]
    rate = case['terminal_rate']
    # 五年后矿服维持同等规模，按零实际增长下持续更新设备的现金流资本化。
    service_terminal_annual = tail[0]['service_fcf'] - tail[0]['holding_cost']
    finite_cash = [row['owner_fcf'] - service_terminal_annual for row in tail]
    return service_terminal_annual / rate + pv(finite_cash, rate)


def justified_book_terminal(facts, case, path, ledger, shares, conversion, note_paid):
    # 第二法独立使用账面资本、正常化账面收益及有限超额回报，不调用矿山折现值。
    open_book = (facts['opening']['q3_common_book'] - facts['opening']['completed_buyback_cash']
                 + facts['opening']['old_book_proxy'] - facts['old_note']['face_after_q3'] *
                 case.get('old_redeemed_share', 0) * facts['old_note']['maturity_multiple'])
    retained = math.fsum(row['owner_profit'] - bridge['bank_interest'] + bridge['cash_interest']
                   - bridge['dividend'] - row['emr_payment'] for row, bridge in zip(path, ledger))
    book = open_book + retained - case['book_project_impairment']
    if conversion:
        book += facts['opening']['new_book']
    else:
        book -= max(0, note_paid - facts['opening']['new_book'])
    normalized_owner_net = math.fsum(row['owner_profit'] for row in path[5:9]) / 4
    exit_finance = ledger[-1]
    normalized_owner_net += (exit_finance['cash'] * case['cash_after_tax_rate']
                             - exit_finance['debt'] * case['bank_after_tax_rate'])
    k = case['terminal_rate']
    years = case['excess_roe_years']
    # 清算值低于账面时显式扣减。以账面资本为分母显示折算后的 P/B。
    tail_book_charge = book * (1 - case['book_recovery']) / (1 + k) ** years
    book_value = book + pv([normalized_owner_net - k * book] * years, k) - tail_book_charge
    return dict(book=book, normalized_profit=normalized_owner_net, roe=normalized_owner_net / book,
                price_to_book=book_value / book, terminal_per_share=per_share(book_value, shares))


def evaluate(facts, case):
    start = starting_balance(facts, case)
    path = operation_path(facts, case)
    note = facts['new_note']
    face = note['face_after_q3']
    ledger = []
    cash, debt = start['cash'], start['debt']
    parent_cash = facts['opening']['parent_cash_budget']
    parent_distributable = facts['opening']['parent_distributable_budget']
    early_payment = case.get('new_put_year', HORIZON) < HORIZON
    terminal_operations = operating_terminal(path, case)
    settlement_shares = 0
    total_note_cash = 0
    for i, row in enumerate(path[:5]):
        year = row['year']
        note_cash = 0
        if year <= case.get('new_put_year', HORIZON) and year < HORIZON:
            note_cash = face * note['coupon_rates_2027_to_2030'][i]
            if early_payment and year == case['new_put_year']:
                note_cash += face
        args = (cash, debt, row['owner_fcf'])
        parent_cash += case['parent_net_cash_after_debt_support'][i]
        parent_distributable += case['parent_distributable_profit_additions'][i]
        cap = max(0, min(case['distribution_caps'][i], parent_cash - case['parent_cash_floor'],
                         parent_distributable))
        if year == HORIZON and not early_payment:
            cash_claim = face * note['maturity_multiple']
            if_converted_addition = face * 1000 / note['strike']
            without_claim = holder_year(*args, 0, cap, case)
            terminal_before_note = terminal_operations + without_claim['cash'] - without_claim['debt']
            value_to_note_holder = terminal_before_note * if_converted_addition / (start['share_count'] + if_converted_addition)
            if value_to_note_holder > cash_claim:
                settlement_shares = if_converted_addition
            else:
                note_cash = cash_claim
        bridge = holder_year(*args, note_cash, cap, case)
        total_note_cash += note_cash
        cash, debt = bridge['cash'], bridge['debt']
        parent_cash -= bridge['dividend']
        parent_distributable -= bridge['dividend']
        bridge['parent_cash_budget'] = parent_cash
        bridge['parent_distributable_budget'] = parent_distributable
        ledger.append(bridge)
    shares = start['share_count'] + settlement_shares
    # 年度分红按旧券完全摊薄股数，第五年假设在新券到期结算后分配。
    distributions = [per_share(row['dividend'], start['share_count']) for row in ledger[:-1]]
    distributions.append(per_share(ledger[-1]['dividend'], shares))
    terminal_before_limited_liability = per_share(terminal_operations + cash - debt, shares)
    terminal = max(0, terminal_before_limited_liability)
    distribution_pv = pv(distributions, case['equity_rate'])
    terminal_pv = terminal / (1 + case['equity_rate']) ** 5
    book = justified_book_terminal(facts, case, path, ledger, shares, settlement_shares > 0, total_note_cash)
    book['value_today'] = distribution_pv + book['terminal_per_share'] / (1 + case['equity_rate']) ** 5
    assert math.isclose(start['share_count'] + note['face_after_q3'] * 1000 / note['strike'],
                        start['maximum_diluted_shares'])
    assert cash >= -1e-12 and debt >= 0
    assert all(item >= 0 for item in distributions)
    assert math.fsum(case['emr_payment'].values()) <= 0.065 * case['fx'] + 1e-12
    assert all(math.fsum(mine['kt']) <= facts['operating']['mines'][name]['max_model_kt']
               for name, mine in case['mines'].items())
    value = distribution_pv + terminal_pv
    return dict(value=value, distributions=distributions, year_5_terminal=terminal,
                terminal_before_limited_liability=terminal_before_limited_liability,
                terminal_pv_share=terminal_pv / value if value > 0 else 0, secondary_book=book,
                starting_bridge=start, terminal_operations=terminal_operations, terminal_net_cash=cash-debt,
                settlement_shares=shares, new_note_cash_paid=total_note_cash,
                terminal_independence='2032年以后矿山逐年现金与年末金融余额',
                financing=ledger, operations=path)


def hand_case():
    mine = dict(ownership=0.8, payable=1, royalty=0.10, sustaining_usd_per_t=1000, income_tax=0.25)
    case = dict(kt=[10], cost_usd_per_t=4000, development={'2027': 0.1}, closure={})
    # 10千吨×1万美元×7 = 7亿元。扣权利金0.7、成本2.8、维持0.7后税前2.8亿元。
    # 所得税0.7亿元，归属1.68亿元。扣权益资本支出0.8亿元，得0.88亿元。
    assert math.isclose(mine_year(mine, case, 0, 10000, 7)['fcf'], 0.088)
    case = dict(bank_after_tax_rate=0.05, cash_after_tax_rate=0, annual_bank_amortization=0.2, extra_cash_reserve=0.1)
    bridge = holder_year(0.4, 0.8, 0.6, 0.05, 0.25, case)
    assert math.isclose(bridge['cash'], 0.46) and math.isclose(bridge['debt'], 0.6)
    assert math.isclose(pv([0.21, 1.21], 0.10), 0.21 / 1.1 + 1)


def output(data):
    paths = {key: evaluate(data, case) for key, case in data['paths'].items()}
    keys = ['structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull']
    anchors = {key: round(paths[key]['value'], 2) for key in keys}
    assert list(anchors.values()) == sorted(anchors.values()) and min(anchors.values()) >= 0
    low = paths['base_low']
    high = paths['base_high']
    assert low['distributions'] == high['distributions']
    def concise(key):
        case = data['paths'][key]
        model = paths[key]
        rows = model['operations'][:5]
        return dict(equity_rate=case['equity_rate'], tail_discount_rate=case['terminal_rate'],
                    pv_terminal_share=round(model['terminal_pv_share'], 6),
                    endpoint_distributions_per_share=[round(value, 6) for value in model['distributions']],
                    year_5_terminal_per_share=round(model['year_5_terminal'], 6),
                    terminal_before_limited_liability_per_share=round(model['terminal_before_limited_liability'], 6),
                    terminal_operating_billion=round(model['terminal_operations'], 5),
                    terminal_net_financial_cash_billion=round(model['terminal_net_cash'], 5),
                    settlement_shares_m=round(model['settlement_shares'], 6),
                    new_note_cash_paid_billion=round(model['new_note_cash_paid'], 5),
                    cash_before_year_one_billion=round(model['starting_bridge']['cash'], 6),
                    bank_debt_before_year_one_billion=round(model['starting_bridge']['debt'], 6),
                    service_revenue_billion=[round(row['service_revenue'], 4) for row in rows],
                    service_nwc_delta_billion=[round(row['service_change_wc'], 4) for row in rows],
                    copper_equity_kt=[round(math.fsum(p['equity_kt'] for p in row['projects'].values()), 4) for row in rows],
                    copper_gross_kt=[round(math.fsum(p['kt'] for p in row['projects'].values()), 4) for row in rows],
                    owner_expansion_billion=[round(math.fsum(p['owner_expansion'] for p in row['projects'].values()), 4)
                                             for row in rows],
                    ordinary_fcf_before_financing_billion=[round(row['owner_fcf'], 4) for row in rows],
                    parent_cash_budget_billion=[round(row['parent_cash_budget'], 4) for row in model['financing']],
                    annual_incremental_loan_billion=[round(row['debt_draw'], 4) for row in model['financing']],
                    secondary_book={name: round(number, 6) for name, number in model['secondary_book'].items()})
    sensitivities = {}
    for key in ('base_low', 'base_high'):
        case = data['paths'][key]
        normalized = case['normalized_copper_usd_per_t']
        lower_copper = {**case, 'copper_usd_per_t': [p - 1000 for p in case['copper_usd_per_t']],
                        'normalized_copper_usd_per_t': normalized - 1000}
        delayed_alacran = {**case, 'mines': {**case['mines'], 'alacran': {**case['mines']['alacran']}}}
        project = delayed_alacran['mines']['alacran']
        project['kt'] = [0, 0] + project['kt']
        project['closure'] = {str(int(year) + 2): cost for year, cost in project['closure'].items()}
        more_service_capital = {**case, 'service_wc_ratio': [r + 0.1 for r in case['service_wc_ratio']]}
        no_renewal = {**case, 'mines': {**case['mines']}}
        lubambe = case['mines']['lubambe']
        no_renewal['mines']['lubambe'] = {**lubambe, 'kt': lubambe['kt'][:7],
                                       'closure': {'2034': math.fsum(lubambe['closure'].values())}}
        more_mine_capital = {**case, 'mines': {name: {**mine, 'development': {
            year: cost * 1.2 for year, cost in mine['development'].items()}}
            for name, mine in case['mines'].items()}}
        sensitivities[key] = {name: round(evaluate(data, variant)['value'] - paths[key]['value'], 2)
                              for name, variant in [('copper_minus_1000', lower_copper),
                                                    ('alacran_production_two_year_delay', delayed_alacran),
                                                    ('service_higher_nwc_ratio', more_service_capital),
                                                    ('lubambe_no_renewal_after_2033', no_renewal),
                                                    ('mine_remaining_build_cost_plus_20pct', more_mine_capital)]}
    return dict(symbol=data['symbol'], report_period=data['report_period'],
                value_range=dict(low=anchors['base_low'], high=anchors['base_high'], currency='CNY'),
                return_model=dict(schema_version=1, method='annual_common_equity_irr_v1', currency='CNY',
                                  model_as_of=data['information_cutoff'],
                                  base_case_distributions_per_share=[round(value, 6) for value in low['distributions']],
                                  base_case_terminal_equity_value_range_per_share={
                                      'year_5': dict(low=round(low['year_5_terminal'], 6),
                                                     high=round(high['year_5_terminal'], 6))}),
                scenarios=dict(currency='CNY', **anchors, horizon_note=data['horizon_note']),
                valuation_note=data['valuation_note'], return_model_note=data['return_model_note'],
                opening_equity_bridge={name: round(number, 6) for name, number in low['starting_bridge'].items()},
                paths={key: concise(key) for key in keys}, sensitivities_cny_per_share=sensitivities)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=HERE / '2026-Q3-input.json')
    parser.add_argument('--output', type=Path, default=HERE / '2026-Q3-output.json')
    args = parser.parse_args()
    hand_case()
    data = json.loads(args.input.read_text(encoding='utf-8'))
    result = output(data)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
