"""恒瑞医药普通股模型。金额为人民币亿元，亿股。运行时只读取同目录当期输入。"""
import argparse
import json
from math import isclose
from pathlib import Path


def present_value(payments, terminal, rate):
    return sum(payment / (1 + rate) ** t for t, payment in enumerate(payments, 1)) + terminal / (1 + rate) ** len(payments)


def cash_release(amount, years, yield_rate, discount):
    """超额本金分期释放，余额赚取税后存款收益。"""
    if amount < 0:
        return amount
    installments = [amount / years + amount * (1 - t / years) * yield_rate for t in range(years)]
    return present_value(installments, 0, discount)


def interpolate(values, year):
    first, last = values
    return first + (last - first) * (year - 1) / 9


def operations(inputs, path):
    f, a = inputs['facts'], inputs['assumptions']
    shares = f['legal_shares_yi'] + f['h_plan_max_yi']
    products = [f[key] * 4 / 3 for key in ('oncology_9m', 'non_oncology_9m', 'generics_9m')]
    growth_rates = [path[key] for key in ('oncology_growth', 'non_oncology_growth', 'generic_growth')]
    debt = f['short_borrowing'] + f['current_lease'] + f['noncurrent_lease']
    post_quarter_buyback = f['oct_buyback'] + f['nov_buyback']
    cash = f['cash_equivalents'] + f['trading_investments'] - debt - f['minority_equity'] - post_quarter_buyback
    ipo = f['ipo_net_h1'] - f['ipo_spent_h1']
    opening_ipo = ipo
    parent_cash = f['parent_cash_h1'] - a['parent_cash_haircut_from_h1']
    parent_retained = f['parent_retained_h1']
    deferred = f['current_contract_liabilities'] + f['noncurrent_contract_liabilities']
    initial_deferred = deferred
    rows = []
    for y in range(1, 11):
        i = y - 1
        prior_products = sum(products)
        products = [rev * (1 + rates[i]) for rev, rates in zip(products, growth_rates)]
        sales = sum(products)
        growth = sales - prior_products
        license_cash = path['near'][i] + path['recurring_license_cash'][i]
        earned_deferred = min(deferred, initial_deferred / 4)
        deferred -= earned_deferred
        license_revenue = license_cash + earned_deferred
        rd = sales * (interpolate(a['rd_rate'], y) + path['rd_change'])
        sales_expense = sales * (interpolate(a['selling_rate'], y) + path['selling_change'])
        gross = sum(v * (m + path['margin_change']) for v, m in zip(products, a['gross_margin_by_product']))
        operating = gross - rd - sales_expense - sales * interpolate(a['admin_and_other_rate'], y) + license_revenue * (1 - a['license_direct_cost'])
        tax = max(0, operating) * a['tax']
        operating_after_tax = operating - tax
        net_fixed = sales * a['net_replacement_capex_per_product'] + max(0, growth) * path['net_fixed_per_growth']
        working = growth * path['working_capital_per_growth']
        cash_from_operations = operating_after_tax - earned_deferred - net_fixed - working
        corporate = 0
        if y == 1:
            already_spent = f['buyback_program_spent_sept'] + post_quarter_buyback
            corporate = f['a_transfer_yi'] * f['employee_price'] - max(0, path['buyback_budget'] - already_spent)
        if y == 10:
            corporate += max(0, f['long_investments'] * path['liquid_portfolio_recovery'] - f['deferred_tax_liability'])
        start_cash = cash
        interest = max(0, cash) * a['after_tax_cash_yield']
        cash += cash_from_operations + corporate + interest
        parent_cash += a['parent_cash_share'] * cash_from_operations + corporate + interest * a['parent_cash_share']
        parent_retained += a['parent_income_share'] * operating_after_tax
        # 各年度研发、投资预算已经支付募投开支。此处只移除资金用途限制。
        ipo = max(0, ipo - opening_ipo / path['ipo_spend_years'])
        reserve = sales * a['minimum_cash_per_product']
        payout_wanted = max(0, operating_after_tax * a['payout'][i] * path['payout_factor'])
        distribution = max(0, min(payout_wanted, cash - reserve - ipo, parent_cash - a['parent_cash_floor'], parent_retained))
        cash -= distribution
        parent_cash -= distribution
        parent_retained -= distribution
        assert isclose(cash, start_cash + interest + cash_from_operations + corporate - distribution, abs_tol=1e-8)
        assert distribution <= payout_wanted + 1e-8 and ipo >= 0
        rows.append(dict(year=y,products=products[:],sales=sales,license_cash=license_cash,license_revenue=license_revenue,
                         rd=rd,operating_after_tax=operating_after_tax,net_fixed=net_fixed,working=working,
                         free_cash=cash_from_operations,dps=distribution/shares,cash=cash,required_cash=reserve,
                         tax=tax,interest=interest,corporate=corporate,ipo=ipo,excess_cash=cash-reserve-ipo))
    assert abs(deferred) < 1e-8
    return shares, rows


