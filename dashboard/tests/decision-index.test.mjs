import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { currentResults } from "../app/lib/display-policy.mjs";
import { calculateIrrRange } from "../app/lib/irr.mjs";
import {
  analyzePortfolioExposure,
  classifyWarRoomBuckets,
  effectiveAnnualIrr,
  hurdleEntryPrice,
  isActionableCompany,
  matchesDecisionLens,
  priceValuationZone,
  scenarioAsymmetry,
  scenarioRulerPositions,
  southboundAfterTaxIrr,
} from "../app/lib/decision-metrics.mjs";
import { compareResearchMapRows } from "../app/lib/opportunity-sort.mjs";
import { buildResearchData, deriveTradability, extractReviewHighlights, projectCompany } from "../scripts/build-research-data.mjs";
import { validateRegistry } from "../scripts/lib/research-standards.mjs";
import { loadPublications } from "../scripts/lib/publications.mjs";

function makeQualifiedCompany(overrides = {}) {
  return {
    symbol: "HK:00700",
    ticker: "HK-00700",
    market: "HK",
    quoteCurrency: "HKD",
    status: "covered",
    universeStatus: "active",
    inQualityPool: true,
    tradability: { eligible: true },
    qualityTier: "core_moat",
    track: "compounder",
    updatedAt: "2026-11-20T10:00:00+08:00",
    informationCutoff: "2026-11-20T10:00:00+08:00",
    display: { eligible: true, state: "current", reason: "已核验" },
    valueRange: { low: 400, high: 500, currency: "HKD" },
    returnModel: {
      schema_version: 1,
      method: "annual_common_equity_irr_v1",
      currency: "HKD",
      model_as_of: "2026-11-20T10:00:00+08:00",
      base_case_distributions_per_share: [10, 10, 10, 10, 10],
      base_case_terminal_equity_value_range_per_share: {
        year_5: { low: 500, high: 600 },
      },
    },
    scenarios: {
      currency: "HKD",
      structural_bear: 260,
      cyclical_bear: 320,
      base_low: 400,
      base_high: 500,
      bull: 640,
      horizon_note: "五年基准与周期对比",
    },
    decisionProfile: {
      track: "compounder",
      valuation_framework: "buyback_total_yield",
      industry_topic: "internet-content-platforms",
      business_quality: "A",
      capital_allocation: "high",
      predictability: "high",
      downside_risk: "low",
      exposure_tags: ["平台经济"],
      thesis_breakers: ["现金流恶化"],
    },
    ahBridge: {
      role: "HK_ONLY",
      pairSymbol: null,
      hShareStructure: "hk_general",
      southboundDividendTaxRate: 0.2,
    },
    ...overrides,
  };
}

