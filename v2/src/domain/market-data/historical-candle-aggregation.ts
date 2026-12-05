import type { HistoricalCandle } from "./feed-adapter";

export type MarketTimeframe =
  | "1m" | "5m" | "15m" | "30m" | "45m"
  | "1h" | "2h" | "4h" | "1d" | "1w" | "1M";

export const MARKET_TIMEFRAME_SECONDS: Readonly<Record<MarketTimeframe, number>> = {
  "1m": 60,
  "5m": 300,
  "15m": 900,
  "30m": 1_800,
  "45m": 2_700,
  "1h": 3_600,
  "2h": 7_200,
  "4h": 14_400,
  "1d": 86_400,
  "1w": 604_800,
  // Used for freshness calculations only. Calendar-month boundaries are
  // calculated explicitly by candleCloseTimeMs and aggregateMonthlyCandles.
  "1M": 2_678_400,
};

export function candleBucketStartTimeMs(timestampMs: number, timeframe: MarketTimeframe): number {
  if (timeframe === "1M") {
    const date = new Date(timestampMs);
    return Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 1);
  }
  const intervalMs = MARKET_TIMEFRAME_SECONDS[timeframe] * 1_000;
  return Math.floor(timestampMs / intervalMs) * intervalMs;
}

export function candleCloseTimeMs(candle: Pick<HistoricalCandle, "time">, timeframe: MarketTimeframe): number {
  if (timeframe === "1M") {
    const date = new Date(candle.time * 1_000);
    return Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 1);
  }
  return (candle.time + MARKET_TIMEFRAME_SECONDS[timeframe]) * 1_000;
}

/** Aggregate exact, aligned source bars. Missing intervals are never fabricated. */
export function aggregateFixedTimeframeCandles(
  source: readonly HistoricalCandle[],
  sourceSeconds: number,
  targetSeconds: number,
  nowMs: number,
): readonly HistoricalCandle[] {
  if (!Number.isInteger(sourceSeconds) || !Number.isInteger(targetSeconds) ||
      sourceSeconds <= 0 || targetSeconds <= sourceSeconds || targetSeconds % sourceSeconds !== 0) {
    throw new Error("Invalid source/target candle interval.");
  }

  const ratio = targetSeconds / sourceSeconds;
  const grouped = new Map<number, HistoricalCandle[]>();
  for (const candle of source) {
    const bucket = Math.floor(candle.time / targetSeconds) * targetSeconds;
    const values = grouped.get(bucket) ?? [];
    values.push(candle);
    grouped.set(bucket, values);
  }

  const output: HistoricalCandle[] = [];
  const nowSeconds = Math.floor(nowMs / 1_000);
  for (const [bucket, unsorted] of [...grouped.entries()].sort((a, b) => a[0] - b[0])) {
    const expectedCount = Math.min(ratio, Math.floor((nowSeconds - bucket) / sourceSeconds) + 1);
    if (expectedCount <= 0) continue;
    const expectedTimes = Array.from({ length: expectedCount }, (_, index) => bucket + index * sourceSeconds);
    const parts = [...unsorted].sort((a, b) => a.time - b.time);
    if (parts.length !== expectedCount || parts.some((part, index) => part.time !== expectedTimes[index])) continue;

    output.push({
      time: bucket,
      open: parts[0].open,
      high: Math.max(...parts.map((part) => part.high)),
      low: Math.min(...parts.map((part) => part.low)),
      close: parts[parts.length - 1].close,
      volume: parts.reduce((sum, part) => sum + (part.volume ?? 0), 0),
      closed: expectedCount === ratio && parts.every((part) => part.closed !== false),
    });
  }
  return output;
}

/** Calendar-aligned monthly candles from daily provider bars. */
export function aggregateMonthlyCandles(
  daily: readonly HistoricalCandle[],
  nowMs: number,
): readonly HistoricalCandle[] {
  const groups = new Map<number, HistoricalCandle[]>();
  for (const candle of daily) {
    const date = new Date(candle.time * 1_000);
    const monthStart = Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 1);
    const values = groups.get(monthStart) ?? [];
    values.push(candle);
    groups.set(monthStart, values);
  }

  return [...groups.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([timeMs, unsorted]) => {
      const parts = [...unsorted].sort((a, b) => a.time - b.time);
      const nextMonthMs = Date.UTC(
        new Date(timeMs).getUTCFullYear(),
        new Date(timeMs).getUTCMonth() + 1,
        1,
      );
      const closed = nextMonthMs <= nowMs && parts.every((part) => part.closed !== false);
      return {
        time: Math.floor(timeMs / 1_000),
        open: parts[0].open,
        high: Math.max(...parts.map((part) => part.high)),
        low: Math.min(...parts.map((part) => part.low)),
        close: parts[parts.length - 1].close,
        volume: parts.reduce((sum, part) => sum + (part.volume ?? 0), 0),
        closed,
      };
    })
    .filter((candle) => Number.isFinite(candle.open) && Number.isFinite(candle.close));
}
