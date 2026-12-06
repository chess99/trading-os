#!/usr/bin/env python3
"""Jafron 2026Q3 rebuilt economic budget. Standard library only, deterministic full JSON stdout.
Amounts CNY 100m, shares 100m. Forecasts are researcher budgets, not statutory entity forecasts.
"""
import copy,json
from pathlib import Path

P = Path(__file__).resolve().parent
INPUT = json.loads((P/'2026-Q3-input.json').read_text(encoding='utf-8'))
FACTS = INPUT['FACTS']
BASE = INPUT['BASE']
CASES = INPUT['CASES']


def variant(name, **overrides):
    return {**BASE, **overrides, 'name': name}

def legal(retained,reserve,registered,profit,wanted,cash):
 add=min(max(0,.5*registered-reserve),.1*max(0,profit+min(0,retained)))
 paid=min(max(0,wanted),max(0,retained+profit-add),max(0,cash))
 return retained+profit-add-paid,reserve+add,paid,add

def tail(c,n):
 pv=0;rows=[]
 for y in range(6,11):
  gr=c['tail_growth']+(c['g']-c['tail_growth'])*(y-6)/4
  prior=n;n*=1+gr;reinvest=max(0,n-prior)/c['roic'];fcf=n-reinvest
  rows.append(dict(year=y,nopat=n,reinvestment=reinvest,fcf=fcf));pv+=fcf/(1+c['r'])**(y-5)
 stable=n*(1+c['g']);stable_fcf=stable*(1-c['g']/c['roic']);perpetuity=stable_fcf/(c['r']-c['g'])/(1+c['r'])**5
 return pv+perpetuity,rows,perpetuity

def run(c,f=None):
 f=FACTS if f is None else f
 pc=f['mother_cash']+c['mother_cash_shift'];sc=f['cash']-pc;pl=f['retained'];pr=f['reserve'];sl=-1.;sr=.1;debt=f['bank'];prev_rev=21.6;capital=19.;rows=[];pvdiv=0
 for i in range(5):
  y=i+1;rev=sum(c[s][i] for s in ['kha','legacy','other']);gross=sum(c[s][i]*m for s,m in zip(['kha','legacy','other'],c['gm']));ebit=gross-rev*(c['sell']+c['admin']+c['rd']+c['other_cost']);n=ebit*(1-c['tax'])
  pn=n*(1+c['sub_loss']);sn=-n*c['sub_loss'];dep=c['da'][i];cx=c['capex'][i];wc=(rev-prev_rev)*c['nwc'];interest=debt*.035*(1-c['tax']);rep=min(debt,.45 if i==0 else .5);debt-=rep
  pi=pc*c['yield_cash'];si=sc*c['yield_cash'];bond=f['bond'] if i==0 else 0;acq=.17592 if i==0 and c['acquire'] else 0;mi=0 if c['acquire'] else c['minority']
  pb=pc+pn+pi+.9*(dep-cx-wc)-.15*(interest+rep)-bond-acq;sb=sc+sn+si+.1*(dep-cx-wc)-.85*(interest+rep)-mi
  injection=max(0,.5-sb)+(.0828 if i==0 and c['acquire'] else 0);pb-=injection;sb+=injection
  lp=pn+pi-.15*interest-(.30 if i==0 and f['bond'] else 0);sp=sn+si-.85*interest-mi
  wanted=max(0,(n+pi+si-interest-mi)*c['payout']);pl,pr,paid,add=legal(pl,pr,f['registered'],lp,wanted,pb-2)
  sl,sr,up,sa=legal(sl,sr,3.,sp,0,sb-.5);pc=pb-paid;sc=sb
  groupfcf=n+pi+si+dep-cx-wc-interest-rep-bond-acq-mi;opening=rows[-1]['group_cash'] if rows else f['cash']
  assert abs(pc+sc-opening-groupfcf+paid)<1e-9
  assert pc>=2-1e-10 and sc>=.5-1e-10 and up==0
  capital+=cx-dep+wc;pvdiv+=paid/(1+c['r'])**y;prev_rev=rev
  rows.append(dict(year=y,revenue=rev,gross_profit=gross,ebit=ebit,nopat=n,mother_nopat=pn,subsidiary_nopat=sn,depreciation=dep,capex=cx,working_capital_increase=wc,bank_interest=interest,bank_repayment=rep,bank_end=debt,bond_redemption=bond,financial_income=pi+si,acquisition=acq,minority_cash=mi,injection=injection,upstream=up,mother_legal_profit=lp,mother_retained=pl,mother_reserve=pr,reserve_addition=add,subsidiary_retained=sl,mother_cash=pc,subsidiary_cash=sc,group_cash=pc+sc,distribution=paid,distribution_per_share=paid/f['shares'],operating_capital=capital))
 op,tr,perp=tail(c,rows[-1]['nopat']);netcash=pc+sc-2.5-debt;invest=f['investment']*c['investment_recovery'];minority_tail=0 if c['acquire'] else c['minority']/c['r'];tv=op+netcash+invest-minority_tail;tvpv=tv/(1+c['r'])**5;value=(pvdiv+tvpv)/f['shares']
 apv=sum(z['distribution']/(1+c['r'])**z['year'] for z in rows[:2]);bridge=rows[1]['group_cash']-2.5-rows[1]['bank_end']+invest-minority_tail
 aux=[(apv+(rows[2]['nopat']*m+bridge)/(1+c['r'])**2)/f['shares'] for m in [14,18]]
 implicit=((value*f['shares']-apv)*(1+c['r'])**2-bridge)/rows[2]['nopat'] if rows[2]['nopat'] else None
 delta=rows[4]['operating_capital']-rows[0]['operating_capital'];increment=(rows[4]['nopat']-rows[0]['nopat'])/delta if delta else None
 return dict(inputs=c,years=rows,tail_years=tr,current_value=value,terminal_year5_per_share=tv/f['shares'],terminal_operation=op,terminal_net_cash=netcash,terminal_investment=invest,terminal_minority=minority_tail,terminal_pv_per_share=tvpv/f['shares'],terminal_total_pv_fraction=tvpv/(pvdiv+tvpv),perpetuity_y11_pv_fraction=perp/(1+c['r'])**5/(pvdiv+tvpv),auxiliary_value_range=aux,auxiliary_equity_bridge=dict(valuation_year=2,past_distribution_pv=apv,cash_after_distribution=rows[1]['group_cash'],bank_debt=rows[1]['bank_end'],buffer=2.5,investment=invest,minority=minority_tail,bridge=bridge,forward_nopat=rows[2]['nopat'],main_implied_forward_multiple=implicit),incremental_roic_y1_to_y5=increment)

