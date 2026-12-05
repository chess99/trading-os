"""杭叉普通股分配、母公司支付约束及制造/联营持续经营价值。金额亿元，股数亿股。"""

from pathlib import Path
import json


def pv_payments(values, discount):
    return sum((v / (1 + discount) ** (index + 1) for index, v in enumerate(values)))


def release_value(principal, discount, cash_yield, n):
    if principal < 0:
        return principal
    return sum(
        (
            (principal / n + principal * (1 - (index - 1) / n) * cash_yield)
            / (1 + discount) ** index
            for index in range(1, n + 1)
        )
    )


def run(params):
    opening_shares = params["parent_registered_capital0"]
    revenue = params["revenue0"]
    cash = params["cash0"]
    debt = params["debt0"]
    shares = opening_shares
    book = params["common_book0"]
    associate_book = params["assoc_book0"]
    associate_surplus = 0.0
    associate_required_capital = associate_book
    operating_capital = book - associate_book - cash + debt
    parent = params["parent_cash_budget0"]
    legal = params["initial_parent_legal_reserve"]
    registered = params["parent_registered_capital0"]
    statutory = params["parent_statutory_reserve0"]
    earmarked = 0.0
    rows = []
    prior_associate_profit = params["assoc_profit1"] / (1 + params["assoc_growth"])
    for index in range(10):
        year = index + 1
        revenue *= 1 + params["growth"][index]
        project_weight = params["project_schedule"][index]
        project_research = params["project_rd"] * project_weight
        project_plant = params["project_capital"] * project_weight
        project_working_capital = params["project_wc"] * project_weight
        mature = revenue * params["margin"][index] - params["project_profit_embedded"][index]
        base_profit = mature + params["project_profit_actual"][index]
        profit = base_profit - project_research - params["loss"][index]
        normal = revenue * params["normal_reinvestment_rate"]
        extra_working_capital = params["extra_nwc"][index]
        fcf = profit - normal - project_plant - project_working_capital - extra_working_capital
        associate_profit = params["assoc_profit1"] * (1 + params["assoc_growth"]) ** index
        associate_reinvestment = (associate_profit - prior_associate_profit) / params[
            "assoc_incremental_return"
        ]
        # 权益法收益中只有真实到账股利可供母公司支付，其余继续留在联营。
        associate_required_capital += associate_reinvestment
        associate_cash_income = associate_surplus * params["cash_yield"]
        associate_dividend = (
            params["assoc_cash_div"][index]
            if index < 5
            else associate_profit * params["assoc_payout_later"]
        )
        next_associate_surplus = (
            associate_surplus
            + associate_profit
            + associate_cash_income
            - associate_reinvestment
            - associate_dividend
        )
        next_associate_book = (
            associate_book + associate_profit + associate_cash_income - associate_dividend
        )
        assert (
            next_associate_surplus >= -1e-09
            and abs(next_associate_book - associate_required_capital - next_associate_surplus)
            < 1e-07
        )
        cash_start = cash
        debt_start = debt
        borrow = params["bond"] if year == params["bond_year"] else 0.0
        fee = params["bond_fee"] if borrow else 0.0
        # 募集本金未投出前不得分配，选择转股时同步消债增股。
        earmarked = max(0.0, earmarked + borrow - params["bond"] * project_weight)
        repay = (
            params["bond"]
            if year == params["bond_repay_year"] and (not params["convert_year"])
            else 0.0
        )
        conversion = params["bond"] if year == params["convert_year"] else 0.0
        if conversion:
            issued = conversion / params["conversion_price"]
            shares += issued
            registered += issued

        debt += borrow - repay - conversion
        interest = (debt_start + borrow - conversion) * params["debt_rate"]
        cash_interest = cash_start * params["cash_yield"]
        self_cfo = (
            base_profit * params["parent_cash_share"]
            + revenue * 0.01
            - params["parent_self_nwc_rate"] * revenue
            - project_research
            - params["loss"][index]
        )
        self_capex = revenue * params["parent_maintenance_rate"] + project_plant
        subprofit = max(0.0, base_profit * (1 - params["parent_cash_share"]))
        sub_cash = max(0.0, fcf - (self_cfo - self_capex - project_working_capital))
        upstream = min(subprofit * params["parent_sub_distribution_ratio"], sub_cash)
        bond_interest = (
            max(0.0, debt_start + borrow - conversion - params["debt0"]) * params["debt_rate"]
        )
        parent_interest = params["parent_existing_debt"] * params["debt_rate"] + bond_interest
        parent_pre = (
            parent
            + self_cfo
            - self_capex
            - project_working_capital
            + upstream
            + associate_dividend
            + borrow
            - repay
            - fee
            - parent_interest
            - params["parent_extra_settlement"][index]
        )
        parent_profit = (
            base_profit * params["parent_cash_share"]
            - project_research
            - params["loss"][index]
            + upstream
            + (associate_profit + associate_cash_income) * params["parent_assoc_share"]
            - parent_interest
            - fee
        )
        retained_start = legal
        statutory_start = statutory
        # 单体先弥补亏损、提法定公积，再与集团和单体现金约束取小值。
        post_loss = max(0.0, parent_profit + min(0.0, legal))
        reserve_add = min(0.1 * post_loss, max(0.0, 0.5 * registered - statutory))
        statutory += reserve_add
        available = legal + parent_profit - reserve_add
        planned = (
            params["dps"][index] * shares
            if index < 5
            else params["payout_later"] * (profit + associate_profit)
        )
        group_pre = (
            cash + fcf + associate_dividend + cash_interest - interest + borrow - repay - fee
        )
        sinking = (
            params["bond"] * year / params["bond_repay_year"]
            if year < params["bond_repay_year"] and (not params["convert_year"])
            else 0.0
        )
        distribution = max(
            0.0,
            min(
                planned,
                max(0.0, group_pre - sinking - earmarked),
                max(0.0, parent_pre - params["parent_cash_floor"] - sinking - earmarked),
                available,
            ),
        )
        cash = group_pre - distribution
        parent = parent_pre - distribution
        legal = available - distribution
        assert (
            abs(legal + statutory - retained_start - statutory_start - parent_profit + distribution)
            < 1e-08
        )
        assert cash >= -1e-08 and parent >= params["parent_cash_floor"] - 1e-08
        earnings = (
            profit + associate_profit + associate_cash_income + cash_interest - interest - fee
        )
        book_next = book + earnings - distribution + conversion
        operating_capital += (
            normal + project_plant + project_working_capital + extra_working_capital
        )
        assert abs(book_next - operating_capital - next_associate_book - cash + debt) < 1e-07
        assert (
            abs(
                cash
                - cash_start
                - fcf
                - associate_dividend
                - cash_interest
                + interest
                - borrow
                + repay
                + fee
                + distribution
            )
            < 1e-08
        )
        assert abs(book_next - book - earnings + distribution - conversion) < 1e-08
        rows.append(
            dict(
                year=year,
                revenue=revenue,
                base_operating_profit=base_profit,
                operating_profit=profit,
                common_earnings=earnings,
                fcf=fcf,
                normal_net_reinvestment=normal,
                extra_nwc=extra_working_capital,
                project_capital=project_plant,
                project_working_capital=project_working_capital,
                project_rd=project_research,
                associate_distribution=associate_dividend,
                distribution=distribution,
                dps=distribution / shares,
                parent_cash_budget=parent,
            )
        )
        book = book_next
        associate_book = next_associate_book
        associate_surplus = next_associate_surplus
        prior_associate_profit = associate_profit
    discount = params["discount"]
    growth = params["terminal_g"]
    steady_manufacturing_profit = base_profit * (1 + growth)
    steady_manufacturing_investment = steady_manufacturing_profit * growth / params["terminal_roic"]
    manufacturing_value = (steady_manufacturing_profit - steady_manufacturing_investment) / (
        discount - growth
    )
    steady_associate_profit = associate_profit * (1 + growth)
    steady_associate_investment = (
        steady_associate_profit * growth / params["assoc_incremental_return"]
    )
    associate_value = (steady_associate_profit - steady_associate_investment) / (discount - growth)
    associate_surplus_value = release_value(
        associate_surplus,
        discount,
        params["cash_yield"],
        params.get("associate_release_years", params["cash_release_years"]),
    )
    net_cash_value = release_value(
        cash - debt, discount, params["cash_yield"], params["cash_release_years"]
    )
    associate_realization = params.get("terminal_associate_realization", 1.0)
    terminal = (
        manufacturing_value
        + (associate_value + associate_surplus_value) * associate_realization
        + net_cash_value
    ) / shares
    distributions = [x["dps"] for x in rows]
    value = pv_payments(distributions, discount) + terminal / (1 + discount) ** 10
    year5 = pv_payments(distributions[5:], discount) + terminal / (1 + discount) ** 5
    assert (
        abs(value - pv_payments(distributions[:5], discount) - year5 / (1 + discount) ** 5) < 1e-09
    )
    denominator = sum(
        (
            x["normal_net_reinvestment"]
            + x["project_capital"]
            + x["project_working_capital"]
            + x["extra_nwc"]
            for x in rows[1:5]
        )
    )
    return dict(
        parameters=params,
        rows=rows,
        current_value_per_share=value,
        year5_value_per_share=year5,
        terminal10_per_share=terminal,
        terminal_pv_share=terminal / (1 + discount) ** 10 / value,
        terminal_bridge=dict(
            operating_profit11=steady_manufacturing_profit,
            operating_reinvestment11=steady_manufacturing_investment,
            operating_value=manufacturing_value,
            associate_profit11=steady_associate_profit,
            associate_reinvestment11=steady_associate_investment,
            associate_operating_value=associate_value,
            associate_financial_value=associate_surplus_value,
            financial_value=net_cash_value,
            cash=cash,
            debt=debt,
            shares=shares,
        ),
        capital_return_year1_to5=(
            rows[4]["base_operating_profit"] - rows[0]["base_operating_profit"]
        )
        / denominator
        if denominator
        else None,
    )


