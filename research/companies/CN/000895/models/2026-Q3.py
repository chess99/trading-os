#!/usr/bin/env python3
"""双汇发展普通股现金模型，读取同目录必要输入，金额单位为人民币十亿元。"""
import json,copy,pathlib,math
INPUT = json.loads(pathlib.Path(__file__).with_name('2026-Q3-input.json').read_text(encoding='utf-8'))
SHARES = INPUT['SHARES']
ASOF = INPUT['ASOF']
INITIAL_ASSETS = INPUT['INITIAL_ASSETS']
INITIAL_DEBT = INPUT['INITIAL_DEBT']
OPERATING_CASH = INPUT['OPERATING_CASH']
REGULATORY_CASH = INPUT['REGULATORY_CASH']
CASES = INPUT['CASES']


def production(c,opening=INITIAL_ASSETS,debt0=INITIAL_DEBT,parent0=4.92685,legal0=4.30024,receivable0=1.104697,reserve0=1.831906632,registered_capital=SHARES,parent_debt0=5.104,minority_net_financial=.10):
 assets=opening-max(minority_net_financial,0);debt=debt0+min(minority_net_financial,0)
 parent,legal,receivable,reserve,parent_debt=parent0,legal0,receivable0,reserve0,parent_debt0
 rows=[]
 for i in range(5):
  meat=c['vol'][i]*c['unit'][i]/1000
  minority_financial_result=max(minority_net_financial,0)*.015+min(minority_net_financial,0)*c['rate']*.75
  minority_operating=.04-minority_financial_result
  op=meat*.75+c['slaughter'][i]*(.85 if c['slaughter'][i]>=0 else 1)+c['other'][i]-minority_operating
  interest=debt*c['rate']*.75;financial=max(assets-OPERATING_CASH,0)*.015
  profit=op+financial-interest
  fcf=profit+c['da'][i]-c['capex'][i]-c['wc'][i]-.04
  declaration=max(profit,0)*c['up']
  receipt=receivable+(1-c['delay'])*declaration
  new_receivable=c['delay']*declaration
  parent_interest=parent_debt*c['rate']*.75
  parent_financial_income=parent*.0142
  parent_operating=.25*c['vol'][i]/1.4
  direct=c.get('parent_direct_profit',[None]*5)[i]
  if direct is None:direct=parent_operating+parent_financial_income-parent_interest
  # 子公司宣派增加母体投资收益，旧应收到账不再增加利润；直接损益不截断负值。
  parent_income=declaration+direct
  profit_after_loss=max(0,parent_income+min(legal,0))
  reserve_transfer=min(max(0,registered_capital*.5-reserve),profit_after_loss*.10)
  legal_available=legal+parent_income-reserve_transfer
  reserve_new=reserve+reserve_transfer
  repayment=c['redemption'][i]
  parent_repayment=min(parent_debt,repayment*c.get('parent_repayment_share',.4))
  parent_before=parent+receipt+direct-.30-c['settle'][i]-parent_repayment
  group_before=assets+fcf-repayment
  target=max(profit,0)*c['payout']
  div=max(0,min(target,legal_available,parent_before-1.5,group_before-OPERATING_CASH-REGULATORY_CASH))
  a1=group_before-div;p1=parent_before-div;l1=legal_available-div;d1=debt-repayment;pd1=parent_debt-parent_repayment
  assert min(a1,p1,d1,pd1)>-1e-9
  assert abs(a1-assets-fcf+repayment+div)<1e-8
  assert abs(receivable+declaration-receipt-new_receivable)<1e-8
  assert abs(l1-legal-parent_income+reserve_transfer+div)<1e-8
  row=dict(year=i+1,meat_ebit=meat,minority_operating_profit=minority_operating,minority_financial_result=minority_financial_result,operating_common_nopat=op,financial_income=financial,interest=interest,common_profit=profit,da=c['da'][i],capex=c['capex'][i],wc=c['wc'][i],fcfe=fcf,dividend=div,dps=div/SHARES,assets=a1,debt=d1,parent_cash=p1,parent_profit=parent_income,parent_legal=l1,parent_statutory_reserve=reserve_new,parent_reserve_transfer=reserve_transfer,parent_direct_profit=direct,parent_debt=pd1,parent_interest=parent_interest,parent_financial_income=parent_financial_income,parent_operating_profit=parent_operating,parent_debt_repaid=parent_repayment,subsidiary_debt_repaid=repayment-parent_repayment,subs_declared=declaration,subs_received=receipt,dividend_receivable=new_receivable,net_internal_settlement=c['settle'][i],debt_repaid=repayment)
  rows.append(row)
  assets,debt,parent,legal,receivable,reserve,parent_debt=a1,d1,p1,l1,new_receivable,reserve_new,pd1
 r,g=c['r'],c['g'];gap=c.get('terminal_maintenance_gap',.05)
 terminal_cash=rows[-1]['operating_common_nopat']*(1+g)*(1-g/c['roic'])-gap-.04
 terminal_operating=terminal_cash/(r-g)
 years=c.get('reg_recovery',10)
 reserve_value=REGULATORY_CASH/(1+r)**years+sum(REGULATORY_CASH*.015/(1+r)**j for j in range(1,years+1))
 terminal_financial=assets-debt-OPERATING_CASH-REGULATORY_CASH+reserve_value
 terminal=(terminal_operating+terminal_financial)/SHARES
 pvdiv=sum(x['dividend']/(1+r)**x['year'] for x in rows)/SHARES;pvtv=terminal/(1+r)**5
 auxiliary=((rows[0]['operating_common_nopat']-gap-.04)/r+opening-minority_net_financial-debt0-OPERATING_CASH-REGULATORY_CASH+reserve_value)/SHARES
 return dict(rows=rows,current_value=pvdiv+pvtv,terminal_value=terminal,pv_dividends=pvdiv,terminal_pv_share=pvtv/(pvdiv+pvtv),terminal_operating=terminal_operating,terminal_financial_bridge=terminal_financial,regulatory_principal_value=reserve_value,auxiliary_no_growth_value=auxiliary)
