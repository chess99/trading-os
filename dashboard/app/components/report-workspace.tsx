"use client";
import { useEffect, useMemo, useState } from "react";
import { loadCatalog, loadQuotes, formatDate, formatIrr, formatPrice, returnIrr, STATUS_META,
  EQUITY_MARKET_LABELS, currencyLabel, type Catalog, type Company, type Quote, type ReportVersion } from "../lib/research";
import { CYCLE_STAGE_LABELS, LIQUIDITY_TIER_LABELS, MACRO_ALIGN_LABELS, QUALITY_LABELS, TRACK_LABELS,
  hasCompleteScenarios, scenarioAsymmetry, scenarioRulerPositions, southboundAfterTaxIrr } from "../lib/decision-metrics.mjs";
import { checkedEvents, checkedTurnover, loadExecutionSnapshot } from "../lib/execution-snapshot.mjs";
import { matchingQuoteCurrency } from "../lib/market-quotes.mjs";
import { readingContext } from "../lib/display-policy.mjs";
import { loadPublicationDirectory, type PublicationDirectory } from "../lib/publications";
import { researchHeadings, researchLinkDefinitions } from "../lib/research-headings.mjs";
import { ResearchMarkdown } from "./research-markdown";
import "../standards.css";

type Scope = "quality_pool" | "independent" | "all_standard";
function matchesScope(company: Company, scope: Scope) {
  if (!company.reports.length) return false;
  if (scope === "independent") return !company.inQualityPool && !!company.basisReportPath && !!company.standardId;
  return scope === "all_standard" || company.inQualityPool;
}
const AUDIT_SECTION_RE = /权益桥|母子资金|法医|审计|复算|来源|模型输入/u;

function splitAuditSections(markdown: string, headings: ReturnType<typeof researchHeadings>) {
  const lines = markdown.split(/\r?\n/u);
  const definitions = researchLinkDefinitions(markdown);
  const starts = [0, ...headings.filter(h => h.depth === 2 && h.line > 1).map(h => h.line - 1)];
  return starts.map((start, index) => {
    const end = starts[index + 1] ?? lines.length;
    const entries = headings.filter(h => h.line > start && h.line <= end);
    const title = entries.find(h => h.line === start + 1 && h.depth === 2)?.label ?? "";
    return { title, body: lines.slice(start, end).join("\n") + (definitions ? "\n\n" + definitions : ""), isAudit: AUDIT_SECTION_RE.test(title),
      headings: entries.map(h => ({ ...h, line: h.line - start })) };
  });
}

