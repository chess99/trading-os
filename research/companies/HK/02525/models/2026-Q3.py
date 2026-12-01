"""以 python 2026-Q3.py 复算禾赛的港股每股价值，输入、输出和脚本同目录。"""
import json
from math import isclose
from pathlib import Path

HERE = Path(__file__).resolve().parent


def capital_bridge(data):
    shares = data['shares']
    cash = data['liquidity']
    repurchases = data['settled_buybacks']
    hk = repurchases['hkd_ordinary_shares_and_price']
    us = repurchases['usd_ordinary_shares_and_ads_price']
    bought = sum(q for q, _ in hk + us) / 1e6
    hk_cost = sum(q * p for q, p in hk) / 1e6 * data['fx_cny_per_hkd']
    us_cost = sum(q * p / shares['ordinary_per_ads'] for q, p in us) / 1e6 * data['fx_cny_per_usd']
    issued = shares['issued_class_a'] + shares['issued_class_b']
    diluted = (issued - shares['estimated_unallocated_depositary'] - bought
               + shares['options_oct'] + shares['rsus_oct'] + shares['rsus_nov16'])
    proceeds = shares['options_oct'] * shares['exercise_cny_per_share']
    excess = (cash['cash_reserve'] - cash['restricted_cash'] - cash['short_loans']
              - cash['long_loans'] - cash['operating_cash_floor'] - hk_cost - us_cost + proceeds)
    assert isclose(bought, 5.079224) and diluted > issued
    return dict(diluted_shares=diluted, excess_cash=excess, repurchased_shares=bought,
                repurchase_cost=hk_cost+us_cost, option_proceeds=proceeds)


def forecast(data, path):
    start = data['starting_business_estimate_2026']
    prior_sales = start['lidar_units_m'] * start['lidar_revenue_per_unit'] + start['sgi_revenue']
    rows = []
    for year in range(5):
        lidar_sales = path['volumes_m'][year] * path['unit_revenues'][year]
        sgi_sales = path['sgi_sales'][year]
        sales = lidar_sales + sgi_sales
        ebit = lidar_sales * path['lidar_margin'][year] + sgi_sales * path['sgi_margin'][year]
        nopat = ebit - max(ebit, 0) * data['cash_tax']
        # 维持性支出由折旧摊销抵消。收入收缩时，库存积压不按比例立即变现。
        fixed = path['net_fixed_rate'] * sales
        working = max(sales - prior_sales, 0) * path['incremental_working_capital']
        repair = path['cash_repair_y1'] if year == 0 else 0
        free_cash = nopat - fixed - working - repair
        assert isclose(nopat, fixed + working + repair + free_cash, abs_tol=1e-8)
        rows.append(dict(sales=sales, nopat=nopat, ebit=ebit, fixed=fixed, working=working, fcf=free_cash))
        prior_sales = sales
    return rows


def cash_and_operating_value(start_cash, flows, operating_exit, risk_rate, cash_yield):
    """既有余现按现金收益率计价，未实现的经营流量折现至今天。持有期内均留存。"""
    years = len(flows)
    pv_operations = operating_exit / (1 + risk_rate) ** years
    pv_flows = sum(fcf / (1 + risk_rate) ** t for t, fcf in enumerate(flows, 1))
    retained = start_cash
    for fcf in flows:
        retained = retained * (1 + cash_yield) + fcf
    return start_cash + pv_flows + pv_operations, retained + operating_exit, pv_operations, retained


def transition_dcf(last, path, tax):
    """独立核算第五年末经营价值。过渡期与永续期都为增长再投资。"""
    sales = last['sales']
    initial_margin = last['ebit'] / sales
    discount = path['risk_rate']
    steady_g = path['mature_growth']
    roic = path['mature_roic']
    future_value = 0.0
    for t in range(1, 6):
        # 第六年从扩张增速开始，至第十年收敛到永续增速。
        growth = path['fade_growth'] + (steady_g - path['fade_growth']) * (t - 1) / 4
        margin = initial_margin + (path['mature_margin'] - initial_margin) * t / 5
        added_sales = sales * growth
        sales += added_sales
        nopat = sales * margin * (1 - tax)
        investment = added_sales * path['mature_margin'] * (1 - tax) / roic
        future_value += (nopat - investment) / (1 + discount) ** t
    assert discount > steady_g and roic > steady_g
    steady_free_cash = nopat * (1 + steady_g) * (1 - steady_g / roic)
    return future_value + steady_free_cash / (discount - steady_g) / (1 + discount) ** 5