def production_tests():
 c=copy.deepcopy(CASES['base']);c.update(vol=[1]*5,unit=[1000]*5,slaughter=[0]*5,other=[0]*5,da=[0]*5,capex=[0]*5,wc=[0]*5,payout=0,rate=0,up=0,settle=[0]*5,redemption=[0]*5)
 k=dict(opening=2.65,debt0=0,minority_net_financial=0,parent_debt0=0)
 z=production(c,**k)
 assert abs(z['rows'][0]['common_profit']-.71975)<1e-12
 assert abs(z['rows'][0]['fcfe']-.67975)<1e-12
 assert abs(z['rows'][0]['assets']-3.32975)<1e-12
 c.update(parent_direct_profit=[-.4,.2,.4,0,0],payout=1)
 z=production(c,**k,parent0=10,legal0=-.1,receivable0=0,reserve0=0,registered_capital=2)
 assert abs(z['rows'][0]['parent_legal']+.5)<1e-12
 assert abs(z['rows'][1]['parent_legal']+.3)<1e-12
 assert z['rows'][0]['dividend']==z['rows'][1]['dividend']==0
 assert abs(z['rows'][2]['parent_reserve_transfer']-.01)<1e-12
 assert abs(z['rows'][2]['dividend']-.09)<1e-12
 c['parent_direct_profit']=[.4,0,0,0,0]
 z=production(c,**k,parent0=10,legal0=0,receivable0=0,reserve0=.99,registered_capital=2)
 assert abs(z['rows'][0]['parent_reserve_transfer']-.01)<1e-12
 assert abs(z['rows'][0]['parent_statutory_reserve']-1)<1e-12
 assert abs(z['rows'][0]['dividend']-.39)<1e-12
 c=copy.deepcopy(CASES['base']);c['payout']=0;z=production(c)
 c['redemption']=[1,0,0,0,0];q=production(c)
 assert abs(z['rows'][0]['parent_cash']-q['rows'][0]['parent_cash']-.4)<1e-12
 assert abs(q['rows'][0]['parent_debt']-4.704)<1e-12
 assert abs(q['rows'][1]['parent_interest']-4.704*.022*.75)<1e-12
 # 少数净债本金与利息两者同时剥离；基准会计净利润不因所有者拆分改变。
 a=production(CASES['base'],minority_net_financial=-.1);b=production(CASES['base'],minority_net_financial=0)
 assert abs(a['rows'][0]['debt']-(INITIAL_DEBT-.1))<1e-12
 assert abs(a['rows'][0]['interest']-(INITIAL_DEBT-.1)*.022*.75)<1e-12
 assert abs(a['rows'][0]['common_profit']-b['rows'][0]['common_profit'])<1e-12
 return {'cash_hand_case':'passed .75-.04+.65*.015-.04=.67975; cash2.65->3.32975','legal_loss_to_profit':'capital2 retained-.1->-.5->-.3; then profit.4 reserve.01 dividend.09 passed','legal_reserve_cap':'capital2 reserve.99->1; transfer.01 dividend.39 passed','parent_repayment':'group repayment1 -> parent repayment.4; debt4.704 and next interest4.704*.022*.75 passed','minority_net_debt':'principal and interest removed, operating minority reconciles total net profit passed'}
