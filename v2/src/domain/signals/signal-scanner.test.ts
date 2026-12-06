import { describe, expect, it, vi } from "vitest";
import { SignalScanner } from "./signal-scanner";
import type { CanonicalQuote, InstrumentQuoteState } from "../market-data/types";
import type { SignalEngineInput, SignalTimeframe, TradingSignal } from "./signal-engine";
import type { SignalEngineResult } from "./signal-engine";

const now = 1_800_000_000_000;

function createQuote(): CanonicalQuote {
  return {
    instrumentId: "XAUUSD",
    provider: "feed-a",
    providerSymbol: "XAUUSD",
    priceBasis: "last",
    price: 100,
    bid: 99.9,
    ask: 100.1,
    last: 100,
    sourceTimeMs: now,
    receivedTimeMs: now,
    sequence: null,
    digits: 2,
  };
}

function resultFor(timeframe: SignalTimeframe, signal: TradingSignal | null): SignalEngineResult {
  return {
    status: signal ? "SIGNAL" : "NO_SETUP",
    signal,
    diagnostics: {
      instrumentId: "XAUUSD",
      quoteFreshness: "LIVE",
      quoteConnected: true,
      quoteTransport: "WEBSOCKET",
      requiredTimeframes: ["1w", "4h", "1h", "15m", "5m"],
      candles: {
        "1w": { timeframe: "1w", required: true, receivedCount: 40, completedCount: 40, minimumRequired: 40, latestCloseTimeMs: now, latestAgeMs: 0, sufficientHistory: true, fresh: true },
        "4h": { timeframe: "4h", required: true, receivedCount: 40, completedCount: 40, minimumRequired: 40, latestCloseTimeMs: now, latestAgeMs: 0, sufficientHistory: true, fresh: true },
        "1h": { timeframe: "1h", required: true, receivedCount: 40, completedCount: 40, minimumRequired: 40, latestCloseTimeMs: now, latestAgeMs: 0, sufficientHistory: true, fresh: true },
        "15m": { timeframe: "15m", required: true, receivedCount: 40, completedCount: 40, minimumRequired: 40, latestCloseTimeMs: now, latestAgeMs: 0, sufficientHistory: true, fresh: true },
        "5m": { timeframe: "5m", required: true, receivedCount: 40, completedCount: 40, minimumRequired: 40, latestCloseTimeMs: now, latestAgeMs: 0, sufficientHistory: true, fresh: true },
      },
      targetTimeframe: timeframe,
      scannedAt: now,
      quoteAgeMs: 0,
      provider: "feed-a",
      priceBasis: "last",
      trend1M: "BULLISH",
      trend1w: "BULLISH",
      trend1d: "BULLISH",
      trend4h: "BULLISH",
      alignedTimeframes: ["1M", "1w", "1d", "4h"],
      alignmentCount: 4,
      structure1h: "BUY_BOS",
      structure15m: "BUY_BOS",
      structure5m: "BUY_BOS",
      rejectionCodes: signal ? [] : ["NO_TIMEFRAME_TRIGGER"],
      rejected: !signal,
    } as unknown as SignalEngineResult["diagnostics"],
  };
}