def opening(data):
    facts, estimates = data["facts"], data["opening_assumptions"]
    quarter, interim, project = facts["q3"], facts["h1"], facts["project"]
    paid = quarter["shares"] * facts["ex_dividend_dps"]
    return dict(
        revenue0=quarter["sales_9m"] + facts["prior_q4_sales"],
        cash0=quarter["group_cash_equivalents"]
        - paid
        - estimates["group_working_cash"]
        - estimates["minority_share_of_cash"],
        debt0=quarter["short_borrowings"]
        + quarter["long_borrowings"]
        + quarter["long_term_payables"]
        - interim["medical_payable"]
        + interim["current_sale_leaseback"],
        common_book0=quarter["common_equity"] - paid,
        assoc_book0=quarter["associates_book"],
        parent_registered_capital0=quarter["shares"],
        parent_statutory_reserve0=interim["parent_reserve"],
        parent_cash_budget0=interim["parent_cash"]
        - estimates["parent_unavailable_before_paid_dividend"]
        - paid,
        initial_parent_legal_reserve=facts["q3_parent_retained"] - paid,
        parent_existing_debt=interim["parent_debt"],
        parent_assoc_share=estimates["associate_share_in_parent"],
        project_capital=project["factory"] + project["electric_expansion"],
        project_rd=project["research"],
        project_wc=project["working_capital"],
        bond_year=1,
        convert_year=0,
        conversion_price=30.0,
    )


