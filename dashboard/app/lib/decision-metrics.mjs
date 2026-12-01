import { matchingQuoteCurrency } from "./market-quotes.mjs";
import { calculateIrrRange } from "./irr.mjs";
import { isCurrentResult } from "./display-policy.mjs";

/** @type {Record<string, string>} */
export const TRACK_LABELS = {
  compounder: "复利质量",
  inflection_growth: "产业拐点",
};

/** @type {Record<string, string>} */
export const CYCLE_STAGE_LABELS = {
  upcycle_tight: "上行景气",
  inflection_bottom: "底部拐点",
  mature_stable: "成熟稳定",
  downcycle_clearing: "下行出清",
  overcapacity: "产能过剩",
};

/** @type {Record<string, string>} */
export const PROFIT_TREND_LABELS = {
  expanding: "利润扩张",
  stable: "利润平稳",
  contracting: "利润承压",
};

/** @type {Record<string, string>} */
export const MACRO_ALIGN_LABELS = {
  tailwind: "宏观顺风",
  neutral: "宏观中性",
  headwind: "宏观逆风",
};

/** @type {Record<string, string>} */
export const QUALITY_LABELS = {
  A: "A · 卓越",
  B: "B · 良好",
  C: "C · 一般",
};

/** @type {Record<string, string>} */
export const ETF_CATEGORY_LABELS = {
  cn_broad: "A股宽基",
  hk_connect: "港股通/恒科",
  global_qdii: "跨境QDII",
  defensive: "国债/黄金/红利防守",
};

/** @type {Record<string, string>} */
export const LIQUIDITY_TIER_LABELS = {
  high: "高流动性",
  medium: "中等流动性",
  low: "低流动性 · 慎控规模",
};

/** @type {Record<string, string>} */
export const PREDICTABILITY_LABELS = {
  high: "高可预见",
  medium: "中可预见",
  low: "低可预见",
};

/** @type {Record<string, number>} */
export const CYCLE_ORDER = {
  inflection_bottom: 0,
  upcycle_tight: 1,
  mature_stable: 2,
  downcycle_clearing: 3,
  overcapacity: 4,
};

/**
 * Compute dynamic four-scenario upside/downside asymmetry from slow scenario anchors and live price.
 * @param {any} company
 * @param {any} [quote]
 * @returns {{ cyclicalDownside: number, structuralDownside: number, bullUpside: number, oddsRatio: number, downsideCovered: boolean } | null}
 */
export function scenarioAsymmetry(company, quote) {
  if (!isCurrentResult(company, "all_standard") || !company?.scenarios) return null;
  if (!matchingQuoteCurrency(quote, company.scenarios.currency)) return null;
  const price = quote?.price;
  if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) return null;
  const { structural_bear: structuralBear, cyclical_bear: cyclicalBear, bull } = company.scenarios;
  if (![structuralBear, cyclicalBear, bull].every((v) => typeof v === "number" && Number.isFinite(v) && v >= 0)) {
    return null;
  }
  const cyclicalDownside = (cyclicalBear - price) / price;
  const structuralDownside = (structuralBear - price) / price;
  const bullUpside = (bull - price) / price;
  const downsideCovered = price <= cyclicalBear;
  const oddsRatio = bullUpside <= 0
    ? 0
    : downsideCovered
      ? Infinity
      : bullUpside / Math.abs(cyclicalDownside);
  return {
    cyclicalDownside,
    structuralDownside,
    bullUpside,
    oddsRatio,
    downsideCovered,
  };
}

/**
 * Estimate Southbound Stock Connect dividend-tax-adjusted IRR for HK stocks without mutating capital gains (0% tax).
 * @param {any} company
 * @param {any} [quote]
 * @param {3 | 5} [horizonYears]
 * @returns {{ taxRate: number, irr: { low: number | null, midpoint: number | null, high: number | null } } | null}
 */