test("decision-index.json follows schema v1, covers active A+H only, and stays decoupled from live prices", async () => {
  const [index, catalog] = await Promise.all([
    readFile(new URL("../public/data/decision-index.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(new URL("../public/data/dashboard-active.json", import.meta.url), "utf8").then(JSON.parse),
  ]);
  assert.equal(index.schemaVersion, 1);
  assert.deepEqual(index.tradingProfile.activeMarkets, ["CN", "HK"]);
  assert.equal(index.tradingProfile.hkChannel, "southbound_stock_connect");
  assert.equal(index.industries.length, 34);
  assert.equal(index.globalBenchmarks.length, 25);
  const bridge = JSON.parse(await readFile(new URL("../../research/markets/ah-southbound-bridge.json", import.meta.url), "utf8"));
  assert.deepEqual(index.ahPairs, bridge.ahPairs);
  assert.equal(index.tradingProfile.hkEligibilityAsOf, bridge.eligibility.asOf);
  assert.deepEqual(index.tradingProfile.hkAnnouncedChanges, bridge.eligibility.announcedChanges ?? []);
  const buyable = new Set(bridge.eligibility.stocks);
  assert.equal(buyable.size, bridge.eligibility.stocks.length);
  assert.ok(bridge.eligibility.etfs.every(symbol => !buyable.has(symbol)));
  assert.equal(new Set(index.ahPairs.map(pair => pair.hSymbol)).size, index.ahPairs.length);
  for (const c of index.companies.filter(c => c.market === "HK" && c.inQualityPool)) assert.ok(buyable.has(c.symbol));
  assert.equal(index.macro.qdiiCatalog.etfs.length, 6);
  assert.ok(index.macro.domesticEtfs.crossAssetBenchmarks.length >= 10);
  assert.ok(Object.keys(index.sectorEtfs).length >= 15);
  assert.equal(index.coverageSummary.totalQualified, index.companies.length);
  for (const nonSb of bridge.researchOnly.symbols) {
    const entry = index.companies.find((company) => company.symbol === nonSb);
    if (!entry) continue; // Unresearched exclusions also belong to the channel list.
    assert.equal(entry.inQualityPool, false);
    assert.equal(entry.tradability.eligible, false);
    assert.equal(isActionableCompany(entry), false);
  }
  const expected = currentResults(catalog.companies, "all_standard");
  assert.equal(index.companies.length, expected.length);
  for (const company of index.companies) {
    assert.ok(["CN", "HK"].includes(company.market));
    assert.ok(company.tradability && typeof company.tradability.eligible === "boolean");
    assert.ok(Array.isArray(company.keyLogic) && Array.isArray(company.risks));
    assert.ok(!("currentIrr" in company) && !("lastClose" in company) && !("price" in company));
    assert.ok(!JSON.stringify(company).includes("legacy/"));
  }
  const horizon = index.companies.find((company) => company.symbol === "HK:09660");
  if (horizon) {
    assert.ok(horizon.keyLogic.length > 0 && horizon.risks.length > 0);
  }
});

test("scenarioAsymmetry computes normal odds, downside coverage, and fail-closed nulls", () => {
  const company = makeQualifiedCompany();
  const quote = { ticker: "HK-00700", currency: "HKD", price: 400 };
  assert.equal(scenarioAsymmetry({ ...company, scenarios: { ...company.scenarios, base_low: null, base_high: null } }, quote), null);
  const normal = scenarioAsymmetry(company, quote);
  assert.ok(normal);
  assert.equal(normal.downsideCovered, false);
  assert.ok(Math.abs(normal.bullUpside - 0.6) < 1e-9);
  assert.ok(Math.abs(normal.cyclicalDownside - (-0.2)) < 1e-9);
  assert.ok(Math.abs(normal.oddsRatio - 3.0) < 1e-9);

  const covered = scenarioAsymmetry(company, { ...quote, price: 300 });
  assert.equal(covered.downsideCovered, true);
  assert.equal(covered.oddsRatio, Infinity);

  assert.equal(scenarioAsymmetry(company, { ticker: "HK-00700", currency: "CNY", price: 400 }), null);
  assert.equal(scenarioAsymmetry(makeQualifiedCompany({ display: { eligible: false, state: "pending_standard", reason: "旧标准" } }), quote), null);
});

test("southboundAfterTaxIrr applies 20% and 28% dividend tax to distributions only", () => {
  const hk20 = makeQualifiedCompany();
  const quote = { ticker: "HK-00700", currency: "HKD", price: 400 };
  const preTax = calculateIrrRange(quote.price, hk20.returnModel, 5);
  const post20 = southboundAfterTaxIrr(hk20, quote, 5);
  assert.ok(preTax && post20);
  assert.equal(post20.taxRate, 0.2);
  assert.ok(post20.irr.midpoint < preTax.midpoint);
  // Check exact terminal invariance at 0 dividend baseline: scaling distributions only leaves pure terminal IRR unchanged
  const pureTerminal = makeQualifiedCompany({
    returnModel: {
      ...hk20.returnModel,
      base_case_distributions_per_share: [0, 0, 0, 0, 0],
    },
  });
  const purePre = calculateIrrRange(quote.price, pureTerminal.returnModel, 5);
  const purePost = southboundAfterTaxIrr(pureTerminal, quote, 5);
  assert.ok(Math.abs(purePost.irr.midpoint - purePre.midpoint) < 1e-9);

  const redChip28 = makeQualifiedCompany({
    symbol: "HK:00941",
    ticker: "HK-00941",
    capitalReturnProfile: { annual_net_buyback_per_share: null, southbound_dividend_tax_rate: 0.28, note: "红筹28%" },
  });
  const post28 = southboundAfterTaxIrr(redChip28, { ticker: "HK-00941", currency: "HKD", price: 400 }, 5);
  assert.equal(post28.taxRate, 0.28);
  assert.ok(post28.irr.midpoint < post20.irr.midpoint);

  const cnStock = makeQualifiedCompany({ symbol: "CN:600519", ticker: "600519", market: "CN", quoteCurrency: "CNY" });
  assert.equal(southboundAfterTaxIrr(cnStock, { ticker: "600519", currency: "CNY", price: 400 }, 5), null);

  const researchOnly = makeQualifiedCompany({
    ahBridge: { southboundUnavailableOn: "2026-11-27", southboundDividendTaxRate: null },
    capitalReturnProfile: { southbound_dividend_tax_rate: 0.2 },
  });
  assert.equal(southboundAfterTaxIrr(researchOnly, quote), null);
  assert.equal(matchesDecisionLens(researchOnly, quote, "ah_southbound"), false);
});

test("matchesDecisionLens and extended sorts rank odds and cycle stages cleanly", () => {
  const coreA = makeQualifiedCompany({
    industryState: { cycleStage: "mature_stable", profitPoolTrend: "stable", macroAlignment: "neutral", inflectionCandidate: false, macroTransmission: "稳健", keyDrivers: ["用户"] },
  });
  const inflection = makeQualifiedCompany({
    symbol: "CN:002594",
    ticker: "002594",
    market: "CN",
    track: "inflection_growth",
    qualityTier: "quality_research",
    decisionProfile: { ...coreA.decisionProfile, track: "inflection_growth", business_quality: "B", downside_risk: "medium" },
    industryState: { cycleStage: "inflection_bottom", profitPoolTrend: "expanding", macroAlignment: "tailwind", inflectionCandidate: true, macroTransmission: "渗出拐点", keyDrivers: ["渗透率"] },
    ahBridge: { role: "A", pairSymbol: "HK:01211", southboundDividendTaxRate: 0.2 },
  });
  assert.equal(matchesDecisionLens(coreA, undefined, "core_defense"), true);
  assert.equal(matchesDecisionLens(coreA, undefined, "inflection_odds"), false);
  assert.equal(matchesDecisionLens(inflection, undefined, "inflection_odds"), true);
  assert.equal(matchesDecisionLens(inflection, undefined, "ah_southbound"), true);

  const byOdds = [
    { ticker: "A", midpointIrr: 0.1, lowRatio: 1, oddsRatio: 2.5 },
    { ticker: "B", midpointIrr: 0.08, lowRatio: 0.9, oddsRatio: Infinity },
    { ticker: "C", midpointIrr: 0.2, lowRatio: 0.8, oddsRatio: null },
  ].sort((a, b) => compareResearchMapRows(a, b, "odds"));
  assert.deepEqual(byOdds.map((x) => x.ticker), ["B", "A", "C"]);

  const byCycle = [
    { ticker: "A", cycleStage: "downcycle_clearing", midpointIrr: 0.15 },
    { ticker: "B", cycleStage: "inflection_bottom", midpointIrr: 0.1 },
    { ticker: "C", cycleStage: null, midpointIrr: 0.2 },
  ].sort((a, b) => compareResearchMapRows(a, b, "cycle"));
  assert.deepEqual(byCycle.map((x) => x.ticker), ["B", "A", "C"]);
});

test("loadPublications validates and exposes industryState and macroState", async () => {
  const root = await mkdtemp(join(tmpdir(), "pub-state-test-"));
  async function save(rel, content) {
    await mkdir(dirname(join(root, rel)), { recursive: true });
    await writeFile(join(root, rel), content);
  }
  try {
    await save("research/industries/catalog.json", JSON.stringify({
      schemaVersion: 1,
      groups: [{ id: "tech", label: "科技" }],
      topics: [{ id: "semiconductors", label: "半导体", group: "tech", scope: "芯片与设备" }],
    }));
    await save("research/industries/semiconductors/reports/2026-10-28.md", "# 半导体\n\n正文。\n");
    await save("research/macro/cross-market-regime/reports/2026-10-28.md", "# 宏观环境\n\n正文。\n");
    const validDocs = [
      {
        id: "semi-2026-10-28",
        kind: "industry",
        type: "report",
        topic: "semiconductors",
        publishedOn: "2026-10-28",
        informationCutoff: "2026-10-28",
        markets: ["CN", "HK"],
        regions: ["中国"],
        regionId: "cn",
        summary: "AI 算力与存储拉动景气上行。",
        sourcePath: "research/industries/semiconductors/reports/2026-10-28.md",
        status: "published",
        industryState: {
          cycleStage: "upcycle_tight",
          profitPoolTrend: "expanding",
          macroAlignment: "tailwind",
          macroTransmission: "下游资本开支与国产替代驱动订单扩张。",
          inflectionCandidate: true,
          keyDrivers: ["国产替代", "HBM需求"],
        },
      },
      {
        id: "regime-2026-10-28",
        kind: "macro",
        type: "report",
        topic: "cross-market-regime",
        publishedOn: "2026-10-28",
        informationCutoff: "2026-10-28",
        markets: ["CN", "HK", "US"],
        regions: ["全球"],
        summary: "宽流动性弱私企信用。",
        sourcePath: "research/macro/cross-market-regime/reports/2026-10-28.md",
        status: "published",
        macroState: {
          asOf: "2026-10-28",
          regimeSummary: "流动性宽松但美债利率偏高。",
          factors: [{ id: "rates", label: "美债利率", direction: "tight", reading: "5.0%", implication: "压制远期估值" }],
        },
      },
    ];
    await save("research/publications.json", JSON.stringify({ schemaVersion: 1, documents: validDocs }));
    const loaded = await loadPublications(root);
    assert.equal(loaded.find((d) => d.kind === "industry").industryState.cycleStage, "upcycle_tight");
    assert.equal(loaded.find((d) => d.kind === "macro").macroState.factors.length, 1);

    const invalid = structuredClone(validDocs);
    invalid[0].industryState.cycleStage = "invalid_stage";
    await save("research/publications.json", JSON.stringify({ schemaVersion: 1, documents: invalid }));
    await assert.rejects(loadPublications(root), /cycleStage/);

    const badMacro = structuredClone(validDocs);
    delete badMacro[1].macroState.factors;
    await save("research/publications.json", JSON.stringify({ schemaVersion: 1, documents: badMacro }));
    await assert.rejects(loadPublications(root), /factors|benchmarks/);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("projectCompany prioritizes current pool track over historical report decision_profile track while keeping report judgment intact", async () => {
  const registry = JSON.parse(await readFile(new URL("../../research/standards/registry.json", import.meta.url), "utf8"));
  const rules = validateRegistry(registry);
  const std = rules.active;
  const sourcePath = "research/companies/CN/002371/reports/2026-Q3.md";
  const row = {
    schema_version: 6,
    symbol: "CN:002371",
    name: "测试半导体设备",
    report_period: "2026-Q3",
    basis_report_path: sourcePath,
    last_research_at: "2026-11-20T10:00:00+08:00",
    information_cutoff: "2026-11-20T10:00:00+08:00",
    status: "covered",
    universe_status: "active",
    summary: "判断成立",
    value_range: { low: 100, high: 140, currency: "CNY" },
    standard_id: std.id,
    spec_revision: std.spec_revision,
    accepted_at: "2026-11-20T10:00:00+08:00",
    decision_profile: {
      track: "inflection_growth",
      valuation_framework: "dividend_dcf_v1",
      industry_topic: "semiconductors",
      business_quality: "A",
      capital_allocation: "high",
      predictability: "medium",
      downside_risk: "medium",
      exposure_tags: ["半导体设备"],
      thesis_breakers: ["订单连续两季下滑"],
    },
  };
  const reports = [{
    period: "2026-Q3",
    path: "/data/reports/002371/2026-Q3.md",
    sourcePath,
    informationCutoff: row.information_cutoff,
    standardId: std.id,
    standardLabel: std.label,
    valueDefinition: std.value_definition,
    acceptedAt: row.accepted_at,
    compatible: true,
  }];
  const inPool = projectCompany(row, reports, { tier: "core_moat", track: "compounder", industry_topic: "semiconductors" }, rules);
  assert.equal(inPool.track, "compounder");
  assert.equal(inPool.decisionProfile.track, "inflection_growth");

  const outsidePool = projectCompany(row, reports, null, rules);
  assert.equal(outsidePool.track, "inflection_growth");
  assert.equal(outsidePool.decisionProfile.track, "inflection_growth");
  assert.equal(typeof buildResearchData, "function");
});

test("war room helpers compute tradability, buckets, portfolio exposure, scenario ruler and review highlights", () => {
  assert.equal(deriveTradability("CN:688608", null).board, "star");
  assert.equal(deriveTradability("CN:300750", null).board, "chinext");
  assert.equal(deriveTradability("CN:920018", null).board, "bse");
  assert.equal(deriveTradability("HK:00700", null).eligible, false);
  assert.equal(deriveTradability("HK:00700", { southboundDividendTaxRate: 0.2 }).eligible, true);
  assert.equal(deriveTradability("HK:09618", { southboundUnavailableOn: "2026-11-27" }).eligible, false);

  const md = [
    "## 前次假设复盘",
    "| 前次假设 | 本期实际 | 判断变化 | 估值影响 |",
    "|---|---|---|---|",
    "| 需求稳定 | 现金偏弱 | 下调利润 | 核心区间下调 |",
  ].join("\n");
  assert.equal(extractReviewHighlights(md).length, 1);
  assert.equal(extractReviewHighlights(md)[0].change, "下调利润");

  const core = makeQualifiedCompany({
    symbol: "CN:000333",
    ticker: "000333",
    market: "CN",
    quoteCurrency: "CNY",
    valueRange: { low: 70, high: 90, currency: "CNY" },
    returnModel: {
      schema_version: 1,
      method: "annual_common_equity_irr_v1",
      currency: "CNY",
      model_as_of: "2026-11-20T10:00:00+08:00",
      base_case_distributions_per_share: [4, 4, 4, 4, 4],
      base_case_terminal_equity_value_range_per_share: { year_5: { low: 90, high: 100 } },
    },
    scenarios: { currency: "CNY", structural_bear: 50, cyclical_bear: 65, base_low: 70, base_high: 90, bull: 100, horizon_note: "test" },
    tradability: { eligible: true, channel: "cn_a_all", board: "main", dailyLimitLabel: "10% 主板" },
    decisionProfile: {
      track: "compounder",
      valuation_framework: "dividend_dcf_v1",
      industry_topic: "home-appliances",
      business_quality: "A",
      capital_allocation: "high",
      predictability: "high",
      downside_risk: "low",
      exposure_tags: ["AI算力Capex", "国内消费"],
      thesis_breakers: ["现金流恶化"],
    },
  });
  const nonSb = makeQualifiedCompany({
    symbol: "HK:09618",
    ticker: "HK-09618",
    inQualityPool: false,
    tradability: { eligible: false, channel: "research_only", board: "hk_main", dailyLimitLabel: "非港股通" },
    ahBridge: { southboundUnavailableOn: "2026-11-27", southboundDividendTaxRate: null },
  });
  const hkActionable = makeQualifiedCompany();
  const quoteAt = "2026-12-01T14:30:00+08:00";
  const snapshot = { turnover: { "CN:000333": { currency: "CNY", amount: 8000000, periodEnd: "2026-11-30", observedAt: quoteAt, source: "https://example.org/turnover" } } };
  const options = { now: Date.parse(quoteAt), snapshot };
  const quotes = new Map([
    ["000333", { ticker: "000333", currency: "CNY", price: 67, quoteAt }],
    ["HK-00700", { ticker: "HK-00700", currency: "HKD", price: 400 }],
  ]);

  assert.equal(isActionableCompany(core), true);
  assert.equal(isActionableCompany(nonSb), false);
  const irrCn = effectiveAnnualIrr(core, quotes.get("000333"), 5);
  const irrHk = effectiveAnnualIrr(hkActionable, quotes.get("HK-00700"), 5);
  assert.equal(irrCn.afterTax, false);
  assert.equal(irrHk.afterTax, true);

  const buckets = classifyWarRoomBuckets([core, nonSb, hkActionable], quotes, [], 0.92, options);
  assert.ok(buckets.coreDefense.some((row) => row.company.symbol === "CN:000333"));
  assert.ok(!buckets.coreDefense.some((row) => row.company.symbol === "HK:09618"));

  const coreBucket = (company, overrides, opts = options) => classifyWarRoomBuckets([company], new Map([
    [company.ticker, { ...quotes.get("000333"), ...overrides }],
  ]), [], null, opts).coreDefense;
  assert.equal(coreBucket(core, { price: 64 }).length, 1);
  assert.equal(coreBucket(core, { price: 49 }).length, 0);
  assert.equal(coreBucket(core, { price: 71 }).length, 0);
  assert.equal(coreBucket(core, { quoteAt: "2026-11-20T14:30:00+08:00" }).length, 0);
  assert.equal(coreBucket(core, { currency: "HKD" }).length, 0);
  assert.equal(coreBucket({ ...core, scenarios: null }, {}).length, 0);
  assert.equal(coreBucket({ ...core, status: "ignore" }, {}).length, 0);
  assert.equal(coreBucket(core, {}, { ...options, snapshot: {} }).length, 1);
  assert.equal(coreBucket(core, {}, { ...options, snapshot: {} })[0].turnoverPending, true);
  assert.equal(coreBucket(core, {}, { ...options, snapshot: {}, requireTurnover: true }).length, 0);
  assert.equal(coreBucket(core, {}, { ...options, snapshot: { turnover: { "CN:000333": { ...snapshot.turnover["CN:000333"], amount: 1000000 } } } }).length, 0);
  assert.equal(coreBucket(core, {}, { ...options, hurdle: 0.99 }).length, 0);
  const partial = analyzePortfolioExposure([{ symbol: core.symbol, weightPct: 20 }], new Map([[core.symbol,core]]));
  assert.equal(partial.byBucket.CN, 20);
  assert.equal(partial.exposureTags[0].warning, false);

  const exposure = analyzePortfolioExposure(
    [{ symbol: "CN:000333", weightPct: 60 }, { symbol: "HK:00700", weightPct: 40 }],
    new Map([["CN:000333", core], ["HK:00700", hkActionable]]),
    new Map(),
    quotes,
  );
  assert.equal(exposure.totalWeight, 100);
  assert.ok(exposure.exposureTags.find((t) => t.tag === "AI算力Capex").warning);

  const ruler = scenarioRulerPositions(core.scenarios, 64);
  assert.ok(ruler && ruler.pricePct < ruler.cyclicalBearPct && ruler.baseHighPct < ruler.bullPct);
});

test("A/H comparison prices a single A-share model in CNY and requires both eligible legs", () => {
  const quoteAt = "2026-12-01T14:20:00+08:00";
  const model = makeQualifiedCompany().returnModel;
  const a = makeQualifiedCompany({ market: "CN", symbol: "CN:600036", ticker: "600036", quoteCurrency: "CNY", returnModel: { ...model, currency: "CNY" } });
  const h = makeQualifiedCompany();
  const pair = { aSymbol: a.symbol, hSymbol: h.symbol, sharesRatio: 1, southboundDividendTaxRate: 0.2 };
  const quotes = new Map([[a.ticker, { currency: "CNY", price: 400, quoteAt }], [h.ticker, { currency: "HKD", price: 380, quoteAt }]]);
  const turnover = Object.fromEntries([a,h].map(c => [c.symbol, { currency: c.quoteCurrency, observedAt: quoteAt, periodEnd: "2026-11-30", amount: 8000000, source: "https://example.org/days" }]));
  const compare = (hCompany, fx) => classifyWarRoomBuckets([a, hCompany], quotes, [pair], fx, { now: Date.parse(quoteAt), snapshot: { turnover } }).ahComparisons;
  const [row] = compare(h, 0.9);
  const expected = { ...a.returnModel, base_case_distributions_per_share: [8, 8, 8, 8, 8] };
  assert.equal(row.hAfterTaxIrr, calculateIrrRange(342, expected, 5).midpoint);
  assert.deepEqual(compare({ ...h, inQualityPool: false }, 0.9), []);
  assert.deepEqual(compare(h, null), []);
  const alternate = { ...h, returnModel: { ...model, base_case_distributions_per_share: [100,100,100,100,100] } };
  assert.equal(compare(alternate, 0.9)[0].irrSpread, row.irrSpread);
});

test("execution observations match the quote time, currency, source and specific thesis condition", async () => {
  const { checkedEvents, checkedTurnover, fundExecution, recentQuote } = await import("../app/lib/execution-snapshot.mjs");
  const observedAt = "2026-12-01T14:20:00+08:00";
  const now = Date.parse(observedAt);
  const source = "https://example.org/announcement";
  const symbol = "CN:513100";
  const fund = { funds: { [symbol]: { iopv: { value: 2, currency: "CNY", observedAt, source },
    subscription: { status: "limited", channel: "etf_primary", limit: "1 万份/日", observedAt, source } } } };
  const quote = { currency: "CNY", price: 2.1, quoteAt: observedAt };
  assert.ok(Math.abs(fundExecution(fund, symbol, quote, now).premium - 0.05) < 1e-9);
  assert.equal(fundExecution(fund, symbol, { ...quote, quoteAt: "2026-12-01T13:20:00+08:00" }, now).premium, null);
  assert.equal(fundExecution(fund, symbol, quote, now + 86400000).quota, null);
  const stopped = { channel: "etf_primary", status: "suspended", source, observedAt };
  const auto = { subscriptions: { [symbol]: stopped }, funds: { [symbol]: { subscription: { ...stopped, observedAt: "2026-11-28T10:00:00+08:00" } } } };
  assert.equal(fundExecution(auto, symbol, quote, now).quota, stopped);
  assert.equal(fundExecution(auto, symbol, quote, now).level, "high");
  assert.equal(recentQuote({ ...quote, quoteAt: null }, "CNY", now), false);
  assert.equal(recentQuote({ ...quote, quoteAt: "2026-11-18T14:20:00+08:00" }, "CNY", now), false);
  assert.equal(recentQuote({ ...quote, quoteAt: "2026-11-25T14:20:00+08:00" }, "CNY", now), true);
  const company = makeQualifiedCompany();
  const event = { kind: "breaker", condition: company.decisionProfile.thesis_breakers[0], status: "near", note: "公告数据接近阈值", date: "2026-12-01", observedAt, source };
  const data = { securities: { [company.symbol]: { events: [event, { ...event, condition: "无关条件" }, { ...event, source: "" }] } } };
  assert.deepEqual(checkedEvents(data, company, now), [event]);
  const notice = { ...event, kind: "notice", publishedAt: "2026-12-01T14:10:00+08:00" };
  data.securities[company.symbol].events = [notice, { ...notice, publishedAt: "2026-12-01T14:21:00+08:00" }];
  assert.deepEqual(checkedEvents(data, { ...company, informationCutoff: "2026-12-01T14:00:00+08:00" }, now), [notice]);
  assert.deepEqual(checkedEvents(data, { ...company, informationCutoff: observedAt }, now), []);
  assert.equal(checkedTurnover({ turnover: { [company.symbol]: { amount: 8000000, currency: "CNY", periodEnd: "2026-11-30", observedAt, source } } }, company, now), null);
});

test("hurdleEntryPrice round-trips IRR accurately, honors southbound tax rules, and pairs with priceValuationZone and a_grade_watch", () => {
  const hk20 = makeQualifiedCompany();
  const cnStock = makeQualifiedCompany({
    symbol: "CN:300750",
    ticker: "300750",
    market: "CN",
    quoteCurrency: "CNY",
    returnModel: { ...hk20.returnModel, currency: "CNY" },
    scenarios: { ...hk20.scenarios, currency: "CNY" },
  });
  const nonSb = makeQualifiedCompany({
    symbol: "HK:09618",
    ticker: "HK-09618",
    tradability: { eligible: false },
    ahBridge: { southboundUnavailableOn: "2026-11-27", southboundDividendTaxRate: null },
  });

  // 1. Round-trip verification against effectiveAnnualIrr for CN and HK (20% and 28% tax)
  for (const targetRate of [0.08, 0.10, 0.12, 0.15]) {
    const cnEp = hurdleEntryPrice(cnStock, targetRate, { quote: { ticker: "300750", currency: "CNY", price: 420 } });
    assert.ok(cnEp && cnEp.afterTax === false && cnEp.taxRate === 0);
    const cnIrr = effectiveAnnualIrr(cnStock, { ticker: "300750", currency: "CNY", price: cnEp.midpoint }, 5);
    assert.ok(cnIrr && Math.abs(cnIrr.midpoint - targetRate) < 1e-6);

    const hkEp = hurdleEntryPrice(hk20, targetRate, { quote: { ticker: "HK-00700", currency: "HKD", price: 347.6 } });
    assert.ok(hkEp && hkEp.afterTax === true && hkEp.taxRate === 0.2);
    const hkIrr = effectiveAnnualIrr(hk20, { ticker: "HK-00700", currency: "HKD", price: hkEp.midpoint }, 5);
    assert.ok(hkIrr && Math.abs(hkIrr.midpoint - targetRate) < 1e-6);
  }

  const redChip28 = makeQualifiedCompany({
    symbol: "HK:00941",
    ticker: "HK-00941",
    capitalReturnProfile: { annual_net_buyback_per_share: null, southbound_dividend_tax_rate: 0.28, note: "红筹28%" },
  });
  const ep28 = hurdleEntryPrice(redChip28, 0.10);
  const irr28 = effectiveAnnualIrr(redChip28, { ticker: "HK-00941", currency: "HKD", price: ep28.midpoint }, 5);
  assert.ok(ep28 && ep28.taxRate === 0.28 && Math.abs(irr28.midpoint - 0.10) < 1e-6);

  // 2. Non-southbound HK stock: null in actionable mode, pretaxReference when explicitly allowed
  assert.equal(hurdleEntryPrice(nonSb, 0.10), null);
  const nonSbPretax = hurdleEntryPrice(nonSb, 0.10, { allowNonSouthboundPretax: true });
  assert.ok(nonSbPretax && nonSbPretax.pretaxReference === true && nonSbPretax.afterTax === false);

  // 3. All 6 valuation zones
  assert.equal(priceValuationZone(hk20, 250), "below_structural_bear");
  assert.equal(priceValuationZone(hk20, 300), "below_cyclical_bear");
  assert.equal(priceValuationZone(hk20, 360), "below_base");
  assert.equal(priceValuationZone(hk20, 450), "in_base");
  assert.equal(priceValuationZone(hk20, 580), "above_base");
  assert.equal(priceValuationZone(hk20, 700), "above_bull");

  // 4. a_grade_watch lens: A quality within (structural_bear, base_high]
  assert.equal(matchesDecisionLens(hk20, { ticker: "HK-00700", currency: "HKD", price: 450 }, "a_grade_watch"), true);
  assert.equal(matchesDecisionLens(hk20, { ticker: "HK-00700", currency: "HKD", price: 250 }, "a_grade_watch"), false);
  assert.equal(matchesDecisionLens(hk20, { ticker: "HK-00700", currency: "HKD", price: 520 }, "a_grade_watch"), false);
  const bQuality = makeQualifiedCompany({
    qualityTier: "quality_research",
    decisionProfile: { ...hk20.decisionProfile, business_quality: "B" },
  });
  assert.equal(matchesDecisionLens(bQuality, { ticker: "HK-00700", currency: "HKD", price: 450 }, "a_grade_watch"), false);

  // 5. Edge guards: fallback to valueRange.high when scenarios missing, and reject invalid hurdle/terminal ranges
  const noScenariosA = makeQualifiedCompany({ scenarios: null, valueRange: { low: 400, high: 500, currency: "HKD" } });
  assert.equal(matchesDecisionLens(noScenariosA, { ticker: "HK-00700", currency: "HKD", price: 480 }, "a_grade_watch"), true);
  assert.equal(matchesDecisionLens(noScenariosA, { ticker: "HK-00700", currency: "HKD", price: 520 }, "a_grade_watch"), false);
  assert.equal(hurdleEntryPrice(hk20, -0.995), null);
  const badTerm = makeQualifiedCompany({
    returnModel: {
      ...hk20.returnModel,
      base_case_terminal_equity_value_range_per_share: { year_5: { low: 600, high: 500 } },
    },
  });
  assert.equal(hurdleEntryPrice(badTerm, 0.10), null);
});
