import { matchingQuoteCurrency } from "./market-quotes.mjs";
import { checkedEvents, checkedTurnover, DEFAULT_IRR_HURDLE, MIN_DAILY_TURNOVER, recentQuote } from "./execution-snapshot.mjs";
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

/** @type {Record<string, string>} */
export const VALUATION_ZONE_LABELS = {
  below_structural_bear: "低于结构受损底",
  below_cyclical_bear: "低于周期底锚点",
  below_base: "低于合理区间下沿",
  in_base: "处于合理区间内",
  above_base: "高于合理区间",
  above_bull: "涨破乐观锚点",
};

/** @type {Record<string, number>} */
export const CYCLE_ORDER = {
  inflection_bottom: 0,
  upcycle_tight: 1,
  mature_stable: 2,
  downcycle_clearing: 3,
  overcapacity: 4,
};

export function hasCompleteScenarios(scenarios) {
  return ["structural_bear", "cyclical_bear", "base_low", "base_high", "bull"]
    .every(key => Number.isFinite(scenarios?.[key]));
}

/**
 * Compute dynamic four-scenario upside/downside asymmetry from slow scenario anchors and live price.
 * @param {any} company
 * @param {any} [quote]
 * @returns {{ cyclicalDownside: number, structuralDownside: number, bullUpside: number, oddsRatio: number, downsideCovered: boolean } | null}
 */
