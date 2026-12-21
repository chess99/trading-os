import assert from "node:assert/strict";
import { access, readFile } from "node:fs/promises";
import test from "node:test";
import { currentResults } from "../app/lib/display-policy.mjs";

async function render(pathname = "/") {
  const workerUrl = new URL("../dist/server/index.js", import.meta.url);
  workerUrl.searchParams.set("test", `${process.pid}-${Date.now()}-${pathname}`);
  const { default: worker } = await import(workerUrl.href);
  return worker.fetch(new Request(`http://localhost${pathname}`, { headers: { accept: "text/html" } }),
    { ASSETS: { fetch: async () => new Response("Not found", { status: 404 }) } },
    { waitUntil() {}, passThroughOnException() {} });
}
test("server-renders the Trading OS workspace with fail-closed data loading", async () => {
  const response = await render();
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type") ?? "", /^text\/html\b/i);
  const html = await response.text();
  assert.match(html, /<title>研究决策台 · Trading OS<\/title>/i);
  assert.match(html, /Trading OS/); assert.match(html, /研究决策台/);
  assert.doesNotMatch(html, /codex-preview|Your site is taking shape|react-loading-skeleton/i);
});
test("current table uses a common eligible set for prices, ranking, stats and export", async () => {
  const [dashboard, research] = await Promise.all([
    readFile(new URL("../app/components/dashboard-client.tsx", import.meta.url), "utf8"),
    readFile(new URL("../app/lib/research.ts", import.meta.url), "utf8"),
  ]);
  for (const title of ["现价", "5年基准情景年化回报", "合理价值", "相对下沿", "相对中枢"]) assert.ok(dashboard.includes(title));
  assert.match(dashboard, /currentResults/); assert.match(dashboard, /progressCounts/);
  assert.match(dashboard, /currentResults\(catalog\.companies\).*: accepted/);
  assert.match(dashboard, /pool\.map\(\(company\) => company\.ticker\)/);
  assert.match(dashboard, /exportName/); assert.match(dashboard, /pricePosition/); assert.match(dashboard, /returnIrr/);
  assert.match(research, /schemaVersion !== 2/); assert.match(research, /isCurrentResult/);
  assert.match(research, /company\.returnModel\.model_as_of !== company\.informationCutoff/);
  assert.doesNotMatch(dashboard, /filter\(isActiveCovered\)/);
});
test("quote refresh keeps the existing timing policy without historical requests", async () => {
  const dashboard = await readFile(new URL("../app/components/dashboard-client.tsx", import.meta.url), "utf8");
  assert.match(dashboard, /QUOTE_REFRESH_INTERVAL_MS = 5 \* 60 \* 1000/);
  assert.match(dashboard, /timeZone: "Asia\/Shanghai"/);
  assert.match(dashboard, /setInterval\(refreshIfDue, 60_000\)/);
  assert.match(dashboard, /view !== "current" && view !== "war_room"/);
  assert.match(dashboard, /generation !== quoteGeneration\.current/);
  assert.match(dashboard, /clearQuoteSnapshot/);
});
test("report library and detail route render", async () => {
  const [library, detail] = await Promise.all([render("/reports"), render("/reports/000001")]);
  assert.equal(library.status, 200); assert.equal(detail.status, 200);
  assert.match(await library.text(), /研报库/); assert.match(await detail.text(), /研报详情/);
});
test("report reader binds period metadata and gates live prices", async () => {
  const reader = await readFile(new URL("../app/components/report-workspace.tsx", import.meta.url), "utf8");
  assert.match(reader, /readingContext/); assert.match(reader, /context\.report\.informationCutoff/);
  assert.match(reader, /context\.historical/); assert.match(reader, /context\.live &&/);
  assert.doesNotMatch(reader, /当前研究摘要|上方状态、行情与右侧摘要来自当前研究/);
});
test("industry and macro publish reports separately from methods and internal instructions", async () => {
  const [industry, macro, home] = await Promise.all([render("/industries"), render("/macro"), render("/")]);
  assert.equal(industry.status, 200); assert.equal(macro.status, 200);
  assert.match(await industry.text(), /行业研究/); assert.match(await macro.text(), /宏观与市场/);
  const homeHtml = await home.text(); assert.match(homeHtml, /价值投资研究/); assert.doesNotMatch(homeHtml, /长期精选|长期企业研究/);
  const { documents, companyReportPaths } = JSON.parse(await readFile(new URL("../public/data/documents.json", import.meta.url), "utf8"));
  const reportsIndex = JSON.parse(await readFile(new URL("../public/data/reports-index.json", import.meta.url), "utf8"));
  const shardPaths = [];
  for (const item of reportsIndex.companies) {
    const detail = JSON.parse(await readFile(new URL(`../public/data/companies/${item.ticker}.json`, import.meta.url), "utf8"));
    assert.equal(detail.company.reports.length, item.reportCount);
    for (const report of detail.company.reports) shardPaths.push(report.sourcePath);
  }
  assert.deepEqual(companyReportPaths, shardPaths.sort());
  assert.ok(documents.some((doc) => doc.id === "valuation-context" && doc.type === "reference"));
  assert.ok(documents.every((doc) => !doc.sourcePath.startsWith("prompts/") && !doc.sourcePath.includes("/sectors/") && !doc.sourcePath.endsWith("README.md")));
  for (const doc of documents) {
    const original = await readFile(new URL(`../../${doc.sourcePath}`, import.meta.url), "utf8");
    const projection = await readFile(new URL(`../public${doc.path}`, import.meta.url), "utf8");
    assert.equal(projection, original);
  }
});
test("sharded production projections match qualified state rows, stay normalized, and redact all unqualified values", async () => {
  // Legacy monolithic research-catalog.json must no longer be emitted to public/data.
  await assert.rejects(access(new URL("../public/data/research-catalog.json", import.meta.url)));

  const [active, reportsIndex, universe, macroEtfs, versionMeta] = await Promise.all([
    readFile(new URL("../public/data/dashboard-active.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(new URL("../public/data/reports-index.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(new URL("../public/data/market-universe.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(new URL("../public/data/macro-etfs.json", import.meta.url), "utf8").then(JSON.parse),
    readFile(new URL("../public/data/data-version.json", import.meta.url), "utf8").then(JSON.parse),
  ]);
  assert.match(versionMeta.version, /^[0-9a-f]{12}$/u);
  assert.ok(macroEtfs.domesticEtfs?.crossAssetBenchmarks?.length >= 10);

  const rows = (await Promise.all(["cn-a", "hk"].map(async (m) => (await readFile(new URL(`../../coverage/${m}/research_state.jsonl`, import.meta.url), "utf8")).split(/\r?\n/u).filter(Boolean).map(JSON.parse)))).flat();
  const sources = new Map(rows.map((row) => [row.symbol, row]));
  const pools = await Promise.all(["cn-a", "hk"].map(async (m) => JSON.parse(await readFile(new URL(`../../screening/${m}/value-quality/pool.json`, import.meta.url), "utf8"))));
  assert.equal(active.stats.researchStateRows, rows.length);
  assert.equal(active.scope.count, pools.reduce((n, p) => n + p.companies.length, 0));
  assert.equal(universe.rows.length, active.stats.total);
  assert.equal(reportsIndex.companies.length, active.stats.reports);

  // Verify no duplicated industryState on normalized active rows.
  for (const company of active.companies) {
    assert.ok(!("industryState" in company), `Normalized active shard must not embed industryState: ${company.symbol}`);
  }

  // Verify every company detail shard and active company against source state & redaction rules.
  const checkedSymbols = new Set();
  const verifyCompany = (company) => {
    assert.ok(!JSON.stringify(company).includes("legacy/"));
    assert.ok(!("currentIrr" in company) && !("lastClose" in company));
    const source = sources.get(company.symbol);
    if (company.display.eligible) {
      assert.ok(source); assert.equal(company.basisReportPath, source.basis_report_path);
      assert.deepEqual(company.valueRange, source.value_range ?? null);
      assert.deepEqual(company.returnModel, source.return_model ?? null);
      assert.equal(company.returnModelNote, source.return_model_note ?? null);
      assert.deepEqual(company.decisionProfile, source.decision_profile ?? null);
      assert.deepEqual(company.scenarios, source.scenarios ?? null);
      assert.deepEqual(company.capitalReturnProfile, source.capital_return_profile ?? null);
      assert.equal(company.summary, source.summary);
      assert.deepEqual(company.keyLogic, source.key_logic ?? []);
      assert.deepEqual(company.risks, source.risks ?? []);
      assert.ok(company.reports.some((report) => report.sourcePath === company.basisReportPath && report.compatible));
    } else {
      assert.equal(company.valueRange, null); assert.equal(company.returnModel, null); assert.equal(company.returnModelNote, null); assert.equal(company.summary, "");
      assert.equal(company.decisionProfile, null); assert.equal(company.scenarios, null); assert.equal(company.capitalReturnProfile, null);
      assert.deepEqual(company.keyLogic, []); assert.deepEqual(company.risks, []);
      assert.deepEqual(company.reviewHighlights ?? [], []);
    }
    if (!source) assert.equal(company.hasResearchState, false);
    checkedSymbols.add(company.symbol);
  };

  for (const company of active.companies) verifyCompany(company);
  for (const item of reportsIndex.companies) {
    const detail = JSON.parse(await readFile(new URL(`../public/data/companies/${item.ticker}.json`, import.meta.url), "utf8"));
    assert.equal(detail.schemaVersion, 2);
    assert.ok(!("industryState" in detail.company));
    verifyCompany(detail.company);
  }
  assert.ok(checkedSymbols.size >= reportsIndex.companies.length);

  // Verify sector shards stay normalized and redacted, and market-universe retains metadata.
  const homeAppliances = JSON.parse(await readFile(new URL("../public/data/sectors/home-appliances.json", import.meta.url), "utf8"));
  assert.equal(homeAppliances.schemaVersion, 2);
  for (const company of [...homeAppliances.companies, ...(homeAppliances.independentCompanies ?? [])]) {
    assert.ok(!("industryState" in company));
    verifyCompany(company);
  }
  const cutoffIdx = universe.fields.indexOf("informationCutoff");
  const ahPairIdx = universe.fields.indexOf("ahPairSymbol");
  assert.ok(cutoffIdx >= 0 && ahPairIdx >= 0);
  const zoomlion = universe.rows.find((row) => row[0] === "CN:000157");
  if (zoomlion) {
    assert.equal(zoomlion[ahPairIdx], "HK:01157");
  }

  const current = currentResults(active.companies);
  assert.equal(active.stats.current.completed, current.length);
  const exported = JSON.parse(await readFile(new URL("../public/data/current-research.json", import.meta.url), "utf8"));
  assert.deepEqual(exported.companies.map((item) => item.symbol), current.map((item) => item.symbol));
  const all = JSON.parse(await readFile(new URL("../public/data/all-current-research.json", import.meta.url), "utf8"));
  assert.equal(all.count, currentResults(active.companies, "all_standard").length);
});
