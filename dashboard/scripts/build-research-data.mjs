import { createHash } from "node:crypto";
import { copyFile, lstat, mkdir, readFile, readdir, realpath, rename, rm, writeFile } from "node:fs/promises";
import { dirname, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { loadStandards, reportMetadata, displayEligibility } from "./lib/research-standards.mjs";
import { loadPublications } from "./lib/publications.mjs";
import { loadIndustryCatalog } from "./lib/industry-catalog.mjs";
import { loadScreeningData } from "./lib/screening-data.mjs";
import { hasCompleteScenarios, isActionableCompany } from "../app/lib/decision-metrics.mjs";
import { currentResults, progressCounts } from "../app/lib/display-policy.mjs";
import { modelArtifactName, researchResourceLink } from "../app/lib/report-reference.mjs";

const dashboardRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const repositoryRoot = resolve(dashboardRoot, "..");
function assertInside(parent, child) {
  const path = relative(parent, child);
  if (!path || path.startsWith(`..${sep}`) || path === "..") throw new Error(`Refusing to write outside ${parent}: ${child}`);
}
function parseJsonLines(text, label) {
  return text.split(/\r?\n/u).filter((line) => line.trim()).map((line, index) => {
    try { return JSON.parse(line); }
    catch (error) { throw new Error(`${label}:${index + 1} is not valid JSON`, { cause: error }); }
  });
}
// Downloads contain readable, bounded research inputs and results only.
export async function exportModelArtifacts(root, output, market, ticker, period, markdown, sourcePath) {
  const route = market === "CN" ? ticker : `${market}-${ticker}`;
  const directory = join(root, "research/companies", market, ticker, "models");
  let canonical;
  try { canonical = await realpath(directory); }
  catch (error) { if (error.code === "ENOENT") return; throw error; }
  const directDirectory = join(await realpath(root), "research/companies", market, ticker, "models");
  if (canonical !== directDirectory) throw new Error("Model directory must not traverse symbolic links");
  const names = new Map([[`${period}.py`, false], [`${period}-engine.py`, false], [`${period}-input.json`, false], [`${period}-output.json`, false]]);
  const hrefs = [...markdown.matchAll(/\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)/gu)].map((match) => match[1]);
  for (const href of hrefs) {
    const link = researchResourceLink(href, sourcePath);
    const prefix = `/data/models/${route}/`;
    if (!link?.startsWith(prefix)) continue;
    const name = link.slice(prefix.length).split(/[?#]/u, 1)[0];
    if (modelArtifactName(name, period)) names.set(name, true);
  }
  async function modules(folder) {
    let entries;
    try { entries = await readdir(join(directory, folder), { withFileTypes: true }); }
    catch (error) { if (error.code === "ENOENT") return; throw error; }
    for (const entry of entries) {
      if (entry.isSymbolicLink()) throw new Error("Model source modules cannot be symbolic links");
      const name = `${folder}/${entry.name}`;
      if (entry.isDirectory()) await modules(name);
      else if (entry.isFile() && modelArtifactName(name, period)) names.set(name, true);
    }
  }
  await modules(period);
  const destination = join(output, "models", route);
  assertInside(output, destination);
  let total = 0;
  for (const [name, required] of [...names].sort(([a], [b]) => a.localeCompare(b))) {
    if (!modelArtifactName(name, period)) throw new Error(`Unsafe model artifact: ${name}`);
    const path = join(directory, name);
    let stat;
    try { stat = await lstat(path); }
    catch (error) { if (error.code === "ENOENT" && !required) continue; throw error; }
    if (!stat.isFile() || stat.isSymbolicLink() || await realpath(path) !== resolve(canonical, name)) {
      throw new Error(`Model artifact must be a direct regular file: ${name}`);
    }
    total += stat.size;
    if (stat.size > 1024 ** 2 || total > 2 * 1024 ** 2) throw new Error(`Research artifact budget exceeded: ${market}:${ticker}/${period}`);
    const bytes = await readFile(path);
    if (name.endsWith(".json")) {
      const data = JSON.parse(bytes);
      if (/lossless|payload|complete_case_manifest/u.test(data?.schema ?? "") || /base64|gzip|xz/u.test(data?.encoding ?? "")) {
        throw new Error(`Archived model output cannot be published: ${name}`);
      }
    }
    await mkdir(destination, { recursive: true });
    await mkdir(dirname(join(destination, name)), { recursive: true });
    await writeFile(join(destination, name), bytes);
  }
}

export function extractReviewHighlights(markdown) {
  if (typeof markdown !== "string" || !markdown.trim()) return [];
  const lines = markdown.split(/\r?\n/u);
  const expected = ["前次假设", "本期实际", "判断变化", "估值影响"];
  for (let index = 0; index < lines.length; index += 1) {
    const cells = lines[index].trim().replace(/^\|/u, "").replace(/\|$/u, "").split("|").map((cell) => cell.trim());
    if (cells.length !== 4 || cells.some((cell, idx) => cell !== expected[idx])) continue;
    if (index + 2 >= lines.length) return [];
    const sep = lines[index + 1].trim().replace(/^\|/u, "").replace(/\|$/u, "").split("|").map((cell) => cell.trim());
    if (sep.length !== 4 || !sep.every((cell) => /^:?-{3,}:?$/u.test(cell))) return [];
    const rows = [];
    for (let cursor = index + 2; cursor < lines.length && rows.length < 4; cursor += 1) {
      const raw = lines[cursor].trim();
      if (!raw.startsWith("|")) break;
      const cols = raw.replace(/^\|/u, "").replace(/\|$/u, "").split("|").map((cell) => cell.trim());
      if (cols.length !== 4 || cols.every((cell) => !cell)) break;
      rows.push({ previous: cols[0], actual: cols[1], change: cols[2], impact: cols[3] });
    }
    return rows;
  }
  return [];
}

export function deriveTradability(symbol, ahBridge) {
  const [market, code = ""] = String(symbol ?? "").split(":");
  if (market === "CN") {
    if (code.startsWith("30")) return { eligible: true, channel: "cn_a_all", board: "chinext", dailyLimitLabel: "20% 创业板" };
    if (/^(?:688|689)/u.test(code)) return { eligible: true, channel: "cn_a_all", board: "star", dailyLimitLabel: "20% 科创板" };
    if (/^(?:920|8|4)/u.test(code)) return { eligible: true, channel: "cn_a_all", board: "bse", dailyLimitLabel: "30% 北交所" };
    return { eligible: true, channel: "cn_a_all", board: "main", dailyLimitLabel: "10% 主板" };
  }
  if (market === "HK") {
    const unavailable = !ahBridge || Boolean(ahBridge.southboundUnavailableOn);
    return {
      eligible: !unavailable,
      channel: unavailable ? "research_only" : "southbound_stock_connect",
      board: "hk_main",
      dailyLimitLabel: !ahBridge ? "港股通资格待核" : unavailable ? "非港股通 · 仅独立研究" : "港股通 T+0",
    };
  }
  return { eligible: false, channel: "research_only", board: "other", dailyLimitLabel: "不可交易" };
}

async function collectReports(root, output, symbol, policy, state) {
  const [market, ticker] = symbol.split(":");
  const route = market === "CN" ? ticker : `${market}-${ticker}`;
  const directory = join(root, "research/companies", market, ticker, "reports");
  let files;
  const periodKey = (name) => {
    const match = /^(20\d{2})-(FY|Q1|H1|Q3)\.md$/u.exec(name);
    const order = { Q1: 1, H1: 2, Q3: 3, FY: 4 };
    return match ? Number(match[1]) * 10 + order[match[2]] : -1;
  };
  try { files = (await readdir(directory)).filter((name) => /^(?:20\d{2})-(?:FY|Q1|H1|Q3)\.md$/u.test(name)).sort((a, b) => periodKey(b) - periodKey(a)); }
  catch (error) { if (error.code === "ENOENT") return { reports: [], basisMarkdown: null, reportDigests: [] }; throw error; }
  const destination = join(output, "reports", route);
  assertInside(output, destination);
  await mkdir(destination, { recursive: true });
  let basisMarkdown = null;
  const reportDigests = [];
  const reports = await Promise.all(files.map(async (filename) => {
    const sourcePath = `research/companies/${market}/${ticker}/reports/${filename}`;
    const body = await readFile(join(root, sourcePath));
    const text = body.toString("utf8");
    if (sourcePath === state?.basis_report_path) basisMarkdown = text;
    reportDigests.push({ path: `reports/${route}/${filename}`, digest: createHash("sha256").update(body).digest("hex") });
    await copyFile(join(root, sourcePath), join(destination, filename));
    await exportModelArtifacts(root, output, market, ticker, filename.replace(/\.md$/u, ""), text, sourcePath);
    const title = /^#\s+(.+)$/mu.exec(text)?.[1] ?? ticker;
    return { period: filename.replace(/\.md$/u, ""), path: `/data/reports/${route}/${filename}`, title,
      ...reportMetadata(sourcePath, body, policy, state) };
  }));
  return { reports, basisMarkdown, reportDigests };
}
async function readOptionalJson(root, relativePath) {
  try { return JSON.parse(await readFile(join(root, relativePath), "utf8")); }
  catch (error) { if (error.code === "ENOENT") return null; throw error; }
}
function resolveAhBridge(symbol, bridgeData) {
  if (!bridgeData) return null;
  const pair = (bridgeData.ahPairs ?? []).find((item) => item.aSymbol === symbol || item.hSymbol === symbol);
  const roster = bridgeData.eligibility;
  const researchOnly = bridgeData.researchOnly?.symbols.includes(symbol)
    || (symbol.startsWith("HK:") && roster && !roster.stocks.includes(symbol));
  if (pair && !researchOnly) {
    const isA = pair.aSymbol === symbol;
    return { role: isA ? "A" : "H", pairSymbol: isA ? pair.hSymbol : pair.aSymbol, pairName: pair.name, issuer: pair.issuer,
      sharesRatio: pair.sharesRatio, hShareStructure: pair.hShareStructure,
      aDividendTaxRateOver1Y: pair.aDividendTaxRateOver1Y, southboundDividendTaxRate: pair.southboundDividendTaxRate,
      taxNote: pair.taxNote };
  }
  if (symbol.startsWith("HK:") && bridgeData.pureHkDefaults) {
    const override = bridgeData.pureHkDefaults.overrides?.[symbol];
    return { role: "HK_ONLY", pairSymbol: null, pairName: null, issuer: symbol, sharesRatio: null,
      hShareStructure: override?.hShareStructure ?? "hk_general", aDividendTaxRateOver1Y: null,
      ...(researchOnly && { southboundUnavailableOn: roster?.asOf ?? bridgeData.researchOnly.checkedOn }),
      southboundDividendTaxRate: researchOnly ? null : override?.southboundDividendTaxRate ?? bridgeData.pureHkDefaults.defaultSouthboundDividendTaxRate,
      taxNote: researchOnly ? "沪深港股通可买名单均未收录，股息按税前金额研究。" : override?.taxNote ?? bridgeData.pureHkDefaults.defaultNote };
  }
  return null;
}
export function projectCompany(row, reports, member, policy, task = null, context = {}) {
  const metadata = reports.find((report) => report.sourcePath === row.basis_report_path);
  const display = displayEligibility(row, metadata);
  const issue = row.last_revision?.display_issue;
  const industry = row.industry || member?.industry || "未分类";
  const track = member?.track ?? (display.eligible ? row.decision_profile?.track : null) ?? "compounder";
  const industryTopic = (display.eligible ? row.decision_profile?.industry_topic : null)
    ?? member?.industry_topic ?? context.topicRoutes?.industryToTopic?.[industry] ?? null;
  const industryState = industryTopic ? (context.industryStates?.get(industryTopic) ?? null) : null;
  const ahBridge = resolveAhBridge(row.symbol, context.ahBridge);
  const tradability = deriveTradability(row.symbol, ahBridge);
  const reviewHighlights = display.eligible && context.basisMarkdown ? extractReviewHighlights(context.basisMarkdown) : [];
  return {
    symbol: row.symbol, ticker: row.symbol.startsWith("CN:") ? row.symbol.slice(3) : row.symbol.replace(":", "-"),
    code: row.symbol.slice(3), market: row.symbol.slice(0, 2),
    quoteCurrency: ({ CN: "CNY", HK: "HKD" })[row.symbol.slice(0, 2)] ?? "CNY",
    issuer: member?.issuer ?? row.symbol, financialBasis: row.financial_basis ?? null,
    securityBasis: row.security_basis ?? null, name: row.name || reports[0]?.title || row.symbol,
    exchange: row.exchange ?? "—", industry,
    track, industryTopic, industryState, ahBridge, tradability, reviewHighlights,
    status: row.status, universeStatus: row.universe_status ?? "unregistered",
    hasResearchState: row.hasResearchState !== false,
    inQualityPool: Boolean(member), qualityTier: member?.tier ?? null,
    updatedAt: row.updated_at ?? null, informationCutoff: row.information_cutoff ?? null,
    display, standardId: metadata?.standardId ?? null, standardLabel: metadata?.standardLabel ?? "未验收",
    acceptedAt: metadata?.acceptedAt ?? null,
    // No old number or conclusion enters the current machine-readable catalog.
    // Historical text remains available only via the explicit report reader.
    summary: display.eligible ? row.summary || "暂无结论摘要。" : "",
    keyLogic: display.eligible && Array.isArray(row.key_logic) ? row.key_logic : [],
    risks: display.eligible && Array.isArray(row.risks) ? row.risks : [],
    valueRange: display.eligible ? row.value_range ?? null : null,
    valuationNote: display.eligible ? row.valuation_note ?? null : null,
    returnModel: display.eligible ? row.return_model ?? null : null,
    returnModelNote: display.eligible ? row.return_model_note ?? null : null,
    returnModelDisplayIssue: display.eligible && issue?.base_report === row.basis_report_path
      && issue?.model_as_of === row.information_cutoff ? issue : null,
    decisionProfile: display.eligible ? row.decision_profile ?? null : null,
    scenarios: display.eligible ? row.scenarios ?? null : null,
    capitalReturnProfile: display.eligible ? row.capital_return_profile ?? null : null,
    basisReportPath: row.basis_report_path ?? null,
    reportPeriod: row.report_period ?? null,
    reportUpdatedAt: row.last_research_at ?? null,
    latestReportPeriod: reports[0]?.period ?? null,
    pendingReportPeriod: task?.report_period ?? null,
    pendingTaskKind: task?.trigger_kind ?? null,
    reports,
  };
}
async function collectResearchDocuments(output, publications, companies, industryCatalog) {
  await mkdir(join(output, "documents"), { recursive: true });
  for (const doc of publications) await writeFile(join(output, "documents", `${doc.id}.md`), doc.markdown, "utf8");
  await mkdir(join(output, "indicators"), { recursive: true });
  for (const doc of publications) if (doc.indicatorData) await writeFile(join(output, "indicators", `${doc.topic}.json`), JSON.stringify(doc.indicatorData, null, 2), "utf8");
  const documents = publications.map((doc) => { const metadata = { ...doc }; delete metadata.markdown; delete metadata.indicatorData; return metadata; });
  const companyReportPaths = companies.flatMap((company) => company.reports.map((report) => report.sourcePath)).sort();
  await writeFile(join(output, "documents.json"), JSON.stringify({ schemaVersion: 1, documents, companyReportPaths, industryCatalog }, null, 2), "utf8");
}
export function makeExports(catalog, scope) {
  const companies = currentResults(catalog.companies, scope);
  return { generatedAt: catalog.generatedAt, scope, activeStandard: catalog.standard,
    count: companies.length, companies };
}
function csvCell(value) {
  let text = value == null ? "" : String(value);
  if (/^[=+@-]/u.test(text)) text = `'${text}`;
  return `"${text.replaceAll('"', '""')}"`;
}
async function exportCurrent(output, catalog, scope, basename) {
  const data = makeExports(catalog, scope);
  await writeFile(join(output, `${basename}.json`), `${JSON.stringify(data)}\n`, "utf8");
  const lines = [["公司", "代码", "研究标准", "资料截止", "完成入库", "价值低端", "价值高端", "币种", "研究结论", "当前摘要"]];
  for (const company of data.companies) lines.push([company.name, company.symbol, company.standardId,
    company.informationCutoff, company.acceptedAt, company.valueRange?.low, company.valueRange?.high,
    company.valueRange?.currency, company.status, company.summary]);
  await writeFile(join(output, `${basename}.csv`), `\uFEFF${lines.map((line) => line.map(csvCell).join(",")).join("\r\n")}\r\n`, "utf8");
}
async function mapBounded(items, concurrency, mapper) {
  const results = new Array(items.length);
  let cursor = 0;
  async function worker() {
    while (cursor < items.length) {
      const index = cursor++;
      results[index] = await mapper(items[index], index);
    }
  }
  await Promise.all(Array.from({ length: Math.min(concurrency, items.length || 1) }, () => worker()));
  return results;
}

function stripIndustryState(company) {
  const copy = { ...company };
  delete copy.industryState;
  return copy;
}

const UNIVERSE_FIELDS = [
  "symbol",
  "ticker",
  "code",
  "market",
  "name",
  "industry",
  "inQualityPool",
  "qualityTier",
  "status",
  "universeStatus",
  "hasResearchState",
  "displayEligible",
  "displayState",
  "displayReason",
  "industryTopic",
  "latestReportPeriod",
  "reportUpdatedAt",
  "pendingReportPeriod",
  "pendingTaskKind",
  "reportCount",
  "informationCutoff",
  "ahPairSymbol",
  "southboundUnavailableOn",
];

function encodeUniverseRow(company) {
  return [
    company.symbol,
    company.ticker,
    company.code,
    company.market,
    company.name,
    company.industry,
    company.inQualityPool ? 1 : 0,
    company.qualityTier ?? null,
    company.status,
    company.universeStatus,
    company.hasResearchState ? 1 : 0,
    company.display.eligible ? 1 : 0,
    company.display.state,
    company.display.reason,
    company.industryTopic ?? null,
    company.latestReportPeriod ?? null,
    company.reportUpdatedAt ?? null,
    company.pendingReportPeriod ?? null,
    company.pendingTaskKind ?? null,
    company.reports.length,
    company.informationCutoff ?? null,
    company.ahBridge?.pairSymbol ?? null,
    company.ahBridge?.southboundUnavailableOn ?? null,
  ];
}

export async function buildResearchData(root = repositoryRoot) {
  const output = join(root, "dashboard/public/data");
  const staging = join(root, `dashboard/public/data.__staging__.${process.pid}`);
  const backup = join(root, `dashboard/public/data.__backup__.${process.pid}`);
  assertInside(join(root, "dashboard"), output);
  assertInside(join(root, "dashboard"), staging);
  assertInside(join(root, "dashboard"), backup);
  // Validate policy before touching any generated projection. Missing or
  // malformed policy is an error, never a reason to show the old full catalog.
  const policy = await loadStandards(root);
  const pool = JSON.parse(await readFile(join(root, policy.registry.scope_source), "utf8"));
  if (![2, 3].includes(pool.schema_version) || !Array.isArray(pool.companies)) throw new Error("质量池缺失或格式不正确");
  const screening = await loadScreeningData(root);
  const poolCompanies = screening.pools.flatMap((item) => item.companies);
  const members = new Map(poolCompanies.map((company) => [company.symbol, company]));
  if (members.size !== poolCompanies.length) throw new Error("质量池存在重复代码");
  async function rowsFor(market, filename) {
    try { return parseJsonLines(await readFile(join(root, `coverage/${market}/${filename}.jsonl`), "utf8"), filename); }
    catch (error) { if (error.code === "ENOENT" && market !== "cn-a") return []; throw error; }
  }
  const activeStateMarkets = ["cn-a", "hk"];
  const activeCompanyMarkets = ["CN", "HK"];
  const states = (await Promise.all(activeStateMarkets.map((m) => rowsFor(m, "research_state")))).flat();
  const queue = (await Promise.all(activeStateMarkets.map((m) => rowsFor(m, "research_queue")))).flat();
  const stateSymbols = new Set(states.map((row) => row.symbol));
  if (stateSymbols.size !== states.length) throw new Error("研究状态代码重复");
  const sourceStateCount = states.length;
  const archiveSymbols = [];
  const existingCompanyDirs = new Set();
  for (const market of activeCompanyMarkets) {
    let directories;
    try { directories = await readdir(join(root, "research/companies", market), { withFileTypes: true }); }
    catch (error) { if (error.code === "ENOENT") continue; throw error; }
    for (const entry of directories) {
      const symbol = `${market}:${entry.name}`;
      if (!entry.isDirectory() || !/^(?:CN:[0-9]{6}|HK:[0-9]{5})$/u.test(symbol)) continue;
      existingCompanyDirs.add(symbol);
      if (!stateSymbols.has(symbol) && !members.has(symbol)) archiveSymbols.push(symbol);
    }
  }
  // Pool-only identities are progress placeholders; archive-only identities
  // make every retained report readable without creating research state.
  const rows = [...states, ...poolCompanies.filter((member) => !stateSymbols.has(member.symbol))
    .map((member) => ({ symbol: member.symbol, name: member.name, industry: member.industry,
      status: "unregistered", hasResearchState: false, report_period: null,
      basis_report_path: null })), ...archiveSymbols.map((symbol) => ({ symbol, name: null,
      industry: "历史档案", status: "unregistered", universe_status: "inactive",
      hasResearchState: false, report_period: null, basis_report_path: null }))];
  const [publications, industryCatalog, topicRoutes, ahBridge, qdiiCatalog, globalLeaders, domesticEtfs] = await Promise.all([
    loadPublications(root),
    loadIndustryCatalog(root),
    readOptionalJson(root, "research/industries/topic-routes.json"),
    readOptionalJson(root, "research/markets/ah-southbound-bridge.json"),
    readOptionalJson(root, "research/macro/us-broad-etf/qdii-catalog.json"),
    readOptionalJson(root, "research/benchmarks/global-leaders.json"),
    readOptionalJson(root, "research/markets/domestic-etf-catalog.json"),
  ]);
  const industryTopicLabels = new Map((industryCatalog?.topics ?? []).map((item) => [item.id, item.label]));
  const industryStates = new Map();
  let macroRegime = null;
  let marketBenchmarks = null;
  for (const doc of publications) {
    if (doc.status !== "published" || doc.type !== "report") continue;
    if (doc.kind === "industry" && doc.regionId === "cn" && doc.industryState && !industryStates.has(doc.topic)) {
      industryStates.set(doc.topic, {
        ...doc.industryState,
        topic: doc.topic,
        label: industryTopicLabels.get(doc.topic) ?? doc.topic,
        documentId: doc.id,
        publishedOn: doc.publishedOn,
        informationCutoff: doc.informationCutoff,
      });
    } else if (doc.kind === "macro" && doc.macroState) {
      if (doc.topic === "cross-market-regime" && !macroRegime) {
        macroRegime = { documentId: doc.id, publishedOn: doc.publishedOn, informationCutoff: doc.informationCutoff, ...doc.macroState };
      } else if (doc.topic === "market-valuation" && !marketBenchmarks) {
        marketBenchmarks = { documentId: doc.id, publishedOn: doc.publishedOn, informationCutoff: doc.informationCutoff, ...doc.macroState };
      }
    }
  }
  const projectContext = { topicRoutes, industryStates, ahBridge };
  await rm(staging, { recursive: true, force: true });
  await mkdir(staging, { recursive: true });
  await writeFile(join(staging, "screening-pools.json"), JSON.stringify(screening, null, 2) + "\n", "utf8");
  const tasksBySymbol = new Map(queue.map((item) => [item.symbol, item]));
  for (const row of rows) {
    if (!/^(?:CN:[0-9]{6}|HK:[0-9]{5})$/u.test(row.symbol)) throw new Error(`无效证券代码: ${row.symbol}`);
  }
  const allReportDigests = [];
  const companies = await mapBounded(rows, 24, async (row) => {
    const { reports, basisMarkdown, reportDigests } = existingCompanyDirs.has(row.symbol)
      ? await collectReports(root, staging, row.symbol, policy, row)
      : { reports: [], basisMarkdown: null, reportDigests: [] };
    for (const digest of reportDigests) allReportDigests.push(digest);
    return projectCompany(row, reports, members.get(row.symbol), policy,
      tasksBySymbol.get(row.symbol) ?? null, { ...projectContext, basisMarkdown });
  });
  await collectResearchDocuments(staging, publications, companies, industryCatalog);
  const status = Object.fromEntries(["unseen", "ignore", "covered", "unregistered"]
    .map((name) => [name, companies.filter((company) => company.status === name).length]));
  const queued = queue.filter((item) => item.status === "queued").length;
  const running = queue.filter((item) => item.status === "running").length;
  const generatedAt = new Date().toISOString();
  const environment = {
    macroRegime,
    marketBenchmarks,
    qdiiCatalog,
    domesticEtfs,
    industryStates: [...industryStates.values()],
    ahPairs: ahBridge?.ahPairs ?? [],
    globalBenchmarksCount: globalLeaders?.leaders?.length ?? 0,
  };
  const scope = {
    id: "quality_pool",
    label: "重点跟踪池",
    asOf: screening.pools.map((p) => p.asOf).sort().at(-1),
    count: members.size,
  };
  const stats = {
    total: companies.length,
    researchStateRows: sourceStateCount,
    active: states.filter((row) => row.universe_status === "active").length,
    reports: companies.filter((company) => company.reports.length).length,
    status,
    queue: { queued, running, total: queue.length },
    current: progressCounts(companies),
    allStandard: progressCounts(companies, "all_standard"),
  };
  const catalog = {
    schemaVersion: 2,
    generatedAt,
    standard: policy.active,
    standards: policy.registry.standards,
    scope,
    environment,
    stats,
    companies,
  };

  // Normalized sharded outputs for the web frontend (content-hashed, no generatedAt inside hash).
  const versionHash = createHash("sha256");
  async function writeVersionedJson(relPath, payload) {
    const json = `${JSON.stringify(payload)}\n`;
    versionHash.update(relPath);
    versionHash.update("\0");
    versionHash.update(json);
    const fullPath = join(staging, relPath);
    assertInside(staging, fullPath);
    await writeFile(fullPath, json, "utf8");
  }

  const activeCompanies = companies
    .filter((company) => company.inQualityPool || company.display.eligible)
    .map(stripIndustryState);
  await writeVersionedJson("dashboard-active.json", {
    schemaVersion: 2,
    standard: policy.active,
    standards: policy.registry.standards,
    scope,
    environment,
    stats,
    companies: activeCompanies,
  });

  const reportCompanies = companies.filter((company) => company.reports.length > 0);
  await writeVersionedJson("reports-index.json", {
    schemaVersion: 2,
    standard: policy.active,
    scope,
    stats: { reports: reportCompanies.length },
    companies: reportCompanies.map((company) => ({
      symbol: company.symbol,
      ticker: company.ticker,
      market: company.market,
      name: company.name,
      industry: company.industry,
      inQualityPool: company.inQualityPool,
      basisReportPath: company.basisReportPath,
      standardId: company.standardId,
      latestReportPeriod: company.latestReportPeriod,
      reportUpdatedAt: company.reportUpdatedAt,
      reportCount: company.reports.length,
    })),
  });

  await mkdir(join(staging, "companies"), { recursive: true });
  await mapBounded(reportCompanies, 24, async (company) => {
    const payload = {
      schemaVersion: 2,
      standard: policy.active,
      company: stripIndustryState(company),
      industryState: company.industryState ?? null,
    };
    const json = `${JSON.stringify(payload)}\n`;
    const filePath = join(staging, "companies", `${company.ticker}.json`);
    assertInside(staging, filePath);
    await writeFile(filePath, json, "utf8");
  });
  for (const company of [...reportCompanies].sort((a, b) => a.ticker.localeCompare(b.ticker))) {
    versionHash.update(`companies/${company.ticker}.json\0`);
    versionHash.update(JSON.stringify({ company: stripIndustryState(company), industryState: company.industryState ?? null }));
  }

  await mkdir(join(staging, "sectors"), { recursive: true });
  const sectorTopicIds = [...new Set([
    ...(industryCatalog?.topics ?? []).map((item) => item.id),
    ...industryStates.keys(),
  ])].sort();
  const leadersList = globalLeaders?.leaders ?? [];
  for (const topicId of sectorTopicIds) {
    const topicCompanies = companies
      .filter((company) => isActionableCompany(company) && company.industryTopic === topicId)
      .sort((a, b) => {
        const aQ = a.decisionProfile?.business_quality ?? "Z";
        const bQ = b.decisionProfile?.business_quality ?? "Z";
        return aQ.localeCompare(bQ) || a.ticker.localeCompare(b.ticker);
      })
      .map(stripIndustryState);
    const independentCompanies = companies
      .filter((company) => !isActionableCompany(company) && company.display.eligible && company.industryTopic === topicId)
      .sort((a, b) => a.ticker.localeCompare(b.ticker))
      .map(stripIndustryState);
    await writeVersionedJson(`sectors/${topicId}.json`, {
      schemaVersion: 2,
      topic: topicId,
      industryState: industryStates.get(topicId) ?? null,
      sectorEtfs: domesticEtfs?.sectorEtfs?.[topicId] ?? [],
      leaders: leadersList.filter((leader) => leader.industryTopic === topicId),
      companies: topicCompanies,
      independentCompanies,
    });
  }

  await writeVersionedJson("macro-etfs.json", {
    schemaVersion: 1,
    domesticEtfs: domesticEtfs ? {
      schemaVersion: domesticEtfs.schemaVersion,
      updatedOn: domesticEtfs.updatedOn,
      purpose: domesticEtfs.purpose,
      crossAssetBenchmarks: domesticEtfs.crossAssetBenchmarks ?? [],
      sectorEtfs: {},
    } : null,
  });

  await writeVersionedJson("market-universe.json", {
    schemaVersion: 2,
    fields: UNIVERSE_FIELDS,
    rows: companies.map(encodeUniverseRow),
  });

  versionHash.update("documents.json\0");
  versionHash.update(await readFile(join(staging, "documents.json"), "utf8"));
  for (const item of allReportDigests.sort((a, b) => a.path.localeCompare(b.path))) {
    versionHash.update(`${item.path}\0${item.digest}\n`);
  }
  for (const doc of [...publications].sort((a, b) => a.id.localeCompare(b.id))) {
    versionHash.update(`documents/${doc.id}.md\0`);
    versionHash.update(doc.markdown ?? "");
    if (doc.indicatorData) {
      versionHash.update(`indicators/${doc.topic}.json\0`);
      versionHash.update(JSON.stringify(doc.indicatorData));
    }
  }

  const dataVersion = versionHash.digest("hex").slice(0, 12);
  await writeFile(join(staging, "data-version.json"), `${JSON.stringify({
    schemaVersion: 1,
    version: dataVersion,
    generatedAt,
  }, null, 2)}\n`, "utf8");

  await writeFile(join(staging, "global-benchmarks.json"), JSON.stringify({
    schemaVersion: 1,
    asOf: globalLeaders?.asOf ?? null,
    purpose: globalLeaders?.purpose ?? null,
    leaders: leadersList,
  }, null, 2) + "\n", "utf8");
  const decisionCompanies = currentResults(companies, "all_standard").map((company) => ({
    symbol: company.symbol,
    ticker: company.ticker,
    name: company.name,
    market: company.market,
    issuer: company.issuer,
    quoteCurrency: company.quoteCurrency,
    industry: company.industry,
    inQualityPool: company.inQualityPool,
    qualityTier: company.qualityTier,
    track: company.track,
    industryTopic: company.industryTopic,
    industryState: company.industryState,
    status: company.status,
    universeStatus: company.universeStatus,
    display: company.display,
    returnModelDisplayIssue: company.returnModelDisplayIssue,
    reportPeriod: company.reportPeriod,
    informationCutoff: company.informationCutoff,
    acceptedAt: company.acceptedAt,
    basisReportPath: company.basisReportPath,
    summary: company.summary,
    keyLogic: company.keyLogic,
    risks: company.risks,
    valueRange: company.valueRange,
    valuationNote: company.valuationNote,
    returnModel: company.returnModel,
    returnModelNote: company.returnModelNote,
    decisionProfile: company.decisionProfile,
    scenarios: company.scenarios,
    capitalReturnProfile: company.capitalReturnProfile,
    ahBridge: company.ahBridge,
    tradability: company.tradability,
  }));
  const actionableCount = decisionCompanies.filter(isActionableCompany).length;
  const independentResearchCount = decisionCompanies.filter((company) => !company.inQualityPool).length;
  const scenariosCount = decisionCompanies.filter((company) => hasCompleteScenarios(company.scenarios)).length;
  await writeFile(join(staging, "decision-index.json"), JSON.stringify({
    schemaVersion: 1,
    generatedAt: catalog.generatedAt,
    activeStandard: policy.active.id,
    tradingProfile: {
      activeMarkets: activeCompanyMarkets,
      hkChannel: ahBridge?.channel ?? "southbound_stock_connect",
      hkEligibilityAsOf: ahBridge?.eligibility?.asOf ?? null,
      hkAnnouncedChanges: ahBridge?.eligibility?.announcedChanges ?? [],
      usChannel: "domestic_qdii_etf",
      taxRules: ahBridge?.taxRules ?? null,
    },
    coverageSummary: {
      totalQualified: decisionCompanies.length,
      actionableCount,
      independentResearchCount,
      scenariosCount,
      missingScenariosCount: decisionCompanies.length - scenariosCount,
    },
    macro: {
      regime: macroRegime,
      marketBenchmarks,
      qdiiCatalog,
      domesticEtfs,
    },
    industries: [...industryStates.values()].sort((a, b) => a.topic.localeCompare(b.topic)),
    globalBenchmarks: leadersList,
    ahPairs: ahBridge?.ahPairs ?? [],
    sectorEtfs: domesticEtfs?.sectorEtfs ?? {},
    companies: decisionCompanies,
  }, null, 2) + "\n", "utf8");
  const companyGaps = decisionCompanies.filter(c => c.inQualityPool && c.status === "covered").map(c => ({
    symbol: c.symbol, name: c.name, reportPeriod: c.reportPeriod, basisReportPath: c.basisReportPath,
    track: c.track, qualityTier: c.qualityTier,
    needsScenarios: !hasCompleteScenarios(c.scenarios) && Boolean(c.valueRange),
    reviewValuationFeasibility: !c.valueRange,
    needsVariantView: !c.decisionProfile?.variant_view,
    needsExecutionNotes: !c.decisionProfile?.execution_notes,
  })).filter(c => c.needsScenarios || c.reviewValuationFeasibility || c.needsVariantView || c.needsExecutionNotes);
  await writeFile(join(staging, "research-gaps.json"), JSON.stringify({
    standard: policy.active.id, companies: companyGaps,
    industries: [...industryStates.values()].filter(i => !i.playbookNote).map(i => ({ topic: i.topic, label: i.label, report: i.documentId })),
  }, null, 2) + "\n");
  await exportCurrent(staging, catalog, "quality_pool", "current-research");
  await exportCurrent(staging, catalog, "all_standard", "all-current-research");
  for (const market of activeCompanyMarkets) {
    const subset = { ...catalog, companies: companies.filter((c) => c.market === market) };
    await exportCurrent(staging, subset, "quality_pool", `current-research-${market}`);
    await exportCurrent(staging, subset, "all_standard", `all-current-research-${market}`);
  }
  const progress = companies.filter((company) => company.inQualityPool).map((company) => ({
    symbol: company.symbol, name: company.name, qualityTier: company.qualityTier,
    hasResearchState: company.hasResearchState, display: company.display,
    informationCutoff: company.informationCutoff, reportPeriod: company.reportPeriod,
    basisReportPath: company.basisReportPath, pendingReportPeriod: company.pendingReportPeriod,
  }));
  await writeFile(join(staging, "research-progress.json"), JSON.stringify({ scope: catalog.scope,
    standard: catalog.standard, stats: catalog.stats.current, companies: progress }), "utf8");

  // Safely swap staging into output while keeping a rollback backup until rename succeeds.
  await rm(backup, { recursive: true, force: true });
  let hadOutput = false;
  try {
    await rename(output, backup);
    hadOutput = true;
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
  try {
    await rename(staging, output);
  } catch (error) {
    if (hadOutput) await rename(backup, output).catch(() => {});
    throw error;
  }
  if (hadOutput) await rm(backup, { recursive: true, force: true });

  process.stdout.write(`Research data (${dataVersion}): ${sourceStateCount} state rows; ${members.size} pool companies; ${catalog.stats.current.completed} current-standard results; ${reportCompanies.length} company shards\n`);
  return catalog;
}
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await buildResearchData();
