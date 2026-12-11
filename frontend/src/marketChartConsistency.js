const PROVIDER_FAMILIES = [
  ['biquote', /biquote/i],
  ['exness', /exness/i],
  ['oanda', /oanda/i],
  ['binance', /binance/i],
  ['siftingio', /sifting[\s_-]*io/i],
  ['twelvedata', /twelve[\s_-]*data/i],
];

const TIMEFRAME_SECONDS = {
  '1m': 60,
  '5m': 300,
  '15m': 900,
  '30m': 1800,
  '45m': 2700,
  '1h': 3600,
  '2h': 7200,
  '4h': 14400,
  '1d': 86400,
  '1w': 604800,
  '1M': 2678400,
};

/**
 * Reduce a provider's display label to its stable feed identity.
 * Labels may describe the endpoint/product (quote, OHLC, SignalR) while
 * still referring to the same underlying provider.
 */
export function marketProviderFamily(provider) {
  if (typeof provider !== 'string' || !provider.trim()) return null;
  for (const [family, pattern] of PROVIDER_FAMILIES) {
    if (pattern.test(provider)) return family;
  }
  return null;
}

/**
 * Return true only when both labels resolve to the same known provider.
 * Unknown or empty labels intentionally fail closed.
 */
export function sameMarketProviderFamily(quoteProvider, candleProvider) {
  const quoteFamily = marketProviderFamily(quoteProvider);
  const candleFamily = marketProviderFamily(candleProvider);
  return quoteFamily !== null && quoteFamily === candleFamily;
}

/**
 * Convert Lightweight Charts' supported time representations to epoch seconds.
 * API candles normally use epoch seconds; BusinessDay values are also handled
 * so the helper remains safe for all Lightweight Charts Time variants.
 */
function candleTimeSeconds(value) {
  if (typeof value === 'number') {
    return Number.isFinite(value) && value > 0 ? value : null;
  }

  if (typeof value === 'string') {
    const numeric = Number(value);
    if (Number.isFinite(numeric) && numeric > 0) return numeric;
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) ? parsed / 1000 : null;
  }

  if (value && typeof value === 'object') {
    const year = Number(value.year);
    const month = Number(value.month);
    const day = Number(value.day);
    if (
      !Number.isInteger(year) || !Number.isInteger(month) || !Number.isInteger(day)
      || month < 1 || month > 12 || day < 1 || day > 31
    ) return null;
    const dateMs = Date.UTC(year, month - 1, day);
    const date = new Date(dateMs);
    if (
      date.getUTCFullYear() !== year
      || date.getUTCMonth() + 1 !== month
      || date.getUTCDate() !== day
    ) return null;
    return dateMs / 1000;
  }

  return null;
}

/**
 * Inspect the actual newest candle timestamp, not the independent live-quote
 * timestamp. This prevents a fresh quote from making an old cached chart look
 * newly updated.
 */
export function inspectChartCandles(candles, timeframe, nowMs = Date.now()) {
  const intervalSeconds = TIMEFRAME_SECONDS[timeframe];
  const latestTime = Array.isArray(candles)
    ? candles.reduce((latest, candle) => {
      const value = candleTimeSeconds(candle?.time);
      return value !== null && value > latest ? value : latest;
    }, 0)
    : 0;

  if (!intervalSeconds || latestTime <= 0 || !Number.isFinite(nowMs)) {
    return { lastCandleAt: null, ageSeconds: null, stale: true };
  }

  const rawAgeSeconds = nowMs / 1000 - latestTime;
  return {
    lastCandleAt: new Date(latestTime * 1000).toISOString(),
    ageSeconds: Math.max(0, Math.floor(rawAgeSeconds)),
    stale: rawAgeSeconds < -30 || rawAgeSeconds > intervalSeconds * 2 + 120,
  };
}
