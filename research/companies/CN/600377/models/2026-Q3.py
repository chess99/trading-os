"""宁沪高速有限路权与法律主体现金预算。以十亿元计，输出摘要注明换算；仅依赖同目录输入。"""
from datetime import date
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = json.loads((HERE / '2026-Q3-input.json').read_text())
AS_OF = date.fromisoformat(DATA['cutoff'][:10])
VALUATION = '沪宁2032年6月之后的新期限与资本仍在研究，锡宜待整体验收核期，广靖的新期限已核但项目结算及融资归属未完整披露。有限路产和收购标的可以分别估计，尚缺能把它们合成为全公司普通股价值的证据。'
HOLDER = '已宣派中期每股0.25元，A股12月4日登记、12月7日支付；2027—2031日历年度分配只作母公司融资约束试算。五周年后主要路权及对应投资、融资归属仍缺关键数据，无法确认整股终值或完整持有人回报。'
HORIZON = '截至2026-12-01，旧权逐路计算至批复终点。锡宜年限、广靖经济分账、沪宁续期投资及未来融资采用四种条件；五年日历分配与苏锡常独立剩余权益均不构成上市公司整股情景锚点。'


def flow_steps(years):
    """每年末收款，末期零头按实际长度及到期日贴现。"""
    for i in range(math.ceil(years)):
        duration = min(1, years - i)
        yield i + 1, duration, i + duration


def value_at(values, times, rate):
    return sum(amount / (1 + rate) ** t for amount, t in zip(values, times, strict=True))


def rights(scenario, rate, renewal=False):
    rules = DATA['road_budget']
    rows = {}
    for segment in DATA['roads']:
        daily_total = sum(r['daily_thousand'] for r in segment['routes'])
        for route in segment['routes']:
            name = route['name']
            share = route['economic_share'] if route['economic_share'] is not None else scenario['guangjing_economic_retention']
            years = ((date.fromisoformat(route['end']) - AS_OF).days / 365.25 if route['end'] else scenario['xiyi_hypothetical_remaining_years'])
            split = route['daily_thousand'] / daily_total
            weight = split * segment['h1_revenue'] / rules['total_h1_toll']
            depreciation = 2 * split * segment['h1_rights_amortisation'] + weight * rules['other_annual_depreciation']
            cash_cost = 2 * split * segment['h1_cost'] - depreciation
            maintenance = weight * rules['additional_annual_major_maintenance'] * scenario['major_maintenance_factor']
            income, cash, times = [], [], []
            for year, duration, time in flow_steps(years):
                factors = scenario['volume_factors']
                volume = factors[min(year, len(factors)) - 1]
                if renewal and name == '沪宁' and year in rules['construction_drag_years']:
                    volume *= 1 - scenario['construction_volume_drag']
                cost = cash_cost * (1 + rules['variable_cost_share'] * (volume - 1))
                operating_income = route['daily_thousand'] * 365 / 1e6 * volume - cost - depreciation - weight * rules['hq_annual']
                nopat = operating_income - max(0, operating_income) * rules['normal_tax']
                income.append(nopat * duration * share)
                cash.append((nopat + depreciation - maintenance) * duration * share)
                times.append(time)
            rows[name] = dict(asset=value_at(cash, times, rate), earnings=value_at(income, times, rate), annual_at_start=cash[0], years=years, economic_share=share)
    return rows


def renewal_economics(scenario, old_rights, rate):
    rules = DATA['road_budget']
    years = scenario['new_huning_term']
    annual = scenario['new_huning_annual_cash']
    cash_value = value_at([annual]*years, range(rules['renewal_delay']+1, rules['renewal_delay']+years+1), rate)
    investment_factor = value_at(rules['renewal_capital_weights'], rules['capital_times'], rate)
    construction_loss = old_rights['沪宁']['asset'] - rights(scenario, rate, True)['沪宁']['asset']
    capital = scenario['new_huning_investment']
    return {'cash_pv':cash_value, 'capex_pv':capital * investment_factor, 'construction_loss':construction_loss,
            'npv':cash_value - capital * investment_factor - construction_loss,
            'break_even_nominal_investment':(cash_value - construction_loss) / investment_factor}