def calculate(data, bridge, path):
    rows = forecast(data, path)
    terminal_operating = rows[-1]['nopat'] * path['exit_multiple']
    flows = [r['fcf'] for r in rows]
    cash_yield = data['liquidity']['cash_yield_after_tax']
    pv, terminal, pv_exit, retained = cash_and_operating_value(
        bridge['excess_cash'], flows, terminal_operating, path['risk_rate'], cash_yield)
    dcf = transition_dcf(rows[-1], path, data['cash_tax'])
    secondary, _, _, _ = cash_and_operating_value(bridge['excess_cash'], flows, dcf, path['risk_rate'], cash_yield)
    unit = bridge['diluted_shares'] * data['fx_cny_per_hkd']
    invested_y2_y5 = sum(r['fixed'] + r['working'] for r in rows[1:])
    assert retained > 0 and min(bridge['excess_cash'] + sum(flows[:i]) for i in range(1, 6)) > 0
    return {"current":round(pv/unit,2), "year5_per_share":round(terminal/unit,2),
            "secondary_dcf_per_share":round(secondary/unit,2), "operating_exit_pv_fraction":round(pv_exit/pv,4),
            "year5_sales_rmb_m":round(rows[-1]['sales'],1), "year5_nopat_rmb_m":round(rows[-1]['nopat'],1),
            "year5_retained_cash_rmb_m":round(retained,1), "five_year_fcf_rmb_m":[round(f,1) for f in flows],
            "y2_to_y5_net_investment_rmb_m":round(invested_y2_y5,1),
            "incremental_nopat_y1_to_y5_rmb_m":round(rows[-1]['nopat']-rows[0]['nopat'],1)}


def main():
    # 手算：无风险利差，期初10、首年FCF 2、次年FCF 3、期末经营资产20。
    pv, terminal, _, _ = cash_and_operating_value(10, [2,3], 20, 0.1, 0.1)
    assert isclose(pv, 10 + 2/1.1 + 23/1.21) and isclose(terminal, 37.3)
    assert isclose(pv, terminal / 1.21)
    data = json.loads((HERE/'2026-Q3-input.json').read_text())
    bridge = capital_bridge(data)
    results = {k: calculate(data, bridge, p) for k, p in data['paths'].items()}
    anchors = {k: v['current'] for k, v in results.items()}
    assert list(anchors.values()) == sorted(anchors.values())
    lo, hi = results['base_low'],results['base_high']
    note = '以雷达出货、混合单只收入及两块业务的经营利润推算第五年税后经营利润，计入五年新增固定资本和周转资金，以十年经营现金流折现校验。每股价值按拆细后、计入已授奖励并扣除已回购股份的港股普通股计算。'
    holder_note = f'五年每股现金股利均为零。未来自由现金留在企业并按税后2%滚存，连同第五年末经营权益形成每股{lo["year5_per_share"]:.2f}—{hi["year5_per_share"]:.2f}港元终值。回购授权余额不计为分配或确定减股。'
    scenarios = {"currency":"HKD",**anchors,"horizon_note":"以五年经营路径折算至资料截止日。雷达销量、实现收入、研发摊薄幅度和战略新业务盈利随情景变化，同时联动净扩产、周转资金和资金成本。"}
    output = {"symbol":data['symbol'],"report_period":data['report_period'],"value_range":{"low":lo['current'],"high":hi['current'],"currency":"HKD"}, "valuation_note":note,
              "return_model":{"schema_version":1,"method":"annual_common_equity_irr_v1","currency":"HKD","model_as_of":data['as_of'],"base_case_distributions_per_share":[0,0,0,0,0],"base_case_terminal_equity_value_range_per_share":{"year_5":{"low":lo['year5_per_share'],"high":hi['year5_per_share']}}},
              "return_model_note":holder_note,"scenarios":scenarios,"bridge_rmb_m_or_m_shares":{k:round(v,3) for k,v in bridge.items()},"paths":results}
    (HERE/'2026-Q3-output.json').write_text(json.dumps(output, ensure_ascii=False, indent=2)+'\n')


if __name__ == '__main__':
    main()
