"use client";

import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { CYCLE_STAGE_LABELS, isActionableCompany, MACRO_ALIGN_LABELS } from "../lib/decision-metrics.mjs";
import { formatDate, type Catalog } from "../lib/research";

const KEY = "trading_os_review_baseline_v1";
interface Baseline {
  savedAt: string;
  anchors: Record<string, { midpoint: number; currency: string; unit: string }>;
  stages: Record<string, string>;
}

function readBaseline() {
  try { return localStorage.getItem(KEY); } catch { return null; }
}
function subscribe(notify: () => void) {
  window.addEventListener("storage", notify);
  window.addEventListener(KEY, notify);
  return () => { window.removeEventListener("storage", notify); window.removeEventListener(KEY, notify); };
}
function parseBaseline(raw: string | null): Baseline | null {
  try {
    const v = raw && JSON.parse(raw);
    return v && typeof v.savedAt === "string" && v.anchors && v.stages ? v : null;
  } catch { return null; }
}

export function ResearchChanges({ catalog }: { catalog: Catalog }) {
  const raw = useSyncExternalStore(subscribe, readBaseline, () => null);
  const previous = useMemo(() => parseBaseline(raw), [raw]);
  const [error, setError] = useState("");
  const companies = useMemo(() => catalog.companies.filter(isActionableCompany), [catalog]);
  const industries = catalog.environment?.industryStates;
  const current = useMemo(() => {
    const anchors: Baseline["anchors"] = {};
    for (const c of companies) {
      const range = c.valueRange;
      if (c.returnModelDisplayIssue || !range || !Number.isFinite(range.high) || range.low <= 0) continue;
      anchors[c.symbol] = { midpoint: (range.low + range.high) / 2, currency: range.currency,
        unit: c.securityBasis ? c.securityBasis.unit + "/" + c.securityBasis.ordinary_shares_per_unit : c.market === "CN" ? "A股每股" : "" };
    }
    return { anchors, stages: Object.fromEntries((industries ?? []).map(i => [i.topic!, i.cycleStage])) };
  }, [companies, industries]);
  useEffect(() => {
    if (!companies.length || !industries?.length) return;
    if (!readBaseline()) {
      try {
        localStorage.setItem(KEY, JSON.stringify({ ...current, savedAt: new Date().toISOString() }));
        window.dispatchEvent(new Event(KEY));
      } catch { /* Explicit acknowledgement below also reports unavailable storage. */ }
    }
  }, [companies.length, industries?.length, current]);
  function acknowledge() {
    const next = { ...current, savedAt: new Date().toISOString() };
    try { localStorage.setItem(KEY, JSON.stringify(next)); window.dispatchEvent(new Event(KEY)); setError(""); }
    catch { setError("浏览器未能保存比较基准。"); }
  }
  const changes = companies.flatMap(company => {
    const old = previous?.anchors[company.symbol];
    const next = current.anchors[company.symbol];
    if (!next || !old || !next.unit || old.currency !== next.currency || old.unit !== next.unit || !(old.midpoint > 0)) return [];
    const delta = next.midpoint / old.midpoint - 1;
    return Math.abs(delta) > 0.15 + 1e-10 ? [{ company, delta, old, next }] : [];
  }).sort((a,b) => Math.abs(b.delta) - Math.abs(a.delta));
  const shifts = (industries ?? []).filter(i => previous?.stages[i.topic!] && previous.stages[i.topic!] !== i.cycleStage);
  const inflectionIndustries = useMemo(
    () => (industries ?? []).filter((ind) => ind.inflectionCandidate && ind.topic),
    [industries],
  );
  const recentCompanies = useMemo(
    () => [...companies].sort((a, b) => String(b.acceptedAt ?? "").localeCompare(String(a.acceptedAt ?? ""))).slice(0, 4),
    [companies],
  );
  return <>
    <p>{previous && `与本机上次已读（${new Date(previous.savedAt).toLocaleDateString("zh-CN")}）比较。`}
      {previous && !changes.length && !shifts.length && " 行业周期及可比的基准估值中点暂无超过门槛的变化。"}
      {" "}<button type="button" onClick={acknowledge}>标记本次已读</button></p>
    {error && <p role="alert">{error}</p>}
    <div className="war-delta-grid">
      {shifts.map(i => <a key={i.topic} className="war-delta-card" href={`/industries?region=cn&topic=${i.topic}&panel=playbook`}>
        <strong>{i.label} · {CYCLE_STAGE_LABELS[previous!.stages[i.topic!]]} → {CYCLE_STAGE_LABELS[i.cycleStage]}</strong>
        <p>{i.macroTransmission}</p></a>)}
      {changes.map(({company, delta, old, next}) => <a key={company.symbol} className="war-delta-card" href={`/reports/${company.ticker}`}>
        <strong>{company.name} · 基准中点 {delta > 0 ? "+" : ""}{(delta * 100).toFixed(1)}%</strong>
        <small>{next.currency} {old.midpoint.toFixed(2)} → {next.midpoint.toFixed(2)} · {company.reportPeriod}</small>
        <p>{company.reviewHighlights?.[0]?.impact ?? company.summary}</p></a>)}
    </div>
    {inflectionIndustries.length > 0 && (
      <div className="war-tag-list war-delta-industries">
        {inflectionIndustries.map((ind) => (
          <a key={ind.topic} className={`decision-pill align-${ind.macroAlignment}`} href={`/industries?region=cn&topic=${ind.topic}&panel=playbook`}>
            拐点雷达：{ind.label}（{CYCLE_STAGE_LABELS[ind.cycleStage]} · {MACRO_ALIGN_LABELS[ind.macroAlignment]}）→
          </a>
        ))}
      </div>
    )}
    {recentCompanies.length > 0 && (
      <details open={!changes.length && !shifts.length}>
        <summary>近期已验收重点公司速览（{recentCompanies.length} 家）</summary>
        <div className="war-delta-grid">
          {recentCompanies.map((company) => (
            <a key={company.symbol} className="war-delta-card" href={`/reports/${company.ticker}`}>
              <div className="war-card-top">
                <strong>{company.name} ({company.ticker})</strong>
                <span>{company.reportPeriod} · 验收 {formatDate(company.acceptedAt)}</span>
              </div>
              <p>{company.summary}</p>
            </a>
          ))}
        </div>
      </details>
    )}
  </>;
}