def reserve_profit(retained, reserve, capital, profit):
    addition = min(max(0, capital / 2 - reserve), .1 * max(0, profit + min(0, retained)))
    return retained + profit - addition, reserve + addition


def corporate_tax(earnings, carry, year):
    taxable = max(0, earnings)
    for expiry in sorted(carry):
        if expiry >= year:
            used = min(taxable, carry[expiry]); taxable -= used; carry[expiry] -= used
    return taxable * .25


def target_budget(b):
    t = DATA['target']; annual_rate = b['rate']; minimum_cash = t['cash_buffer']
    retained = t['open_retained'] + t['forecast_2026']; reserve = t['open_reserve']
    cash = minimum_cash; debt = t['start_debt']
    carry = {int(year):v for year,v in t['tax_loss_by_expiration'].items()}
    corporate_tax(t['forecast_2026'] - t['reported_7m_profit'], carry, 2026)
    dividends, profits = [], []
    for i in range(1,21):
        volume = b['target_volume'][min(i,len(b['target_volume']))-1]
        cost = (t['COST'][i] - t['DA'][i]) * (.8 + .2 * volume)
        ebit = t['REV'][i] * volume - cost - t['DA'][i] - t['overhead']
        maintenance = t['annual_maintenance'] * (1 + t['maintenance_growth']) ** (i - 1)
        principal = debt / (21 - i); draw = 0
        for _ in range(60):
            pretax = ebit - annual_rate * (debt + .5 * draw)
            losses_after = carry.copy()
            profit = pretax - corporate_tax(pretax, losses_after, 2026+i)
            available = cash + profit + t['DA'][i] - maintenance - principal
            new_draw = min(b['target_credit'], max(0, minimum_cash - available))
            if abs(draw - new_draw) < 1e-10: break
            draw = new_draw
        carry = losses_after; debt += draw - principal
        legal, reserve = reserve_profit(retained, reserve, t['registered_capital'], profit)
        dividend = min(max(0, legal), max(0, available + draw - minimum_cash))
        retained = legal - dividend
        new_cash = available + draw - dividend
        assert new_cash >= minimum_cash - 1e-8 and abs(new_cash - cash - (profit+t['DA'][i]-maintenance-principal+draw-dividend)) < 1e-8
        cash = new_cash; dividends.append(dividend); profits.append(profit)
    liquidation = max(0, cash - debt - minimum_cash)
    discount = t['discount']; end = dividends+[liquidation]; dates = list(range(1,22))
    terminal = value_at(end[5:], range(1,17), discount); total = value_at(end, dates, discount)
    assert abs(total - value_at(dividends[:5],range(1,6),discount) - terminal/(1+discount)**5) < 1e-8
    three_years = t['forecast_2026'] + sum(profits[:2]); promise = t['profit_commitment']
    comp = min(t['price'],promise-three_years) if three_years < t['compensation_trigger']*promise else 0
    return {'dividends':dividends[:5], 'equity_2026_end':total,'equity_2031_end':terminal,'liquidation_pv_share': liquidation / (1+discount)**21/total, 'compensation':comp}