export function southboundAfterTaxIrr(company, quote, horizonYears = 5) {
  if (!company || company.market !== "HK" || company.ahBridge?.southboundUnavailableOn) return null;
  if (!isCurrentResult(company, "all_standard") || company.returnModelDisplayIssue) return null;
  if (!company.returnModel || company.returnModel.model_as_of !== company.informationCutoff) return null;
  if (!matchingQuoteCurrency(quote, company.returnModel.currency)) return null;
  const taxRate = company.capitalReturnProfile?.southbound_dividend_tax_rate ?? company.ahBridge?.southboundDividendTaxRate ?? null;
  if (typeof taxRate !== "number" || !Number.isFinite(taxRate) || taxRate <= 0 || taxRate >= 1) return null;
  const afterTaxModel = {
    schema_version: company.returnModel.schema_version,
    method: company.returnModel.method,
    currency: company.returnModel.currency,
    model_as_of: company.returnModel.model_as_of,
    base_case_distributions_per_share: company.returnModel.base_case_distributions_per_share.map((/** @type {number} */ d) => d * (1 - taxRate)),
    base_case_terminal_equity_value_range_per_share: company.returnModel.base_case_terminal_equity_value_range_per_share,
  };
  const irr = calculateIrrRange(quote?.price, afterTaxModel, horizonYears);
  if (!irr) return null;
  return { taxRate, irr };
}

/**
 * Filter companies by executive decision lens without inventing hidden scores.
 * @param {any} company
 * @param {any} [quote]
 * @param {string} [lens]
 * @returns {boolean}
 */
export function matchesDecisionLens(company, quote, lens = "all") {
  if (!lens || lens === "all") return true;
  if (lens === "core_defense") {
    const qualityOk = company.decisionProfile
      ? company.decisionProfile.business_quality === "A"
      : company.qualityTier === "core_moat";
    const riskOk = company.decisionProfile ? company.decisionProfile.downside_risk !== "high" : true;
    const macroOk = company.industryState?.macroAlignment !== "headwind";
    const asym = scenarioAsymmetry(company, quote);
    const priceNotOverstretched = asym ? asym.bullUpside > -0.1 : true;
    return qualityOk && riskOk && macroOk && priceNotOverstretched;
  }
  if (lens === "inflection_odds") {
    return company.track === "inflection_growth"
      || company.industryState?.inflectionCandidate === true
      || company.industryState?.cycleStage === "inflection_bottom"
      || company.industryState?.cycleStage === "upcycle_tight";
  }
  if (lens === "ah_southbound") {
    return !company.ahBridge?.southboundUnavailableOn && (company.market === "HK" || Boolean(company.ahBridge?.pairSymbol));
  }
  return true;
}

/**
 * Determine whether a company belongs to the user's actionable quality pool (excludes non-southbound / independent-only).
 * @param {any} company
 * @returns {boolean}
 */
export function isActionableCompany(company) {
  return isCurrentResult(company, "quality_pool")
    && company?.tradability?.eligible !== false
    && !company?.ahBridge?.southboundUnavailableOn;
}

/**
 * Compute effective 5-year midpoint IRR (after Southbound dividend tax for eligible HK stocks, pre-tax for A shares).
 * @param {any} company
 * @param {any} [quote]
 * @param {3 | 5} [horizonYears]
 * @returns {{ midpoint: number, low: number | null, high: number | null, afterTax: boolean, taxRate: number | null } | null}
 */
export function effectiveAnnualIrr(company, quote, horizonYears = 5) {
  if (!company || !isCurrentResult(company, "all_standard") || company.returnModelDisplayIssue) return null;
  if (!company.returnModel || company.returnModel.model_as_of !== company.informationCutoff) return null;
  if (!matchingQuoteCurrency(quote, company.returnModel.currency)) return null;
  if (company.market === "HK" && !company.ahBridge?.southboundUnavailableOn) {
    const post = southboundAfterTaxIrr(company, quote, horizonYears);
    if (post?.irr?.midpoint != null) {
      return {
        midpoint: post.irr.midpoint,
        low: post.irr.low,
        high: post.irr.high,
        afterTax: true,
        taxRate: post.taxRate,
      };
    }
  }
  const base = calculateIrrRange(quote?.price, company.returnModel, horizonYears);
  if (!base || base.midpoint == null) return null;
  return {
    midpoint: base.midpoint,
    low: base.low,
    high: base.high,
    afterTax: false,
    taxRate: company.market === "CN" ? 0 : null,
  };
}

function quoteForCompany(company, quotesMap) {
  if (!quotesMap || !company) return undefined;
  return quotesMap instanceof Map ? quotesMap.get(company.ticker) : quotesMap[company.ticker];
}