export function scenarioAsymmetry(company, quote) {
  if (!isCurrentResult(company, "all_standard") || !hasCompleteScenarios(company?.scenarios)) return null;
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
  if (!company || company.market !== "HK" || company.tradability?.eligible === false || company.ahBridge?.southboundUnavailableOn
      || company.decisionProfile?.execution_notes?.southbound_inclusion_risk === "unavailable") return null;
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
  if (lens === "a_grade_watch") {
    const qualityOk = company.decisionProfile
      ? company.decisionProfile.business_quality === "A"
      : company.qualityTier === "core_moat";
    if (!qualityOk) return false;
    const price = quote?.price;
    if (typeof price === "number" && Number.isFinite(price) && price > 0) {
      if (hasCompleteScenarios(company?.scenarios) && matchingQuoteCurrency(quote, company.scenarios.currency)) {
        return price <= company.scenarios.base_high && price > company.scenarios.structural_bear;
      }
      if (company.valueRange && matchingQuoteCurrency(quote, company.valueRange.currency)
          && typeof company.valueRange.high === "number" && Number.isFinite(company.valueRange.high)) {
        return price <= company.valueRange.high;
      }
    }
    return true;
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
    && company?.status === "covered"
    && company?.tradability?.eligible === true
    && company?.decisionProfile?.execution_notes?.southbound_inclusion_risk !== "unavailable"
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
  if (company.market === "HK") {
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
    return null;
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

/**
 * Compute reverse-DCF implied entry price range for a target annual return hurdle,
 * holding the model's 5Y distributions and terminal equity value fixed.
 * @param {any} company
 * @param {number} hurdleRate
 * @param {{ horizonYears?: 3 | 5, quote?: any, allowNonSouthboundPretax?: boolean }} [options]
 */
export function hurdleEntryPrice(company, hurdleRate, options = {}) {
  const { horizonYears = 5, quote = null, allowNonSouthboundPretax = false } = options;
  if (!company || !isCurrentResult(company, "all_standard") || company.returnModelDisplayIssue) return null;
  if (!company.returnModel || company.returnModel.model_as_of !== company.informationCutoff) return null;
  if (typeof hurdleRate !== "number" || !Number.isFinite(hurdleRate) || hurdleRate <= -0.99) return null;
  const rm = company.returnModel;
  if (!Array.isArray(rm.base_case_distributions_per_share) || rm.base_case_distributions_per_share.length < horizonYears) {
    return null;
  }
  const termRange = horizonYears === 5
    ? rm.base_case_terminal_equity_value_range_per_share?.year_5
    : horizonYears === 3
      ? rm.base_case_terminal_equity_value_range_per_share?.year_3
      : null;
  if (
    !termRange
    || typeof termRange.low !== "number"
    || !Number.isFinite(termRange.low)
    || termRange.low < 0
    || typeof termRange.high !== "number"
    || !Number.isFinite(termRange.high)
    || termRange.high < termRange.low
  ) return null;

  const isNonSouthbound = company.market === "HK" && (
    company.tradability?.eligible === false
    || Boolean(company.ahBridge?.southboundUnavailableOn)
    || company.decisionProfile?.execution_notes?.southbound_inclusion_risk === "unavailable"
  );
  if (isNonSouthbound && !allowNonSouthboundPretax) return null;

  let afterTax = false;
  let taxRate = company.market === "CN" ? 0 : null;
  let pretaxReference = false;
  let dists = rm.base_case_distributions_per_share.slice(0, horizonYears);
  if (!dists.every((d) => typeof d === "number" && Number.isFinite(d) && d >= 0)) return null;

  if (company.market === "HK") {
    if (isNonSouthbound) {
      pretaxReference = true;
      taxRate = null;
    } else {
      const rate = company.capitalReturnProfile?.southbound_dividend_tax_rate ?? company.ahBridge?.southboundDividendTaxRate ?? null;
      if (typeof rate !== "number" || !Number.isFinite(rate) || rate <= 0 || rate >= 1) return null;
      taxRate = rate;
      afterTax = true;
      dists = dists.map((d) => d * (1 - rate));
    }
  }

  const pvDist = dists.reduce((sum, d, idx) => sum + d / ((1 + hurdleRate) ** (idx + 1)), 0);
  const discFactor = (1 + hurdleRate) ** horizonYears;
  const low = pvDist + termRange.low / discFactor;
  const midTerm = termRange.low + (termRange.high - termRange.low) / 2;
  const midpoint = pvDist + midTerm / discFactor;
  const high = pvDist + termRange.high / discFactor;

  const validPrice = quote && matchingQuoteCurrency(quote, rm.currency)
    && typeof quote.price === "number" && Number.isFinite(quote.price) && quote.price > 0
    ? quote.price
    : null;
  const priceGapPct = validPrice != null && midpoint > 0 ? (validPrice - midpoint) / midpoint : null;
  const underHurdle = validPrice != null ? validPrice <= midpoint : null;

  return {
    currency: rm.currency,
    hurdleRate,
    horizonYears,
    low,
    midpoint,
    high,
    afterTax,
    taxRate,
    pretaxReference,
    priceGapPct,
    underHurdle,
  };
}

function quoteForCompany(company, quotesMap) {
  if (!quotesMap || !company) return undefined;
  return quotesMap instanceof Map ? quotesMap.get(company.ticker) : quotesMap[company.ticker];
}

export function priceValuationZone(company, price) {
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
 * @param {{snapshot?: any, hurdle?: number, now?: number, requireTurnover?: boolean}} [options]
 */
export function classifyWarRoomBuckets(companies, quotesMap = new Map(), ahPairs = [], hkdCnyRate = null, options = {}) {
  const { snapshot, hurdle = DEFAULT_IRR_HURDLE, now = Date.now(), requireTurnover = false } = options;
  const actionable = companies.filter(company => isActionableCompany(company)
    && !company.returnModelDisplayIssue && company.decisionProfile?.execution_notes?.liquidity_tier !== "low");
  const priced = new Map();
  const coreDefense = [];
  const inflectionOdds = [];
  const pendingLiquidity = new Set();
  for (const company of actionable) {
    const quote = quoteForCompany(company, quotesMap);
    if (!recentQuote(quote, company.quoteCurrency, now)) continue;
    const turnover = checkedTurnover(snapshot, company, now);
    if (turnover && turnover.amount < MIN_DAILY_TURNOVER) continue;
    if (checkedEvents(snapshot, company, now).some(event => event.kind === "breaker" && event.status === "triggered")) continue;
    const row = { company, quote, price: quote.price, turnover, turnoverPending: !turnover, asym: scenarioAsymmetry(company, quote), irr: effectiveAnnualIrr(company, quote) };
    priced.set(company.symbol, row);
    if (!row.asym || !row.irr) continue;
    const core = company.track === "compounder" && company.decisionProfile?.business_quality === "A"
      && company.decisionProfile.downside_risk !== "high" && company.industryState?.macroAlignment !== "headwind"
      && row.price > company.scenarios.structural_bear && row.price <= company.scenarios.base_low && row.irr.midpoint >= hurdle;
    const inflection = matchesDecisionLens(company, quote, "inflection_odds") && row.asym.oddsRatio > 3
      && row.price > company.scenarios.structural_bear && row.irr.midpoint > 0;
    if (!core && !inflection) continue;
    if (!turnover) {
      pendingLiquidity.add(company.symbol);
      if (requireTurnover) continue;
    }
    if (core) coreDefense.push(row);
    else inflectionOdds.push(row);
  }
  coreDefense.sort((a,b) => b.irr.midpoint - a.irr.midpoint || a.company.symbol.localeCompare(b.company.symbol));
  inflectionOdds.sort((a,b) => b.asym.oddsRatio - a.asym.oddsRatio || b.irr.midpoint - a.irr.midpoint || a.company.symbol.localeCompare(b.company.symbol));

  // Both sides own the same issuer cash flows. Convert the H entry cost to
  // CNY per A-equivalent share, and tax only the dividends on that side.
  const ahComparisons = [];
  for (const pair of ahPairs) {
    const a = priced.get(pair.aSymbol);
    const h = priced.get(pair.hSymbol);
    if (!a?.irr || !h || !Number.isFinite(hkdCnyRate) || hkdCnyRate <= 0 || !(pair.sharesRatio > 0)) continue;
    if (Math.abs(Date.parse(a.quote.quoteAt) - Date.parse(h.quote.quoteAt)) > 3 * 86_400_000) continue;
    const taxRate = h.company.capitalReturnProfile?.southbound_dividend_tax_rate ?? pair.southboundDividendTaxRate;
    if (!Number.isFinite(taxRate) || taxRate <= 0 || taxRate >= 1) continue;
    const model = a.company.returnModel;
    const hCost = h.price * hkdCnyRate * pair.sharesRatio;
    const hIrr = calculateIrrRange(hCost, { ...model,
      base_case_distributions_per_share: model.base_case_distributions_per_share.map(value => value * (1 - taxRate)),
    }, 5)?.midpoint;
    if (hIrr == null) continue;
    const irrSpread = hIrr - a.irr.midpoint;
    if (Math.abs(irrSpread) < 0.005) continue;
    const turnoverPending = !a.turnover || !h.turnover;
    if (turnoverPending) {
      if (!a.turnover) pendingLiquidity.add(pair.aSymbol);
      if (!h.turnover) pendingLiquidity.add(pair.hSymbol);
      if (requireTurnover) continue;
    }
    ahComparisons.push({ pair, aCompany: a.company, hCompany: h.company, aPrice: a.price, hPrice: h.price,
      aIrr: a.irr.midpoint, hAfterTaxIrr: hIrr, taxRate, irrSpread, haDiscountPct: hCost / a.price - 1,
      turnoverPending, preferredSide: irrSpread > 0 ? "H" : "A" });
  }
  ahComparisons.sort((a,b) => Math.abs(b.irrSpread) - Math.abs(a.irrSpread) || a.pair.aSymbol.localeCompare(b.pair.aSymbol));
  // Preserve the top of each populated category, redistributing empty slots.
  const lanes = [coreDefense, inflectionOdds, ahComparisons];
  const limits = [0, 0, 0];
  let total = 0;
  for (let rank = 0; rank < 10 && total < 10; rank++) {
    for (let i = 0; i < lanes.length && total < 10; i++) {
      if (rank < lanes[i].length) { limits[i]++; total++; }
    }
  }
  return { coreDefense: coreDefense.slice(0,limits[0]), inflectionOdds: inflectionOdds.slice(0,limits[1]),
    ahComparisons: ahComparisons.slice(0,limits[2]), pendingLiquidity: [...pendingLiquidity] };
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
    const pct = item.weightPct;

    if (etf) {
      byBucket.ETF_QDII += pct;
      const etfTag = etf.category === "global_qdii" ? "海外/QDII敞口" : etf.category === "defensive" ? "防守/利率黄金" : etf.trackedIndex;
      const existing = tagMap.get(etfTag) ?? { tag: etfTag, weightPct: 0, symbols: [] };
      existing.weightPct += pct;
      existing.symbols.push(etf.name);
      tagMap.set(etfTag, existing);
      rows.push({ symbol: normalized, name: etf.name, kind: "etf", weightPct: item.weightPct, zone: null, irr: null, thesisBreakers: [], tradable: true });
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
        zone: priceValuationZone(company, price),
        price,
        irr: irr?.midpoint ?? null,
        thesisBreakers: company.decisionProfile?.thesis_breakers ?? [],
        tradable: company.tradability?.eligible !== false,
      });
      continue;
    }

    byBucket.OTHER += pct;
    rows.push({ symbol: normalized, name: normalized, kind: "unknown", weightPct: item.weightPct, zone: null, irr: null, thesisBreakers: [], tradable: true });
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