def tests():
 a=legal(-2,0,10,5,99,99);assert max(abs(x-y) for x,y in zip(a,(0,.3,2.7,.3)))<1e-12
 assert legal(-7,0,10,5,99,99)==(-2,0,0,0)
 c=variant('hand',kha=[10]*5,legacy=[0]*5,other=[0]*5,gm=[1,0,0],sell=0,admin=0,rd=0,other_cost=0,tax=0,r=.1,g=0,tail_growth=0,capex=[0]*5,da=[0]*5,nwc=0,payout=.5,sub_loss=0,yield_cash=0,acquire=False,minority=0)
 f=dict(FACTS,shares=1,cash=25,mother_cash=20,bank=0,bond=0,investment=0,retained=100)
 h=run(c,f);hand=sum(5/1.1**t for t in range(1,6))+147.5/1.1**5;assert abs(h['current_value']-hand)<1e-9
 assert [x['group_cash'] for x in h['years']]==[30,35,40,45,50]
 ah=[5/1.1+5/1.1**2+(10*m+35-2.5)/1.1**2 for m in (14,18)];assert max(abs(a-b) for a,b in zip(h['auxiliary_value_range'],ah))<1e-9
 assert abs(tail(c,10)[0]-100)<1e-9
 m=run(dict(c,minority=.02),f);mh=sum(.01/1.1**t for t in range(1,6))+.25/1.1**5;assert abs(h['current_value']-m['current_value']-mh)<1e-9
 ma=.01/1.1+.01/1.1**2+.22/1.1**2;assert max(abs(a-b-ma) for a,b in zip(h['auxiliary_value_range'],m['auxiliary_value_range']))<1e-9
 return dict(loss_before_reserve=list(a),production_full_chain=hand,auxiliary_hand=ah,permanent_minority_difference=mh)


def compact():
    low=run(BASE | {'r':.105,'tail_growth':.025,'roic':.16})
    high=run(BASE | {'r':.095,'tail_growth':.05,'roic':.20})
    common=[row['distribution_per_share'] for row in low['years']]
    assert common==[row['distribution_per_share'] for row in high['years']]
    for path, rate in ((low, .105), (high, .095)):
        pv = sum(cash / (1 + rate) ** year for year, cash in enumerate(common, 1))
        assert abs(pv + path['terminal_year5_per_share'] / (1 + rate) ** 5 - path['current_value']) < 1e-9
    paths={'structural_bear':run(CASES['structural']), 'cyclical_bear':run(CASES['cyclical'] | {'r':.105,'tail_growth':.025,'roic':.16}),
           'base_low':low,'base_high':high,'bull':run(CASES['optimistic'])}
    anchors={key:round(row['current_value'],2) for key,row in paths.items()}
    assert list(anchors.values())==sorted(anchors.values())
    return {'symbol':INPUT['symbol'],'report_period':INPUT['period'],'information_cutoff':INPUT['information_cutoff'],
            'value_range':{'low':anchors['base_low'],'high':anchors['base_high'],'currency':'CNY'},
            'scenarios':{'currency':'CNY',**anchors,'horizon_note':'初始股本、转债付款与母子资金口径相同；偏弱按基准低端资本成本折现，首五年少分随疗程恢复改善。基准同一组五年现金，各自独立第五年末余值。'},
            'return_model':{'schema_version':1,'method':'annual_common_equity_irr_v1','currency':'CNY','model_as_of':INPUT['information_cutoff'],
                'base_case_distributions_per_share':common,'base_case_terminal_equity_value_range_per_share':{'year_5':{'low':low['terminal_year5_per_share'],'high':high['terminal_year5_per_share']}}},
            'return_model_note':'基准两端共用五次可支付普通股现金，按9.5%和10.5%分别折现后续经营净值与分配后现金。转债尚余面值9.998亿元，基准按合同到期现金清偿，未提前计转股。',
            'valuation_note':'普通股实际现金及第五年普通股剩余权益折现为主，另以第三年前瞻经营利润和母公司金融权益核验。出资、可转债、少数权益和现金分配分别约束。',
            'scenario_details':{key:{name:path[name] for name in ('current_value','terminal_year5_per_share','terminal_total_pv_fraction')} for key,path in paths.items()},
            'checks':tests()}


if __name__ == '__main__':
    (P/'2026-Q3-output.json').write_text(json.dumps(compact(),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