def parent_budget(b, target, weak=False, replace_january=True):
    p = DATA['parent']; t = DATA['target']; shares = DATA['shares_billion']
    cash = p['cash']; debt = p['debt']; retained = p['retained']; reserve = p['reserve']
    accrual_receivable = 0; distributions = []; prior_receivable = p['old_receivable']; minimum_cash = p['minimum_cash']
    for i, requested in enumerate(p['requested_dps']):
        duration = .5 if i == 0 else 1; rate = b['rate']
        target_dividend = target['dividends'][i-1] if i else 0
        cash_received = b['receipts'][i] + target_dividend
        accrual_receivable += b['decl'][i]-b['receipts'][i]
        assert accrual_receivable >= -1e-9
        old_receipt = prior_receivable if i == (1 if weak else 0) else 0; prior_receivable -= old_receipt
        old_payment = p['fy2025_dividend_due'] if i == 0 else 0
        acquisition = (t['price']-t['second_instalment'] if i==0 else t['second_instalment']*(1+t['instalment_interest']) if i==1 else 0)
        comp = .75*target['compensation'] if i==3 else 0
        refinancing_gap = sum(p['jan_due_alloc']) if i == 1 and not replace_january else 0
        available = cash + b['cfo'][i] + cash_received + old_receipt + comp - old_payment - acquisition - b['invest'][i] - p['maintenance']*duration - debt*rate*duration - refinancing_gap
        wanted = requested*shares; shortfall=max(0, minimum_cash + wanted - available)
        draw = min(b['capacity'][i], shortfall/(1-rate*duration/2))
        interest = (debt+draw/2)*rate*duration
        legal,reserve = reserve_profit(retained,reserve,shares,b['profit'][i]+b['decl'][i]+target_dividend-interest)
        funded = available + draw*(1-rate*duration/2)
        dividend = wanted if i == 0 else min(wanted,max(0,legal),max(0,funded-minimum_cash))
        retained=legal-dividend; repay=min(debt+draw,max(0,funded-dividend-p['repayment_cash']))
        cash_end=funded-dividend-repay; debt+=draw-repay-refinancing_gap
        assert dividend<=max(0,legal)+1e-8 and abs(cash_end-(cash+b['cfo'][i]+cash_received+old_receipt+comp+draw-b['invest'][i]-p['maintenance']*duration-acquisition-old_payment-interest-dividend-repay-refinancing_gap))<1e-8
        distributions.append(dividend/shares);cash=cash_end
        if cash < minimum_cash-1e-8:
            return {'feasible':False,'stop_period':2026+i,'end_cash':cash,'dps_until_failure':distributions[:-1]}
    return {'feasible':True,'dps_2027_2031':distributions[1:], 'end_cash':cash,'end_interest_debt':debt,'interest_free_debt':p['interest_free']}


def main():
    assert value_at([1,1],[1,2],.1) == 1/1.1+1/1.1**2
    assert reserve_profit(-8,0,100,10) == (1.8,.2)
    assert sum(DATA['parent']['gross_scp_nov']) == sum(DATA['parent']['jan_due_alloc'])
    assert abs(sum(n for _,n,_ in flow_steps(2.25))-2.25)<1e-10
    conditions={}; core_ends={}; case0=DATA['cases']['reference']; shares=DATA['shares_billion']
    for rate in DATA['road_budget']['reference_rates']:
        rows=rights(case0,rate); known=[x for n,x in rows.items() if n not in ('广靖','锡宜')]
        core_ends[str(rate)]={'known_asset':sum(r['asset'] for r in known), 'known_earnings':sum(r['earnings'] for r in known),'per_route':rows}
    for name,scenario in DATA['cases'].items():
        rate=scenario['discount']; rows=rights(scenario,rate); renew=renewal_economics(scenario,rows,rate)
        target=target_budget(scenario['entity_budget']);parent=parent_budget(scenario['entity_budget'],target,name=='cyclical_bear')
        no_roll=parent_budget(scenario['entity_budget'],target,name=='cyclical_bear',False)
        conditions[name]={'road_cash_pv':sum(r['asset'] for r in rows.values()),'road_earnings_pv':sum(r['earnings'] for r in rows.values()), 'renewal':renew,'renewal_npvs_per_share':renew['npv']/shares,'target':target,'parent':parent,'jan_no_replacement':no_roll}
    r=DATA['target']; estimate=value_at(r['FCFF'],[i+.5 for i in range(21)],r['appraisal_rate'])+r['appraisal_residual']/(1+r['appraisal_rate'])**21+r['appraisal_adj']-r['appraisal_debt']
    assert all(a['road_cash_pv']<b['road_cash_pv'] and a['renewal']['npv']<b['renewal']['npv'] for a,b in zip(list(conditions.values()),list(conditions.values())[1:]))
    result={'symbol':DATA['symbol'],'report_period':DATA['report_period'],'information_cutoff':DATA['cutoff'],'value_range':None,'return_model':None,'scenarios':None,'valuation_note':VALUATION,'return_model_note':HOLDER,'conditional_horizon_note':HORIZON,'unit':'CNY billion; per-share fields in CNY','known_rights':core_ends,'conditional_scenarios':conditions,'target_old_appraisal_check':estimate,'gross_scp_due_jan_2027':sum(DATA['parent']['jan_due_alloc']),'post_commitment_retained':r['open_retained']+r['profit_commitment']}
    (HERE/'2026-Q3-output.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')


if __name__=='__main__':
    main()
