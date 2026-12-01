"use client";
/* eslint-disable @next/next/no-html-link-for-pages */

import { useMemo, useState, useSyncExternalStore } from "react";
import {
  currencyLabel,
  formatDate,
  formatIrr,
  formatPrice,
  type Catalog,
  type CrossAssetEtf,
  type Quote,
} from "../lib/research";
import {
  analyzePortfolioExposure,
  classifyWarRoomBuckets,
  CYCLE_STAGE_LABELS,
  ETF_CATEGORY_LABELS,
  MACRO_ALIGN_LABELS,
  QUALITY_LABELS,
  TRACK_LABELS,
} from "../lib/decision-metrics.mjs";

const PORTFOLIO_STORAGE_KEY = "trading_os_private_portfolio_v1";
const PORTFOLIO_EVENT = "trading-os-portfolio-change";

interface LocalHolding {
  symbol: string;
  weightPct: number;
}

function subscribePortfolio(callback: () => void) {
  window.addEventListener("storage", callback);
  window.addEventListener(PORTFOLIO_EVENT, callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener(PORTFOLIO_EVENT, callback);
  };
}

function getPortfolioSnapshot() {
  try {
    return window.localStorage.getItem(PORTFOLIO_STORAGE_KEY) ?? "[]";
  } catch {
    return "[]";
  }
}

function getPortfolioServerSnapshot() {
  return "[]";
}

function parseHoldings(raw: string): LocalHolding[] {
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item) => item && typeof item.symbol === "string" && typeof item.weightPct === "number" && item.weightPct > 0,
    );
  } catch {
    return [];
  }
}

interface WarRoomPanelProps {
  catalog: Catalog;
  quotes: Map<string, Quote>;
  quoteAt: string | null;
  quoteRefreshing: boolean;
  onRefreshQuotes: () => void;
  onOpenCurrentTable: (lens?: string) => void;
}

const ZONE_LABELS: Record<string, string> = {
  below_structural_bear: "低于结构受损底",
  below_cyclical_bear: "进入周期底安全区",
  below_base: "低于合理区间下沿",
  in_base: "处于合理区间内",
  above_base: "高于合理区间",
  above_bull: "涨破乐观锚点 · 留意止盈",
};

const SAMPLE_HOLDINGS: LocalHolding[] = [
  { symbol: "CN:000333", weightPct: 25 },
  { symbol: "CN:000651", weightPct: 15 },
  { symbol: "HK:00700", weightPct: 20 },
  { symbol: "CN:688608", weightPct: 15 },
  { symbol: "CN:513100", weightPct: 15 },
  { symbol: "CN:518880", weightPct: 10 },
];

