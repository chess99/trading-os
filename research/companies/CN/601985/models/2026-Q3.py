"""中国核电 2026-Q3 普通股现金分配及剩余收益。金额亿元，容量 GW，股数亿股。"""
import argparse
import json
from math import isclose
from pathlib import Path


def near(a, b):
    return isclose(a, b, rel_tol=1e-9, abs_tol=1e-8)


def value_cash_flows(opening_book, profits, dividends, rate, growth, shares):
    book = opening_book
    pv_dividend = pv_residual = 0.0
    for year, (profit, dividend) in enumerate(zip(profits, dividends, strict=True), 1):
        pv_dividend += dividend / (1 + rate) ** year
        pv_residual += (profit - rate * book) / (1 + rate) ** year
        book += profit - dividend
    n = len(profits)
    profit_next = profits[-1] * (1 + growth)
    dividend_next = profit_next - growth * book
    terminal = dividend_next / (rate - growth)
    residual_terminal = (profit_next - rate * book) / (rate - growth)
    pv_terminal = terminal / (1 + rate) ** n
    dcf = (pv_dividend + pv_terminal) / shares
    residual = (opening_book + pv_residual + residual_terminal / (1 + rate) ** n) / shares
    future_distributions = sum(cash / (1 + rate) ** (year - 5)
                               for year, cash in enumerate(dividends, 1) if year > 5)
    terminal_y5 = (future_distributions + terminal / (1 + rate) ** (n - 5)) / shares
    pv_rebuilt = sum(cash / shares / (1 + rate) ** year
                     for year, cash in enumerate(dividends[:5], 1)) + terminal_y5 / (1 + rate) ** 5
    assert near(dcf, residual) and near(dcf, pv_rebuilt)
    return dict(value=dcf, residual_income_value=residual, terminal_year_5=terminal_y5,
                terminal_book=book, terminal_next_profit=profit_next,
                terminal_next_dividend=dividend_next, mature_roe=profit_next / book,
                mature_payout=dividend_next / profit_next, explicitly_forecast_dividends_pv=pv_dividend / shares,
                mature_terminal_share=pv_terminal / shares / dcf,
                year_5_terminal_share=terminal_y5 / (1 + rate) ** 5 / dcf)


def prepare_projects(data, p):
    remaining = sum(x['budget'] - x['h1_spent'] for x in data['projects'])
    projects = []
    for item in data['projects']:
        selected = {**item}
        initial_remaining = item['budget'] - item['h1_spent']
        already_paid = p['q3_growth_paid'] * initial_remaining / remaining
        selected['remaining'] = (initial_remaining - already_paid) * p['overrun']
        selected['budget'] = item['h1_spent'] + already_paid + selected['remaining']
        selected['start_book'] = item['h1_spent'] + already_paid
        selected['delay'] = 0 if item['name'] == '田湾7号' else p['delay']
        selected['ownership'] = p['renew_ownership'] if item['renewable'] else item['ownership']
        projects.append(selected)
    assert near(sum(x['start_book'] for x in projects),
                sum(x['h1_spent'] for x in projects) + p['q3_growth_paid'])
    return projects


