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
  async saveSnapshot(snapshot: DemoAccountSnapshot): Promise<void> {
    this.account = snapshot.account;
    this.positions = new Map(snapshot.positions.map((position) => [position.id, position]));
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
      ? { tp1: 105, tp2: 110, tp3: 115, tp4: 120 }
      : { tp1: 95, tp2: 90, tp3: 85, tp4: 80 },
    riskReward: { tp1: 1, tp2: 2, tp3: 3, tp4: 4 },
    invalidationPrice: buy ? 95 : 105,
    confidence: 75,
    structure: "BOS",
    zone: buy
      ? { kind: "DEMAND_SUPPORT", lower: entry - 2, upper: entry - 1, midpoint: entry - 1.5, pivotCount: 3, touchCount: 2, strengthScore: 80, lastSeen: 700, lastReaction: 700, invalidated: false }
      : { kind: "SUPPLY_RESISTANCE", lower: entry + 1, upper: entry + 2, midpoint: entry + 1.5, pivotCount: 3, touchCount: 2, strengthScore: 80, lastSeen: 700, lastReaction: 700, invalidated: false },
    trends: { "1M": "BULLISH", "1w": "BULLISH", "1d": "BULLISH", "4h": "BULLISH" },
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

describe("Demo account restoration safety", () => {
  it("waits for hydration and refuses to replace an existing saved account", async () => {
    const repository = new MemoryDemoRepository();
    const existing: DemoAccount = {
      id: "primary",
      currency: "NGN",
      startingBalance: 300_000,
      balance: 325_894.94,
      riskPercent: 5,
      autoTrading: true,
      createdAtMs: 1_000,
      updatedAtMs: 2_000,
    };
    repository.account = existing;
    const position: DemoPosition = {
      id: "saved-position",
      signal: makeSignal("BTCUSD", "saved-position"),
      status: "OPEN",
      entryPrice: 46_600,
      stopLoss: 46_000,
      takeProfits: { tp1: 47_200, tp2: 47_800, tp3: 48_400, tp4: 49_000 },
      riskPercent: 5,
      riskAmount: 16_294.747,
      realizedPnl: 0,
      remainingFraction: 1,
      reachedTargets: [],
      openedAtMs: 2_000,
      closedAtMs: null,
      exitPrice: null,
      closeReason: null,
      lastMarkPrice: 46_600,
      unrealizedPnl: 2_988.83,
    };
    repository.positions.set(position.id, position);

    const engine = new DemoTradingEngine(repository, () => 3_000);
    expect(engine.getHydrationState()).toBe("NOT_STARTED");

    // Simulates the first screen render offering a default 300,000 balance
    // while the persisted account is still being read.
    await expect(engine.createAccount(300_000)).rejects.toThrow(/already exists/i);

    expect(engine.getHydrationState()).toBe("READY");
    expect(engine.getSnapshot().account).toEqual(existing);
    expect(engine.getSnapshot().positions).toEqual([position]);
    expect(repository.account).toEqual(existing);
  });

  it("does not create an account when saved storage cannot be read", async () => {
    const repository = new MemoryDemoRepository();
    repository.load = async () => {
      throw new Error("IndexedDB read failed.");
    };
    let saveCalls = 0;
    repository.saveAccount = async () => { saveCalls += 1; };

    const engine = new DemoTradingEngine(repository, () => 3_000);
    await expect(engine.createAccount(300_000)).rejects.toThrow(/IndexedDB read failed/);
    expect(engine.getHydrationState()).toBe("ERROR");
    expect(engine.getHydrationError()).toContain("IndexedDB read failed");
    expect(saveCalls).toBe(0);
    expect(engine.getSnapshot().account).toBeNull();
  });

  it("publishes hydration state transitions to subscribed screens", async () => {
    const engine = new DemoTradingEngine(new MemoryDemoRepository(), () => 3_000);
    const states: string[] = [];
    engine.subscribeHydration(() => states.push(engine.getHydrationState()));

    await engine.hydrate();

    expect(states).toContain("LOADING");
    expect(states[states.length - 1]).toBe("READY");
  });
});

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
      takeProfits: { tp1: 105, tp2: 110, tp3: 115, tp4: 120 },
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

describe("Demo manual execution", () => {
  it("uses the current executable entry only while price remains inside the signal zone", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 2_000);
    await engine.createAccount(100_000);
    const signal = makeSignal("XAUUSD", "manual-xau");
    const currentQuote = makeQuote("XAUUSD", 2_000, 100.4, 100.5);

    await engine.takeTrade(signal, makeState(currentQuote));

    expect(engine.getSnapshot().positions).toHaveLength(1);
    expect(engine.getSnapshot().positions[0]?.entryPrice).toBe(100.5);
    expect(engine.getSnapshot().positions[0]?.status).toBe("OPEN");
  });

  it.each([
    ["REST snapshot", 2_000, (quote: CanonicalQuote) => ({ ...quote, transport: "REST_SNAPSHOT" as const })],
    ["stale quote", 40_000, (quote: CanonicalQuote) => quote],
  ])("rejects a %s manual entry", async (label, nowMs, transform) => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => nowMs);
    await engine.createAccount(100_000);
    const signal = makeSignal("XAUUSD", "manual-xau-" + label);
    const quote = transform(makeQuote("XAUUSD", 1_000, 99.99, 100));

    await expect(engine.takeTrade(signal, makeState(quote))).rejects.toThrow();
    expect(engine.getSnapshot().positions).toHaveLength(0);
  });

  it("rejects a manual entry after price has left the validated entry zone", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 2_000);
    await engine.createAccount(100_000);
    const signal = makeSignal("XAUUSD", "manual-xau-missed");
    const quote = makeQuote("XAUUSD", 2_000, 101.4, 101.5);

    await expect(engine.takeTrade(signal, makeState(quote))).rejects.toThrow(/outside this setup's entry zone/);
    expect(engine.getSnapshot().positions).toHaveLength(0);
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

  it("opens when a later executable quote reaches the validated entry zone", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 2_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    await engine.setRiskPercent(2.5);

    const signal = makeSignal("XAUUSD", "xau-zone-retest");
    // The signal was generated on the prior tick; the entry trigger arrives later.
    const quote = makeQuote("XAUUSD", 2_000, 100.39, 100.40);
    await engine.onValidatedSignal(signal, makeState(quote));

    const position = engine.getSnapshot().positions[0];
    expect(engine.getSnapshot().positions).toHaveLength(1);
    expect(position?.entryPrice).toBe(100.40);
    expect(position?.riskPercent).toBe(2.5);
    expect(position?.riskAmount).toBe(7_500);
  });

  it("does not auto-enter when the executable price is outside the setup zone", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 2_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);

    const signal = makeSignal("XAUUSD", "xau-outside-zone");
    const quote = makeQuote("XAUUSD", 2_000, 101.40, 101.50);
    await engine.onValidatedSignal(signal, makeState(quote));

    expect(engine.getSnapshot().positions).toHaveLength(0);
  });

  it("persists the selected risk percentage across account hydration", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    await engine.setRiskPercent(3.5);

    const restored = new DemoTradingEngine(repository, () => 2_000);
    await restored.hydrate();

    expect(restored.getSnapshot().account?.riskPercent).toBe(3.5);
    expect(restored.getSnapshot().account?.autoTrading).toBe(true);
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

  it("does not scale out at TP1/TP2 and closes the full position at SL", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    await engine.setRiskPercent(5);
    const signal = makeSignal("XAUUSD", "xau-tp1-tp2-sl");
    const initialQuote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(signal, makeState(initialQuote));

    const tp1 = makeQuote("XAUUSD", 2_000, 105, 105.01);
    await engine.onQuote(tp1, makeState(tp1));
    let position = engine.getSnapshot().positions[0];
    expect(position?.reachedTargets).toEqual(["TP1"]);
    expect(position?.remainingFraction).toBe(1);
    expect(position?.scaleOutPlan).toEqual([0, 0, 0.50, 0.50]);
    expect(position?.realizedPnl).toBe(0);
    expect(engine.getSnapshot().account?.balance).toBe(300_000);

    const tp2 = makeQuote("XAUUSD", 2_500, 110, 110.01);
    await engine.onQuote(tp2, makeState(tp2));
    position = engine.getSnapshot().positions[0];
    expect(position?.reachedTargets).toEqual(["TP1", "TP2"]);
    expect(position?.remainingFraction).toBe(1);
    expect(engine.getSnapshot().account?.balance).toBe(300_000);

    const stopQuote = makeQuote("XAUUSD", 3_000, 95, 95.01);
    await engine.onQuote(stopQuote, makeState(stopQuote));
    const closed = engine.getSnapshot().positions[0];
    expect(closed?.status).toBe("CLOSED");
    expect(closed?.closeReason).toBe("SL");
    expect(engine.getSnapshot().account?.balance).toBeCloseTo(285_000);
  });


  it("keeps the pre-upgrade TP1 allocation for a restored open position", async () => {
    const repository = new MemoryDemoRepository();
    const firstEngine = new DemoTradingEngine(repository, () => 1_000);
    await firstEngine.createAccount(300_000);
    await firstEngine.setAutoTrading(true);
    await firstEngine.setRiskPercent(5);
    const signal = makeSignal("XAUUSD", "legacy-open-position");
    const initial = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await firstEngine.onValidatedSignal(signal, makeState(initial));

    const created = firstEngine.getSnapshot().positions[0];
    expect(created).toBeDefined();
    await repository.savePosition({
      ...created!,
      scaleOutPlan: undefined,
      remainingFraction: 1,
      reachedTargets: [],
    });

    const restoredEngine = new DemoTradingEngine(repository, () => 2_000);
    await restoredEngine.hydrate();
    const tp1 = makeQuote("XAUUSD", 2_000, 105, 105.01);
    await restoredEngine.onQuote(tp1, makeState(tp1));

    expect(restoredEngine.getSnapshot().positions[0]?.remainingFraction).toBeCloseTo(0.5);
    expect(restoredEngine.getSnapshot().account?.balance).toBeCloseTo(307_500);
  });

  it("closes 50% at TP3 and the remaining 50% at TP4", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(300_000);
    await engine.setAutoTrading(true);
    await engine.setRiskPercent(5);
    const signal = makeSignal("XAUUSD", "xau-tp4");
    const initial = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(signal, makeState(initial));

    const tp3 = makeQuote("XAUUSD", 2_000, 115, 115.01);
    await engine.onQuote(tp3, makeState(tp3));
    const afterTp3 = engine.getSnapshot().positions[0];
    expect(afterTp3?.reachedTargets).toEqual(["TP1", "TP2", "TP3"]);
    expect(afterTp3?.status).toBe("OPEN");
    expect(afterTp3?.remainingFraction).toBeCloseTo(0.50);
    expect(afterTp3?.realizedPnl).toBeCloseTo(22_500);
    expect(afterTp3?.unrealizedPnl).toBeCloseTo(22_500);
    expect(engine.getSnapshot().account?.balance).toBeCloseTo(322_500);

    const tp4 = makeQuote("XAUUSD", 3_000, 120, 120.01);
    await engine.onQuote(tp4, makeState(tp4));
    const closed = engine.getSnapshot().positions[0];
    expect(closed?.reachedTargets).toEqual(["TP1", "TP2", "TP3", "TP4"]);
    expect(closed?.status).toBe("CLOSED");
    expect(closed?.closeReason).toBe("TP4");
    expect(closed?.remainingFraction).toBe(0);
    expect(closed?.realizedPnl).toBeCloseTo(52_500);
    expect(engine.getSnapshot().account?.balance).toBeCloseTo(352_500);
  });
  it("supports deposits and pauses new entries without closing existing positions", async () => {
    const repository = new MemoryDemoRepository();
    const engine = new DemoTradingEngine(repository, () => 1_000);
    await engine.createAccount(50_000);
    await engine.addFunds(25_000);
    await engine.setAutoTrading(false);
    const quote = makeQuote("XAUUSD", 1_000, 99.99, 100);
    await engine.onValidatedSignal(makeSignal("XAUUSD", "xau-paused"), makeState(quote));

    expect(engine.getSnapshot().account?.balance).toBe(75_000);
    expect(engine.getSnapshot().account?.autoTrading).toBe(false);
    expect(engine.getSnapshot().positions).toHaveLength(0);
  });
});
