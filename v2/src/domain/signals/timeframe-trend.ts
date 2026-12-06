import type { HistoricalCandle } from "../market-data/feed-adapter";
import {
  candleCloseTimeMs,
  MARKET_TIMEFRAME_SECONDS,
  type MarketTimeframe,
} from "../market-data/historical-candle-aggregation";
import { analyzeStructure } from "./structure-analysis";

const MIN_HISTORY = 40;
const DAY_MS = 24 * 60 * 60 * 1_000;

function isFinitePositive(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

/**
 * Match the signal engine's timeframe trend calculation:
 * validated completed candles -> freshness/history checks -> confirmed structure.
 * The chart must not derive a separate EMA direction for the same timeframe.
 */
export function calculateTimeframeTrend(
  candles: readonly HistoricalCandle[],
  timeframe: MarketTimeframe,
  nowMs: number,
): "BULLISH" | "BEARISH" | "RANGE" | "—" {
  const byTime = new Map<number, HistoricalCandle>();

  for (const candle of candles) {
    if (
      !Number.isFinite(candle.time) ||
      !isFinitePositive(candle.open) ||
      !isFinitePositive(candle.high) ||
      !isFinitePositive(candle.low) ||
      !isFinitePositive(candle.close) ||
      candle.high < Math.max(candle.open, candle.close, candle.low) ||
      candle.low > Math.min(candle.open, candle.close) ||
      candle.closed === false ||
      candleCloseTimeMs(candle, timeframe) > nowMs
    ) continue;

    byTime.set(candle.time, candle);
  }

  const completed = [...byTime.values()].sort((a, b) => a.time - b.time);
  if (completed.length < MIN_HISTORY) return "—";

  const latest = completed[completed.length - 1];
  const ageMs = nowMs - candleCloseTimeMs(latest, timeframe);
  const freshnessLimitMs = timeframe === "1w"
    ? 10 * DAY_MS
    : timeframe === "1M"
      ? 45 * DAY_MS
      : MARKET_TIMEFRAME_SECONDS[timeframe] * 2_000;

  if (ageMs < 0 || ageMs > freshnessLimitMs) return "—";

  return analyzeStructure(completed).trend;
}