export function ReportWorkspace({ initialTicker }: { initialTicker?: string }) {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [publications, setPublications] = useState<PublicationDirectory>({ documents: [], companyReportPaths: [] });
  const [plannedAmount, setPlannedAmount] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [scope, setScope] = useState<Scope>(initialTicker ? "all_standard" : "quality_pool");
  const [selectedTicker, setSelectedTicker] = useState(initialTicker ?? "");
  const [version, setVersion] = useState<string | null>(null);
  const [market, setMarket] = useState("all");
  const [query, setQuery] = useState("");
  const [mode, setReadingMode] = useState<"full" | "concise" | null>(null);
  const [execution, setExecution] = useState<Awaited<ReturnType<typeof loadExecutionSnapshot>>>(null);
  const [content, setContent] = useState<{ path: string; body: string } | null>(null);
  const [bodyError, setBodyError] = useState<{ path: string; message: string } | null>(null);
  const [quoteSnapshot, setQuoteSnapshot] = useState<{ ticker: string; quote: Quote } | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    loadPublicationDirectory(controller.signal).then(setPublications).catch(() => { /* Unverified cross-report links stay disabled. */ });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    loadCatalog(controller.signal).then((data) => {
      const params = new URLSearchParams(window.location.search);
      const requestedVersion = params.get("version");
      const requestedScope = params.get("scope");
      setCatalog(data); setVersion(requestedVersion);
      if (!initialTicker && (requestedScope === "quality_pool" || requestedScope === "independent" || requestedScope === "all_standard")) {
        setScope(requestedScope);
      }
      if (!initialTicker) {
        const scope = requestedScope === "independent" || requestedScope === "all_standard" ? requestedScope : "quality_pool";
        const rows = data.companies.filter((company) => matchesScope(company, scope));
        setSelectedTicker(rows.sort((a, b) => a.ticker.localeCompare(b.ticker))[0]?.ticker ?? "");
      }
    }).catch((e: Error) => { if (e.name !== "AbortError") setError(e.message); });
    return () => controller.abort();
  }, [initialTicker]);
  const selected = useMemo(() => catalog?.companies.find((company) => company.ticker === selectedTicker && (market === "all" || company.market === market)) ?? null, [catalog, selectedTicker, market]);
  const context = readingContext(selected, version) as { report: ReportVersion | null; live: boolean; historical: boolean };
  const readingMode = mode ?? (context.live ? "concise" : "full");
  const path = context.report?.path ?? "";
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    fetch(path, { signal: controller.signal }).then((response) => {
      if (!response.ok) throw new Error("所选研报暂时不可用；没有回退到其他周期。");
      return response.text();
    }).then((body) => { setContent({ path, body }); setBodyError(null); })
      .catch((e: Error) => { if (e.name !== "AbortError") setBodyError({ path, message: e.message }); });
    return () => controller.abort();
  }, [path]);
  useEffect(() => {
    if (!selected || !context.live) return;
    const controller = new AbortController();
    const ticker = selected.ticker;
    loadExecutionSnapshot(controller.signal).then(data => { if (!controller.signal.aborted) setExecution(data); }).catch(() => {});
    loadQuotes([ticker], controller.signal).then((quotes) => setQuoteSnapshot(quotes[0] ? { ticker, quote: quotes[0] } : null))
      .catch((e: Error) => { if (e.name !== "AbortError") setQuoteSnapshot(null); });
    return () => controller.abort();
  }, [selected, context.live]);
  const markdown = content?.path === path ? content.body : "";
  const quote = context.live && quoteSnapshot?.ticker === selectedTicker ? quoteSnapshot.quote : undefined;
  const asym = context.live && selected ? scenarioAsymmetry(selected, quote) : null;
  const baseIrr = context.live && selected ? returnIrr(selected, quote, 5) : null;
  const afterTax = context.live && selected ? southboundAfterTaxIrr(selected, quote, 5) : null;
  const ruler = context.live && selected?.scenarios ? scenarioRulerPositions(selected.scenarios, matchingQuoteCurrency(quote, selected.scenarios.currency) ? quote?.price : null) : null;
  const turnover = selected && context.live ? checkedTurnover(execution, selected) : null;
  const events = selected && context.live ? checkedEvents(execution, selected) : [];
  const headings = useMemo(() => researchHeadings(markdown), [markdown]);
  const conciseSections = useMemo(() => (readingMode === "concise" && markdown ? splitAuditSections(markdown, headings) : []), [readingMode, markdown, headings]);
  const toc = headings.filter((heading) => heading.depth === 2 || heading.depth === 3);
  const rows = (catalog?.companies ?? []).filter((company) => matchesScope(company, scope) && (market === "all" || company.market === market))
    .filter((company) => [company.name, company.ticker, company.industry].join(" ").toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => a.ticker.localeCompare(b.ticker));
  const independentCount = useMemo(() => (catalog?.companies ?? []).filter((company) => matchesScope(company, "independent")).length, [catalog]);
  function choose(company: Company) {
    setPlannedAmount(""); setSelectedTicker(company.ticker); setVersion(null); setQuoteSnapshot(null);
    window.history.replaceState({}, "", `/reports/${company.ticker}`);
  }
  if (error) return <main className="standards-workspace"><h1>研报库</h1><p role="alert">{error}</p></main>;
  return <main className="standards-workspace standards-reader">
    <aside className="standards-library"><h1>研报库</h1><p>每个财报周期保留一份完整研究，同周期重写直接更新原文件。</p>
      <label>市场<select aria-label="研报市场" disabled={!catalog} value={market} onChange={(e) => { setMarket(e.target.value); setSelectedTicker(""); setVersion(null); setQuoteSnapshot(null); }}>{Object.entries(EQUITY_MARKET_LABELS).map(([id,label]) => <option key={id} value={id}>{label}</option>)}</select></label>
      <label>公司范围<select aria-label="研报公司范围" disabled={!catalog} value={scope} onChange={(event) => { const next = event.target.value as Scope; setScope(next); if (selected && !matchesScope(selected, next)) { setSelectedTicker(""); setVersion(null); setQuoteSnapshot(null); window.history.replaceState({}, "", `/reports?scope=${next}`); } }}><option value="quality_pool">重点跟踪池 · {catalog?.scope.count ?? "—"}家</option><option value="independent">独立研究与非池 · {independentCount}家</option><option value="all_standard">全部归档</option></select></label>
      <input aria-label="搜索研报" placeholder="公司、代码、行业" value={query} onChange={(event) => setQuery(event.target.value)} />
      <p>{rows.length} 家有研究报告</p>
      {catalog && !rows.length && <p>该范围尚无已完成研报。</p>}
      <div className="standards-library-list">{rows.map((company) => <button key={company.symbol} aria-pressed={selectedTicker === company.ticker} onClick={() => choose(company)}><strong>{company.name}</strong><small>{company.ticker} · {company.industry}{!company.inQualityPool ? " · 独立研究" : ""}</small><span>最新 {company.latestReportPeriod}{company.reportUpdatedAt ? ` · 更新 ${formatDate(company.reportUpdatedAt)}` : ""} · 共 {company.reports.length} 个周期</span></button>)}</div>
    </aside>
    <section className="standards-reading" aria-label="所选报告">
      {selected ? <><header><span className="section-eyebrow">{context.live ? "1-PAGE IC MEMO · CURRENT STANDARD" : "RESEARCH ARCHIVE"}</span><h2>{selected.name}</h2>
        {context.report ? <><p className="standards-meta">研究周期 {context.report.period}{context.report.periodEnd ? ` · 财务期末 ${context.report.periodEnd}` : ""} · 资料截止 {formatDate(context.report.informationCutoff)} · {context.report.standardLabel}</p>
          {context.report.sourcePath === selected.basisReportPath && <p className="standards-meta">报告更新 {formatDate(selected.reportUpdatedAt, true)} · 完成入库 {formatDate(context.report.acceptedAt, true)}</p>}</> : <p>{selected.reports.length ? "该研究周期不存在" : "尚无已完成研报"}</p>}
        {context.live && <div className="standards-reader-price ic-memo-card" data-testid="live-research-panel">
          <div className="ic-memo-top">
            <span>{STATUS_META[selected.status].label}</span>
            <strong>现价 {currencyLabel(quote?.currency ?? selected.quoteCurrency)}{formatPrice(quote?.price)}</strong>
            {selected.valueRange && <span>基准区间 {currencyLabel(selected.valueRange.currency)}{formatPrice(selected.valueRange.low)}–{formatPrice(selected.valueRange.high)}</span>}
            {baseIrr?.midpoint != null && <strong>5年基准IRR {formatIrr(baseIrr.midpoint)}</strong>}
            {afterTax?.irr?.midpoint != null && <strong>港股通税后({Math.round(afterTax.taxRate * 100)}%) ≈ {formatIrr(afterTax.irr.midpoint)}</strong>}
            <span>行情 {formatDate(quote?.quoteAt, true)}</span>
          </div>

          <p className="ic-memo-summary">{selected.summary}</p>
          {selected.decisionProfile?.variant_view && (
            <p className="ic-variant-view"><strong>核心预期差：</strong>{selected.decisionProfile.variant_view}</p>
          )}

          {selected.scenarios && ruler && (
            <div className="ic-scenario-ruler" data-testid="scenario-price-ruler">
              <div className="ic-ruler-head">
                <strong>{hasCompleteScenarios(selected.scenarios) ? "四情景价格尺" : "已建条件情景"}（{currencyLabel(selected.scenarios.currency)}）</strong>
                {asym && (
                  <strong>
                    {asym.downsideCovered ? "现价已覆盖周期底" : `赔率 ${asym.oddsRatio.toFixed(1)}×`}
                    （乐观 {asym.bullUpside >= 0 ? "+" : ""}{(asym.bullUpside * 100).toFixed(0)}% / 周期底 {asym.cyclicalDownside >= 0 ? "+" : ""}{(asym.cyclicalDownside * 100).toFixed(0)}%）
                  </strong>
                )}
              </div>
              {!hasCompleteScenarios(selected.scenarios) && <p>{selected.scenarios.horizon_note}</p>}
              <div className="ic-ruler-track" aria-hidden="true">
                {ruler.baseLowPct != null && ruler.baseHighPct != null && (
                  <div className="ic-ruler-base-band" style={{ left: `${ruler.baseLowPct}%`, width: `${Math.max(2, ruler.baseHighPct - ruler.baseLowPct)}%` }} />
                )}
                {ruler.structuralBearPct != null && <span className="ic-ruler-dot is-struct" style={{ left: `${ruler.structuralBearPct}%` }} title={`结构不利 ${formatPrice(selected.scenarios.structural_bear)}`} />}
                {ruler.cyclicalBearPct != null && <span className="ic-ruler-dot is-cyc" style={{ left: `${ruler.cyclicalBearPct}%` }} title={`周期底 ${formatPrice(selected.scenarios.cyclical_bear)}`} />}
                {ruler.bullPct != null && <span className="ic-ruler-dot is-bull" style={{ left: `${ruler.bullPct}%` }} title={`乐观 ${formatPrice(selected.scenarios.bull)}`} />}
                {ruler.pricePct != null && <span className="ic-ruler-price-pin" style={{ left: `${ruler.pricePct}%` }} title={`现价 ${formatPrice(quote?.price)}`}>现</span>}
              </div>
              <div className="ic-ruler-labels">
                <span>结构底 {formatPrice(selected.scenarios.structural_bear)}</span>
                <span>周期底 {formatPrice(selected.scenarios.cyclical_bear)}</span>
                <span>基准 {formatPrice(selected.scenarios.base_low)}–{formatPrice(selected.scenarios.base_high)}</span>
                <span>乐观 {formatPrice(selected.scenarios.bull)}</span>
              </div>
            </div>
          )}

          <div className="decision-live-meta">
            <span>轨道：{TRACK_LABELS[selected.track ?? "compounder"]}</span>
            {selected.tradability && <span className={selected.tradability.eligible ? "" : "is-warn-text"}>交易通道：{selected.tradability.dailyLimitLabel}</span>}
            {!selected.inQualityPool && <span className="is-warn-text">归属：独立研究（不进交易池）</span>}
            {selected.industryState && (
              <a href={`/industries?topic=${selected.industryTopic}&region=cn&panel=playbook`}>
                行业坐标：{CYCLE_STAGE_LABELS[selected.industryState.cycleStage]} · {MACRO_ALIGN_LABELS[selected.industryState.macroAlignment]} →
              </a>
            )}
            {selected.decisionProfile && <span>质量评级：{QUALITY_LABELS[selected.decisionProfile.business_quality]}</span>}
            {selected.ahBridge?.southboundUnavailableOn && <span>港股独立研究 · 截至 {selected.ahBridge.southboundUnavailableOn} 无法通过港股通买入</span>}
            {selected.ahBridge?.southboundDividendTaxRate != null && (
              <span title={selected.ahBridge.taxNote}>
                港股通红利税 {Math.round(selected.ahBridge.southboundDividendTaxRate * 100)}%
                {selected.ahBridge.pairSymbol && (
                  <> · 对照 <a href={`/reports/${selected.ahBridge.pairSymbol.startsWith("CN:") ? selected.ahBridge.pairSymbol.slice(3) : selected.ahBridge.pairSymbol.replace(":", "-")}`}>{selected.ahBridge.pairSymbol}</a></>
                )}
              </span>
            )}
            {turnover ? <a href={turnover.source}>20 日均成交额 {(turnover.amount / 1e4).toFixed(0)} 万 {turnover.currency} · 截至 {turnover.periodEnd}</a> : <span>20 日均成交额待核</span>}
            {selected.decisionProfile?.execution_notes?.southbound_inclusion_risk === "watch" && <span className="is-warn-text">研究提示港股通调出风险</span>}
            {selected.decisionProfile?.execution_notes?.liquidity_tier && (
              <span>流动性：{LIQUIDITY_TIER_LABELS[selected.decisionProfile.execution_notes.liquidity_tier]}</span>
            )}
            {selected.decisionProfile?.execution_notes?.unlock_or_overhang_note && (
              <span>筹码提示：{selected.decisionProfile.execution_notes.unlock_or_overhang_note}</span>
            )}
          </div>

          {turnover && turnover.amount > 0 && <details className="ic-review-highlights">
            <summary>测算计划成交金额</summary>
            <label>金额（万 {turnover.currency}） <input type="number" min="0" value={plannedAmount} onChange={event => setPlannedAmount(event.target.value)} /></label>
            {Number(plannedAmount) > 0 && <p>占 20 日均成交额 {formatIrr(Number(plannedAmount) * 1e4 / turnover.amount)}。按日均成交额的 10% 参与测算，约需 {Math.ceil(Number(plannedAmount) * 1e4 / (turnover.amount * .1))} 个交易日。</p>}
          </details>}
          <details className="ic-review-highlights"><summary>公告与未来六个月交易日历（{events.length} 条已核实）</summary>
            {events.length ? events.map(event => <p key={event.date + event.note}><a href={event.source}>{event.date} · {event.note}</a></p>) : <p>当前缺少已核实的公告或事件记录。</p>}
          </details>
          {selected.decisionProfile?.thesis_breakers?.length ? (
            <div className="ic-kill-switches">
              <strong>置顶改判条件（Kill-Switch）</strong>
              <ul className="decision-live-breakers">
                {selected.decisionProfile.thesis_breakers.map((item) => <li key={item}>{item}</li>)}
              </ul>
            </div>
          ) : null}

          {selected.reviewHighlights?.length ? (
            <details className="ic-review-highlights">
              <summary>前次假设复盘摘要（{selected.reviewHighlights.length} 项）</summary>
              <ul>
                {selected.reviewHighlights.map((item, idx) => (
                  <li key={`${item.previous}-${idx}`}>
                    <strong>{item.previous}</strong> → 实际：{item.actual}；判断：{item.change}（估值影响：{item.impact}）
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
        </div>}
        <div className="ic-toolbar-row">
          {selected.reports.length > 0 && <label>研究周期<select aria-label="研究周期" value={context.report?.period ?? ""} onChange={(event) => { setVersion(event.target.value); setQuoteSnapshot(null); window.history.replaceState({}, "", `/reports/${selected.ticker}?version=${event.target.value}`); }}>
            {!context.report && <option value="" disabled>选择研究周期</option>}{selected.reports.map((report) => <option key={report.sourcePath} value={report.period}>{report.period} · {report.standardLabel}{report.sourcePath === selected.basisReportPath ? " · 状态依据" : ""}</option>)}</select></label>}
          {markdown && (
            <div className="ic-reading-mode" role="group" aria-label="研报阅读层次">
              <button type="button" aria-pressed={readingMode === "full"} onClick={() => setReadingMode("full")}>完整研报</button>
              <button type="button" aria-pressed={readingMode === "concise"} onClick={() => setReadingMode("concise")}>精简决策视图（折叠审计底稿）</button>
            </div>
          )}
        </div>
      </header>
      {context.historical && <div className="standards-history-note" data-testid="historical-notice"><strong>历史研究周期</strong><p>本报告保留该周期最后一次完整研究，不加载现价、不参与现行结果排序。</p></div>}
      {!context.report ? <div className="standards-empty"><strong>{selected.reports.length ? "所选研究周期不存在" : "尚无已完成研报"}</strong></div>
        : bodyError?.path === path ? <p role="alert">{bodyError.message}</p>
          : !markdown ? <p aria-busy="true">正在读取所选报告…</p>
            : readingMode === "concise" && conciseSections.length ? (
              <article className="markdown-document" data-testid="concise-report-body">
                {conciseSections.map((section, idx) =>
                  section.isAudit ? (
                    <details key={`${section.title}-${idx}`} className="ic-audit-details">
                      <summary>展开审计底稿：{section.title}</summary>
                      <ResearchMarkdown markdown={section.body} sourcePath={context.report!.sourcePath} headings={section.headings} links={publications} />
                    </details>
                  ) : (
                    <ResearchMarkdown key={`${section.title}-${idx}`} markdown={section.body} sourcePath={context.report!.sourcePath} headings={section.headings} links={publications} />
                  ),
                )}
              </article>
            ) : <article className="markdown-document"><ResearchMarkdown markdown={markdown} sourcePath={context.report.sourcePath} headings={headings} links={publications} /></article>}
      </> : <div className="standards-empty"><h2>{catalog ? "从左侧选择报告" : "正在读取研报库…"}</h2></div>}
    </section>
    <aside className="standards-toc"><h3>本期目录</h3><nav aria-label="本期目录">{toc.map((item, index) => <a key={`${item.id}-${index}`} href={`#${item.id}`} style={{ paddingLeft: item.depth === 3 ? 12 : 0 }}>{item.label}</a>)}</nav></aside>
  </main>;
}
