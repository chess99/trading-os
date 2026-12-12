"use client";

import { checkedEvents, checkedTurnover, recentQuote, fundExecution, observedFx, DEFAULT_IRR_HURDLE, loadExecutionSnapshot } from "../lib/execution-snapshot.mjs";
import { ResearchChanges } from "./research-changes";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import {
  currencyLabel,
  dashboardFunds,
  formatDate,
  formatIrr,
  formatPrice,
  type Catalog,
  type Quote,
} from "../lib/research";
import {
  analyzePortfolioExposure,
  classifyWarRoomBuckets,
  CYCLE_STAGE_LABELS,
  ETF_CATEGORY_LABELS,
  hurdleEntryPrice,
  QUALITY_LABELS,
  isActionableCompany,
  hasCompleteScenarios,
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

const WATCH_KEY = "trading_os_private_watchlist_v1";
function getWatchSnapshot() {
  try { return localStorage.getItem(WATCH_KEY) ?? ""; } catch { return ""; }
}
function emptyWatch() { return ""; }

function getPortfolioServerSnapshot() {
  return "[]";
}

function holdingSymbol(value: unknown) {
  if (typeof value !== "string") return null;
  const raw = value.trim().toUpperCase();
  if (/^(?:CN[:-])?\d{6}$/u.test(raw)) return "CN:" + raw.slice(-6);
  if (/^(?:HK[:-])?\d{5}$/u.test(raw)) return "HK:" + raw.slice(-5);
  return null;
}

function parseHoldings(raw: string): LocalHolding[] {
  try {
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    const weights = new Map<string, number>();
    for (const item of parsed) {
      if (typeof item?.symbol !== "string" || !Number.isFinite(item.weightPct) || item.weightPct <= 0) continue;
      const symbol = holdingSymbol(item.symbol) ?? item.symbol;
      weights.set(symbol, (weights.get(symbol) ?? 0) + item.weightPct);
    }
    return [...weights].map(([symbol, weightPct]) => ({ symbol, weightPct }));
  } catch {
    return [];
  }
}

interface WarRoomPanelProps {
  catalog: Catalog;
  quotes: Map<string, Quote>;
  snapshot: Awaited<ReturnType<typeof loadExecutionSnapshot>>;
  quoteAt: string | null;
  quoteRefreshing: boolean;
  onRefreshQuotes: () => void;
  onOpenCurrentTable: (lens?: string) => void;
  onNeedUniverse?: () => void;
}

const ZONE_LABELS: Record<string, string> = {
  below_structural_bear: "低于结构受损底",
  below_cyclical_bear: "低于周期底锚点",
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
  snapshot,
  quoteAt,
  quoteRefreshing,
  onRefreshQuotes,
  onOpenCurrentTable,
  onNeedUniverse,
}: WarRoomPanelProps) {
  const rawHoldings = useSyncExternalStore(
    subscribePortfolio,
    getPortfolioSnapshot,
    getPortfolioServerSnapshot,
  );
  const holdings = useMemo(() => parseHoldings(rawHoldings), [rawHoldings]);
  const watch = useSyncExternalStore(subscribePortfolio, getWatchSnapshot, emptyWatch);
  const [watchDraft, setWatchDraft] = useState("");
  const [watchError, setWatchError] = useState("");
  function saveWatch(value: string) {
    const entries = value.trim().split(/[，,、\s]+/u).filter(Boolean).map(holdingSymbol);
    if (entries.some(symbol => !symbol)) { setWatchError("请输入有效的 A 股、港股或境内基金代码。"); return; }
    try {
      localStorage.setItem(WATCH_KEY, [...new Set(entries)].join(","));
      window.dispatchEvent(new Event(PORTFOLIO_EVENT));
      setWatchError(""); setWatchDraft("");
    } catch { setWatchError("浏览器未能保存观察池。"); }
  }
  const [portfolioOpen, setPortfolioOpen] = useState(false);
  const [draftSymbol, setDraftSymbol] = useState("");
  const [draftWeight, setDraftWeight] = useState("10");
  const [importText, setImportText] = useState("");
  const [importVisible, setImportVisible] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [hkdCnyRateInput, setHkdCnyRateInput] = useState<string | null>(null);
  const [requireTurnover, setRequireTurnover] = useState(false);
  const [referenceSymbol, setReferenceSymbol] = useState("");
  const [hurdlePct, setHurdlePct] = useState(String(DEFAULT_IRR_HURDLE * 100));
  const [holdingError, setHoldingError] = useState("");
  const [activeEtfCategory, setActiveEtfCategory] = useState<string>("all");

  function persistHoldings(next: LocalHolding[]) {
    try {
      window.localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(next));
      window.dispatchEvent(new Event(PORTFOLIO_EVENT));
    } catch {
      setHoldingError("浏览器未能保存持仓，请检查本地存储权限。");
    }
  }

  const fx = observedFx(snapshot);
  const effectiveFxInput = hkdCnyRateInput ?? (fx ? String(fx.value) : "0.92");
  const hkdCnyRate = effectiveFxInput.trim() && Number(effectiveFxInput) > 0 ? Number(effectiveFxInput) : null;
  const manualHurdle = hurdlePct.trim() && Number(hurdlePct) >= 0 ? Number(hurdlePct) / 100 : Infinity;

  const domesticEtfs = catalog.environment?.domesticEtfs ?? null;
  const ahPairs = useMemo(() => catalog.environment?.ahPairs ?? [], [catalog.environment?.ahPairs]);
  const sectorEtfs = domesticEtfs?.sectorEtfs ?? {};
  const crossAssetBenchmarks = useMemo(
    () => dashboardFunds(catalog.environment),
    [catalog.environment],
  );

  const companiesBySymbol = useMemo(
    () => new Map(catalog.companies.map((company) => [company.symbol, company])),
    [catalog.companies],
  );

  const etfsBySymbol = useMemo(() => {
    const etfs = new Map<string, { name: string; category: string; trackedIndex: string }>();
    for (const [topic, funds] of Object.entries(domesticEtfs?.sectorEtfs ?? {})) {
      for (const fund of funds) etfs.set(fund.symbol, { name: fund.name, category: "sector", trackedIndex: fund.focus || topic });
    }
    for (const fund of catalog.environment?.qdiiCatalog?.etfs ?? []) {
      etfs.set(fund.symbol, { ...fund, category: "global_qdii" });
    }
    for (const fund of crossAssetBenchmarks) etfs.set(fund.symbol, fund);
    return etfs;
  }, [crossAssetBenchmarks, domesticEtfs, catalog.environment]);

  useEffect(() => {
    if (!onNeedUniverse) return;
    const watchSymbols = watch.split(",").filter(Boolean);
    const needed = [...holdings.map((item) => item.symbol), ...watchSymbols];
    if (needed.some((symbol) => !companiesBySymbol.has(symbol) && !etfsBySymbol.has(symbol))) {
      onNeedUniverse();
    }
  }, [holdings, watch, companiesBySymbol, etfsBySymbol, onNeedUniverse]);

  const portfolioAnalysis = useMemo(
    () => analyzePortfolioExposure(holdings, companiesBySymbol, etfsBySymbol, quotes),
    [holdings, companiesBySymbol, etfsBySymbol, quotes],
  );

  const comparableHoldings = portfolioAnalysis.rows.filter(row => {
    const company = companiesBySymbol.get(row.symbol);
    return company && row.irr != null && recentQuote(quotes.get(company.ticker), company.quoteCurrency);
  });
  const reference = comparableHoldings.find(row => row.symbol === referenceSymbol);
  const hurdle = referenceSymbol ? Number(reference?.irr ?? Infinity) : manualHurdle;
  const buckets = useMemo(
    () => classifyWarRoomBuckets(catalog.companies, quotes, ahPairs, hkdCnyRate, { snapshot, hurdle, requireTurnover }),
    [catalog.companies, quotes, ahPairs, hkdCnyRate, snapshot, hurdle, requireTurnover],
  );

  const deltaFeed = useMemo(() => {
    const qualified = catalog.companies.filter((company) => company.display.eligible);
    const missingScenariosCount = qualified.filter((company) => !hasCompleteScenarios(company.scenarios)).length;
    const independentCount = qualified.filter((company) => !company.inQualityPool).length;
    return { qualifiedCount: qualified.length, actionable: qualified.filter(isActionableCompany).length, missingScenariosCount, independentCount };
  }, [catalog.companies]);

  const noticeSources = new Set<string>();
  const notices = Object.keys(snapshot?.securities ?? {}).flatMap(symbol => {
    const company = companiesBySymbol.get(symbol);
    if (!company || !isActionableCompany(company)) return [];
    return checkedEvents(snapshot, company).flatMap(event => {
      if (event.kind !== "notice") return [];
      const key = company.issuer + "|" + event.source;
      if (noticeSources.has(key)) return [];
      noticeSources.add(key);
      return [{ company, event }];
    });
  }).sort((a, b) => Date.parse(b.event.publishedAt) - Date.parse(a.event.publishedAt));

  const filteredEtfs = useMemo(
    () =>
      activeEtfCategory === "all"
        ? crossAssetBenchmarks
        : crossAssetBenchmarks.filter((etf) => etf.category === activeEtfCategory),
    [crossAssetBenchmarks, activeEtfCategory],
  );

  const crossBorder = crossAssetBenchmarks.filter(fund => ["hk_connect", "global_qdii"].includes(fund.category));
  const fundChecks = crossBorder.map(fund => ({ fund, ...fundExecution(snapshot, fund.symbol, quotes.get(fund.ticker)) }));
  const fundAlerts = fundChecks.filter(row => (row.premium != null && row.premium > .02) || (row.quota && row.quota.status !== "open"));
  function addHolding() {
    const raw = draftSymbol.trim().toUpperCase();
    const weight = Number.parseFloat(draftWeight);
    const normalized = holdingSymbol(raw);
    if (!normalized || !Number.isFinite(weight) || weight <= 0 || weight > 100) {
      setHoldingError("请输入 A 股、港股或境内基金代码和有效的组合权重。"); return;
    }
    const existing = holdings.find((item) => item.symbol === normalized);
    const next = existing
      ? holdings.map((item) => (item.symbol === normalized ? { ...item, weightPct: weight } : item))
      : [...holdings, { symbol: normalized, weightPct: weight }];
    if (next.reduce((sum, item) => sum + item.weightPct, 0) > 100.000001) {
      setHoldingError("持仓权重合计超过 100%，请调整后保存。"); return;
    }
    setHoldingError("");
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
      const valid: LocalHolding[] = [];
      for (const item of parsed) {
        const symbol = holdingSymbol(item?.symbol);
        if (!symbol || !Number.isFinite(item.weightPct) || item.weightPct <= 0 || valid.some(row => row.symbol === symbol)) {
          throw new Error("请检查证券代码、重复记录和权重。");
        }
        valid.push({ symbol, weightPct: item.weightPct });
      }
      if (!valid.length || valid.reduce((sum, item) => sum + item.weightPct, 0) > 100.000001) throw new Error("请输入非空组合，权重合计最多 100%。");
      setHoldingError("");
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
            可参与筛选 {deltaFeed.actionable} 家 · 独立研究 {deltaFeed.independentCount} 家 · 实时报价 {formatDate(quoteAt, true)}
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
            <h2>跨资产机会成本</h2>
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
                <small>估值截至 {bm.observedOn ?? catalog.environment?.marketBenchmarks?.asOf} · {bm.note}</small>
              </article>
            ))}
          </div>
        )}

        {crossBorder.length > 0 && <div className="war-fund-checks">
          <small>跨境基金 {crossBorder.length} 只 · 同刻 IOPV 已核 {fundChecks.filter(row => row.iopv).length} 只 · 当日申购状态已核 {fundChecks.filter(row => row.quota).length} 只</small>
          {fundAlerts.map(row => <p key={row.fund.symbol} className="is-warn-text">{row.fund.name} · {row.premium != null && row.premium > .02 && `溢价 ${formatIrr(row.premium)} `}{row.quota?.status === "limited" ? `申购限额 ${row.quota.limit}` : row.quota?.status === "suspended" ? "暂停申购" : ""}</p>)}
        </div>}
        {crossAssetBenchmarks.length > 0 && (
          <details className="war-etf-strip"><summary>境内可投基金与跨境申购状态（{crossAssetBenchmarks.length} 只）</summary>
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
                const turnover = checkedTurnover(snapshot, { symbol: etf.symbol, quoteCurrency: "CNY" });
                const { premium, iopv, quota, level } = fundExecution(snapshot, etf.symbol, quote);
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
                    {etf.annualFee && <a href={etf.annualFee.source}>管理费 {etf.annualFee.managementPct}% + 托管费 {etf.annualFee.custodyPct}%/年</a>}
                    {turnover && <small>20 日均成交 {(turnover.amount / 1e8).toFixed(2)} 亿元</small>}
                    {(etf.category === "global_qdii" || etf.category === "hk_connect") && <>
                      <span className={`fund-status status-${level}`}>{{ high: "高溢价或暂停申购", watch: "留意溢价或限购", normal: "折溢价与申购已核", pending: "盘中资料待核" }[level]}</span>
                      {iopv ? <a className={premium! > 0.02 ? "is-warn-text" : ""} href={iopv.source}>IOPV 折溢价 {formatIrr(premium)} · {formatDate(iopv.observedAt, true)}</a> : <small>当日同刻 IOPV 待核</small>}
                      {quota ? <a className={quota.status === "open" ? "" : "is-warn-text"} href={quota.source}>{quota.channel === "etf_primary" ? "一级申购" : "场外申购"} · {quota.status === "open" ? "开放" : quota.status === "limited" ? quota.limit : "暂停"}</a> : <small>当日申购状态待核</small>}
                    </>}
                    <small>
                      {etf.role} · {etf.currencyExposure}
                    </small>
                  </div>
                );
              })}
            </div>
          </details>
        )}
      </section>

      {/* Layer 1.2: Local private portfolio lens */}
      <section className="war-section war-portfolio-card" aria-label="我的实盘持仓体检">
        <header className="war-section-head">
          <div>
            <h2>我的实盘持仓体检</h2>
            <p>
              {holdings.length
                ? `当前已录入 ${holdings.length} 只持仓（权重合计 ${portfolioAnalysis.totalWeight.toFixed(0)}%）：A股 ${portfolioAnalysis.byBucket.CN.toFixed(0)}% · 港股 ${portfolioAnalysis.byBucket.HK.toFixed(0)}% · ETF/防守 ${portfolioAnalysis.byBucket.ETF_QDII.toFixed(0)}% · 其他 ${portfolioAnalysis.byBucket.OTHER.toFixed(0)}% · ${portfolioAnalysis.totalWeight <= 100 ? `未录入 ${(100 - portfolioAnalysis.totalWeight).toFixed(1)}%` : "合计超过 100%，请核对权重"}`
                : "按总资产权重录入持仓，查看共同敞口、估值和改判信号。持仓仅保存在本机浏览器。"}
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
            {holdingError && <p role="alert">{holdingError}</p>}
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
                <h3>隐性共同风险敞口穿透（≥30% 高亮）</h3>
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
            {portfolioAnalysis.rows.filter(row => row.zone === "above_bull").map(row => <p className="is-warn-text" key={row.symbol}>{row.name} · 现价越过乐观锚点</p>)}
            {portfolioAnalysis.rows.flatMap(row => checkedEvents(snapshot, companiesBySymbol.get(row.symbol) ?? {symbol: row.symbol})
              .filter(event => event.kind === "breaker").map(event => <p key={row.symbol + event.note}><a className="is-warn-text" href={event.source}>{row.name} · {event.status === "triggered" ? "触及" : "逼近"}改判条件 · {event.note}</a></p>))}
            <details><summary>持仓明细与交易日历（{portfolioAnalysis.rows.length}）</summary>
            <div className="standards-table-scroll">
              <table className="standards-table war-portfolio-table">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>占总资产</th>
                    <th>现价 / 水位</th>
                    <th>5年税后IRR</th>
                    <th>改判条件与公告</th>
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
                        {row.weightPct.toFixed(1)}%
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
                        {checkedEvents(snapshot, companiesBySymbol.get(row.symbol) ?? { symbol: row.symbol }).map(event =>
                          <p key={event.date + event.note}><a href={event.source}>{event.date} · {event.kind === "notice" ? "期后公告" : event.kind === "calendar" ? "日历" : event.status === "triggered" ? "触及改判条件" : "逼近改判条件"} · {event.note}</a></p>)}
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
            </div></details>
          </div>
        )}
        <details className="ic-review-highlights">
          <summary>我的观察池（{watch ? watch.split(",").length : 0}）</summary>
          <p>观察标的仅保存在本机，权重不计入持仓。</p>
          <div className="war-portfolio-form"><input aria-label="观察证券代码" placeholder="可用逗号分隔多个代码" value={watchDraft} onChange={e => setWatchDraft(e.target.value)} />
            <button type="button" onClick={() => saveWatch([watch, watchDraft].filter(Boolean).join(","))}>加入观察</button></div>
          {watchError && <p role="alert">{watchError}</p>}
          {watch.split(",").filter(Boolean).map(symbol => {
            const company = companiesBySymbol.get(symbol);
            return <p key={symbol}>{company?.reports.length ? <a href={`/reports/${company.ticker}`}>{company.name} · {symbol}</a> : etfsBySymbol.get(symbol)?.name ?? symbol}
              {" "}{company && !company.inQualityPool ? "独立研究" : ""}
              {" "}<button type="button" onClick={() => saveWatch(watch.split(",").filter(key => key !== symbol).join(","))}>移出观察</button></p>;
          })}
        </details>
      </section>

      {/* Layer 1.3: Three hitting-zone buckets */}
      <section className="war-section" aria-label="三类击球区行动清单">
        <header className="war-section-head">
          <div>
            <h2>击球区行动清单</h2>
            <p>三栏合计最多 10 项；已核成交额低于 500 万本币自动过滤。{buckets.pendingLiquidity.length > 0 && `当前有 ${buckets.pendingLiquidity.length} 只入围证券的 20 日均成交额待核。`}</p>
          </div>
          <label className="war-rate-input">
            <input type="checkbox" checked={requireTurnover} onChange={(event) => setRequireTurnover(event.target.checked)} />
            仅看已核成交额 ≥ 500 万
          </label>
        </header>

        <div className="war-buckets-grid">
          {/* Bucket A: Core Defense */}
          <article className="war-bucket-col" data-testid="bucket-core-defense">
            <div className="war-bucket-head">
              <h3>底仓复利击球区</h3>
              <div className="war-bucket-links">
                <button type="button" className="war-link-btn" onClick={() => onOpenCurrentTable("core_defense")}>
                  在全表筛选 →
                </button>
                <button type="button" className="war-link-btn" onClick={() => onOpenCurrentTable("a_grade_watch")}>
                  A 级基准观察 →
                </button>
              </div>
            </div>
            <div className="war-bucket-list">
              {(comparableHoldings.length > 0 || referenceSymbol) && <label>回报基准 <select value={referenceSymbol} onChange={e => setReferenceSymbol(e.target.value)}>
                <option value="">自定门槛</option>
                {referenceSymbol && !reference && <option value={referenceSymbol}>所选持仓回报待核</option>}
                {comparableHoldings.map(row => <option key={row.symbol} value={row.symbol}>{row.name} · {formatIrr(row.irr)}</option>)}
              </select></label>}
              {!referenceSymbol && <label>5 年基准 IRR 门槛（%） <input aria-label="底仓 IRR 门槛" type="number" min="0" max="100" step="0.5" value={hurdlePct} onChange={e => setHurdlePct(e.target.value)} /></label>}
              {!buckets.coreDefense.length && <p>暂无满足 A 级质地、高于结构底且低于基准下沿及回报门槛的标的。</p>}
              {buckets.coreDefense.map(({ company, quote, price, asym, irr, turnoverPending }) => {
                const entry = Number.isFinite(hurdle) ? hurdleEntryPrice(company, hurdle, { quote }) : null;
                return (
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
                    {entry && (
                      <span title="固定本模型5年分配与终值反推的门槛买价（未重算终值隐含折现率）">
                        门槛价 {currencyLabel(entry.currency)}{formatPrice(entry.midpoint)}
                      </span>
                    )}
                    <strong>
                      {irr?.afterTax ? "税后IRR " : "IRR "}
                      {formatIrr(irr?.midpoint)}
                    </strong>
                    {asym && (
                      <span>
                        {asym.downsideCovered ? "已覆周期底" : `赔率 ${asym.oddsRatio.toFixed(1)}×`}
                      </span>
                    )}
                    {turnoverPending && <span className="war-tag">成交额待核</span>}
                  </div>
                  {irr && reference?.irr != null && <small>相对{reference.name} {((irr.midpoint - reference.irr) * 100).toFixed(1)} 个百分点</small>}
                  <p>{company.decisionProfile?.variant_view ?? company.summary}</p>
                </a>
                );
              })}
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
              {!buckets.inflectionOdds.length && <p>暂无通过交易体检且四情景赔率超过 3 倍的拐点标的。</p>}
              {buckets.inflectionOdds.map(({ company, quote, price, asym, irr, turnoverPending }) => {
                const topicEtfs = company.industryTopic ? sectorEtfs[company.industryTopic] ?? [] : [];
                const entry = Number.isFinite(hurdle) ? hurdleEntryPrice(company, hurdle, { quote }) : null;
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
                      {entry && (
                        <span title="固定本模型5年分配与终值反推的门槛买价（未重算终值隐含折现率）">
                          门槛价 {currencyLabel(entry.currency)}{formatPrice(entry.midpoint)}
                        </span>
                      )}
                      <strong>
                        {asym ? (asym.downsideCovered ? "覆盖周期底" : `赔率 ${asym.oddsRatio.toFixed(1)}×`) : "四情景待补"}
                      </strong>
                      <span>
                        {irr?.afterTax ? "税后IRR " : "IRR "}
                        {formatIrr(irr?.midpoint)}
                      </span>
                      {turnoverPending && <span className="war-tag">成交额待核</span>}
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
                          {company.decisionProfile?.predictability === "low" ? "单股可预见性低，优先比较篮子" : "篮子备选"} · {topicEtfs[0].ticker} {topicEtfs[0].name}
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
                  min="0.0001"
                  placeholder={fx ? String(fx.value) : "0.92"}
                  aria-label="港币兑人民币参考汇率"
                  value={effectiveFxInput}
                  onChange={(event) => setHkdCnyRateInput(event.target.value)}
                />
              </label>
            </div>
            <div className="war-bucket-list">
              <small>沿用 A 股每股现金流，近 3 日两地报价，H 股仅对分红扣税。回报差门槛 0.5 个百分点，未计换仓成本。</small>
              {fx && hkdCnyRateInput == null ? <a href={fx.source}>日参考汇率 {fx.value} · {formatDate(fx.observedAt, true)}</a> : hkdCnyRateInput == null ? <small>当前使用参考汇率 0.92（可直接在右上修改）</small> : null}
              {!buckets.ahComparisons.length && <p>{hkdCnyRate != null && hkdCnyRate > 0 ? "暂无满足当前门槛与回报差要求的配对。" : "输入港币兑人民币汇率后比较两地回报。"}</p>}
              {buckets.ahComparisons.map((item) => (
                <div key={item.pair.issuer} className="war-idea-card">
                  <div className="war-card-top">
                    <strong>{item.pair.name}</strong>
                    <span className={`war-badge${item.preferredSide === "H" ? " is-h" : item.preferredSide === "A" ? " is-a" : ""}`}>
                      {item.preferredSide === "H"
                        ? `H股税后占优 (+${((item.irrSpread ?? 0) * 100).toFixed(1)} 个百分点)`
                        : item.preferredSide === "A"
                          ? `A股税后占优 (+${(Math.abs(item.irrSpread ?? 0) * 100).toFixed(1)} 个百分点)`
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
                    {item.turnoverPending && <span className="war-tag">成交额待核</span>}
                  </div>
                  <small>
                    港股通扣红利税 {Math.round(item.taxRate * 100)}%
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
            <h2>上次已读后的研究变化</h2>
            <p>
              当前合格研究 {deltaFeed.qualifiedCount} 家：其中 {deltaFeed.qualifiedCount - deltaFeed.missingScenariosCount} 家已建四情景锚点，
              <strong>{deltaFeed.missingScenariosCount} 家待补四情景</strong>。合格研究中含 {deltaFeed.independentCount} 份独立研究。
            </p>
          </div>
          <a href="/data/research-gaps.json" download>下载投研补件清单</a>
        </header>

        {notices.slice(0, 6).map(({company, event}) => <div className="war-delta-card" key={company.symbol + event.source}>
          <strong><a href={`/reports/${company.ticker}`}>{company.name}</a> · 期后公告</strong>
          <p>{event.note}</p><small><a href={event.source}>公告原文 · {formatDate(event.publishedAt, true)}</a></small>
        </div>)}
        <ResearchChanges catalog={catalog} />
      </section>
    </div>
  );
}
