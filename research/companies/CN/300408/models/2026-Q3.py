"""三环集团普通股分配模型。python 2026-Q3.py 在本目录重建简明结果。"""
from math import isclose
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parent


def bridge(b):
    deposits = b['other_noncurrent_q3'] * b['long_deposits_h1'] / b['other_noncurrent_h1']
    debt = sum(b[k] for k in ('short_debt', 'long_debt', 'current_long_debt', 'leases'))
    repurchase = (b['second_repurchase_final'] - b['second_repurchase_at_sep'] + b['third_repurchase']
                  + sum(b[k] for k in ('fourth_repurchase_nov5','fourth_repurchase_nov6','fourth_repurchase_nov23')))
    stub = b['stub_revenue']*b['stub_margin'] + b['stub_depreciation'] - b['stub_capex'] - b['stub_working_capital']
    available = (b['equivalents_q3'] + b['wealth_products_q3'] + deposits - debt - b['minorities']
                 - b['operating_cash_floor'] - b['a_unreleased_surplus'] - repurchase + b['employee_cash'] + stub)
    return dict(long_deposits=deposits, debt=debt, repurchased_after_q3=repurchase,
                stub_fcfe=stub, net_financial_above_floor=available)


def distribution(cash, earmarked, retained, cash_remittable, proposed):
    return max(0, min(cash-earmarked, retained, cash_remittable, proposed))


def present_value(dividends, terminal, rate):
    return sum(v/(1+rate)**t for t,v in enumerate(dividends,1)) + terminal/(1+rate)**len(dividends)


def operating_years(p, a):
    last_sales = a['sales_anchor']
    for i, sales in enumerate(p['sales']):
        nopat = sales * p['margins'][i]
        # Do not presume receivables or inventories release cash immediately in a downturn.
        wc = max(0, sales-last_sales) * p['wc_rate'] + p['uncollected'][i]
        net_fixed = p['capex'][i] - p['da'][i]
        yield sales, nopat, net_fixed+wc, p['capex'][i], wc
        last_sales = sales
    for i in range(5, 100):
        j = i-5
        maturity = min((j+1)/5,1)
        margin = p['margins'][-1]*(1-maturity) + p['mature_margin']*maturity
        growth = p['transition_growth'][j] if j<5 else p['growth']
        next_growth = p['transition_growth'][j+1] if j<4 else p['growth']
        sales = last_sales*(1+growth)
        nopat = sales*margin
        # The current year's investment supports next year's growth at mature incremental ROIC.
        reinvestment = sales*p['mature_margin']*next_growth / p['roic']
        yield sales, nopat, reinvestment, reinvestment, 0
        last_sales = sales