def independent_literal(data):
 """不调用production，重新literal递推全部正式经营路径。"""
 checks=[]
 paths=list(data['inputs'].items())
 altered=dict(data['inputs']['base']);altered['unit']=[x-500 for x in altered['unit']]
 paths.append(('unit_minus_500',altered))
 for name,c in paths:
  a=16.17;b=12.98;pc=4.92685;lr=4.30024;ar=1.104697;reserve=1.831906632;pb=5.104;pv=0
  for n in range(5):
   e=c['vol'][n]*c['unit'][n]*.001*.75+c['slaughter'][n]*(.85 if c['slaughter'][n]>=0 else 1)+c['other'][n]-.0385
   profit=e+(a-2)*.015-b*c['rate']*.75
   free=profit+c['da'][n]-c['capex'][n]-c['wc'][n]-.04
   declare=max(0,profit)*c['up'];recv=ar+declare*(1-c['delay']);ar=declare*c['delay']
   pcost=pb*c['rate']*.75;direct=.25*c['vol'][n]/1.4+pc*.0142-pcost
   prep=min(pb,c['redemption'][n]*.4)
   income=declare+direct
   levy=min(max(0,3.464661213*.5-reserve),max(0,income+min(lr,0))*.1)
   reserve+=levy;lr+=income-levy
   pc+=recv+direct-.3-c['settle'][n]-prep
   a+=free-c['redemption'][n];b-=c['redemption'][n];pb-=prep
   paid=max(0,min(max(0,profit)*c['payout'],lr,pc-1.5,a-2.65))
   pc-=paid;lr-=paid;a-=paid;pv+=paid/(1+c['r'])**(n+1)
   reference=data['sensitivities'][name] if name=='unit_minus_500' else data['outputs'][name]
   ref=reference['rows'][n]
   for key,val in [('common_profit',profit),('fcfe',free),('assets',a),('debt',b),('parent_cash',pc),('parent_legal',lr),('dividend',paid),('dividend_receivable',ar),('parent_statutory_reserve',reserve),('parent_reserve_transfer',levy),('parent_debt',pb),('parent_debt_repaid',prep),('parent_interest',pcost)]:
    assert math.isclose(val,ref[key],rel_tol=1e-12,abs_tol=1e-11),(name,n,key)
  r=c['r'];g=c['g'];gap=c.get('terminal_maintenance_gap',.05)
  op=(e*(1+g)*(1-g/c['roic'])-gap-.04)/(r-g)
  reg=.65/(1+r)**10+.00975*(1-(1+r)**-10)/r
  tv=(op+a-b-2.65+reg)/3.464661213;value=pv/3.464661213+tv/(1+r)**5
  assert abs(tv-reference['terminal_value'])<1e-10
  assert abs(value-reference['current_value'])<1e-10
  checks.append(dict(case=name,value=value,terminal=tv,status='passed'))
 assert abs(data['outputs']['base']['rows'][0]['common_profit']-data['sensitivities']['unit_minus_500']['rows'][0]['common_profit']-.525)<1e-10
 return dict(method='independent literal, no production call',cases=checks,dominant_parameter='吨利-500元首年利润-5.25亿元 passed')

OTHER_BRIDGE = dict(units='亿元',h1_segment=-2.0600095931,q3_ytd_segment=-2.571494,h1_interest_income=.9868257102,h1_interest_cost=.0066312074,h1_fee_cost=.0040604963,q3_ytd_interest_income=1.4439667585,q3_ytd_interest_cost=.0100967645,q3_ytd_fee_cost=.0068661228)
def other_bridge():
 b=dict(OTHER_BRIDGE)
 for key in ['h1','q3_ytd']:
  b[key+'_net_financial']=b[key+'_interest_income']-b[key+'_interest_cost']-b[key+'_fee_cost']
  b[key+'_residual']=b[key+'_segment']-b[key+'_net_financial']
 b['q3_only_residual']=b['q3_ytd_residual']-b['h1_residual']
 b['h1_annualized']=b['h1_residual']*2
 b['q3_ytd_annualized']=b['q3_ytd_residual']*4/3
 b['q3_only_annualized']=b['q3_only_residual']*4
 b['base_year1_budget']=CASES['base']['other'][0]*10
 b['repair_vs_ytd']=b['base_year1_budget']-b['q3_ytd_annualized']
 b['scope']='合并已抵销净金融收支代理；未辨金融运营费用留在剩余亏损；负值无即时税盾；非精确税后分部对账'
 return b