def normalized_value(params, second):
    """成熟业务不含专项收益，先付新项目预算；正常现金延后两年到普通股。"""
    rate, growth = params["discount"], second["terminal_growth"]
    manufacturing = params["revenue0"] * second["normalized_manufacturing_margin"]
    collection_lag = second["distribution_lag_years"]
    operations = (
        manufacturing
        * (1 - growth / params["terminal_roic"])
        / (rate - growth)
        / (1 + rate) ** collection_lag
    )
    assoc_rate = rate + second["associate_premium"]
    associates = (
        second["normalized_associate_profit"]
        * (1 - growth / params["assoc_incremental_return"])
        / (assoc_rate - growth)
        / (1 + assoc_rate) ** collection_lag
    )
    money = release_value(
        params["cash0"] - params["debt0"], rate, params["cash_yield"], params["cash_release_years"]
    )
    project = params["project_capital"] + params["project_wc"] + params["project_rd"]
    future_spending = pv_payments([project * w for w in params["project_schedule"]], rate)
    return (operations + associates + money - future_spending) / params[
        "parent_registered_capital0"
    ]


def result(data):
    params = data["base"] | opening(data)
    paths = {name: run(params | changes) for name, changes in data["scenarios"].items()}
    center = run(params)
    # 恒定利润全部分配，10%折现，面值可手算为每股10元。
    flat = params | dict(
        revenue0=params["parent_registered_capital0"],
        growth=[0.0] * 10,
        margin=[1.0] * 10,
        normal_reinvestment_rate=0,
        project_capital=0,
        project_rd=0,
        project_wc=0,
        cash0=0,
        debt0=0,
        assoc_book0=0,
        assoc_profit1=0,
        assoc_growth=0,
        assoc_cash_div=[0.0] * 5,
        dps=[1.0] * 5,
        payout_later=1.0,
        parent_cash_budget0=1000.0,
        parent_cash_floor=0,
        parent_cash_share=1.0,
        parent_self_nwc_rate=0.01,
        parent_maintenance_rate=0,
        parent_existing_debt=0,
        terminal_g=0,
        discount=0.10,
        project_profit_embedded=[0.0] * 10,
        project_profit_actual=[0.0] * 10,
    )
    assert abs(run(flat)["current_value_per_share"] - 10) < 1e-8
    money = [round(r["dps"], 6) for r in center["rows"][:5]]
    values = {name: round(path["current_value_per_share"], 2) for name, path in paths.items()}
    assert (
        0
        <= values["structural_bear"]
        <= values["cyclical_bear"]
        <= values["base_low"]
        <= values["base_high"]
        <= values["bull"]
    )
    terminal = {}
    alternative = {}
    for side in ("low", "high"):
        path = paths["base_" + side]
        terminal[side] = round(path["year5_value_per_share"], 2)
        rate = path["parameters"]["discount"]
        assert money == [round(r["dps"], 6) for r in path["rows"][:5]]
        assert (
            abs(
                pv_payments(money, rate) + terminal[side] / (1 + rate) ** 5 - values["base_" + side]
            )
            < 0.01
        )
        alternative[side] = round(normalized_value(path["parameters"], data["second_method"]), 2)

    financing = dict(bond=data["facts"]["project"]["issuance_limit"], bond_fee=0.2)
    sensitivities = {
        "自筹基准中心": center,
        "发行债券并六周年还本": run(params | financing),
        "第三年初按30元假设价转股": run(params | financing | dict(convert_year=3)),
        "制造归属利润率各年少一个百分点": run(
            params | dict(margin=[m - 0.01 for m in params["margin"]])
        ),
        "联营长期现金权益仅能实现一半": run(params | dict(terminal_associate_realization=0.5)),
        "联营额外本金延后二十年回收": run(params | dict(associate_release_years=20)),
        "项目收益慢两年且半数达产": run(
            params | dict(project_profit_actual=[0, 0, 0, 0.05, 0.2, 0.5, 0.9, 1.2, 1.3, 1.35])
        ),
    }
    valuation_note = f"主法折现未来普通股实付现金和独立的持续经营终值，基准五年折现率低端10.5%、高端9.5%，稳态制造增量回报9.5%—11.5%。辅助法按现有制造与联营盈利资本化，折现必要投入及上划时滞，得到{alternative['low']:.2f}—{alternative['high']:.2f}元。"
    return_note = f"五个完整周年按税前普通股实际现金预算分配，第五年末{terminal['low']:.2f}—{terminal['high']:.2f}元来自第六至十年分配及其后持续经营利益。基准自筹扩建并维持13.098亿股，集团、母公司支付能力与法定余额同时约束派息，11月已派0.20元已扣。"
    scenario_note = "均为截至资料日每股普通股折现价值。结构弱持续压低制造利润率并增加信用损失，周期弱先占款后恢复，基准自行支付项目预算，上行加快投产和销售并承担新增资本。"
    # 发行6年后还本或第3年转股，到第10年两者都只剩原有金融债。
    for label in ("发行债券并六周年还本", "第三年初按30元假设价转股"):
        assert abs(sensitivities[label]["terminal_bridge"]["debt"] - params["debt0"]) < 1e-8
    conversion_shares = params["parent_registered_capital0"] + financing["bond"] / 30.0
    assert (
        abs(
            sensitivities["第三年初按30元假设价转股"]["terminal_bridge"]["shares"]
            - conversion_shares
        )
        < 1e-8
    )
    summary = {}
    for name, path in paths.items():
        summary[name] = {
            "end_of_year_5": round(path["year5_value_per_share"], 2),
            "distributions_first_5": [round(row["dps"], 4) for row in path["rows"][:5]],
            "year_10_terminal_pv_fraction": round(path["terminal_pv_share"], 4),
            "year_1_to_5_incremental_manufacturing_return": round(
                path["capital_return_year1_to5"], 4
            ),
            "minimum_parent_cash": round(min(r["parent_cash_budget"] for r in path["rows"]), 3),
        }
    return dict(
        symbol=data["symbol"],
        report_period=data["report_period"],
        value_range=dict(low=values["base_low"], high=values["base_high"], currency="CNY"),
        valuation_note=valuation_note,
        return_model_note=return_note,
        return_model=dict(
            schema_version=1,
            method="annual_common_equity_irr_v1",
            currency="CNY",
            model_as_of=data["cutoff"],
            base_case_distributions_per_share=money,
            base_case_terminal_equity_value_range_per_share=dict(year_5=terminal),
        ),
        scenarios=dict(currency="CNY", **values, horizon_note=scenario_note),
        opening_equity_bridge={
            k: round(params[k], 4)
            for k in (
                "revenue0",
                "cash0",
                "debt0",
                "common_book0",
                "assoc_book0",
                "parent_cash_budget0",
                "initial_parent_legal_reserve",
            )
        },
        normalized_method=alternative,
        scenario_details=summary,
        sensitivities={
            name: round(path["current_value_per_share"], 2) for name, path in sensitivities.items()
        },
        base_first_five=[
            {
                k: round(r[k], 3)
                for k in (
                    "year",
                    "revenue",
                    "operating_profit",
                    "common_earnings",
                    "normal_net_reinvestment",
                    "project_capital",
                    "project_working_capital",
                    "project_rd",
                    "fcf",
                    "associate_distribution",
                    "distribution",
                    "parent_cash_budget",
                )
            }
            for r in center["rows"][:5]
        ],
        terminal_center={k: round(v, 3) for k, v in center["terminal_bridge"].items()},
        tests=dict(
            constant_one_yuan_perpetuity=10,
            annual_cash_and_equity_rollforwards=True,
            five_and_ten_year_pv_reconcile=True,
        ),
    )


if __name__ == "__main__":
    folder = Path(__file__).resolve().parent
    inputs = json.loads((folder / "2026-Q3-input.json").read_text())
    outputs = result(inputs)
    (folder / "2026-Q3-output.json").write_text(
        json.dumps(outputs, ensure_ascii=False, indent=2) + "\n"
    )
