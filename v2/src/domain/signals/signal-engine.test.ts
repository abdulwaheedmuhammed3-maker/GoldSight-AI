import { describe, expect, it } from "vitest";
import { analyzeTradingSignal } from "./signal-engine";
import { analyzeStructure } from "./structure-analysis";
import type { HistoricalCandle } from "../market-data/feed-adapter";
import type { InstrumentQuoteState } from "../market-data/types";

const now = 1_800_000_000_000;

function bars(
  timeframeSeconds: number,
  count = 96,
  base = 73,
  direction: 1 | -1 = 1,
  trigger = true,
): HistoricalCandle[] {
  const pattern = [0, 3, 6, 2, 4, 7];
  const result: HistoricalCandle[] = Array.from({ length: count }, (_, index) => {
    const close = base + direction * (Math.floor(index / 6) * 4 + pattern[index % 6]);
    const open = close - direction * 0.2;
    return {
      time: Math.floor((now - (count - index) * timeframeSeconds * 1_000) / 1_000),
      open,
      high: Math.max(open, close) + 0.2,
      low: Math.min(open, close) - 0.3,
      close,
      closed: true,
    };
  });
  const initial = analyzeStructure(result);
  const last = result[result.length - 1];
  const latestHigh = initial.swingHigh?.price ?? last.high;
  const latestLow = initial.swingLow?.price ?? last.low;
  const close = trigger
    ? direction === 1 ? latestHigh + 1 : latestLow - 1
    : (latestHigh + latestLow) / 2;
  const open = close - direction * 0.3;
  result[result.length - 1] = {
    ...last,
    open,
    high: Math.max(open, close) + 0.2,
    low: Math.min(open, close) - 0.3,
    close,
  };
  return result;
}

function quoteState(freshness: InstrumentQuoteState["freshness"] = "LIVE"): InstrumentQuoteState {
  return {
    instrumentId: "XAUUSD",
    freshness,
    connected: freshness === "LIVE",
    connectionStartedAtMs: freshness === "LIVE" ? now - 500 : null,
    refreshing: false,
    version: 1,
    lastError: null,
    persistenceError: null,
    activeProvider: "feed-a",
    quoteAgeMs: 100,
    quote: {
      instrumentId: "XAUUSD",
      provider: "feed-a",
      providerSymbol: "XAUUSD",
      priceBasis: "last",
      price: 140,
      bid: 139.9,
      ask: 140.1,
      last: 140,
      sourceTimeMs: now - 100,
      receivedTimeMs: now,
      sequence: 1,
      digits: 2,
    },
  };
}

function createInput(overrides: Partial<Parameters<typeof analyzeTradingSignal>[0]> = {}) {
  return {
    instrumentId: "XAUUSD",
    quoteState: quoteState(),
    candles: {
      "5m": bars(300),
      "15m": bars(900),
      "1h": bars(3600),
      "4h": bars(14400),
      "1w": bars(604_800),
    },
    candleProvider: "feed-a",
    candlePriceBasis: "last" as const,
    nowMs: now,
    ...overrides,
  };
}



function quoteStateAt(price: number): InstrumentQuoteState {
  const state = quoteState();
  return {
    ...state,
    quote: {
      ...state.quote!,
      price,
      bid: price - 0.1,
      ask: price + 0.1,
      last: price,
      sourceTimeMs: now - 100,
      receivedTimeMs: now,
    },
  };
}