export function WarRoomPanel({
  catalog,
  quotes,
  quoteAt,
  quoteRefreshing,
  onRefreshQuotes,
  onOpenCurrentTable,
}: WarRoomPanelProps) {
  const rawHoldings = useSyncExternalStore(
    subscribePortfolio,
    getPortfolioSnapshot,
    getPortfolioServerSnapshot,
  );
  const holdings = useMemo(() => parseHoldings(rawHoldings), [rawHoldings]);
  const [portfolioOpen, setPortfolioOpen] = useState(false);
  const [draftSymbol, setDraftSymbol] = useState("");
  const [draftWeight, setDraftWeight] = useState("10");
  const [importText, setImportText] = useState("");
  const [importVisible, setImportVisible] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [hkdCnyRateInput, setHkdCnyRateInput] = useState("0.92");
  const [activeEtfCategory, setActiveEtfCategory] = useState<string>("all");

  function persistHoldings(next: LocalHolding[]) {
    try {
      window.localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(next));
      window.dispatchEvent(new Event(PORTFOLIO_EVENT));
    } catch {
      // Ignore storage quota errors.
    }
  }

  const hkdCnyRate = useMemo(() => {
    const num = Number.parseFloat(hkdCnyRateInput);
    return Number.isFinite(num) && num > 0.5 && num < 1.5 ? num : null;
  }, [hkdCnyRateInput]);

  const domesticEtfs = catalog.environment?.domesticEtfs ?? null;
  const ahPairs = useMemo(() => catalog.environment?.ahPairs ?? [], [catalog.environment?.ahPairs]);
  const sectorEtfs = domesticEtfs?.sectorEtfs ?? {};
  const crossAssetBenchmarks = useMemo(
    () => domesticEtfs?.crossAssetBenchmarks ?? [],
    [domesticEtfs],
  );

  const companiesBySymbol = useMemo(
    () => new Map(catalog.companies.map((company) => [company.symbol, company])),
    [catalog.companies],
  );

  const etfsBySymbol = useMemo(
    () => new Map<string, CrossAssetEtf>(crossAssetBenchmarks.map((etf) => [etf.symbol, etf])),
    [crossAssetBenchmarks],
  );

  const buckets = useMemo(
    () => classifyWarRoomBuckets(catalog.companies, quotes, ahPairs, hkdCnyRate),
    [catalog.companies, quotes, ahPairs, hkdCnyRate],
  );

  const portfolioAnalysis = useMemo(
    () => analyzePortfolioExposure(holdings, companiesBySymbol, etfsBySymbol, quotes),
    [holdings, companiesBySymbol, etfsBySymbol, quotes],
  );

  const deltaFeed = useMemo(() => {
    const qualified = catalog.companies.filter((company) => company.display.eligible);
    const missingScenariosCount = qualified.filter((company) => !company.scenarios).length;
    const independentCount = qualified.filter((company) => !company.inQualityPool).length;
    const recentCompanies = [...qualified]
      .sort((a, b) => String(b.acceptedAt ?? "").localeCompare(String(a.acceptedAt ?? "")))
      .slice(0, 6);
    const inflectionIndustries = [
      ...new Map(
        qualified
          .filter((company) => company.industryState?.inflectionCandidate && company.industryTopic)
          .map((company) => [company.industryTopic!, company.industryState!]),
      ).values(),
    ];
    return { qualifiedCount: qualified.length, missingScenariosCount, independentCount, recentCompanies, inflectionIndustries };
  }, [catalog.companies]);

  const filteredEtfs = useMemo(
    () =>
      activeEtfCategory === "all"
        ? crossAssetBenchmarks
        : crossAssetBenchmarks.filter((etf) => etf.category === activeEtfCategory),
    [crossAssetBenchmarks, activeEtfCategory],
  );

  function addHolding() {
    const raw = draftSymbol.trim().toUpperCase();
    const weight = Number.parseFloat(draftWeight);
    if (!raw || !Number.isFinite(weight) || weight <= 0) return;
    const normalized = raw.includes(":")
      ? raw
      : /^\d{6}$/u.test(raw)
        ? `CN:${raw}`
        : /^\d{5}$/u.test(raw)
          ? `HK:${raw}`
          : raw;
    const existing = holdings.find((item) => item.symbol === normalized);
    const next = existing
      ? holdings.map((item) => (item.symbol === normalized ? { ...item, weightPct: weight } : item))
      : [...holdings, { symbol: normalized, weightPct: weight }];
    persistHoldings(next);
    setDraftSymbol("");
  }

  function removeHolding(symbol: string) {
    persistHoldings(holdings.filter((item) => item.symbol !== symbol));
  }

  function importHoldingsJson() {
    setImportError(null);
    try {
      const parsed = JSON.parse(importText);
      if (!Array.isArray(parsed)) throw new Error("请输入持仓 JSON 数组");
      const valid = parsed
        .filter((item) => item && typeof item.symbol === "string" && Number.isFinite(Number(item.weightPct)) && Number(item.weightPct) > 0)
        .map((item) => ({ symbol: String(item.symbol).trim().toUpperCase(), weightPct: Number(item.weightPct) }));
      if (!valid.length) throw new Error("未识别到有效持仓条目");
      persistHoldings(valid);
      setImportVisible(false);
      setImportText("");
    } catch (error) {
      setImportError(error instanceof Error ? error.message : "JSON 格式错误");
    }
  }

  const macroRegime = catalog.environment?.macroRegime;
  const benchmarks = catalog.environment?.marketBenchmarks?.benchmarks ?? [];

  return (
    <div className="war-room" data-testid="war-room-panel">
      {/* Top status bar */}
      <div className="war-room-bar">
        <div className="war-room-bar-meta">
          <strong>投资总监作战台 · {catalog.standard.label}</strong>
          <span>
            可交易重点池 {deltaFeed.qualifiedCount - deltaFeed.independentCount} 家 · 独立研究 {deltaFeed.independentCount} 家 · 实时报价 {formatDate(quoteAt, true)}
          </span>
        </div>
        <div className="war-room-bar-actions">
          <button type="button" disabled={quoteRefreshing} onClick={onRefreshQuotes}>
            {quoteRefreshing ? "刷新报价中…" : "刷新实时行情"}
          </button>
          <a href="/data/decision-index.json" download>
            AI 决策索引 ↓
          </a>
          <button type="button" className="war-link-btn" onClick={() => onOpenCurrentTable("all")}>
            全表检索 →
          </button>
        </div>
      </div>

      {/* Layer 1.1: Cross-asset opportunity cost thermometer */}
      <section className="war-section" aria-label="跨资产机会成本温度计">
        <header className="war-section-head">
          <div>
            <h2>1. 跨资产机会成本温度计</h2>
            <p>{macroRegime?.regimeSummary ?? "先锚定宽基股债利差、美股 QDII 溢价与防守利率资产，再决定权益仓位。"}</p>
          </div>
          <a href="/macro">完整宏观与宽基估值 →</a>
        </header>

        {benchmarks.length > 0 && (
          <div className="war-benchmark-grid">
            {benchmarks.map((bm) => (
              <article key={bm.id} className="war-benchmark-card">
                <div className="war-card-top">
                  <strong>{bm.name}</strong>
                  <span className="war-tag">{bm.market}</span>
                </div>
                <div className="war-benchmark-metrics">
                  <span>PE {bm.pe != null ? `${bm.pe.toFixed(1)}×` : "—"}</span>
                  <span>
                    ERP {bm.erpPct != null ? `${bm.erpPct >= 0 ? "+" : ""}${bm.erpPct.toFixed(2)}%` : "—"}
                  </span>
                  {bm.bondYield10yPct != null && <span>10Y债 {bm.bondYield10yPct.toFixed(2)}%</span>}
                  {bm.cape != null && <span>CAPE {bm.cape.toFixed(1)}</span>}
                </div>
                <small>{bm.note}</small>
              </article>
            ))}
          </div>
        )}

        {crossAssetBenchmarks.length > 0 && (
          <div className="war-etf-strip">
            <div className="war-etf-tabs" role="group" aria-label="境内可投ETF分类">
              <button
                type="button"
                aria-pressed={activeEtfCategory === "all"}
                onClick={() => setActiveEtfCategory("all")}
              >
                全部工具 {crossAssetBenchmarks.length}
              </button>
              {Object.entries(ETF_CATEGORY_LABELS).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  aria-pressed={activeEtfCategory === id}
                  onClick={() => setActiveEtfCategory(id)}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="war-etf-grid">
              {filteredEtfs.map((etf) => {
                const quote = quotes.get(etf.ticker);
                const pct = quote?.changePercent;
                return (
                  <div key={etf.symbol} className="war-etf-card" title={etf.checkNote}>
                    <div className="war-card-top">
                      <code>{etf.ticker}</code>
                      <span className={pct == null ? "" : pct >= 0 ? "is-up" : "is-down"}>
                        {quote ? `¥${formatPrice(quote.price)}` : "—"}
                        {pct != null ? ` (${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)` : ""}
                      </span>
                    </div>
                    <strong>{etf.name}</strong>
                    <small>
                      {etf.role} · {etf.currencyExposure}
                    </small>
                  </div>
                );
              })}
            </div>
          </div>
        )}
      </section>

      {/* Layer 1.2: Local private portfolio lens */}
      <section className="war-section war-portfolio-card" aria-label="我的实盘持仓体检">
        <header className="war-section-head">
          <div>
            <h2>2. 我的实盘持仓体检（纯本地浏览器存储，不进 Git）</h2>
            <p>
              {holdings.length
                ? `当前已录入 ${holdings.length} 只持仓（权重合计 ${portfolioAnalysis.totalWeight.toFixed(0)}%）：A股 ${portfolioAnalysis.byBucket.CN.toFixed(0)}% · 港股通 ${portfolioAnalysis.byBucket.HK.toFixed(0)}% · ETF/防守 ${portfolioAnalysis.byBucket.ETF_QDII.toFixed(0)}%`
                : "录入你的实盘或拟建仓组合，即时穿透隐性共同宏观敞口（exposure_tags）与四情景水位警报。"}
            </p>
          </div>
          <div className="war-portfolio-actions">
            {!holdings.length && (
              <button
                type="button"
                onClick={() => {
                  persistHoldings(SAMPLE_HOLDINGS);
                  setPortfolioOpen(true);
                }}
              >
                载入示例组合
              </button>
            )}
            <button type="button" onClick={() => setPortfolioOpen((prev) => !prev)}>
              {portfolioOpen ? "收起编辑" : holdings.length ? "编辑持仓" : "录入持仓"}
            </button>
          </div>
        </header>

        {portfolioOpen && (
          <div className="war-portfolio-editor">
            <div className="war-portfolio-form">
              <input
                list="war-room-symbols"
                aria-label="持仓证券代码"
                placeholder="输入代码如 000333 / HK-00700 / 513100"
                value={draftSymbol}
                onChange={(event) => setDraftSymbol(event.target.value)}
              />
              <datalist id="war-room-symbols">
                {catalog.companies
                  .filter((company) => company.display.eligible)
                  .map((company) => (
                    <option key={company.symbol} value={company.symbol}>
                      {company.name} ({company.ticker})
                    </option>
                  ))}
                {crossAssetBenchmarks.map((etf) => (
                  <option key={etf.symbol} value={etf.symbol}>
                    {etf.name} ({etf.ticker})
                  </option>
                ))}
              </datalist>
              <input
                type="number"
                min="1"
                max="100"
                step="1"
                aria-label="持仓权重百分比"
                placeholder="权重%"
                value={draftWeight}
                onChange={(event) => setDraftWeight(event.target.value)}
              />
              <button type="button" onClick={addHolding}>
                添加/更新
              </button>
              <button type="button" onClick={() => setImportVisible((prev) => !prev)}>
                导入JSON
              </button>
              {holdings.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    navigator.clipboard?.writeText(JSON.stringify(holdings, null, 2)).catch(() => {});
                  }}
                >
                  复制JSON
                </button>
              )}
              {holdings.length > 0 && (
                <button type="button" onClick={() => persistHoldings([])}>
                  清空
                </button>
              )}
            </div>
            {importVisible && (
              <div className="war-import-box">
                <textarea
                  rows={3}
                  aria-label="粘贴持仓 JSON"
                  placeholder='[{"symbol":"CN:000333","weightPct":30},{"symbol":"HK:00700","weightPct":25}]'
                  value={importText}
                  onChange={(event) => setImportText(event.target.value)}
                />
                <button type="button" onClick={importHoldingsJson}>
                  确认导入
                </button>
                {importError && <span role="alert">{importError}</span>}
              </div>
            )}
          </div>
        )}

        {holdings.length > 0 && (
          <div className="war-portfolio-body">
            <div className="war-exposure-grid">
              <div>
                <h3>隐性共同风险敞口穿透（权重 ≥30% 高亮预警）</h3>
                <div className="war-tag-list">
                  {portfolioAnalysis.exposureTags.slice(0, 10).map((item) => (
                    <span
                      key={item.tag}
                      className={`war-exposure-pill${item.warning ? " is-warn" : ""}`}
                      title={item.symbols.join("、")}
                    >
                      {item.tag} · {item.weightPct.toFixed(0)}% ({item.symbols.length})
                    </span>
                  ))}
                </div>
              </div>
              <div>
                <h3>行业主题集中度</h3>
                <div className="war-tag-list">
                  {portfolioAnalysis.industryConcentrations.slice(0, 6).map((item) => (
                    <span
                      key={item.topic}
                      className={`war-exposure-pill${item.warning ? " is-warn" : ""}`}
                      title={item.symbols.join("、")}
                    >
                      {item.label} · {item.weightPct.toFixed(0)}%
                    </span>
                  ))}
                </div>
              </div>
            </div>
            <div className="standards-table-scroll">
              <table className="standards-table war-portfolio-table">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>归一化权重</th>
                    <th>现价 / 水位</th>
                    <th>5年税后IRR</th>
                    <th>核心改判红线（Kill-Switch）</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {portfolioAnalysis.rows.map((row) => (
                    <tr key={row.symbol}>
                      <td>
                        {row.ticker ? (
                          <a className="research-company-link" href={`/reports/${row.ticker}`}>
                            <strong>{row.name}</strong>
                          </a>
                        ) : (
                          <strong>{row.name}</strong>
                        )}
                        <small>{row.symbol}</small>
                      </td>
                      <td>
                        {row.normalizedPct.toFixed(1)}%
                        <small>原填 {row.weightPct}%</small>
                      </td>
                      <td>
                        {row.price != null ? formatPrice(row.price) : "—"}
                        {row.zone && (
                          <small className={row.zone === "above_bull" ? "is-warn-text" : ""}>
                            {ZONE_LABELS[row.zone] ?? row.zone}
                          </small>
                        )}
                      </td>
                      <td>{row.irr != null ? formatIrr(row.irr) : "—"}</td>
                      <td className="summary-cell">
                        {row.thesisBreakers.length ? row.thesisBreakers[0] : row.kind === "etf" ? "参考指数估值与IOPV溢价" : "暂无结构化改判红线"}
                      </td>
                      <td>
                        <button type="button" className="war-remove-btn" onClick={() => removeHolding(row.symbol)}>
                          移除
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>

      {/* Layer 1.3: Three hitting-zone buckets */}
      <section className="war-section" aria-label="三类击球区行动清单">
        <header className="war-section-head">
          <div>
            <h2>3. 进入击球区候选清单（已自动剔除不可买标的）</h2>
            <p>直接展示可交易重点池中的核心防御、产业拐点高赔率与 A/H 税后比价线索，点击直达 1-Page 投委会拍板卡。</p>
          </div>
        </header>

        <div className="war-buckets-grid">
          {/* Bucket A: Core Defense */}
          <article className="war-bucket-col" data-testid="bucket-core-defense">
            <div className="war-bucket-head">
              <h3>底仓复利击球区</h3>
              <button type="button" className="war-link-btn" onClick={() => onOpenCurrentTable("core_defense")}>
                在全表筛选 →
              </button>
            </div>
            <div className="war-bucket-list">
              {buckets.coreDefense.map(({ company, price, asym, irr }) => (
                <a key={company.symbol} className="war-idea-card" href={`/reports/${company.ticker}`}>
                  <div className="war-card-top">
                    <strong>{company.name}</strong>
                    <span className="war-badge">
                      {company.tradability?.dailyLimitLabel ?? company.market}
                      {company.decisionProfile ? ` · ${QUALITY_LABELS[company.decisionProfile.business_quality]}` : ""}
                    </span>
                  </div>
                  <div className="war-idea-nums">
                    <span>
                      现价 {currencyLabel(company.quoteCurrency)}
                      {formatPrice(price)}
                    </span>
                    <span>
                      区间 {company.valueRange ? `${formatPrice(company.valueRange.low)}–${formatPrice(company.valueRange.high)}` : "—"}
                    </span>
                    <strong>
                      {irr?.afterTax ? "税后IRR " : "IRR "}
                      {formatIrr(irr?.midpoint)}
                    </strong>
                    {asym && (
                      <span>
                        {asym.downsideCovered ? "已覆周期底" : `赔率 ${asym.oddsRatio.toFixed(1)}×`}
                      </span>
                    )}
                  </div>
                  <p>{company.decisionProfile?.variant_view ?? company.summary}</p>
                </a>
              ))}
            </div>
          </article>

          {/* Bucket B: Inflection Odds */}
          <article className="war-bucket-col" data-testid="bucket-inflection-odds">
            <div className="war-bucket-head">
              <h3>产业拐点高赔率区</h3>
              <button type="button" className="war-link-btn" onClick={() => onOpenCurrentTable("inflection_odds")}>
                在全表筛选 →
              </button>
            </div>
            <div className="war-bucket-list">
              {buckets.inflectionOdds.map(({ company, price, asym, irr }) => {
                const topicEtfs = company.industryTopic ? sectorEtfs[company.industryTopic] ?? [] : [];
                return (
                  <div key={company.symbol} className="war-idea-card">
                    <div className="war-card-top">
                      <a className="research-company-link" href={`/reports/${company.ticker}`}>
                        <strong>{company.name}</strong>
                      </a>
                      <span className="war-badge">
                        {TRACK_LABELS[company.track ?? "compounder"]}
                        {company.industryState ? ` · ${CYCLE_STAGE_LABELS[company.industryState.cycleStage]}` : ""}
                      </span>
                    </div>
                    <div className="war-idea-nums">
                      <span>
                        现价 {currencyLabel(company.quoteCurrency)}
                        {formatPrice(price)}
                      </span>
                      <strong>
                        {asym ? (asym.downsideCovered ? "覆盖周期底" : `赔率 ${asym.oddsRatio.toFixed(1)}×`) : "四情景待补"}
                      </strong>
                      <span>
                        {irr?.afterTax ? "税后IRR " : "IRR "}
                        {formatIrr(irr?.midpoint)}
                      </span>
                    </div>
                    <p>{company.decisionProfile?.variant_view ?? company.summary}</p>
                    <div className="war-idea-foot">
                      {company.industryTopic && (
                        <a href={`/industries?topic=${company.industryTopic}&region=cn&panel=playbook`}>
                          赛道赛马 →
                        </a>
                      )}
                      {topicEtfs.length > 0 && (
                        <span>
                          篮子备选：{topicEtfs[0].ticker} {topicEtfs[0].name}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </article>

          {/* Bucket C: A/H Southbound Parity */}
          <article className="war-bucket-col" data-testid="bucket-ah-parity">
            <div className="war-bucket-head">
              <h3>A/H 同股税后比价</h3>
              <label className="war-rate-input">
                HKD/CNY
                <input
                  type="number"
                  step="0.01"
                  min="0.7"
                  max="1.2"
                  aria-label="港币兑人民币参考汇率"
                  value={hkdCnyRateInput}
                  onChange={(event) => setHkdCnyRateInput(event.target.value)}
                />
              </label>
            </div>
            <div className="war-bucket-list">
              {buckets.ahComparisons.slice(0, 8).map((item) => (
                <div key={item.pair.issuer} className="war-idea-card">
                  <div className="war-card-top">
                    <strong>{item.pair.name}</strong>
                    <span className={`war-badge${item.preferredSide === "H" ? " is-h" : item.preferredSide === "A" ? " is-a" : ""}`}>
                      {item.preferredSide === "H"
                        ? `H股税后占优 (+${((item.irrSpread ?? 0) * 100).toFixed(1)}%)`
                        : item.preferredSide === "A"
                          ? `A股税后占优 (+${(Math.abs(item.irrSpread ?? 0) * 100).toFixed(1)}%)`
                          : "税后IRR接近"}
                    </span>
                  </div>
                  <div className="war-idea-nums">
                    <a href={`/reports/${item.aCompany.ticker}`}>
                      A ¥{formatPrice(item.aPrice)} ({formatIrr(item.aIrr)})
                    </a>
                    <a href={`/reports/${item.hCompany.ticker}`}>
                      H HK${formatPrice(item.hPrice)} (税后 {formatIrr(item.hAfterTaxIrr)})
                    </a>
                  </div>
                  <small>
                    港股通扣红利税 {Math.round((item.taxRate ?? 0.2) * 100)}%
                    {item.haDiscountPct != null
                      ? ` · H/A 折溢价 ${item.haDiscountPct >= 0 ? "+" : ""}${(item.haDiscountPct * 100).toFixed(1)}%`
                      : ""}
                  </small>
                </div>
              ))}
            </div>
          </article>
        </div>
      </section>

      {/* Layer 1.4: Delta Feed & Coverage Gaps */}
      <section className="war-section" aria-label="近期研究增量与底座缺口">
        <header className="war-section-head">
          <div>
            <h2>4. 近期研究增量流（Delta Feed）</h2>
            <p>
              当前合格研究 {deltaFeed.qualifiedCount} 家：其中 {deltaFeed.qualifiedCount - deltaFeed.missingScenariosCount} 家已建四情景锚点，
              <strong>{deltaFeed.missingScenariosCount} 家待补四情景</strong>（待派研究完善）；另有 {deltaFeed.independentCount} 份独立研究在研报库单独存档。
            </p>
          </div>
          <a href="/reports">进入研报库 →</a>
        </header>

        {deltaFeed.inflectionIndustries.length > 0 && (
          <div className="war-tag-list war-delta-industries">
            {deltaFeed.inflectionIndustries.map((ind) => (
              <a
                key={ind.topic}
                className={`decision-pill align-${ind.macroAlignment}`}
                href={`/industries?topic=${ind.topic}&region=cn&panel=playbook`}
              >
                拐点雷达：{ind.label}（{CYCLE_STAGE_LABELS[ind.cycleStage]} · {MACRO_ALIGN_LABELS[ind.macroAlignment]}）→
              </a>
            ))}
          </div>
        )}

        <div className="war-delta-grid">
          {deltaFeed.recentCompanies.map((company) => {
            const firstReview = company.reviewHighlights?.[0];
            return (
              <a key={company.symbol} className="war-delta-card" href={`/reports/${company.ticker}`}>
                <div className="war-card-top">
                  <strong>
                    {company.name} ({company.ticker})
                  </strong>
                  <span>
                    {company.reportPeriod} · 验收 {formatDate(company.acceptedAt)}
                  </span>
                </div>
                <p>{company.summary}</p>
                {firstReview && (
                  <small>
                    复盘变动：{firstReview.change}（{firstReview.impact}）
                  </small>
                )}
              </a>
            );
          })}
        </div>
      </section>
    </div>
  );
}