def forecast(p,b,a,rate):
    issued = b['issued_a']+b['issued_h']
    treasury = b['treasury_at_nov23']
    sale = (treasury-b['reserved_employee_shares'])*p['cash_resale_per_share']
    cash = bridge(b)['net_financial_above_floor']
    project_balances = [b['a_construction_unspent_h1'], b['h_proceeds']*b['h_build_use'],
                        b['h_proceeds']*b['h_innovation_use']]
    earmarked = sum(project_balances)
    legal = b['h1_parent_retained']*(1-a['parent_legal_opening_haircut'])
    dividends, first, tail_annual_release = [], [], 0
    for year,(sales,profit,investment,capex,wc) in enumerate(operating_years(p,a),1):
        opening = cash
        free = max(0,cash-earmarked)
        interest = free*a['annual_cash_yield_net']
        operating_fcf = profit-investment
        # A/H project cash is released only against outlays already expensed in the margin or capex.
        rd_cost = sales*a['rd_to_sales']
        eligible = [capex*a['project_capex_fraction_a'], capex*a['project_capex_fraction_h_build'],
                    capex*a['project_capex_fraction_h_rd'] + rd_cost*a['project_spend_rd_fraction']]
        project_balances = [max(0,balance-cost*p['spending_release'])
                            for balance,cost in zip(project_balances,eligible)]
        earmarked = sum(project_balances)
        cash += operating_fcf + interest + (sale if year==3 else 0)
        external_shares = issued-treasury if year<3 else issued
        fade = max(0,min(1,(year-5)/5))
        upstream = p['subsidiary_upstream']*(1-fade) + a['mature_parent_upstream_ratio']*fade
        parent_profit = profit*(b['parent_profit_fraction']+(1-b['parent_profit_fraction'])*upstream)
        legal += parent_profit + interest
        access = parent_profit + interest + free*a['annual_available_cash_transfer_premium']
        if year<=5:
            proposed = profit*p['dividend_rate']
        elif year<=10:
            proposed = operating_fcf + interest + free*a['annual_available_cash_transfer_premium']
        else:
            proposed = operating_fcf + interest + tail_annual_release
        paid = distribution(cash,earmarked,legal,access,proposed)
        legal -= paid
        cash -= paid
        assert cash >= -1e-8 and legal>=-1e-8
        assert isclose(cash+paid-opening, operating_fcf+interest+(sale if year==3 else 0),abs_tol=1e-8)
        dividends.append(paid/external_shares)
        if year<=5:
            first.append(dict(sales=sales,nopat=profit,net_investment=investment,wc=wc,
                              free_cash=operating_fcf,dividend=paid,net_cash=cash,ringfenced=earmarked))
        if year==10:
            tail_annual_release=cash/10
        if year>10 and cash<1e-7 and earmarked<1e-7:
            # Recovered historic cash is gone. Only next year's sustainable operating cash continues.
            assert parent_profit >= operating_fcf-1e-8 and rate>p['growth']
            terminal = operating_fcf*(1+p['growth']) / (rate-p['growth']) / issued
            break
    else:
        raise ValueError('可用现金或专款尚未结清，不能直接接入稳态')
    term5 = present_value(dividends[5:],terminal,rate)
    value = present_value(dividends[:5],term5,rate)
    assert isclose(value,present_value(dividends,terminal,rate),abs_tol=1e-8)
    paired_capital = sum(row['net_investment'] for row in first[1:])
    return dict(value=value,distributions=dividends[:5],terminal5=term5,rows=first,
                terminal_pv_share=term5/(1+rate)**5/value,release_year=year,
                incremental_roic=(first[-1]['nopat']-first[0]['nopat'])/paired_capital,
                resale_proceeds=sale)


