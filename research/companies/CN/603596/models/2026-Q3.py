"""伯特利单公司估值。金额为人民币十亿元，股数为十亿股；仅用标准库。"""

import argparse
import json
from math import isclose
from copy import deepcopy
from pathlib import Path


HERE = Path(__file__).resolve().parent
SEGMENTS = ('electronic', 'mechanical', 'yubei', 'wanda')


def pv(cash_flows, rate):
    return sum(cash / (1 + rate) ** year for year, cash in enumerate(cash_flows, 1))


def holder_value(dividends, residual_equity, rate):
    return pv([*dividends[:-1], dividends[-1] + residual_equity], rate)


def attributable(amounts, share):
    return sum(amount * weight for amount, weight in zip(amounts, share, strict=True))


def operating_budget(data, case, wanda_deal):
    actual, existing, policy = (data[key] for key in ('observed', 'opening_estimates', 'assumptions'))
    years = []
    sales = existing['initial_annualized_revenue']
    nwc = existing['initial_nwc_allocated']
    plant = existing['initial_plant_attributable']
    before = [1.0, 1.0, actual['yubei_ownership'], actual['wanda_ownership_before']]
    share = [*before[:-1], actual['wanda_ownership_after']] if wanda_deal else before
    for i in range(5):
        growth = [case[f'{segment}_growth'][i] for segment in SEGMENTS]
        margin = [case[f'{segment}_nopat_margin'][i] for segment in SEGMENTS]
        sales = [prior * (1 + change) for prior, change in zip(sales, growth, strict=True)]
        net_operating_profit = attributable([s * m for s, m in zip(sales, margin, strict=True)], share)
        depreciation = attributable([s * d for s, d in zip(sales, policy['plant_depreciation_sales_ratios'], strict=True)], share)
        maintenance = depreciation * policy['maintenance_capex_multiple_of_da']
        capex = maintenance + case['growth_capex'][i]
        closing_nwc = [s * target for s, target in zip(sales, case['nwc_sales_ratio'], strict=True)]
        wc_invested = attributable([new - old for new, old in zip(closing_nwc, nwc, strict=True)], share)
        incident = case['quality_incident_cash_expense_after_tax'][i]
        recurring_fcf = net_operating_profit + depreciation - capex - wc_invested
        plant += capex - depreciation
        assert plant > 0 and min(closing_nwc) > 0
        years.append({
            'year': 2027 + i, 'sales': sales, 'growth': growth, 'margin': margin,
            'gross_revenue': sum(sales), 'nopat': net_operating_profit,
            'depreciation': depreciation, 'capex': capex, 'growth_capex': case['growth_capex'][i],
            'working_capital_investment': wc_invested, 'attributable_nwc': attributable(closing_nwc, share),
            'attributable_plant': plant, 'quality_incident': incident, 'operating_cash': recurring_fcf - incident,
        })
        nwc = closing_nwc
    return years, share


