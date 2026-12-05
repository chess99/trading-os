// Public execution observations are independent of the quarterly research catalog.
const DAY = 86_400_000;
export const MIN_DAILY_TURNOVER = 5_000_000;
export const DEFAULT_IRR_HURDLE = 0.10;

export function tradingDate(time) {
  return new Date(time + 8 * 3600_000).toISOString().slice(0, 10);
}

function timestamp(value) {
  return typeof value === "string" && /T.*(?:Z|[+-]\d\d:\d\d)$/u.test(value) ? Date.parse(value) : NaN;
}

// Allow quotes within 10 calendar days so long holidays or single-market
// closures do not wipe out the action list, while still rejecting stale data.
export function recentQuote(quote, currency, now = Date.now()) {
  const time = timestamp(quote?.quoteAt);
  if (!Number.isFinite(time) || time > now || quote.currency !== currency || !Number.isFinite(quote.price) || quote.price <= 0) return false;
  return now - time <= 10 * DAY;
}

function sourcedToday(item, now) {
  const time = timestamp(item?.observedAt);
  return Number.isFinite(time) && time <= now && tradingDate(time) === tradingDate(now)
    && typeof item.source === "string" && /^https?:\/\//u.test(item.source);
}

export function checkedTurnover(snapshot, company, now = Date.now()) {
  const row = snapshot?.securities?.[company.symbol]?.turnover20d ?? snapshot?.turnover?.[company.symbol];
  const observed = timestamp(row?.observedAt);
  if (!Number.isFinite(observed) || observed > now || now - observed > 7 * DAY || !/^https?:\/\//u.test(row.source) || row.currency !== company.quoteCurrency || !Number.isFinite(row.amount) || row.amount < 0) return null;
  if (!/^\d{4}-\d{2}-\d{2}$/u.test(row.periodEnd) || row.periodEnd > tradingDate(now) || row.periodEnd < tradingDate(now - 7 * DAY)) return null;
  return row;
}

export function checkedEvents(snapshot, company, now = Date.now()) {
  const rows = snapshot?.securities?.[company.symbol]?.events;
  const cutoff = Date.parse(company.informationCutoff);
  const end = new Date(now + 8 * 3600_000);
  end.setUTCMonth(end.getUTCMonth() + 6);
  const endDay = end.toISOString().slice(0, 10);
  return Array.isArray(rows) ? rows.filter(row => {
    if (!sourcedToday(row, now) || typeof row.note !== "string" || !row.note.trim() || !/^\d{4}-\d{2}-\d{2}$/u.test(row.date)) return false;
    if (row.kind === "notice") {
      const published = timestamp(row.publishedAt);
      return Number.isFinite(cutoff) && published > cutoff && published <= timestamp(row.observedAt)
        && tradingDate(published) === row.date;
    }
    if (row.kind === "breaker") {
      return Number.isFinite(cutoff) && row.date >= tradingDate(cutoff) && row.date <= tradingDate(now)
        && company.decisionProfile?.thesis_breakers?.includes(row.condition) && ["near", "triggered"].includes(row.status);
    }
    return row.kind === "calendar" && row.date >= tradingDate(now) && row.date <= endDay;
  }).sort((a,b) => a.date.localeCompare(b.date)) : [];
}

export function fundExecution(snapshot, symbol, quote, now = Date.now()) {
  const row = snapshot?.funds?.[symbol];
  const iopv = row?.iopv;
  const comparable = sourcedToday(iopv, now) && iopv.currency === "CNY" && Number.isFinite(iopv.value) && iopv.value > 0
    && recentQuote(quote, "CNY", now) && tradingDate(timestamp(quote.quoteAt)) === tradingDate(now)
    && Math.abs(timestamp(quote.quoteAt) - timestamp(iopv.observedAt)) <= 300_000;
  const premium = comparable ? quote.price / iopv.value - 1 : null;
  const quota = sourcedToday(row?.subscription, now) ? row.subscription : snapshot?.subscriptions?.[symbol];
  const validQuota = sourcedToday(quota, now) && ["etf_primary", "fund_otc"].includes(quota.channel)
    && (["open", "suspended"].includes(quota.status) || (quota.status === "limited" && typeof quota.limit === "string" && quota.limit.trim()));
  const subscription = validQuota ? quota : null;
  let level = "pending";
  if ((premium != null && premium > 0.02 + 1e-10) || subscription?.status === "suspended") level = "high";
  else if ((premium != null && premium > 0.01 + 1e-10) || subscription?.status === "limited") level = "watch";
  else if (premium != null && subscription) level = "normal";
  return { premium, iopv: comparable ? iopv : null, quota: subscription, level };
}

export function observedFx(snapshot, now = Date.now()) {
  const fx = snapshot?.hkdCny;
  return sourcedToday(fx, now) && Number.isFinite(fx.value) && fx.value > 0 ? fx : null;
}

export async function loadExecutionSnapshot(signal) {
  async function read(path) {
    try {
      const response = await fetch(path, { cache: "no-store", signal });
      if (!response.ok) return null;
      const data = await response.json();
      return data?.schemaVersion === 1 ? data : null;
    } catch (error) {
      if (signal?.aborted) throw error;
      return null;
    }
  }
  const [extra, volumes] = await Promise.all([read("/market-observations.json"), read("/market-turnover.json")]);
  return { ...extra, hkdCny: extra?.hkdCny ?? volumes?.hkdCny, turnover: volumes?.turnover, subscriptions: volumes?.subscriptions };
}