def construction_year(projects, year, p, data, extra_capital_prior):
    growth = parent = minority = cap_interest = new_ebit = new_ebit_common = new_da = new_maintenance = 0.0
    group_refunds = ordinary_refunds = 0.0
    reported_construction_interest = data['facts']['construction_interest_h1'] * 2 + 10
    work_in_progress = sum(x['start_book'] for x in projects)
    for project in projects:
        delay = project['delay']
        factors = project['operations']
        index = year - delay - 1
        factor = 0 if index < 0 else factors[index] if index < len(factors) else 1
        weights = project['spend_weights']
        original_index = year - 1
        delayed_weight = weights[index] if 0 <= index < len(weights) else 0
        original_weight = weights[original_index] if original_index < len(weights) else 0
        # 工程进度即便延迟，已安排施工与设备付款仍发生大半。
        prior_weight = .65 * sum(weights[:original_index]) + .35 * sum(weights[:max(0, index)])
        weight = .65 * original_weight + .35 * delayed_weight
        spend = project['remaining'] * weight
        growth += spend
        parent += spend * p['project_equity_fraction'] * project['ownership']
        minority += spend * p['project_equity_fraction'] * (1 - project['ownership'])
        # 基准预算已含原预计资本化利息。该时序只计算费用化分界。
        cap_interest += (reported_construction_interest * project['start_book'] / work_in_progress
                         + p['reference_rate'] * .8 * (project['remaining'] * prior_weight + spend / 2)) * (1 - factor)
        renewable = project['renewable']
        hours = p['renew_hours'] if renewable else p['nuclear_hours']
        price = p['renew_price'] if renewable else p['nuclear_price']
        cash_cost = p['renew_cost'] if renewable else p['nuclear_cost']
        units = project['gw'] * hours / 100 * factor
        depreciation = project['budget'] / (20 if renewable else 40) * factor
        refund = units * price * project['vat_rate'] if index < project['refund_exit'] else 0
        project_ebit = units * (price - cash_cost) - depreciation
        new_ebit += project_ebit
        new_ebit_common += project_ebit * project['ownership']
        group_refunds += refund
        ordinary_refunds += refund * project['ownership']
        new_da += depreciation
        age = max(0, index - next(i for i, x in enumerate(factors) if x > 0))
        new_maintenance += depreciation * min(1, .55 + .06 * age)
    excess_interest = cap_interest * (p['funding_rate'] / p['reference_rate'] - 1)
    growth += excess_interest
    parent += excess_interest * p['project_equity_fraction'] * .53
    minority += excess_interest * p['project_equity_fraction'] * .47
    extra_da = extra_capital_prior / 40
    new_ebit -= extra_da
    new_ebit_common -= extra_da * .53
    new_da += extra_da
    new_maintenance += extra_da * min(1, .55 + .06 * year)
    return (growth, parent, minority, cap_interest + excess_interest, new_ebit, new_ebit_common,
            new_da, new_maintenance, excess_interest, group_refunds, ordinary_refunds)