def financial_budget(data, case, years, wanda_deal, convert=False):
    actual, estimates = (data[key] for key in ('observed', 'opening_estimates'))
    recognized_cash = (
        actual['q3_cash_equivalents'] + actual['q3_trading_assets'] + actual['q3_debt_investments']
        - estimates['financial_asset_haircut'] - estimates['operating_cash_excluded']
        - estimates['nci_financial_cash_excluded'] - estimates['q4_cash_haircut_including_buyback']
    )
    restricted = estimates['parent_restricted_for_projects']
    parent = estimates['parent_cash_including_project_funds'] - restricted
    child = recognized_cash - parent - restricted
    parent_debt = estimates['parent_bank_debt']
    bank_debt = actual['q3_bank_and_lease_debt'] - estimates['nci_bank_debt_excluded']
    restricted_initial = restricted
    statutory_profit = estimates['parent_retained_profit']
    prior_owner_profit = estimates['prior_normalized_owner_earnings']
    parent_cash_floor = estimates['initial_parent_operating_liquidity_floor']
    credit_remaining = case['extra_parent_credit_limit']
    redemption = 0.0 if convert else actual['unconverted_bond_face'] * actual['2031_redemption_multiple_including_final_coupon']
    finance_rows = []
    for i, year in enumerate(years):
        starting_cash = parent + child + restricted
        direct_fraction = case['parent_direct_fcf_fraction']
        group_fcf = year['operating_cash']
        child_fcf = group_fcf * (1 - direct_fraction)
        released = min(restricted, case['total_special_cash_spend'][i], year['capex'])
        restricted -= released
        parent_interest_income = (parent + 0.5 * restricted) * case['deposit_rate_after_tax']
        group_interest_income = parent_interest_income + child * case['deposit_rate_after_tax']
        parents_bank_interest = parent_debt * case['bank_rate']
        bank_interest = bank_debt * case['bank_rate']
        bond_out = actual['unconverted_bond_face'] * actual['2027_2030_cash_coupon_rates'][i] if i < 4 else redemption
        # The issuer's loan overlaps consolidated debt. Add a new draw to both balances only once.
        wanda_payment = actual['wanda_price'] if i == 0 and wanda_deal else 0.0
        child += child_fcf + group_interest_income - parent_interest_income - (bank_interest - parents_bank_interest)
        transfer = min(max(child_fcf, 0) * case['parent_upstream_rate'], max(child, 0))
        child -= transfer
        assert child >= 0
        # Released project cash pays capital outlays already deducted by operating_budget.
        pre_bond_parent = (
            parent + direct_fraction * group_fcf + released + parent_interest_income
            - parents_bank_interest + transfer - wanda_payment
        )
        if i == 4 and not convert:
            # July redemption stress: at most half of annual net inflows acquired before maturity.
            first_half_cash = parent + 0.5 * (pre_bond_parent - parent)
            early_draw = max(0.0, parent_cash_floor + bond_out - first_half_cash)
        else:
            early_draw = 0.0
        before_draw = pre_bond_parent - bond_out
        draw = max(0.0, early_draw, (parent_cash_floor - before_draw) / (1 - 0.5 * case['bank_rate']))
        assert draw <= credit_remaining + 1e-9, (case['discount_rate'], i, draw, credit_remaining)
        draw_interest = draw * case['bank_rate'] * 0.5
        credit_remaining -= draw
        bank_debt += draw
        parent_debt += draw
        parent = before_draw + draw - draw_interest

        coupon_or_final_premium = bond_out if i < 4 else max(0.0, bond_out - actual['unconverted_bond_face'])
        normalized_parent_company_profit = (
            year['nopat'] * direct_fraction + transfer + parent_interest_income
            - parents_bank_interest - draw_interest - coupon_or_final_premium
            - year['quality_incident'] * direct_fraction
        )
        statutory_profit += normalized_parent_company_profit
        owner_normalized_profit = (
            year['nopat'] - bank_interest - draw_interest - coupon_or_final_premium
            - year['quality_incident']
        )
        # Clear enough cash for a progressively larger portion of the known bond maturity.
        bond_reserve = redemption * min(0.60, (i + 1) * 0.15) if i < 4 else 0.0
        intended_distribution = max(0.0, prior_owner_profit * case['payout_rate'][i])
        distribution = min(
            intended_distribution, max(0.0, statutory_profit),
            max(0.0, parent - parent_cash_floor - bond_reserve - draw),
        )
        prior_owner_profit = owner_normalized_profit
        parent -= distribution
        statutory_profit -= distribution
        closing_cash = parent + child + restricted
        expected_cash = (
            starting_cash + group_fcf + group_interest_income - bank_interest - draw_interest - bond_out
            - wanda_payment + draw - distribution
        )
        assert isclose(closing_cash, expected_cash, abs_tol=1e-10)
        assert parent >= parent_cash_floor - 1e-10 and restricted >= 0
        finance_rows.append({
            'parent_free_cash': parent, 'subsidiary_cash': child, 'restricted_cash': restricted,
            'parent_bank_debt': parent_debt, 'total_bank_debt': bank_debt,
            'cash_bond_payments': bond_out, 'bank_interest': bank_interest + draw_interest,
            'bank_draw': draw, 'intra_group_transfer': transfer, 'parent_retained_profit': statutory_profit,
            'distribution': distribution, 'owner_normalized_profit': owner_normalized_profit,
            'wanda_payment': wanda_payment, 'restricted_cash_used': released,
            'deposit_interest': group_interest_income
        })
    assert isclose(restricted_initial, restricted + sum(row['restricted_cash_used'] for row in finance_rows), abs_tol=1e-10)
    assert isclose(bank_debt, actual['q3_bank_and_lease_debt'] - estimates['nci_bank_debt_excluded'] + sum(row['bank_draw'] for row in finance_rows), abs_tol=1e-10)
    return recognized_cash, finance_rows


