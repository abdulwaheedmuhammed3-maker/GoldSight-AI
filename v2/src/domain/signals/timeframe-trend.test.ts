import { describe, expect, it } from "vitest";
import type { HistoricalCandle } from "../market-data/feed-adapter";
import { candleCloseTimeMs } from "../market-data/historical-candle-aggregation";
import { calculateTimeframeTrend } from "./timeframe-trend";

const WEEK_SECONDS = 7 * 24 * 60 * 60;

function weeklyCandles(direction: 1 | -1, count = 72): HistoricalCandle[] {
  const pattern = [0, 3, 6, 2, 4, 7];
  return Array.from({ length: count }, (_, index) => {
    const close = 100 + direction * (Math.floor(index / 6) * 4 + pattern[index % 6]);
    const open = close - direction * 0.2;
    return {
      time: index * WEEK_SECONDS,
      open,
      high: Math.max(open, close) + 0.2,
      low: Math.min(open, close) - 0.3,
      close,
      closed: true,
    };
  });
}

function nowAfterLastClose(candles: readonly HistoricalCandle[]): number {
  const last = candles[candles.length - 1];
  return candleCloseTimeMs(last, "1w") + 1_000;
}

describe("chart timeframe trend uses signal-engine structure", () => {
  it("uses confirmed higher-high/higher-low structure for bullish trend", () => {
    const candles = weeklyCandles(1);
    expect(calculateTimeframeTrend(candles, "1w", nowAfterLastClose(candles))).toBe("BULLISH");
  });

  it("uses confirmed lower-high/lower-low structure for bearish trend", () => {
    const candles = weeklyCandles(-1);
    expect(calculateTimeframeTrend(candles, "1w", nowAfterLastClose(candles))).toBe("BEARISH");
  });

  it("ignores an in-progress candle and keeps the last completed candle trend", () => {
    const candles = weeklyCandles(1);
    const last = candles[candles.length - 1];
    candles[candles.length - 1] = {
      ...last,
      open: last.close,
      high: last.close + 1,
      low: last.close - 501,
      close: last.close - 500,
      closed: false,
    };
    expect(calculateTimeframeTrend(candles, "1w", nowAfterLastClose(candles))).toBe("BULLISH");
  });

  it("returns unknown when completed history is below the signal engine minimum", () => {
    const candles = weeklyCandles(1, 39);
    expect(calculateTimeframeTrend(candles, "1w", nowAfterLastClose(candles))).toBe("—");
  });

  it("returns unknown when the latest completed candle is stale", () => {
    const candles = weeklyCandles(1);
    const staleNow = nowAfterLastClose(candles) + 11 * 24 * 60 * 60 * 1_000;
    expect(calculateTimeframeTrend(candles, "1w", staleNow)).toBe("—");
  });

  it("ignores a candle whose close boundary is still in the future", () => {
    const candles = weeklyCandles(1);
    const future = { ...candles[candles.length - 1], time: candles[candles.length - 1].time + WEEK_SECONDS };
    const now = nowAfterLastClose(candles);
    expect(calculateTimeframeTrend([...candles, future], "1w", now)).toBe("BULLISH");
  });
});