def main_path(inputs, path):
    shares, rows = operations(inputs, path)
    a, r, g = inputs['assumptions'], path['rate'], path['g']
    last = rows[-1]
    # 第11年以后，产品组合稳定、许可收款和研发随销售增长；增加实体、营运及必要现金。
    next_sales = last['sales'] * (1 + g)
    increase = last['sales'] * g
    next_profit = last['operating_after_tax'] * (1 + g)
    reinvestment = next_sales * a['net_replacement_capex_per_product'] + increase * (
        path['net_fixed_per_growth'] + path['working_capital_per_growth'] + a['minimum_cash_per_product'])
    next_free = next_profit - reinvestment + last['required_cash'] * a['after_tax_cash_yield']
    assert next_free > 0 and r > g
    terminal_business = next_free / (r - g)
    distributable_reserve = cash_release(last['excess_cash'], path['cash_release_years'], a['after_tax_cash_yield'], r)
    terminal10 = (terminal_business + distributable_reserve) / shares
    divs = [row['dps'] for row in rows]
    terminal5 = present_value(divs[5:], terminal10, r)
    today = present_value(divs[:5], terminal5, r)
    assert isclose(today, present_value(divs, terminal10, r))
    return dict(value=today,terminal5=terminal5,pv_terminal_share=terminal5/(1+r)**5/today,
                dps=divs[:5],rate=r,g=g,year5=rows[4],year10=last)


def secondary(inputs, side, path):
    """第五年起以经济利润和增量资本回报推导现金，不继续采用逐品类预测。"""
    a = inputs['assumptions']
    shares, rows = operations(inputs,path)
    y5 = rows[4]
    r, g, growth, roic = [side[k] for k in ('rate','g','growth','roic')]
    # 以三年实际建模的新增回款平均值规范化已排除期初递延确认的第五年利润。
    mean_license = sum(x['license_cash'] for x in rows[2:5])/3
    profit = y5['operating_after_tax'] - (y5['license_cash'] - mean_license) * (1-a['license_direct_cost']) * (1-a['tax'])
    flows = []
    for _ in range(7):
        extra = profit * growth
        profit += extra
        flows.append(profit - extra / roic)
    steady = profit * (1+g) - profit * g / roic
    operations_value = present_value(flows, steady/(r-g), r)
    # 期初金融股权与已留现金分别在第五年估计，资本回报率已包括未来必要经营现金。
    f = inputs['facts']
    financial = max(0,f['long_investments']*path['liquid_portfolio_recovery']-f['deferred_tax_liability'])/(1+r)**5
    terminal = (operations_value + financial + cash_release(y5['excess_cash'],path['cash_release_years'],a['after_tax_cash_yield'],r))/shares
    return present_value([x['dps'] for x in rows[:5]], terminal, r)


def build_output(inputs):
    assert isclose(present_value([1]*5,10,.10),10)
    assert isclose(cash_release(10,2,0,0),10)
    paths = dict(inputs['paths'])
    for name, overrides in inputs['base_endpoints'].items():
        paths[name] = {**paths['base'], **overrides}
    results = {name:main_path(inputs,p) for name,p in paths.items()}
    values = {n:round(results[n]['value'],2) for n in ('structural_bear','cyclical_bear','base_low','base_high','bull')}
    assert list(values.values()) == sorted(values.values())
    base = results['base']
    assert base['dps'] == results['base_low']['dps'] == results['base_high']['dps']
    distributions = [round(v,4) for v in base['dps']]
    terminal = {s:round(results['base_'+s]['terminal5'],4) for s in ('low','high')}
    secondary_values = {s:round(secondary(inputs,p,paths['base']),2) for s,p in inputs['secondary'].items()}
    for side in terminal:
        reconstructed = present_value(distributions, terminal[side], results['base_'+side]['rate'])
        assert abs(reconstructed-values['base_'+side]) < .006
    note = (f"主方法折现十年实际股息及其后扣足研发和净投资的普通股现金。基准两端折现率分别为10.3%和9.3%，"
            f"长期增长分别为2%和2.5%。第五年经济盈利与新增资本回报交叉估值为{secondary_values['low']:.2f}—{secondary_values['high']:.2f}元。")
    ret_note = ("分配受集团研发和经营储备、母公司现金与留存利润约束。第五年终值包括以后年度股利、成熟经营现金及分期返还的留存，"
                "已付股利从余额扣除。A/H共用66.382亿股完全稀释预算，员工持股回购未计净注销。")
    horizon = "按未来十年预估国内肿瘤、非肿瘤、仿制药销售及国际许可收款。四种经营路径分别调整研发、准入成本、投资、股利和资金返还期，基准端点采用相同前五年分配。"
    return dict(symbol=inputs['symbol'],report_period=inputs['report_period'],information_cutoff=inputs['information_cutoff'],
                value_range=dict(low=values['base_low'],high=values['base_high'],currency='CNY'),valuation_note=note,
                return_model=dict(schema_version=1,method='annual_common_equity_irr_v1',currency='CNY',model_as_of=inputs['information_cutoff'],
                                  base_case_distributions_per_share=distributions,base_case_terminal_equity_value_range_per_share={'year_5':terminal}),
                return_model_note=ret_note,scenarios={'currency':'CNY',**values,'horizon_note':horizon},
                secondary=secondary_values,case_economics={k:{'discount':v['rate'],'terminal_growth':v['g'],'year5_sales_by_product':[round(x,2) for x in v['year5']['products']],
                    'year5_license_cash':round(v['year5']['license_cash'],2),'year5_rd':round(v['year5']['rd'],2),'year5_nopat':round(v['year5']['operating_after_tax'],2),
                    'year5_free_cash':round(v['year5']['free_cash'],2),'year5_excess_cash':round(v['year5']['excess_cash'],2),'pv_terminal_fraction':round(v['pv_terminal_share'],4)}
                    for k,v in results.items()})


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=here/'2026-Q3-input.json')
    parser.add_argument('--output', type=Path, default=here/'2026-Q3-output.json')
    args = parser.parse_args()
    result = build_output(json.loads(args.input.read_text()))
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n')


if __name__ == '__main__':
    main()