def year_five_operations(case, years, share, rate, fade_years):
    last = years[-1]
    sales = list(last['sales'])
    previous_profit = last['nopat']
    previous_growth = last['growth']
    sustainable_growth = case['terminal_growth']
    roic = case['terminal_reinvestment_roic']
    assert 0 < sustainable_growth < min(roic, rate)
    cash_flows = []
    for year in range(1, fade_years + 1):
        progress = year / fade_years
        for i in range(len(sales)):
            growth = previous_growth[i] * (1 - progress) + sustainable_growth * progress
            sales[i] *= 1 + growth
        margins = [initial * (1 - progress) + target * progress for initial, target in zip(last['margin'], case['terminal_margins'], strict=True)]
        profit = attributable([s * m for s, m in zip(sales, margins, strict=True)], share)
        # Book investment against demand growth even if price erosion offsets the resulting extra profit.
        growth_profit_at_old_margin = attributable([
            s * m * (g * (1 - progress) + sustainable_growth * progress)
            / (1 + g * (1 - progress) + sustainable_growth * progress)
            for s, m, g in zip(sales, margins, previous_growth, strict=True)
        ], share)
        reinvestment = max(growth_profit_at_old_margin, profit - previous_profit, 0) / roic
        cash_flows.append(profit - reinvestment)
        previous_profit = profit
    steady_profit = previous_profit * (1 + sustainable_growth)
    steady_cash = steady_profit * (1 - sustainable_growth / roic)
    perpetuity = steady_cash / (rate - sustainable_growth)
    operating_value = holder_value(cash_flows, perpetuity, rate)
    return operating_value, perpetuity, cash_flows, steady_profit


def evaluate(data, case, rate, *, wanda_deal=True, convert=False):
    actual, policy = (data[key] for key in ('observed', 'assumptions'))
    operating, ownership = operating_budget(data, case, wanda_deal)
    initial_cash, financing = financial_budget(data, case, operating, wanda_deal, convert)
    annual = [{**ops, **fin} for ops, fin in zip(operating, financing, strict=True)]
    final = annual[-1]
    y5_operating, tail_value, transition, y11_nopat = year_five_operations(
        case, operating, ownership, rate, policy['post_y5_operating_fade_years']
    )
    affiliate = actual['q3_affiliates_book'] * actual['yubei_ownership'] * case['affiliate_value_to_book']
    investments = actual['q3_strategic_equity_assets'] * case['strategic_assets_recovery']
    child_cash_value = final['subsidiary_cash'] * case['subsidiary_cash_value_fraction']
    financing_bridge = final['parent_free_cash'] + child_cash_value - final['total_bank_debt'] + investments + affiliate
    y5_equity = y5_operating + financing_bridge
    shares = actual['registered_shares']
    closing_shares = shares + (actual['unconverted_bond_face'] / actual['convert_price'] if convert else 0)
    distributions = [row['distribution'] / shares for row in annual]
    if convert:
        distributions[-1] = annual[-1]['distribution'] / closing_shares
    end_value = y5_equity / closing_shares
    value = holder_value(distributions, end_value, rate)
    y5_normalized_nopat = attributable(
        [sales * margin for sales, margin in zip(final['sales'], case['terminal_margins'], strict=True)],
        ownership,
    )
    matrix_y5_operating = y5_normalized_nopat * policy['base_secondary_operating_profit_multiple']
    secondary = holder_value(distributions, (matrix_y5_operating + financing_bridge) / closing_shares, rate)
    incremental_capital = (
        final['attributable_nwc'] + final['attributable_plant']
        - annual[0]['attributable_nwc'] - annual[0]['attributable_plant']
    )
    remaining_tail_present = tail_value / (1 + rate) ** (len(transition) + len(annual)) / closing_shares
    return {
        'rate': rate, 'annual': annual, 'opening_financial_cash': initial_cash,
        'distributions': distributions, 'y5_per_share': end_value,
        'y5_operating_equity': y5_operating, 'y5_financial_bridge': financing_bridge,
        'y5_affiliates': affiliate, 'y5_strategic_investments': investments,
        'y5_equity': y5_equity, 'y5_shares': closing_shares,
        'value': value, 'forever_cash_share_of_value': remaining_tail_present / value,
        'matrix_value': secondary, 'matrix_y5_normalized_nopat': y5_normalized_nopat,
        'transition_operating_cash': transition, 'y11_nopat': y11_nopat,
        'y1_to_y5_incremental_nopat': final['nopat'] - annual[0]['nopat'],
        'y1_to_y5_incremental_capital': incremental_capital,
    }


def rounded(value):
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [rounded(item) for item in value]
    return round(value, 7) if isinstance(value, float) else value