describe("SignalScanner", () => {
  it("scans all eleven timeframes and registers a repeated setup only once", async () => {
    const quote = createQuote();
    const signal = {
      id: "XAUUSD:BUY:5m:feed-a:1",
      instrumentId: "XAUUSD",
      side: "BUY",
      timeframe: "5m",
      generatedAt: now,
      source: "feed-a",
      priceBasis: "last",
      quoteTimeMs: now,
      entry: 100,
      entryZone: { low: 99, high: 100 },
      stopLoss: 98,
      takeProfits: { tp1: 102, tp2: 104, tp3: 106, tp4: 108 },
      riskReward: { tp1: 1, tp2: 2, tp3: 3, tp4: 4 },
      invalidationPrice: 98,
      confidence: 70,
      structure: "BOS",
      zone: { kind: "DEMAND_SUPPORT", lower: 98, upper: 99, midpoint: 98.5, pivotCount: 3, touchCount: 2, strengthScore: 80, lastSeen: now - 300, lastReaction: now - 300, invalidated: false },
      trends: { "4h": "BULLISH", "1h": "BULLISH", "15m": "BULLISH", "5m": "BULLISH" },
      reasoning: [],
    } as unknown as TradingSignal;

    const quoteState: InstrumentQuoteState = {
      instrumentId: "XAUUSD",
      freshness: "LIVE",
      connected: true,
      connectionStartedAtMs: now - 100,
      refreshing: false,
      version: 1,
      lastError: null,
      persistenceError: null,
      activeProvider: "feed-a",
      quoteAgeMs: 0,
      quote,
    };

    const market = { getCandles: vi.fn(() => []) };
    const quotes = { getSnapshot: vi.fn(() => quoteState) };
    const registered = new Set<string>();
    const outcomes = {
      registerPersisted: vi.fn((candidate: TradingSignal) => {
        if (registered.has(candidate.id)) return false;
        registered.add(candidate.id);
        return true;
      }),
    };
    const analyze = vi.fn((input: SignalEngineInput) =>
      input.targetTimeframe === "5m"
        ? resultFor("5m", signal)
        : resultFor(input.targetTimeframe ?? "5m", null),
    );
    const notifySetup = vi.fn();
    const scanner = new SignalScanner(
      market as never,
      quotes as never,
      outcomes as never,
      () => now,
      analyze,
      notifySetup,
    );

    const first = await scanner.scanQuote(quote);
    const second = await scanner.scanQuote(quote);

    expect(first?.status).toBe("SIGNAL");
    expect(first?.timeframeResults.map((item) => item.timeframe)).toEqual(["1M", "1w", "1d", "4h", "2h", "1h", "45m", "30m", "15m", "5m", "1m"]);
    expect(first?.timeframeResults.filter((item) => item.status === "SIGNAL")).toHaveLength(1);
    expect(second?.generatedCount).toBe(1);
    expect(outcomes.registerPersisted).toHaveBeenCalledTimes(2);
    expect(notifySetup).toHaveBeenCalledTimes(1);
    expect(notifySetup).toHaveBeenCalledWith([signal]);
    expect(scanner.getSnapshot().totalScans).toBe(2);
    expect(scanner.getSnapshot().totalSignals).toBe(1);
    expect(analyze).toHaveBeenCalledTimes(22);
  });



  it("retains developing zone candidates without registering or notifying them as trades", async () => {
    const quote = createQuote();
    const base = resultFor("5m", null);
    const candidateResult: SignalEngineResult = {
      ...base,
      candidate: {
        side: "SELL",
        timeframe: "5m",
        state: "WATCHING",
        zone: {
          kind: "SUPPLY_RESISTANCE",
          lower: 102,
          upper: 104,
          midpoint: 103,
          pivotCount: 3,
          touchCount: 2,
          strengthScore: 80,
          lastSeen: now - 300,
          lastReaction: now - 300,
          invalidated: false,
        },
        distanceAtr: 0.25,
        pendingConditions: ["Wait for a completed rejection candle at supply/resistance."],
      },
    };
    const outcomes = { registerPersisted: vi.fn(() => true) };
    const notifySetup = vi.fn();
    const scanner = new SignalScanner(
      { getCandles: vi.fn(() => []) } as never,
      { getSnapshot: vi.fn(() => ({
        instrumentId: "XAUUSD",
        freshness: "LIVE",
        connected: true,
        connectionStartedAtMs: now - 100,
        refreshing: false,
        version: 1,
        lastError: null,
        persistenceError: null,
        activeProvider: "feed-a",
        quoteAgeMs: 0,
        quote,
      })) } as never,
      outcomes as never,
      () => now,
      vi.fn((input: SignalEngineInput) =>
        input.targetTimeframe === "5m"
          ? candidateResult
          : resultFor(input.targetTimeframe ?? "5m", null),
      ),
      notifySetup,
    );

    const record = await scanner.scanQuote(quote);
    const fiveMinute = record.timeframeResults.find((item) => item.timeframe === "5m");

    expect(record.status).toBe("NO_SETUP");
    expect(record.generatedCount).toBe(0);
    expect(fiveMinute?.candidate?.side).toBe("SELL");
    expect(fiveMinute?.candidate?.state).toBe("WATCHING");
    expect(fiveMinute?.candidate?.zone.kind).toBe("SUPPLY_RESISTANCE");
    expect(outcomes.registerPersisted).not.toHaveBeenCalled();
    expect(notifySetup).not.toHaveBeenCalled();
  });

  it("sends one grouped notification for same-direction setups across timeframes", async () => {
    const quote = createQuote();
    const makeSignal = (timeframe: "4h" | "1h" | "15m"): TradingSignal => ({
      id: "XAUUSD:SELL:" + timeframe + ":feed-a:1",
      instrumentId: "XAUUSD",
      side: "SELL",
      timeframe,
      generatedAt: now,
      source: "feed-a",
      priceBasis: "last",
      quoteTimeMs: now,
      entry: 100,
      entryZone: { low: 99, high: 100 },
      stopLoss: 102,
      takeProfits: { tp1: 98, tp2: 96, tp3: 94 },
      riskReward: { tp1: 1, tp2: 2, tp3: 3 },
      invalidationPrice: 102,
      confidence: 70,
      structure: "BOS",
      trends: { "4h": "BEARISH", "1h": "BEARISH", "15m": "BEARISH", "5m": "BEARISH" },
      reasoning: [],
    } as unknown as TradingSignal);
    const signals = [makeSignal("4h"), makeSignal("1h"), makeSignal("15m")];
    const byTimeframe = new Map(signals.map((signal) => [signal.timeframe, signal]));
    const eventOrder: string[] = [];
    const outcomes = {
      registerPersisted: vi.fn(async () => {
        eventOrder.push("history-saved");
        return true;
      }),
    };
    const notifySetup = vi.fn(() => { eventOrder.push("setup-notified"); });
    const published: TradingSignal[] = [];
    const scanner = new SignalScanner(
      { getCandles: vi.fn(() => []) } as never,
      { getSnapshot: vi.fn(() => ({ freshness: "LIVE" })) } as never,
      outcomes as never,
      () => now,
      vi.fn((input: SignalEngineInput) =>
        resultFor(input.targetTimeframe ?? "4h", byTimeframe.get(input.targetTimeframe ?? "4h") ?? null),
      ),
      notifySetup,
    );
    scanner.subscribeNewSignals((signal) => published.push(signal));

    const record = await scanner.scanQuote(quote);

    expect(record.generatedCount).toBe(3);
    expect(notifySetup).toHaveBeenCalledOnce();
    expect(notifySetup).toHaveBeenCalledWith(signals);
    expect(published).toEqual(signals);
    expect(eventOrder).toEqual(["history-saved", "history-saved", "history-saved", "setup-notified"]);
  });

  it("does not analyze or count XAUUSD ticks while its market session is closed", async () => {
    const saturday = Date.parse("2026-11-28T12:00:00Z");
    const quote = { ...createQuote(), receivedTimeMs: saturday, sourceTimeMs: saturday };
    const analyze = vi.fn();
    const outcomes = { registerPersisted: vi.fn() };
    const scanner = new SignalScanner(
      { getCandles: vi.fn(() => []) } as never,
      { getSnapshot: vi.fn(() => ({ freshness: "LIVE" })) } as never,
      outcomes as never,
      () => saturday,
      analyze as never,
    );

    const record = await scanner.scanQuote(quote);
    expect(record.status).toBe("MARKET_CLOSED");
    expect(record.scanCount).toBe(0);
    expect(record.sessionDetail).toContain("weekend closure");
    expect(analyze).not.toHaveBeenCalled();
    expect(outcomes.registerPersisted).not.toHaveBeenCalled();
    expect(scanner.getSnapshot().totalScans).toBe(0);
    expect(scanner.getSnapshot().records).toHaveLength(1);
  });

  it("seeds explicit market-closed and waiting-for-tick rows when the scanner starts", () => {
    const saturday = Date.parse("2026-11-28T12:00:00Z");
    const scanner = new SignalScanner(
      { addQuoteObserver: vi.fn(() => vi.fn()) } as never,
      { getSnapshot: vi.fn() } as never,
      { registerPersisted: vi.fn() } as never,
      () => saturday,
    );

    scanner.start();
    const records = new Map(
      scanner.getSnapshot().records.map((record) => [record.instrumentId, record]),
    );

    expect(records.get("BTCUSD")?.status).toBe("WAITING_FOR_TICK");
    expect(records.get("XAUUSD")?.status).toBe("MARKET_CLOSED");
    expect(records.get("EURUSD")?.status).toBe("MARKET_CLOSED");
    expect(records.get("GBPUSD")?.status).toBe("MARKET_CLOSED");
    expect(records.get("USDJPY")?.status).toBe("MARKET_CLOSED");
    expect(records.get("AUDUSD")?.status).toBe("MARKET_CLOSED");
    expect(records.has("XAGUSD")).toBe(false);
    expect(records.has("XPTUSD")).toBe(false);
    expect(records.has("WTIUSD")).toBe(false);
    expect(scanner.getSnapshot().totalScans).toBe(0);
    scanner.stop();
  });

  it("does not scan or publish an unselected commodity", async () => {
    const unselectedQuote = {
      ...createQuote(),
      instrumentId: "XAGUSD",
      providerSymbol: "XAGUSD",
    };
    const analyze = vi.fn();
    const scanner = new SignalScanner(
      { getCandles: vi.fn(() => []) } as never,
      { getSnapshot: vi.fn(() => ({ freshness: "LIVE" })) } as never,
      { registerPersisted: vi.fn() } as never,
      () => now,
      analyze as never,
    );

    const result = await scanner.scanQuote(unselectedQuote);

    expect(result.sessionDetail).toContain("Not selected in Settings");
    expect(analyze).not.toHaveBeenCalled();
    expect(scanner.getSnapshot().records.some((record) => record.instrumentId === "XAGUSD")).toBe(false);
    expect(scanner.getSnapshot().totalScans).toBe(0);
  });

  it("continues scanning BTCUSD during the FX and gold weekend closure", async () => {
    const saturday = Date.parse("2026-11-28T12:00:00Z");
    const quote = {
      ...createQuote(),
      instrumentId: "BTCUSD",
      provider: "Binance Spot",
      providerSymbol: "BTCUSDT",
      receivedTimeMs: saturday,
      sourceTimeMs: saturday,
    };
    const analyze = vi.fn((input: SignalEngineInput) =>
      resultFor(input.targetTimeframe ?? "5m", null),
    );
    const scanner = new SignalScanner(
      { getCandles: vi.fn(() => []) } as never,
      { getSnapshot: vi.fn(() => ({
        instrumentId: "BTCUSD",
        freshness: "LIVE",
        connected: true,
        connectionStartedAtMs: saturday,
        refreshing: false,
        version: 1,
        lastError: null,
        persistenceError: null,
        activeProvider: "Binance Spot",
        quoteAgeMs: 0,
        quote,
      })) } as never,
      { registerPersisted: vi.fn() } as never,
      () => saturday,
      analyze,
    );

    expect((await scanner.scanQuote(quote)).status).toBe("NO_SETUP");
    expect(analyze).toHaveBeenCalledTimes(11);
    expect(scanner.getSnapshot().totalScans).toBe(1);
  });

  it.each(["REST_SNAPSHOT", "WEBSOCKET_SNAPSHOT"] as const)("does not create live signals from %s", (transport) => {
    const observer: { current?: (quote: CanonicalQuote) => void } = {};
    const analyze = vi.fn();
    const addQuoteObserver = vi.fn((listener: (quote: CanonicalQuote) => void) => {
      observer.current = listener;
      return vi.fn();
    });
    const outcomes = { registerPersisted: vi.fn() };
    const scanner = new SignalScanner(
      { addQuoteObserver, getCandles: vi.fn(() => []) } as never,
      { getSnapshot: vi.fn() } as never,
      outcomes as never,
      () => now,
      analyze as never,
    );

    scanner.start();
    observer.current?.({ ...createQuote(), transport });

    expect(analyze).not.toHaveBeenCalled();
    expect(outcomes.registerPersisted).not.toHaveBeenCalled();
    expect(scanner.getSnapshot().totalScans).toBe(0);
    scanner.stop();
  });

  it("subscribes only once and can stop observing accepted quote ticks", () => {
    const remove = vi.fn();
    const addQuoteObserver = vi.fn(() => remove);
    const scanner = new SignalScanner(
      { addQuoteObserver } as never,
      { getSnapshot: vi.fn() } as never,
      { registerPersisted: vi.fn() } as never,
    );
    scanner.start();
    scanner.start();
    expect(addQuoteObserver).toHaveBeenCalledTimes(1);
    scanner.stop();
    expect(remove).toHaveBeenCalledTimes(1);
  });
});