function priceValuationZone(company, price) {
  if (typeof price !== "number" || !Number.isFinite(price) || price <= 0) return null;
  const sc = company?.scenarios;
  if (sc) {
    if (typeof sc.structural_bear === "number" && price <= sc.structural_bear) return "below_structural_bear";
    if (typeof sc.cyclical_bear === "number" && price <= sc.cyclical_bear) return "below_cyclical_bear";
    if (typeof sc.base_low === "number" && price < sc.base_low) return "below_base";
    if (typeof sc.base_high === "number" && price <= sc.base_high) return "in_base";
    if (typeof sc.bull === "number" && price <= sc.bull) return "above_base";
    if (typeof sc.bull === "number" && price > sc.bull) return "above_bull";
  }
  const vr = company?.valueRange;
  if (vr) {
    if (price < vr.low) return "below_base";
    if (price <= vr.high) return "in_base";
    return "above_base";
  }
  return null;
}

/**
 * Group actionable companies into three executive hitting-zone buckets and A/H live comparisons.
 * @param {any[]} companies
 * @param {Map<string, any> | Record<string, any>} [quotesMap]
 * @param {any[]} [ahPairs]
 * @param {number | null} [hkdCnyRate]
 */
export function classifyWarRoomBuckets(companies, quotesMap = new Map(), ahPairs = [], hkdCnyRate = null) {
  const actionable = (companies ?? []).filter(isActionableCompany);
  const enrich = (company) => {
    const quote = quoteForCompany(company, quotesMap);
    const asym = scenarioAsymmetry(company, quote);
    const irr = effectiveAnnualIrr(company, quote, 5);
    const price = quote && matchingQuoteCurrency(quote, company.quoteCurrency) ? quote.price : null;
    const lowRatio = price != null && company.valueRange?.low > 0 ? price / company.valueRange.low : null;
    return { company, quote, price, asym, irr, lowRatio, zone: priceValuationZone(company, price) };
  };

  const scoreCore = (row) => {
    let score = 0;
    if (row.asym?.downsideCovered) score += 40;
    else if (row.lowRatio != null && row.lowRatio <= 1.0) score += 25;
    else if (row.lowRatio != null && row.lowRatio <= 1.1) score += 10;
    if (row.irr?.midpoint != null) score += Math.min(35, Math.max(-10, row.irr.midpoint * 200));
    if (row.company.scenarios) score += 5;
    return score;
  };

  const coreDefense = actionable
    .filter((company) => {
      const track = company.track ?? "compounder";
      const quality = company.decisionProfile?.business_quality;
      const isA = quality ? quality === "A" : company.qualityTier === "core_moat";
      const riskOk = company.decisionProfile ? company.decisionProfile.downside_risk !== "high" : true;
      const macroOk = company.industryState?.macroAlignment !== "headwind";
      return track === "compounder" && isA && riskOk && macroOk;
    })
    .map(enrich)
    .filter((row) => !row.asym || row.asym.bullUpside > -0.1)
    .sort((a, b) => scoreCore(b) - scoreCore(a)
      || String(b.company.acceptedAt ?? "").localeCompare(String(a.company.acceptedAt ?? ""))
      || a.company.ticker.localeCompare(b.company.ticker))
    .slice(0, 8);

  const scoreInflection = (row) => {
    let score = 0;
    if (row.asym?.downsideCovered) score += 50;
    else if (row.asym?.oddsRatio != null && Number.isFinite(row.asym.oddsRatio)) score += Math.min(40, row.asym.oddsRatio * 8);
    if (row.irr?.midpoint != null) score += Math.min(25, Math.max(-10, row.irr.midpoint * 150));
    if (row.company.track === "inflection_growth") score += 8;
    if (row.company.industryState?.cycleStage === "inflection_bottom") score += 6;
    if (row.company.scenarios) score += 4;
    return score;
  };

  const inflectionOdds = actionable
    .filter((company) => company.track === "inflection_growth"
      || company.industryState?.cycleStage === "inflection_bottom"
      || company.industryState?.cycleStage === "upcycle_tight"
      || company.industryState?.inflectionCandidate === true)
    .map(enrich)
    .sort((a, b) => scoreInflection(b) - scoreInflection(a)
      || String(b.company.acceptedAt ?? "").localeCompare(String(a.company.acceptedAt ?? ""))
      || a.company.ticker.localeCompare(b.company.ticker))
    .slice(0, 8);

  const bySymbol = new Map((companies ?? []).map((company) => [company.symbol, company]));
  const ahComparisons = (ahPairs ?? []).flatMap((pair) => {
    const aComp = bySymbol.get(pair.aSymbol);
    const hComp = bySymbol.get(pair.hSymbol);
    if (!aComp || !hComp || !isCurrentResult(aComp, "all_standard") || !isCurrentResult(hComp, "all_standard")) {
      return [];
    }
    const aQuote = quoteForCompany(aComp, quotesMap);
    const hQuote = quoteForCompany(hComp, quotesMap);
    const aIrr = effectiveAnnualIrr(aComp, aQuote, 5);
    const hAfterTax = effectiveAnnualIrr(hComp, hQuote, 5);
    const aPrice = aQuote && matchingQuoteCurrency(aQuote, "CNY") ? aQuote.price : null;
    const hPrice = hQuote && matchingQuoteCurrency(hQuote, "HKD") ? hQuote.price : null;
    const validRate = typeof hkdCnyRate === "number" && Number.isFinite(hkdCnyRate) && hkdCnyRate > 0 ? hkdCnyRate : null;
    const hPriceInCny = hPrice != null && validRate != null ? hPrice * validRate * (pair.sharesRatio ?? 1) : null;
    const haDiscountPct = aPrice != null && hPriceInCny != null ? (hPriceInCny - aPrice) / aPrice : null;
    const irrSpread = aIrr && hAfterTax ? hAfterTax.midpoint - aIrr.midpoint : null;
    return [{
      pair,
      aCompany: aComp,
      hCompany: hComp,
      aPrice,
      hPrice,
      aIrr: aIrr?.midpoint ?? null,
      hAfterTaxIrr: hAfterTax?.midpoint ?? null,
      taxRate: hAfterTax?.taxRate ?? pair.southboundDividendTaxRate,
      irrSpread,
      haDiscountPct,
      preferredSide: irrSpread == null ? null : irrSpread >= 0.005 ? "H" : irrSpread <= -0.005 ? "A" : "neutral",
    }];
  }).sort((a, b) => Math.abs(b.irrSpread ?? 0) - Math.abs(a.irrSpread ?? 0));

  return { coreDefense, inflectionOdds, ahComparisons };
}