def main(data):
    assert isclose(holder_value([10, 10, 10, 10, 10], 100, 0.10), 100, abs_tol=1e-12)
    cases, policy, actual = (data[key] for key in ('cases', 'assumptions', 'observed'))
    wanda_deal = policy['undistributed_wanda_interest_acquired_in_y1']
    assessed = {
        name: evaluate(data, case, case['discount_rate'], wanda_deal=wanda_deal)
        for name, case in cases.items()
    }
    base_case = cases['base']
    base = assessed['base']
    low = evaluate(data, base_case, policy['base_rate_low_value'], wanda_deal=wanda_deal)
    high = evaluate(data, base_case, policy['base_rate_high_value'], wanda_deal=wanda_deal)
    assert low['annual'] == base['annual'] == high['annual']
    distributions = [round(cash, 8) for cash in base['distributions']]
    terminal = {'low': round(low['y5_per_share'], 2), 'high': round(high['y5_per_share'], 2)}
    bounds = {key: round(holder_value(distributions, terminal[key], val['rate']), 2)
              for key, val in (('low', low), ('high', high))}
    scenario_values = [round(assessed['structural_bear']['value'], 2), round(assessed['cyclical_bear']['value'], 2),
                       bounds['low'], bounds['high'], round(assessed['bull']['value'], 2)]
    assert 0 <= scenario_values[0] and scenario_values == sorted(scenario_values)
    assert terminal['low'] > bounds['low'] and terminal['high'] > bounds['high']
    convert = evaluate(data, base_case, base['rate'], wanda_deal=wanda_deal, convert=True)
    no_wanda = evaluate(data, base_case, base['rate'], wanda_deal=False)
    assert convert['y5_shares'] > base['y5_shares'] and convert['annual'][-1]['cash_bond_payments'] == 0
    assert no_wanda['annual'][0]['wanda_payment'] == 0
    margin_stress, working_capital_stress, capex_stress = [deepcopy(base_case) for _ in range(3)]
    margin_stress['electronic_nopat_margin'] = [margin - 0.01 for margin in base_case['electronic_nopat_margin']]
    margin_stress['terminal_margins'][0] -= 0.01
    working_capital_stress['nwc_sales_ratio'] = [target + 0.03 for target in base_case['nwc_sales_ratio']]
    capex_stress['growth_capex'] = [
        capex + (0.20 if year < 3 else 0.0) for year, capex in enumerate(base_case['growth_capex'])
    ]
    sensitivities = {
        name: evaluate(data, case, base['rate'], wanda_deal=wanda_deal)['value'] - base['value']
        for name, case in (
            ('electronic_margin_minus_1pp', margin_stress),
            ('nwc_sales_plus_3pp', working_capital_stress),
            ('extra_growth_capex_200m_y1_y3', capex_stress),
        )
    }
    note = (
        '以2026年12月6日为起点，2027—2031按五个约十二个月的模型年度列实际普通股现金，采用11月转增后的'
        f'{actual["registered_shares"] * 10:.4f}亿经济股。五笔现金两端相同，按母公司可分配留存、'
        '在账资金与到期预留约束。2031年按面值110%兑付伯25转债，与银行债及已付分配同账；'
        f'两端按{low["rate"]:.2%}、{high["rate"]:.2%}折现对应的五笔现金和独立第五年权益。'
        '第五年权益包括其后经营现金价值及当时的普通股金融权益，子公司现金按上划折扣，未支完专款不给自由现金价值。'
        '暂按万达增购在第一年完成。回购供员工持股或激励，不计普通股现金分配或净注销增厚。'
    )
    scenario_notes = (
        '以转增后同一股本、银行债/转债和归属权益口径估值。结构性不利含平台流失、质保现金和融资约束；'
        '周期性弱保留认证位置，需求、账期和海外利用率分两年修复；乐观要求电控制动复用、海外利用率和转向回款同步改善。'
        '核心两端共用基准经营、五笔实际现金及送转后分母，各自折现独立第五年权益。'
    )
    return {
        'symbol': data['symbol'], 'report_period': data['report_period'],
        'value_range': {'currency': 'CNY', **bounds},
        'return_model': {
            'schema_version': 1, 'method': 'annual_common_equity_irr_v1', 'currency': 'CNY',
            'model_as_of': data['information_cutoff'],
            'base_case_distributions_per_share': distributions,
            'base_case_terminal_equity_value_range_per_share': {'year_5': terminal},
        },
        'scenarios': {'currency': 'CNY', **dict(zip(
            ('structural_bear', 'cyclical_bear', 'base_low', 'base_high', 'bull'), scenario_values, strict=True
        )), 'horizon_note': scenario_notes},
        'return_model_note': note,
        'audit': rounded({
            'units': data['unit'], 'base': base,
            'endpoints': {key: {f: val[f] for f in ('rate', 'y5_equity', 'y5_operating_equity',
                                                   'y5_financial_bridge', 'forever_cash_share_of_value')}
                          for key, val in (('low', low), ('high', high))},
            'alternate_cases': {key: {f: val[f] for f in ('rate', 'value', 'annual', 'y5_per_share')}
                                for key, val in assessed.items() if key != 'base'},
            'fully_converted': {f: convert[f] for f in ('value', 'y5_per_share', 'y5_shares')},
            'wanda_transaction_fails': {f: no_wanda[f] for f in ('value', 'y5_per_share')},
            'base_price_sensitivity_per_share': sensitivities,
        }),
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=HERE / '2026-Q3-input.json')
    parser.add_argument('--output', type=Path, default=HERE / '2026-Q3-output.json')
    args = parser.parse_args()
    result = main(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