def forecast(data, p, common_dividends=None, enforce_common_dividends=True):
    f = data['facts']
    shares = f['shares']
    old_group = f['group_net_profit_ytd'] * 4 / 3
    old_common = f['parent_attributed_profit_ytd'] * 4 / 3
    old_common_share = old_common / old_group
    opening_book = f['parent_attributed_equity'] - f['perpetual_principal'] - f['buyback_paid_after_q3']
    ordinary_book = opening_book
    minority_book = f['minority_equity']
    debt = f['debt_proxy']
    pdebt = f['parent_debt']
    reserve = f['parent_undistributed']
    statutory = f['parent_statutory']
    prev_late = new_inside_loans = extra_capitalized = 0.0
    parent_cash = f['parent_cash'] - f['paid_interim_dividend'] - f['buyback_paid_after_q3']
    group_cash = f['group_cash'] - f['paid_interim_dividend'] - f['buyback_paid_after_q3']
    years = data['valuation']['explicit_years']
    coupon = f['perpetual_cash_coupon']
    projects = prepare_projects(data, p)
    rows = []
    for year in range(1, years + 1):
        (growth, injection, minority_in, cap_interest, new_ebit, new_common_ebit,
         new_da, new_maintenance, extra_interest, group_refunds, ordinary_refunds) = construction_year(
            projects, year, p, data, extra_capitalized)
        additional_investment = p['outside_plan_annual'] if year <= 3 else 0.0
        project_equity = p['project_equity_fraction'] * additional_investment
        injection += project_equity * .53
        minority_in += project_equity * .47
        extra_capitalized += extra_interest
        legacy_price_effect = f['legacy_nuclear_grid_sales_ytd'] * 4 / 3 * p['legacy_price_shift']
        legacy_support_exit = p['legacy_support_to_exit'] * min(1, year / 10)
        period_shock = p['three_year_operating_pressure'] * max(0, 4 - year) / 3
        legacy_ebit_delta = (legacy_price_effect + p['operations_recovery'] * min(1, year / 3)
                             - legacy_support_exit - period_shock - p['structural_operating_pressure'])
        depreciation = f['old_da'] + new_da
        maintenance = f['old_da'] * min(1, p['maintenance_start'] + p['maintenance_step'] * (year - 1)) + new_maintenance
        capex = growth + maintenance + additional_investment
        working_capital = p['working_capital'] if year <= 8 else 0
        extra_payments = p['accelerated_payables'] if year == 1 else 0
        new_buyback = p['unpaid_buyback_budget'] if year == 1 else 0
        group_buffer = p['group_cash_floor']
        parent_buffer = p['parent_cash_floor']
        reference_interest = f['interest_expensed_ytd'] * 4 / 3
        normalized_gross = reference_interest + f['construction_interest_h1'] * 2 + 10
        if year <= 5:
            parent_loan = p['annual_parent_loan']
        else:
            parent_loan = -min(new_inside_loans, max(0, rows[-1]['group_pre_financing_after_minority']) * .25)
        parent_investment = injection + parent_loan
        prefunded_parent = (min(max(0, parent_investment) * p['parent_project_finance_fraction'],
                                max(0, p['parent_debt_cap'] - pdebt)))
        new_debt = debt
        for _ in range(100):
            gross_interest = (normalized_gross + ((new_debt + debt) / 2 - f['debt_proxy']) * p['funding_rate']
                              + (p['funding_rate'] - p['reference_rate']) * f['debt_proxy'] * min(year / 8, 1))
            expensed_interest = max(0, gross_interest - cap_interest)
            interest_delta = expensed_interest - reference_interest
            parent_net_cost = (f['parent_net_expense_ytd'] * 4 / 3 + coupon
                               + p['funding_rate'] * (pdebt + prefunded_parent / 2 - f['parent_debt']
                                                      - new_inside_loans - parent_loan / 2))
            parent_net_cost = max(coupon, parent_net_cost)
            parent_cost_delta = parent_net_cost - f['parent_net_expense_ytd'] * 4 / 3 - coupon
            post_tax = 1 - p['earnings_tax_rate']
            group_profit = old_group + post_tax * (legacy_ebit_delta + new_ebit - interest_delta) + group_refunds
            common_profit = (old_common + post_tax * (legacy_ebit_delta * old_common_share + new_common_ebit
                             - interest_delta * .53 - parent_cost_delta * .47) + ordinary_refunds - coupon)
            minority_profit = group_profit - common_profit - coupon
            minority_dividend = max(0, minority_profit) * (p['minority_payout'] if year <= 10 else .62)
            upstream_fraction = min(.98, p['upstream_start'] + max(0, year - 8) * .02)
            upstream_declared = max(0, common_profit + parent_net_cost) * upstream_fraction
            late = upstream_declared * p['upstream_delay'] if year <= 5 else 0
            upstream_cash = upstream_declared - late + prev_late
            # 投资融资覆盖一部分有明确用途的增资或委贷，当年新增借款上限与股利目标无关。
            parent_cash_before_dividend = (parent_cash + upstream_cash + prefunded_parent
                                           - parent_net_cost - parent_investment - new_buyback)
            parent_cash_available = max(0, parent_cash_before_dividend - parent_buffer)
            parent_legal_profit = upstream_declared - parent_net_cost
            statutory_add = min(max(0, parent_legal_profit) * .1, max(0, shares * .5 - statutory))
            legal_amount = reserve + parent_legal_profit - statutory_add
            group_pre_financing = (group_profit + depreciation - working_capital - capex - minority_dividend
                                   - coupon - extra_payments - new_buyback)
            group_issuance_capacity = min(max(0, p['group_debt_cap'] - debt), max(0, growth + additional_investment) + 30)
            group_cash_available = max(0, group_cash - group_buffer + group_pre_financing
                                       + group_issuance_capacity + minority_in)
            payout = p['payout_first_5'] if year <= 5 else min(p['mature_explicit_payout'], .5 + (year - 6) * .028)
            policy_available = max(0, common_profit * payout)
            available = min(parent_cash_available, legal_amount, group_cash_available, policy_available)
            proposed = data['valuation']['dividend_budget_per_share'][year - 1] * shares if year <= 5 else available
            dividend = min(available, proposed)
            if common_dividends is not None and year <= 5:
                expected = shares * common_dividends[year - 1]
                dividend = expected if enforce_common_dividends else min(available, expected)
            nd = debt + group_buffer - group_cash - group_pre_financing - minority_in + dividend
            if near(new_debt, nd):
                new_debt = nd
                break
            new_debt = nd
        else:
            raise AssertionError('借款与费用化利息未收敛')
        assert dividend >= -1e-8 and dividend <= available + 1e-7
        assert parent_cash_before_dividend >= parent_buffer - 1e-7, (year, '母公司资本预算缺口', parent_cash_before_dividend)
        assert new_debt > 0 and new_debt <= p['group_debt_cap'] + 1e-7, (year, '集团债务上限', new_debt)
        old_pdebt = pdebt
        # 由集团内上划收现形成的剩余母公司现金先还债。
        principal_sweep = min(pdebt + prefunded_parent, parent_cash_before_dividend - dividend - parent_buffer)
        pdebt += prefunded_parent - principal_sweep
        retained_parent_cash = parent_cash_before_dividend - dividend - principal_sweep
        cash_returned_to_projects = max(0, retained_parent_cash - parent_buffer)
        next_parent_cash = retained_parent_cash - cash_returned_to_projects
        assert next_parent_cash <= group_buffer
        assert 0 <= pdebt <= p['parent_debt_cap'] + 1e-7
        assert near(parent_cash + upstream_cash + pdebt - old_pdebt - parent_net_cost
                    - parent_investment - new_buyback - dividend - cash_returned_to_projects, next_parent_cash)
        assert near(group_cash + group_pre_financing + minority_in + new_debt - debt - dividend, group_buffer)
        new_common_book = ordinary_book + common_profit - dividend - new_buyback
        new_minority_book = minority_book + minority_profit + minority_in - minority_dividend
        assert near((new_common_book - ordinary_book) + (new_minority_book - minority_book) + (new_debt - debt),
                    capex - depreciation + working_capital + extra_payments + group_buffer - group_cash)
        # 尚未执行的回购计划耗现金、形成库存股。按保守全发行股数估值，回购现金单列入清洁盈余桥。
        rows.append(dict(year=year, group_profit=group_profit, common_profit=common_profit,
                         profit_for_residual_income=common_profit - new_buyback, minority_profit=minority_profit,
                         dividend=dividend, dividend_capacity=available, ordinary_book=new_common_book,
                         minority_book=new_minority_book, debt=new_debt, parent_debt=pdebt, capex=capex,
                         growth_capex=growth, maintenance_capex=maintenance, other_investment=additional_investment,
                         expensed_interest=expensed_interest,
                         cap_interest=cap_interest, group_pre_financing_after_minority=group_pre_financing,
                         parent_upstream_cash=upstream_cash, parent_cost=parent_net_cost,
                         parent_project_injection=injection, parent_finance=prefunded_parent,
                         parent_inside_loan=parent_loan, parent_cash=next_parent_cash,
                         parent_retained_reinvested=cash_returned_to_projects,
                         parent_legal_reserve=legal_amount-dividend))
        ordinary_book, minority_book, debt = new_common_book, new_minority_book, new_debt
        group_cash, parent_cash = group_buffer, next_parent_cash
        reserve = legal_amount - dividend
        statutory += statutory_add
        prev_late = late
        new_inside_loans += parent_loan
    values = value_cash_flows(opening_book, [r['profit_for_residual_income'] for r in rows],
                              [r['dividend'] for r in rows], p['discount_rate'], p['growth'], shares)
    assert near(values['terminal_book'], ordinary_book)
    assert values['terminal_next_dividend'] >= 0
    mature_parent_cost = rows[-1]['parent_cost'] * (1 + p['growth'])
    mature_upstream = min(.98, p['upstream_start'] + (years - 7) * .02)
    mature_parent_budget = (values['terminal_next_profit'] + mature_parent_cost) * mature_upstream - mature_parent_cost
    # 由留存支持资产增长和更新，债务与少数权益按同增速扩张。成熟母公司预算不使用存量现金。
    values['mature_parent_payment_capacity'] = mature_parent_budget
    mature_da = depreciation * (1 + p['growth'])
    mature_minor_profit = rows[-1]['minority_profit'] * (1 + p['growth'])
    mature_minor_dividend = mature_minor_profit - minority_book * p['growth']
    values['mature_group_capex'] = mature_da + (ordinary_book + minority_book + debt) * p['growth']
    assert mature_minor_dividend >= 0
    assert near(values['terminal_next_profit'] + mature_minor_profit + mature_da + debt * p['growth'],
                values['mature_group_capex'] + values['terminal_next_dividend'] + mature_minor_dividend)
    assert values['terminal_next_dividend'] <= mature_parent_budget + 1e-7, (p, values)
    return dict(values=values, rows=rows, opening_ordinary_equity=opening_book,
                remaining_construction=sum(x['remaining'] for x in projects))