def main():
    data=json.loads((ROOT/'2026-Q3-input.json').read_text())
    b,a,paths=data['balance'],data['working_assumptions'],data['paths']
    # Hand examples run through the formal payment and valuation routines.
    assert distribution(10,4,20,12,9)==6 and distribution(10,0,3,12,9)==3
    assert distribution(10,0,20,0,9)==0 and isclose(present_value([1,1],10,0.1),10)
    results={}
    for name in ('structural_bear','cyclical_bear','base_low','base_high','bull'):
        p=paths['base'] if name.startswith('base_') else paths[name]
        rate=p['discount_'+name.split('_')[1]+'_value'] if name.startswith('base_') else p['discount']
        results[name]=forecast(p,b,a,rate)
    values=[row['value'] for row in results.values()]
    assert all(x>=0 for x in values) and values==sorted(values)
    low,high=results['base_low'],results['base_high']
    assert low['distributions']==high['distributions'] and low['rows']==high['rows']
    scenario={k:round(v['value'],2) for k,v in results.items()}
    scenario.update(currency='CNY',horizon_note='均为截至资料日每股人民币现值。结构受损、去库恢复、基准及高端扩产路径分别重算利润、购建与周转、子公司上划、售股及派息。')
    returned=dict(schema_version=1,method='annual_common_equity_irr_v1',currency='CNY',
                  model_as_of=data['information_cutoff'],base_case_distributions_per_share=[round(x,6) for x in low['distributions']],
                  base_case_terminal_equity_value_range_per_share={'year_5':dict(low=round(low['terminal5'],6),high=round(high['terminal5'],6))})
    # Independent no-growth earning power. Excess cash net of residual project commitments is
    # received over ten years while earning the same cash yield. Mature plant renewal equals D&A.
    financial = bridge(b)
    normalized_cash = (financial['net_financial_above_floor'] - a['secondary_capex_in_excess_of_maintenance']
                       - b['h_proceeds']*0.412)
    issued=b['issued_a']+b['issued_h']
    secondary=[]
    # Principal dividends additionally require distributable reserves. A permanent balance earns
    # only its interest if the stationary business never liquidates and cannot pay out that capital.
    recognized_reserves = min(normalized_cash, b['h1_parent_retained']*(1-a['parent_legal_opening_haircut']))
    locked_principal = normalized_cash-recognized_reserves
    for earnings,rate in zip(a['secondary_normal_profit'],a['secondary_rates']):
        recovery=[recognized_reserves/10 + recognized_reserves*(1-i/10)*a['annual_cash_yield_net'] for i in range(10)]
        receipt=(b['treasury_at_nov23']-b['reserved_employee_shares'])*paths['base']['cash_resale_per_share']
        # First two dividends go only to external shares; all shares participate once treasury is transferred.
        initial_shares=issued-b['treasury_at_nov23']
        owner_earnings=earnings*(b['parent_profit_fraction']+(1-b['parent_profit_fraction'])*a['mature_parent_upstream_ratio'])
        owner_earnings += locked_principal*a['annual_cash_yield_net']
        uplift=sum((owner_earnings+recovery[t])*(1/initial_shares-1/issued)/(1+rate)**(t+1) for t in (0,1))
        secondary.append((owner_earnings/rate + present_value(recovery,0,rate) + receipt*a['annual_cash_yield_net']/rate/(1+rate)**3)/issued+uplift)
    def brief(x): return round(x,3)
    diagnostics={k:dict(rate=(paths['base']['discount_'+k.split('_')[1]+'_value'] if k.startswith('base_') else paths[k]['discount']),
                        y5_sales=brief(v['rows'][-1]['sales']),y5_profit=brief(v['rows'][-1]['nopat']),
                        y5_cash=brief(v['rows'][-1]['net_cash']),y5_terminal=brief(v['terminal5']),
                        first_year_dividend=brief(v['distributions'][0]),pv_after_y5=brief(v['terminal_pv_share']),
                        paired_incremental_roic=brief(v['incremental_roic']),release_year=v['release_year']) for k,v in results.items()}
    out=dict(symbol=data['symbol'],report_period=data['report_period'],information_cutoff=data['information_cutoff'],
             value_range=dict(low=scenario['base_low'],high=scenario['base_high'],currency='CNY'),scenarios=scenario,return_model=returned,
             valuation_note=f"以普通股可分现金流为主，基准权益折现率10.25%与9.25%，第六至十年利润率向25%收敛。辅助采用成熟产线无增长盈利与分期可收金融资产，每股{secondary[0]:.2f}—{secondary[1]:.2f}元。",
             return_model_note='前五年现金股利预算以税后经营利润32.85%为上限，受可动用现金、母公司留存及子公司上划约束。前两年库存股无分配权，第三年按处置后全部19.97亿股摊薄。第五年末价值为其后普通股分配的折现值，回购没有计作股息。',
             financial_bridge={k:brief(v) for k,v in financial.items()},secondary_range=[round(x,2) for x in secondary],
             base_five_years=[{k:brief(v) for k,v in row.items()} for row in low['rows']], diagnostics=diagnostics)
    (ROOT/'2026-Q3-output.json').write_text(json.dumps(out,ensure_ascii=False,indent=2)+'\n')

if __name__=='__main__':
    main()