function zoneBars(
  timeframeSeconds: number,
  side: "BUY" | "SELL",
  reaction = true,
): HistoricalCandle[] {
  const pattern = [
    { open: 100.5, high: 102, low: 99.5, close: 101 },
    { open: 101, high: 103, low: 100.5, close: 102 },
    { open: 102, high: 103, low: 100, close: 101.5 },
    { open: 101.5, high: 102, low: 99, close: 100.5 },
    { open: 100.5, high: 101, low: 98, close: 99.5 },
    { open: 99.5, high: 101, low: 98.8, close: 100.5 },
    { open: 100.5, high: 102, low: 100, close: 101.5 },
    { open: 101.5, high: 104, low: 101, close: 102.5 },
    { open: 102.5, high: 103, low: 100.5, close: 101.5 },
    { open: 101.5, high: 102, low: 99, close: 100.5 },
  ];
  const output: HistoricalCandle[] = Array.from({ length: 6 }, (_, cycle) =>
    pattern.map((bar, index) => {
      const offset = cycle * pattern.length + index;
      return {
        ...bar,
        time: Math.floor((now - (61 - offset) * timeframeSeconds * 1_000) / 1_000),
        closed: true,
      };
    }),
  ).flat();
  const index = output.length;
  const finalBar = side === "BUY"
    ? reaction
      ? { open: 98.6, high: 100.3, low: 97.7, close: 100.1 }
      : { open: 100.2, high: 101.2, low: 99.6, close: 100.4 }
    : reaction
      ? { open: 103.4, high: 104.5, low: 101.7, close: 102.0 }
      : { open: 101, high: 102, low: 100.4, close: 100.8 };
  output.push({
    ...finalBar,
    time: Math.floor((now - timeframeSeconds * 1_000) / 1_000),
    closed: true,
  });
  return output;
}

function zoneInput(
  timeframe: "4h" | "1h" | "15m" | "5m",
  side: "BUY" | "SELL",
  overrides: Partial<Parameters<typeof analyzeTradingSignal>[0]> = {},
) {
  const timeframeSeconds = { "4h": 14_400, "1h": 3_600, "15m": 900, "5m": 300 }[timeframe];
  const candles = {
    "1w": bars(604_800),
    "4h": bars(14_400),
    [timeframe]: zoneBars(timeframeSeconds, side),
    ...(overrides.candles ?? {}),
  };
  return createInput({
    targetTimeframe: timeframe,
    quoteState: quoteStateAt(side === "BUY" ? 99.5 : 102.5),
    ...overrides,
    candles,
  });
}