def generate():
 outputs={k:production(c) for k,c in CASES.items()};sens={}
 changes={'unit_minus_500':{'unit':[x-500 for x in CASES['base']['unit']]},'capex_plus_03':{'capex':[2.2]*5},'parent_delay_80pct':{'delay':.8,'up':.7,'settle':[1.5,.7,.3,.2,.2]},'no_roll_5bn':{'redemption':[5,0,0,0,0],'rate':.04},'reg_immediate':{'reg_recovery':0},'reg_20years':{'reg_recovery':20}}
 for name,change in changes.items():
  c=copy.deepcopy(CASES['base']);c.update(change);sens[name]=production(c)
 sens['financial_assets_minus_08']=production(CASES['base'],opening=15.47)
 c=copy.deepcopy(CASES['base']);c.update(changes['parent_delay_80pct']);sens['parent_opening_and_delay']=production(c,parent0=2,legal0=2.5)
 sens['minority_net_debt_01']=production(CASES['base'],minority_net_financial=-.1)
 sens['minority_financial_02']=production(CASES['base'],minority_net_financial=.2)
 tr=[]
 for r,g,ic in [(.095,.005,.13),(.085,.015,.18)]:
  c=copy.deepcopy(CASES['base']);c.update(r=r,g=g,roic=ic);tr.append(production(c)['terminal_value'])
 data=dict(snapshot_kind='new reconstruction; historical byte identity unproven',asof=ASOF,units='十亿元；销量百万吨；吨利润元；股数十亿股',inputs=CASES,other_business_bridge=other_bridge(),outputs=outputs,sensitivities=sens,base_terminal_range=tr,checks=production_tests())
 return data


MODEL_NOTE = "前五年分配共用同一温和业务和付款能力路径，按8.5%—9.5%分别折现独立第五年终值；已派股息仅反映于开账。母公司受实际到账、偿债与法定利润限制。"
VALUATION = "主方法为普通股可支付现金折现；成熟后经营权益与法定缓冲后可归普通股的金融本金分开核算。无增长盈利资本化用于交叉检查。"
HORIZON = "统一普通股分母。基准用相同前五年经营、偿债与付款，两个相应的第五年末权益价值；偏弱检验库存和压价的恢复力，结构性永久调整量价和维护后现金。"


def compact():
    grouped = generate()
    old = grouped['outputs']
    low = production(CASES['base'] | {'r':.095,'g':.005,'roic':.13})
    high = production(CASES['base'] | {'r':.085,'g':.015,'roic':.18})
    cycle = production(CASES['cycle'] | {'r':.095,'g':.005,'roic':.13})
    distributions = [row['dps'] for row in low['rows']]
    assert distributions == [row['dps'] for row in high['rows']]
    for path, rate in ((low,.095),(high,.085)):
        today = sum(amount/(1+rate)**year for year,amount in enumerate(distributions,1)) + path['terminal_value']/(1+rate)**5
        assert abs(today-path['current_value'])<1e-8
    cases = {'structural_bear':old['structural'],'cyclical_bear':cycle,'base_low':low,'base_high':high,'bull':old['upside']}
    anchors = {k:round(v['current_value'],2) for k,v in cases.items()}
    assert list(anchors.values())==sorted(anchors.values())
    return {'symbol':INPUT['symbol'],'report_period':INPUT['period'],'information_cutoff':ASOF,
            'value_range':{'currency':'CNY','low':anchors['base_low'],'high':anchors['base_high']},
            'scenarios':{**anchors,'horizon_note':HORIZON,'currency':'CNY'},
            'return_model':{'schema_version':1,'method':'annual_common_equity_irr_v1','currency':'CNY','model_as_of':ASOF,
              'base_case_distributions_per_share':distributions,'base_case_terminal_equity_value_range_per_share':{'year_5':{'low':low['terminal_value'],'high':high['terminal_value']}}},
            'return_model_note':MODEL_NOTE,'valuation_note':VALUATION,
            'base_diagnostics': {k:old['base'][k] for k in ('current_value','terminal_value','terminal_pv_share')},
            'scenarios_details': {k:{name:v[name] for name in ('current_value','terminal_value','terminal_pv_share')} for k,v in cases.items()},
            'prior_operating_crosschecks':[old['core_low']['current_value'],old['core_high']['current_value']],
            'checks':grouped['checks']}


if __name__ == '__main__':
    result = compact()
    pathlib.Path(__file__).with_name('2026-Q3-output.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
