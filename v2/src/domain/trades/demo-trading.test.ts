import { describe, expect, it } from "vitest";
import type { CanonicalQuote, InstrumentQuoteState } from "../market-data/types";
import type { TradingSignal } from "../signals/signal-engine";
import {
  calculateDemoRiskAmount,
  calculateDemoUnrealizedPnl,
  DemoTradingEngine,
  DEMO_MAX_OPEN_POSITIONS,
  type DemoAccount,
  type DemoAccountRepository,
  type DemoAccountSnapshot,
  type DemoPosition,
} from "./demo-trading";

class MemoryDemoRepository implements DemoAccountRepository {
  account: DemoAccount | null = null;
  positions = new Map<string, DemoPosition>();

  async load(): Promise<DemoAccountSnapshot> {
    return { account: this.account, positions: [...this.positions.values()] };
  }
  async saveAccount(account: DemoAccount): Promise<void> {
    this.account = account;
  }
  async savePosition(position: DemoPosition): Promise<void> {
    this.positions.set(position.id, position);
  }
  async exportAll(): Promise<DemoAccountSnapshot> {
    return this.load();
  }
  async importAll(snapshot: DemoAccountSnapshot): Promise<void> {
    if (snapshot.account) this.account = snapshot.account;
    for (const position of snapshot.positions) this.positions.set(position.id, position);
  }
}

function makeSignal(
  instrumentId: string,
  id: string,
  side: "BUY" | "SELL" = "BUY",
): TradingSignal {
  const buy = side === "BUY";
  const entry = 100;
  const risk = 5;
  return {
    id,
    instrumentId,
    side,
    timeframe: "4h",
    generatedAt: 1_000,
    source: "SiftingIO Market Data",
    priceBasis: "mid",
    quoteTimeMs: 1_000,
    entry,
    entryZone: { low: buy ? 100 : 99, high: buy ? 101 : 100 },
    stopLoss: buy ? entry - risk : entry + risk,
    takeProfits: buy
      ? { tp1: 105, tp2: 110, tp3: 115 }
      : { tp1: 95, tp2: 90, tp3: 85 },
    riskReward: { tp1: 1, tp2: 2, tp3: 3 },
    invalidationPrice: buy ? 95 : 105,
    confidence: 75,
    structure: "BOS",
    trends: { "1w": "BULLISH", "4h": "BULLISH", "1h": "BULLISH", "15m": "BULLISH", "5m": "BULLISH" },
    reasoning: ["Confirmed structure break."],
  };
}

function makeQuote(
  instrumentId: string,
  sourceTimeMs: number,
  bid: number,
  ask: number,
): CanonicalQuote {
  return {
    instrumentId,
    provider: "SiftingIO Market Data",
    providerSymbol: instrumentId,
    transport: "WEBSOCKET",
    priceBasis: "mid",
    price: (bid + ask) / 2,
    bid,
    ask,
    last: (bid + ask) / 2,
    sourceTimeMs,
    receivedTimeMs: sourceTimeMs,
    sequence: sourceTimeMs,
    digits: 2,
  };
}

function makeState(quote: CanonicalQuote): InstrumentQuoteState {
  return {
    instrumentId: quote.instrumentId,
    quote,
    freshness: "LIVE",
    connected: true,
    connectionStartedAtMs: 900,
    refreshing: false,
    version: 1,
    lastError: null,
    persistenceError: null,
    activeProvider: quote.provider,
    quoteAgeMs: 0,
  };
}

describe("Demo account risk controls", () => {
  it("calculates risk from balance and rejects any value above 5%", () => {
    expect(calculateDemoRiskAmount(300_000, 1)).toBe(3_000);
    expect(calculateDemoRiskAmount(300_000, 5)).toBe(15_000);
    expect(() => calculateDemoRiskAmount(300_000, 5.01)).toThrow(/no more than 5%/);
    expect(() => calculateDemoRiskAmount(300_000, 0)).toThrow();
  });

  it("calculates floating P&L using the remaining risk fraction", () => {
    const position: DemoPosition = {
      id: "signal-1",
      signal: makeSignal("XAUUSD", "signal-1"),
      status: "OPEN",
      entryPrice: 100,
      stopLoss: 95,
      takeProfits: { tp1: 105, tp2: 110, tp3: 115 },
      riskPercent: 5,
      riskAmount: 15_000,
      realizedPnl: 0,
      remainingFraction: 0.5,
      reachedTargets: ["TP1"],
      openedAtMs: 1_000,
      closedAtMs: null,
      exitPrice: null,
      closeReason: null,
      lastMarkPrice: 100,
      unrealizedPnl: 0,
    };
    expect(calculateDemoUnrealizedPnl(position, 105)).toBe(7_500);
    expect(calculateDemoUnrealizedPnl(position, 95)).toBe(-7_500);
  });
});