/**
 * Analyze user-entered local portfolio holdings for hidden macro/factor exposure concentration and thesis alerts.
 * @param {{ symbol: string, weightPct: number }[]} holdings
 * @param {Map<string, any>} companiesBySymbol
 * @param {Map<string, any>} [etfsBySymbol]
 * @param {Map<string, any> | Record<string, any>} [quotesMap]
 */
export function analyzePortfolioExposure(holdings, companiesBySymbol, etfsBySymbol = new Map(), quotesMap = new Map()) {
  const valid = (holdings ?? []).filter((item) => item && typeof item.symbol === "string" && item.symbol.trim() && Number.isFinite(item.weightPct) && item.weightPct > 0);
  const totalWeight = valid.reduce((sum, item) => sum + item.weightPct, 0);
  const byBucket = { CN: 0, HK: 0, ETF_QDII: 0, OTHER: 0 };
  /** @type {Map<string, { tag: string, weightPct: number, symbols: string[] }>} */
  const tagMap = new Map();
  /** @type {Map<string, { topic: string, label: string, weightPct: number, symbols: string[] }>} */
  const topicMap = new Map();
  const rows = [];

  for (const item of valid) {
    const raw = item.symbol.trim().toUpperCase();
    const normalized = raw.includes(":") ? raw : (/^(?:5|15|16)\d{4}$/u.test(raw) || /^\d{6}$/u.test(raw) ? `CN:${raw}` : /^\d{5}$/u.test(raw) ? `HK:${raw}` : raw);
    const company = companiesBySymbol.get(normalized);
    const etf = etfsBySymbol.get(normalized);
    const pct = totalWeight > 0 ? (item.weightPct / totalWeight) * 100 : item.weightPct;

    if (etf) {
      byBucket.ETF_QDII += pct;
      const etfTag = etf.category === "global_qdii" ? "海外/QDII敞口" : etf.category === "defensive" ? "防守/利率黄金" : etf.trackedIndex;
      const existing = tagMap.get(etfTag) ?? { tag: etfTag, weightPct: 0, symbols: [] };
      existing.weightPct += pct;
      existing.symbols.push(etf.name);
      tagMap.set(etfTag, existing);
      rows.push({ symbol: normalized, name: etf.name, kind: "etf", weightPct: item.weightPct, normalizedPct: pct, zone: null, irr: null, thesisBreakers: [], tradable: true });
      continue;
    }

    if (company) {
      if (company.market === "HK") byBucket.HK += pct;
      else byBucket.CN += pct;
      const tags = company.decisionProfile?.exposure_tags ?? [];
      for (const tag of tags) {
        const entry = tagMap.get(tag) ?? { tag, weightPct: 0, symbols: [] };
        entry.weightPct += pct;
        if (!entry.symbols.includes(company.name)) entry.symbols.push(company.name);
        tagMap.set(tag, entry);
      }
      if (company.industryTopic) {
        const label = company.industryState?.label ?? company.industry ?? company.industryTopic;
        const entry = topicMap.get(company.industryTopic) ?? { topic: company.industryTopic, label, weightPct: 0, symbols: [] };
        entry.weightPct += pct;
        if (!entry.symbols.includes(company.name)) entry.symbols.push(company.name);
        topicMap.set(company.industryTopic, entry);
      }
      const quote = quoteForCompany(company, quotesMap);
      const price = quote && matchingQuoteCurrency(quote, company.quoteCurrency) ? quote.price : null;
      const irr = effectiveAnnualIrr(company, quote, 5);
      rows.push({
        symbol: normalized,
        ticker: company.ticker,
        name: company.name,
        kind: "company",
        weightPct: item.weightPct,
        normalizedPct: pct,
        zone: priceValuationZone(company, price),
        price,
        irr: irr?.midpoint ?? null,
        thesisBreakers: company.decisionProfile?.thesis_breakers ?? [],
        tradable: company.tradability?.eligible !== false,
      });
      continue;
    }

    byBucket.OTHER += pct;
    rows.push({ symbol: normalized, name: normalized, kind: "unknown", weightPct: item.weightPct, normalizedPct: pct, zone: null, irr: null, thesisBreakers: [], tradable: true });
  }

  const exposureTags = [...tagMap.values()]
    .map((entry) => ({ ...entry, warning: entry.weightPct >= 30 }))
    .sort((a, b) => b.weightPct - a.weightPct);
  const industryConcentrations = [...topicMap.values()]
    .map((entry) => ({ ...entry, warning: entry.weightPct >= 30 }))
    .sort((a, b) => b.weightPct - a.weightPct);

  return { totalWeight, byBucket, exposureTags, industryConcentrations, rows };
}

/**
 * Compute linear 0-100% coordinates for a four-scenario price ruler.
 * @param {any} scenarios
 * @param {number | null | undefined} [price]
 */
export function scenarioRulerPositions(scenarios, price) {
  if (!scenarios) return null;
  const anchors = [scenarios.structural_bear, scenarios.cyclical_bear, scenarios.base_low, scenarios.base_high, scenarios.bull]
    .filter((v) => typeof v === "number" && Number.isFinite(v));
  if (anchors.length < 2) return null;
  const hasPrice = typeof price === "number" && Number.isFinite(price) && price > 0;
  const values = hasPrice ? [...anchors, price] : anchors;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min;
  const toPct = (value) => {
    if (typeof value !== "number" || !Number.isFinite(value)) return null;
    if (span <= 0) return 50;
    return Math.max(0, Math.min(100, ((value - min) / span) * 100));
  };
  return {
    min,
    max,
    structuralBearPct: toPct(scenarios.structural_bear),
    cyclicalBearPct: toPct(scenarios.cyclical_bear),
    baseLowPct: toPct(scenarios.base_low),
    baseHighPct: toPct(scenarios.base_high),
    bullPct: toPct(scenarios.bull),
    pricePct: hasPrice ? toPct(price) : null,
  };
}