describe("zone-first multi-timeframe signal engine", () => {
  it("rejects direct signal analysis when the instrument market is closed", () => {
    const weekendNow = Date.parse("2026-11-28T12:00:00Z");
    const input = createInput({
      nowMs: weekendNow,
      quoteState: {
        ...quoteState(),
        quote: {
          ...quoteState().quote!,
          sourceTimeMs: weekendNow - 100,
          receivedTimeMs: weekendNow,
        },
      },
    });
    const result = analyzeTradingSignal(input);
    expect(result.status).toBe("NO_SETUP");
    expect(result.signal).toBeNull();
    expect(result.diagnostics.rejectionCodes).toContain("MARKET_CLOSED");
  });

  it("continues to accept a valid BTC analysis during the Forex weekend", () => {
    const saturday = Date.parse("2026-11-28T12:00:00Z");
    const btcQuote = {
      instrumentId: "BTCUSD",
      provider: "Binance Spot",
      providerSymbol: "BTCUSDT",
      transport: "WEBSOCKET" as const,
      priceBasis: "last" as const,
      price: 140,
      bid: 139.9,
      ask: 140.1,
      last: 140,
      sourceTimeMs: saturday - 100,
      receivedTimeMs: saturday,
      sequence: 1,
      digits: 2,
    };
    const btcQuoteState: InstrumentQuoteState = {
      ...quoteState(),
      instrumentId: "BTCUSD",
      activeProvider: "Binance Spot",
      quote: btcQuote,
      freshness: "LIVE",
      connected: true,
      connectionStartedAtMs: saturday - 200,
      quoteAgeMs: 100,
    };
    const input = createInput({
      instrumentId: "BTCUSD",
      quoteState: btcQuoteState,
      candles: {
        "5m": bars(300),
        "15m": bars(900),
        "1h": bars(3_600),
        "4h": bars(14_400),
        "1w": bars(604_800),
      },
      candleProvider: "Binance Spot",
      nowMs: saturday,
    });
    const result = analyzeTradingSignal(input);
    expect(result.diagnostics.rejectionCodes).not.toContain("MARKET_CLOSED");
  });

  it("does not create a setup from stale prices", () => {
    const result = analyzeTradingSignal(createInput({ quoteState: quoteState("STALE") }));
    expect(result.status).toBe("NO_SETUP");
    expect(result.diagnostics.rejectionCodes).toContain("NO_LIVE_QUOTE");
  });

  it("rejects candle sources that do not match the current quote source", () => {
    const result = analyzeTradingSignal(createInput({ candleProvider: "different-feed" }));
    expect(result.status).toBe("NO_SETUP");
    expect(result.diagnostics.rejectionCodes).toContain("SOURCE_MISMATCH");
  });

  it("reports completed candle counts and minimum history for every timeframe", () => {
    const input = createInput({
      candles: {
        "5m": bars(300, 12),
        "15m": bars(900),
        "1h": bars(3_600),
        "4h": bars(14_400),
        "1w": bars(604_800),
      },
    });
    const result = analyzeTradingSignal(input);
    const fiveMinute = result.diagnostics.candles["5m"];
    const fourHour = result.diagnostics.candles["4h"];

    expect(fiveMinute.required).toBe(true);
    expect(fiveMinute.receivedCount).toBe(12);
    expect(fiveMinute.completedCount).toBe(12);
    expect(fiveMinute.minimumRequired).toBe(40);
    expect(fiveMinute.sufficientHistory).toBe(false);
    expect(fourHour.receivedCount).toBe(96);
    expect(fourHour.completedCount).toBe(96);
    expect(fourHour.sufficientHistory).toBe(true);
  });

  it("identifies which required timeframe has stale completed candles", () => {
    const oldFourHourBars = bars(14_400).map((candle) => ({
      ...candle,
      time: candle.time - 3 * 14_400,
    }));
    const result = analyzeTradingSignal(createInput({
      candles: {
        "5m": bars(300),
        "15m": bars(900),
        "1h": bars(3_600),
        "4h": oldFourHourBars,
        "1w": bars(604_800),
      },
    }));

    expect(result.status).toBe("NO_SETUP");
    expect(result.diagnostics.rejectionCodes).toContain("STALE_CANDLES");
    expect(result.diagnostics.candles["4h"].required).toBe(true);
    expect(result.diagnostics.candles["4h"].fresh).toBe(false);
    expect(result.diagnostics.candles["4h"].latestAgeMs).toBeGreaterThan(2 * 14_400_000);
  });

  it("records insufficient candle history instead of inventing missing bars", () => {
    const input = createInput({
      candles: {
        "5m": bars(300, 12),
        "15m": bars(900),
        "1h": bars(3600),
        "4h": bars(14400),
        "1w": bars(604_800),
      },
    });
    const result = analyzeTradingSignal(input);
    expect(result.status).toBe("NO_SETUP");
    expect(result.diagnostics.rejectionCodes).toContain("INSUFFICIENT_HISTORY");
  });

  it("requires at least 40 completed weekly candles for directional context", () => {
    const result = analyzeTradingSignal(createInput({
      candles: {
        "1w": bars(604_800, 20),
        "4h": bars(14_400),
        "1h": bars(3_600),
        "15m": bars(900),
        "5m": bars(300),
      },
    }));
    expect(result.status).toBe("NO_SETUP");
    expect(result.diagnostics.rejectionCodes).toContain("INSUFFICIENT_HISTORY");
    expect(result.diagnostics.candles["1w"].required).toBe(true);
  });

  it("rejects weekly context older than ten days", () => {
    const staleWeekly = bars(604_800).map((candle) => ({
      ...candle,
      time: candle.time - 11 * 24 * 60 * 60,
    }));
    const result = analyzeTradingSignal(createInput({
      candles: {
        "1w": staleWeekly,
        "4h": bars(14_400),
        "1h": bars(3_600),
        "15m": bars(900),
        "5m": bars(300),
      },
    }));
    expect(result.status).toBe("NO_SETUP");
    expect(result.diagnostics.rejectionCodes).toContain("STALE_CANDLES");
    expect(result.diagnostics.candles["1w"].fresh).toBe(false);
  });

  it("keeps a zone-confirmed SELL when 1W is bullish and 4H is bearish", () => {
    const result = analyzeTradingSignal(zoneInput("5m", "SELL", {
      candles: {
        "1w": bars(604_800, 96, 100, 1),
        "4h": bars(14_400, 96, 100, -1),
      },
    }));
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.side).toBe("SELL");
    expect(result.signal?.zone.kind).toBe("SUPPLY_RESISTANCE");
    expect(result.diagnostics.rejectionCodes).not.toContain("WEEKLY_TREND_CONFLICT");
  });

  it("accepts a 4H demand-zone rejection without requiring lower execution timeframes", () => {
    const result = analyzeTradingSignal(zoneInput("4h", "BUY", {
      candles: {
        "1w": bars(604_800),
        "15m": [],
        "5m": [],
      },
    }));
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.timeframe).toBe("4h");
    expect(result.signal?.zone.kind).toBe("DEMAND_SUPPORT");
    expect(result.diagnostics.candles["1h"].required).toBe(false);
  });

  it("generates a 5M BUY from a completed demand/support rejection", () => {
    const result = analyzeTradingSignal(zoneInput("5m", "BUY"));
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.side).toBe("BUY");
    expect(result.signal?.timeframe).toBe("5m");
    expect(result.signal?.zone.kind).toBe("DEMAND_SUPPORT");
    expect(result.signal?.takeProfits.tp2).toBeGreaterThan(result.signal!.entry);
    expect(result.signal?.takeProfits.tp4).toBeGreaterThan(result.signal!.takeProfits.tp3);
    expect(result.signal?.stopLoss).toBeLessThan(result.signal!.entry);
    expect(result.signal?.riskReward).toEqual({ tp1: 1, tp2: 2, tp3: 3, tp4: 4 });
  });

  it("can validate a 4H opportunity without requiring lower-timeframe candles", () => {
    const input = createInput({
      targetTimeframe: "4h",
      candles: {
        "1w": bars(604_800),
        "4h": bars(14_400),
        "1h": bars(3_600),
        "15m": [],
        "5m": [],
      },
    });
    const result = analyzeTradingSignal(input);
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.timeframe).toBe("4h");
    expect(result.diagnostics.candles["1h"].required).toBe(false);
    expect(result.diagnostics.structure1h).toBe("BUY_BOS");
  });

  it("can validate a 1H demand-zone rejection without requiring 15M or 5M history", () => {
    const input = zoneInput("1h", "BUY", {
      candles: { "15m": [], "5m": [] },
    });
    const result = analyzeTradingSignal(input);
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.timeframe).toBe("1h");
  });

  it("can validate a 15M supply-zone rejection without requiring 5M history", () => {
    const input = zoneInput("15m", "SELL", { candles: { "5m": [] } });
    const result = analyzeTradingSignal(input);
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.timeframe).toBe("15m");
    expect(result.signal?.side).toBe("SELL");
    expect(result.signal?.zone.kind).toBe("SUPPLY_RESISTANCE");
  });
  it("uses the zone sweep-and-reclaim as a valid supporting trigger", () => {
    const result = analyzeTradingSignal(zoneInput("5m", "BUY"));
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.structure).toBe("LIQUIDITY_SWEEP");
  });

  it("keeps 15M history independent when validating a 5M zone reaction", () => {
    const result = analyzeTradingSignal(zoneInput("5m", "BUY", {
      candles: { "15m": bars(900, 96, 100, -1, false) },
    }));
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.timeframe).toBe("5m");
    expect(result.diagnostics.candles["15m"].required).toBe(false);
  });

  it("shows a watching candidate at a demand zone until a completed rejection forms", () => {
    const result = analyzeTradingSignal(zoneInput("5m", "BUY", {
      candles: { "5m": zoneBars(300, "BUY", false) },
    }));
    expect(result.status).toBe("NO_SETUP");
    expect(result.candidate?.side).toBe("BUY");
    expect(result.candidate?.state).toBe("WATCHING");
    expect(result.candidate?.zone.kind).toBe("DEMAND_SUPPORT");
    expect(result.diagnostics.rejectionCodes).toContain("ZONE_REJECTION_PENDING");
  });

  it("does not let an opposing 1H structure erase a confirmed 5M zone reaction", () => {
    const result = analyzeTradingSignal(zoneInput("5m", "BUY", {
      candles: { "1h": bars(3_600, 96, 100, -1) },
    }));
    expect(result.status).toBe("SIGNAL");
    expect(result.signal?.timeframe).toBe("5m");
    expect(result.diagnostics.candles["1h"].required).toBe(false);
  });

});