def compact(result):
    rows = result['rows']
    return dict(**result['values'], opening_ordinary_equity=result['opening_ordinary_equity'],
                remaining_construction=result['remaining_construction'],
                peak_group_debt=max(r['debt'] for r in rows), peak_parent_debt=max(r['parent_debt'] for r in rows),
                years=[r for r in rows if r['year'] in (1, 2, 3, 4, 5, 10, 20)])


def solve(data):
    inputs = data['valuation']
    f = data['facts']
    p0 = inputs['central_parameters']
    shares = f['shares']
    cases = {name: {**p0, **change} for name, change in inputs['scenarios'].items()}
    unconstrained = [forecast(data, cases[name]) for name in ('base_low', 'base_high')]
    dps = [int(min(x['rows'][year]['dividend'] for x in unconstrained) / shares * 100 + 1e-8) / 100
           for year in range(5)]
    outputs = {name: forecast(data, p, dps if name in ('base_low', 'central', 'base_high') else None)
               for name, p in cases.items()}
    values = {name: round(case['values']['value'], 2) for name, case in outputs.items()}
    field_names = ['structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull']
    ordered_values = [values[name] for name in field_names]
    assert sorted(ordered_values) == ordered_values and ordered_values[0] >= 0, values
    value_range = dict(currency='CNY', low=values['base_low'], high=values['base_high'])
    terminal5 = {end: round(outputs[f'base_{end}']['values']['terminal_year_5'], 2) for end in ('low', 'high')}
    assert terminal5['low'] <= terminal5['high']
    for endpoint in ('low', 'high'):
        rate = cases[f'base_{endpoint}']['discount_rate']
        value_from_exposed_inputs = sum(d / (1 + rate) ** y for y, d in enumerate(dps, 1)) + terminal5[endpoint] / (1 + rate) ** 5
        assert abs(value_from_exposed_inputs - value_range[endpoint]) < .01
    scenarios = {'currency': 'CNY', **{name: values[name] for name in field_names},
                 'horizon_note': data['horizon_note']}
    return_model = dict(schema_version=1, method='annual_common_equity_irr_v1', currency='CNY',
                        model_as_of=data['information_cutoff'], base_case_distributions_per_share=dps,
                        base_case_terminal_equity_value_range_per_share={'year_5': terminal5})
    checks = value_cash_flows(100, [8] * 20, [8] * 20, .08, 0, 1)
    assert near(checks['value'], 100) and near(checks['terminal_year_5'], 100)
    retained = value_cash_flows(100, [10] * 20, [8] * 20, .10, 0, 1)
    retained_hand = sum(8 / 1.10 ** year for year in range(1, 21)) + 100 / 1.10 ** 20
    assert near(retained['value'], retained_hand)
    sensitivity = {}
    for name, change in inputs['sensitivities'].items():
        result = forecast(data, {**p0, **change}, dps, enforce_common_dividends=False)
        sensitivity[name] = {k: result['values'][k] for k in ('value', 'terminal_year_5')}
        sensitivity[name]['five_year_dividends_per_share'] = [round(r['dividend'] / shares, 4) for r in result['rows'][:5]]
        sensitivity[name]['five_year_dividend_capacity_per_share'] = [round(r['dividend_capacity'] / shares, 4) for r in result['rows'][:5]]
    liquidity = sorted(data['trading']['daily_turnover_10k_cny'].values())
    assert len(liquidity) == 20 and all(amount > 0 for amount in liquidity)
    return dict(schema='trading_os_research_result_v1', symbol=data['symbol'], report_period=data['report_period'],
                information_cutoff=data['information_cutoff'], valuation_note=data['valuation_note'],
                return_model_note=data['return_model_note'],
                value_range=value_range, scenarios=scenarios, return_model=return_model,
                forecast_conventions=data['source_notes'],
                case_results={name: compact(result) for name, result in outputs.items()}, sensitivity=sensitivity,
                execution_evidence=dict(mean_turnover_100m_cny=sum(liquidity) / 200000,
                                        median_turnover_100m_cny=(liquidity[9] + liquidity[10]) / 20000,
                                        unlock_percent=f['restricted_shares'] / f['shares'] * 100),
                hand_check={'book_equals_value': checks['value'], 'same_function_terminal_year_5': checks['terminal_year_5'],
                            'retained_case_model': retained['value'], 'retained_case_hand': retained_hand})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path(__file__).with_name('2026-Q3-input.json'))
    parser.add_argument('--output', type=Path, default=Path(__file__).with_name('2026-Q3-output.json'))
    args = parser.parse_args()
    output = solve(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({key: output[key] for key in ('value_range', 'scenarios', 'return_model')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
