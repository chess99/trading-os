"use client";

import { useEffect, useMemo, useState } from "react";
import {
  currencyLabel,
  formatIrr,
  formatPrice,
  loadCatalog,
  loadQuotes,
  type Catalog,
  type GlobalLeader,
  type IndustryState,
  type Quote,
} from "../lib/research";
import { IndustryIndicators } from "./industry-indicators";
import { checkedTurnover, loadExecutionSnapshot, recentQuote } from "../lib/execution-snapshot.mjs";
import {
  CYCLE_STAGE_LABELS,
  effectiveAnnualIrr,
  isActionableCompany,
  MACRO_ALIGN_LABELS,
  PREDICTABILITY_LABELS,
  PROFIT_TREND_LABELS,
  QUALITY_LABELS,
  scenarioAsymmetry,
  TRACK_LABELS,
} from "../lib/decision-metrics.mjs";

interface SectorPlaybookProps {
  topic: string;
  label: string;
  scopeText?: string;
  indicatorPath?: string | null;
  industryState?: IndustryState | null;
}

export function SectorPlaybook({ topic, label, scopeText, industryState, indicatorPath }: SectorPlaybookProps) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [allTopic, setAllTopic] = useState("");
  const [leaders, setLeaders] = useState<GlobalLeader[]>([]);
  const [execution, setExecution] = useState<Awaited<ReturnType<typeof loadExecutionSnapshot>>>(null);
  const [quotes, setQuotes] = useState<Map<string, Quote>>(new Map());
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      loadCatalog(controller.signal),
      fetch("/data/global-benchmarks.json", { signal: controller.signal })
        .then((res) => (res.ok ? res.json() : { leaders: [] }))
        .catch(() => ({ leaders: [] })),
    ])
      .then(([cat, bench]) => {
        setCatalog(cat);
        setLeaders(Array.isArray(bench?.leaders) ? bench.leaders : []);
      })
      .catch((reason: Error) => {
        if (reason.name !== "AbortError") setError(reason.message);
      });
    return () => controller.abort();
  }, []);

  const sectorCompanies = useMemo(() => {
    if (!catalog) return [];
    return catalog.companies
      .filter((company) => isActionableCompany(company) && company.industryTopic === topic)
      .sort((a, b) => {
        const aQ = a.decisionProfile?.business_quality ?? "Z";
        const bQ = b.decisionProfile?.business_quality ?? "Z";
        return aQ.localeCompare(bQ) || a.ticker.localeCompare(b.ticker);
      });
  }, [catalog, topic]);

  const independentCompanies = useMemo(() => {
    if (!catalog) return [];
    return catalog.companies
      .filter((company) => !isActionableCompany(company) && company.display.eligible && company.industryTopic === topic)
      .sort((a, b) => a.ticker.localeCompare(b.ticker));
  }, [catalog, topic]);

  const topicEtfs = useMemo(
    () => catalog?.environment?.domesticEtfs?.sectorEtfs?.[topic] ?? [],
    [catalog, topic],
  );

  const topicLeaders = useMemo(
    () => leaders.filter((item) => item.industryTopic === topic),
    [leaders, topic],
  );

  useEffect(() => {
    if (!catalog) return;
    const tickers = [
      ...new Set([
        ...sectorCompanies.map((company) => company.ticker),
        ...topicEtfs.map((etf) => etf.ticker),
      ]),
    ];
    if (!tickers.length) return;
    const controller = new AbortController();
    loadExecutionSnapshot(controller.signal).then(data => { if (!controller.signal.aborted) setExecution(data); }).catch(() => {});
    loadQuotes(tickers, controller.signal)
      .then((rows) => setQuotes(new Map(rows.map((quote) => [quote.ticker, quote]))))
      .catch((reason: Error) => {
        if (reason.name !== "AbortError") setQuotes(new Map());
      });
    return () => controller.abort();
  }, [catalog, sectorCompanies, topicEtfs]);

  const horseRaceSummary = useMemo(() => {
    if (!sectorCompanies.length) return null;
    const actionable = sectorCompanies;
    const enriched = actionable.map((company) => {
      const latest = quotes.get(company.ticker);
      const quote = recentQuote(latest, company.quoteCurrency) ? latest : undefined;
      return {
        company,
        irr: effectiveAnnualIrr(company, quote, 5),
        asym: scenarioAsymmetry(company, quote),
      };
    });
    const bestIrr = [...enriched].filter((item) => item.irr).sort((a, b) => (b.irr?.midpoint ?? -1) - (a.irr?.midpoint ?? -1))[0];
    const bestOdds = [...enriched]
      .filter((item) => item.asym)
      .sort((a, b) => {
        const ao = a.asym?.downsideCovered ? Infinity : (a.asym?.oddsRatio ?? -1);
        const bo = b.asym?.downsideCovered ? Infinity : (b.asym?.oddsRatio ?? -1);
        if (ao === bo) return 0;
        if (ao === Infinity) return -1;
        if (bo === Infinity) return 1;
        return bo - ao;
      })[0];
    return { actionableCount: actionable.length, bestIrr, bestOdds };
  }, [sectorCompanies, quotes]);

  if (error) return <p role="alert">{error}</p>;
  if (!catalog) return <p aria-busy="true">正在装载同赛道赛马对比卡…</p>;

  return (
    <section className="sector-playbook" aria-label="赛道赛马对比卡" data-testid="sector-playbook">
      <header className="playbook-head">
        <div>
          <span className="section-eyebrow">SECTOR PLAYBOOK · {topic}</span>
          <h2>{label} · 赛道赛马对比卡</h2>
          {scopeText && <p>{scopeText}</p>}
        </div>
        {industryState && (
          <div className="playbook-state-card">
            <div className="war-tag-list">
              <span className={`decision-pill align-${industryState.macroAlignment}`}>
                {CYCLE_STAGE_LABELS[industryState.cycleStage]} · {PROFIT_TREND_LABELS[industryState.profitPoolTrend]} · {MACRO_ALIGN_LABELS[industryState.macroAlignment]}
              </span>
              {industryState.inflectionCandidate && <span className="decision-pill align-tailwind">拐点候选雷达</span>}
            </div>
            <p>{industryState.macroTransmission}</p>
            <small>关键驱动：{industryState.keyDrivers.join(" / ")}</small>
            {industryState.playbookNote && <small className="playbook-note">赛马要点：{industryState.playbookNote}</small>}
          </div>
        )}
      </header>

      {indicatorPath && <IndustryIndicators path={indicatorPath} compact />}
      <div className="playbook-meta-grid">
        <article className="playbook-subcard">
          <h3>全球产业龙头天花板参照</h3>
          {topicLeaders.length ? (
            <ul className="playbook-list">
              {topicLeaders.map((leader) => (
                <li key={leader.symbol}>
                  <strong>
                    {leader.name} ({leader.symbol})
                  </strong>
                  <span> · {leader.role}</span>
                  <p>{leader.keyEconomics}</p>
                  <small>对标启示：{leader.ceilingReference}</small>
                </li>
              ))}
            </ul>
          ) : (
            <p className="playbook-empty">当前全球 25 家龙头参照表暂无该细分子行业条目，可直接对比本赛道 A/H 核心企业。</p>
          )}
        </article>

        <article className="playbook-subcard">
          <h3>场内赛道 ETF 备选（篮子 vs 单票）</h3>
          {topicEtfs.length ? (
            <ul className="playbook-list">
              {topicEtfs.map((etf) => {
                const quote = quotes.get(etf.ticker);
                const pct = quote?.changePercent;
                const turnover = checkedTurnover(execution, { symbol: etf.symbol, quoteCurrency: "CNY" });
                return (
                  <li key={etf.symbol}>
                    <div className="war-card-top">
                      <strong>
                        <code>{etf.ticker}</code> {etf.name}
                      </strong>
                      <span>
                        {quote ? `¥${formatPrice(quote.price)}` : "—"}
                        {pct != null ? ` (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)` : ""}
                      </span>
                    </div>
                    <p>{etf.focus}</p>
                    {etf.trackedIndex && <small>跟踪指数 · {etf.trackedIndex}</small>}
                    {turnover ? <a href={turnover.source}>20 日均成交 {(turnover.amount / 1e4).toFixed(0)} 万元 · {turnover.periodEnd}</a> : <small>20 日均成交额待核</small>}
                    {etf.annualFee && /^https?:\/\//u.test(etf.annualFee.source) ? <a href={etf.annualFee.source}>管理费 {etf.annualFee.managementPct}% + 托管费 {etf.annualFee.custodyPct}%/年 · {etf.annualFee.asOf}</a> : <small>管理费与托管费待核</small>}
                    <small>{etf.note}</small>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="playbook-empty">暂无专一赛道高流动性 ETF 映射，建议以沪深300/中证A500/红利低波作为机会成本参照。</p>
          )}
        </article>
      </div>

      {horseRaceSummary && (
        <div className="playbook-conclusion">
          <strong>横向赛马即时提示：</strong>
          <span>
            首屏按商业质量展示最多 5 家。全赛道可交易重点池 {horseRaceSummary.actionableCount} 家。
            {horseRaceSummary.bestIrr && ` 税后基准 IRR 最高：${horseRaceSummary.bestIrr.company.name} (${formatIrr(horseRaceSummary.bestIrr.irr?.midpoint)})；`}
            {horseRaceSummary.bestOdds && ` 四情景赔率最优：${horseRaceSummary.bestOdds.company.name} (${horseRaceSummary.bestOdds.asym?.downsideCovered ? "覆盖周期底" : `${horseRaceSummary.bestOdds.asym?.oddsRatio.toFixed(1)}×`})。`}
          </span>
        </div>
      )}

      <div className="standards-table-scroll">
        <table className="standards-table playbook-table">
          <thead>
            <tr>
              <th>公司与交易通道</th>
              <th>轨道 / 质地 / 风险</th>
              <th>现价与基准区间</th>
              <th>模型口径与截止</th>
              <th>5年税后IRR</th>
              <th>四情景赔率</th>
              <th>预期差与核心结论</th>
              <th>拍板卡</th>
            </tr>
          </thead>
          <tbody>
            {(allTopic === topic ? sectorCompanies : sectorCompanies.slice(0, 5)).map((company) => {
              const quote = quotes.get(company.ticker);
              const irr = effectiveAnnualIrr(company, quote, 5);
              const asym = scenarioAsymmetry(company, quote);

              return (
                <tr key={company.symbol}>
                  <td>
                    <a className="research-company-link" href={`/reports/${company.ticker}`}>
                      <strong>{company.name}</strong>
                    </a>
                    <small>
                      {company.ticker} · {company.tradability?.dailyLimitLabel ?? company.market}
                    </small>
                  </td>
                  <td>
                    {TRACK_LABELS[company.track ?? "compounder"]}
                    <small>
                      {company.decisionProfile
                        ? `${QUALITY_LABELS[company.decisionProfile.business_quality]} · ${PREDICTABILITY_LABELS[company.decisionProfile.predictability]}`
                        : "待补结构化画像"}
                    </small>
                  </td>
                  <td>
                    {quote ? `${currencyLabel(company.quoteCurrency)}${formatPrice(quote.price)}` : "—"}
                    <small>
                      {company.valueRange
                        ? `${currencyLabel(company.valueRange.currency)}${formatPrice(company.valueRange.low)}–${formatPrice(company.valueRange.high)}`
                        : "暂无法估值"}
                    </small>
                  </td>
                  <td>{company.decisionProfile ? ({ dividend_dcf_v1: "分红折现", buyback_total_yield: "股东总回报", growth_terminal_matrix: "增长终值矩阵", cyclical_cost_curve: "周期成本曲线" })[company.decisionProfile.valuation_framework] : "待核"}
                    <small>{company.informationCutoff?.slice(0,10)}</small></td>
                  <td>
                    <strong>{formatIrr(irr?.midpoint)}</strong>
                    {irr?.afterTax && <small>已扣 {Math.round((irr.taxRate ?? 0.2) * 100)}% 港股通税</small>}
                  </td>
                  <td>
                    {asym ? (
                      <>
                        <strong>{asym.downsideCovered ? "覆盖周期底" : `${asym.oddsRatio.toFixed(1)}×`}</strong>
                        <small>
                          上 {asym.bullUpside >= 0 ? "+" : ""}
                          {(asym.bullUpside * 100).toFixed(0)}% / 底 {asym.cyclicalDownside >= 0 ? "+" : ""}
                          {(asym.cyclicalDownside * 100).toFixed(0)}%
                        </small>
                      </>
                    ) : company.scenarios ? (
                      <span>已建锚</span>
                    ) : (
                      <small>待补四情景</small>
                    )}
                  </td>
                  <td className="summary-cell">
                    <p>{company.decisionProfile?.variant_view ?? company.summary}</p>
                  </td>
                  <td>
                    <a href={`/reports/${company.ticker}`}>1-Page卡 →</a>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {sectorCompanies.length > 5 && <button type="button" onClick={() => setAllTopic(allTopic === topic ? "" : topic)}>{allTopic === topic ? "收起" : `查看全部 ${sectorCompanies.length} 家`}</button>}
      {independentCompanies.length > 0 && (
        <details className="ic-review-highlights">
          <summary>本赛道独立研究参照（非交易池 · {independentCompanies.length} 家）</summary>
          <ul>
            {independentCompanies.map((company) => (
              <li key={company.symbol}>
                <a className="research-company-link" href={`/reports/${company.ticker}`}>
                  <strong>{company.name} ({company.ticker})</strong>
                </a>
                <span> · {company.tradability?.dailyLimitLabel ?? company.market}：{company.summary}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {!sectorCompanies.length && (
        <div className="standards-empty">
          <strong>本赛道暂未收录现行标准已验收公司</strong>
          <p>可在全市场商业质量池筛选该行业候选后派发深研。</p>
        </div>
      )}
    </section>
  );
}