describe("Demo automatic execution", () => {
  it("opens only new validated live WebSocket setups and risks the chosen percentage", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    await engine.setRiskPercent(5);

    const quote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    const signal = makeSignal("XAUUSD", "xau-buy");
    await engine.onValidatedSignal(signal, makeState(quote));
    await engine.onValidatedSignal(signal, makeState(quote));

    const snapshot = engine.getSnapshot();
    expect(snapshot.positions).toHaveLength(1);
    expect(snapshot.positions[0]?.riskAmount).toBe(15_000);
    expect(snapshot.positions[0]?.status).toBe("OPEN");
  });

  it("rejects REST snapshots, stale quotes and a second position on the same symbol", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(100_000);
    await engine.setAutoTrading(true);

    const signal = makeSignal("XAUUSD", "xau-first");
    const restQuote = { ...makeQuote("XAUUSD", 1_000, 99.99, 100), transport: "REST_SNAPSHOT" as const };
    await engine.onValidatedSignal(signal, makeState(restQuote));
    expect(engine.getSnapshot().positions).toHaveLength(0);

    const quote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(signal, { ...makeState(quote), freshness: "STALE" });
    expect(engine.getSnapshot().positions).toHaveLength(0);

    await engine.onValidatedSignal(signal, makeState(quote));
    await engine.onValidatedSignal(makeSignal("XAUUSD", "xau-second"), makeState(quote));
    expect(engine.getSnapshot().positions).toHaveLength(1);
  });

  it("never opens more than three simultaneous positions", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    const symbols = ["XAUUSD", "EURUSD", "GBPUSD", "AUDUSD"];
    for (const symbol of symbols) {
      const quote = makeQuote(symbol, 1_000, 99.99, 100);
      await engine.onValidatedSignal(makeSignal(symbol, symbol + "-signal"), makeState(quote));
    }
    expect(engine.getSnapshot().positions.filter((position) => position.status === "OPEN")).toHaveLength(DEMO_MAX_OPEN_POSITIONS);
  });

  it("realizes one-third at TP1, two-thirds risk remainder at stop and closes exactly once", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    await engine.setRiskPercent(5);
    const signal = makeSignal("XAUUSD", "xau-tp1-sl");
    const initialQuote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(signal, makeState(initialQuote));

    await engine.onQuote(makeQuote("XAUUSD", 2_000, 105, 105.01), makeState(makeQuote("XAUUSD", 2_000, 105, 105.01)));
    expect(engine.getSnapshot().positions[0]?.reachedTargets).toEqual(["TP1"]);
    expect(engine.getSnapshot().account?.balance).toBeCloseTo(305_000);

    const stopQuote = makeQuote("XAUUSD", 3_000, 95, 95.01);
    await engine.onQuote(stopQuote, makeState(stopQuote));
    const closed = engine.getSnapshot().positions[0];
    expect(closed?.status).toBe("CLOSED");
    expect(closed?.closeReason).toBe("SL");
    expect(engine.getSnapshot().account?.balance).toBeCloseTo(295_000);
  });

  it("keeps automatic execution OFF by default and requires manual approval", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(100_000);

    const signal = makeSignal("XAUUSD", "xau-manual-approval");
    const quote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(signal, makeState(quote));
    expect(engine.getSnapshot().positions).toHaveLength(0);

    await engine.takeTrade(signal);
    expect(engine.getSnapshot().positions).toHaveLength(1);
    expect(engine.getSnapshot().positions[0]?.status).toBe("OPEN");
    expect(engine.getSnapshot().account?.autoTrading).toBe(false);
  });

  it("supports deposits and pauses new entries without closing existing positions", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(50_000);
    expect(engine.getSnapshot().account?.autoTrading).toBe(false);
    await engine.addFunds(25_000);
    await engine.setAutoTrading(false);
    const quote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(makeSignal("XAUUSD", "xau-paused"), makeState(quote));

    expect(engine.getSnapshot().account?.balance).toBe(75_000);
    expect(engine.getSnapshot().account?.autoTrading).toBe(false);
    expect(engine.getSnapshot().positions).toHaveLength(0);
  });
});
