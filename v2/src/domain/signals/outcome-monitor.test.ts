import { describe, expect, it, vi } from "vitest";
import { OutcomeMonitor } from "./outcome-monitor";
import type { TradingSignal } from "./signal-engine";
import type { CanonicalQuote } from "../market-data/types";

const now = 1_800_000_000_000;

function makeSignal(overrides: Partial<TradingSignal> = {}): TradingSignal {
  return {
    id: "XAUUSD:BUY:test:1",
    instrumentId: "XAUUSD",
    side: "BUY",
    timeframe: "5m",
    generatedAt: now - 1_000,
    source: "broker-feed",
    priceBasis: "last",
    quoteTimeMs: now - 1_000,
    entry: 100,
    entryZone: { low: 99.5, high: 100.5 },
    stopLoss: 98,
    takeProfits: { tp1: 102, tp2: 104, tp3: 106, tp4: 108 },
    riskReward: { tp1: 1, tp2: 2, tp3: 3, tp4: 4 },
    invalidationPrice: 98,
    confidence: 75,
    structure: "BOS",
    zone: { kind: "DEMAND_SUPPORT", lower: 98, upper: 99, midpoint: 98.5, pivotCount: 3, touchCount: 2, strengthScore: 80, lastSeen: now - 300, lastReaction: now - 300, invalidated: false },
    trends: { "1M": "BULLISH", "1w": "BULLISH", "1d": "BULLISH", "4h": "BULLISH" },
    reasoning: ["test signal"],
    ...overrides,
  };
}

function makeQuote(price: number, sourceTimeMs = now): CanonicalQuote {
  return {
    instrumentId: "XAUUSD",
    provider: "broker-feed",
    providerSymbol: "XAUUSD",
    priceBasis: "last",
    price,
    bid: price - 0.05,
    ask: price + 0.05,
    last: price,
    sourceTimeMs,
    receivedTimeMs: sourceTimeMs,
    sequence: null,
    digits: 2,
  };
}

describe("OutcomeMonitor", () => {
  it.each(["REST_SNAPSHOT", "WEBSOCKET_SNAPSHOT"] as const)("ignores %s prices for TP/SL milestones", (transport) => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    monitor.register(makeSignal());
    const snapshot = { ...makeQuote(103, now), transport };
    expect(monitor.ingestQuote(snapshot, now)).toEqual([]);
    expect(monitor.getSnapshot().events).toHaveLength(0);
    expect(monitor.getSnapshot().setups[0].reachedTargets).toEqual([]);
  });
  it("does not report TP/SL hits from a weekend-closed Gold market", () => {
    const weekendNow = Date.parse("2026-11-28T12:00:00Z");
    const monitor = new OutcomeMonitor({
      now: () => weekendNow,
      maxQuoteAgeMs: () => 5_000,
    });
    monitor.register(makeSignal({
      generatedAt: weekendNow - 1_000,
      quoteTimeMs: weekendNow - 1_000,
    }));

    expect(monitor.ingestQuote(makeQuote(104, weekendNow), weekendNow)).toEqual([]);
    expect(monitor.getSnapshot().events).toHaveLength(0);
    expect(monitor.getSnapshot().setups[0].reachedTargets).toEqual([]);
  });

  it("continues monitoring BTC setups over the weekend", () => {
    const weekendNow = Date.parse("2026-11-28T12:00:00Z");
    const monitor = new OutcomeMonitor({
      now: () => weekendNow,
      maxQuoteAgeMs: () => 5_000,
    });
    const btcSignal = makeSignal({
      id: "BTCUSD:BUY:test:1",
      instrumentId: "BTCUSD",
      source: "Binance Spot",
      generatedAt: weekendNow - 1_000,
      quoteTimeMs: weekendNow - 1_000,
    });
    monitor.register(btcSignal);
    const btcQuote: CanonicalQuote = {
      instrumentId: "BTCUSD",
      provider: "Binance Spot",
      providerSymbol: "BTCUSDT",
      transport: "WEBSOCKET",
      priceBasis: "last",
      price: 104.2,
      bid: 104.15,
      ask: 104.25,
      last: 104.2,
      sourceTimeMs: weekendNow,
      receivedTimeMs: weekendNow,
      sequence: 2,
      digits: 2,
    };

    expect(monitor.ingestQuote(btcQuote, weekendNow).map((event) => event.milestone)).toEqual(["TP1", "TP2"]);
  });

  it("registers a setup only once", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    const signal = makeSignal();
    expect(monitor.register(signal)).toBe(true);
    expect(monitor.register(signal)).toBe(false);
  });

  it("marks a pending BUY limit VOID when TP1 is reached before entry", async () => {
    const notify = vi.fn();
    const monitor = new OutcomeMonitor({
      now: () => now,
      maxQuoteAgeMs: () => 5_000,
      notification: { notify },
    });
    const signal = makeSignal();
    const initialQuote = makeQuote(100.4, now - 500);
    expect(await monitor.registerPersisted(signal, initialQuote)).toBe(true);
    expect(monitor.getSnapshot().setups[0].status).toBe("ACTIVE");
    expect(monitor.getSnapshot().setups[0].triggeredAtMs).toBeNull();

    expect(monitor.ingestQuote(makeQuote(102.2, now))).toEqual([]);
    const setup = monitor.getSnapshot().setups[0];
    expect(setup.status).toBe("VOID");
    expect(setup.closedAt).toBe(now);
    expect(setup.voidReason).toContain("TP1");
    expect(notify).toHaveBeenCalledTimes(1);
    expect(notify.mock.calls[0][0].milestone).toBe("SENT");
  });

  it("marks an already-invalid pending BUY limit VOID at registration", async () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    expect(await monitor.registerPersisted(makeSignal(), makeQuote(102.2, now - 500))).toBe(true);
    expect(monitor.getSnapshot().setups[0].status).toBe("VOID");
  });

  it("sends setup-sent and entry-triggered alerts separately for a BUY LIMIT", async () => {
    const notify = vi.fn();
    const monitor = new OutcomeMonitor({
      now: () => now,
      maxQuoteAgeMs: () => 5_000,
      notification: { notify },
    });
    const signal = makeSignal();
    const initialQuote = makeQuote(100.4, now - 500); // ask 100.45: BUY LIMIT at 100.
    expect(await monitor.registerPersisted(signal, initialQuote)).toBe(true);
    expect(notify).toHaveBeenCalledTimes(1);
    expect(notify.mock.calls[0][0].milestone).toBe("SENT");
    expect(monitor.getSnapshot().events.map((event) => event.milestone)).toEqual(["SENT"]);

    expect(monitor.ingestQuote(makeQuote(100.2, now))).toEqual([]);
    expect(monitor.getSnapshot().events.map((event) => event.milestone)).toEqual(["SENT"]);

    const triggerQuote = makeQuote(99.9, now + 100); // ask 99.95 reaches entry.
    const triggered = monitor.ingestQuote(triggerQuote);
    expect(triggered.map((event) => event.milestone)).toEqual(["TRIGGERED"]);
    expect(triggered[0].targetPrice).toBe(100);
    expect(triggered[0].observedPrice).toBe(99.95);
    expect(monitor.getSnapshot().setups[0].triggeredAtMs).toBe(now + 100);
    expect(notify).toHaveBeenCalledTimes(2);
    expect(notify.mock.calls[1][0].milestone).toBe("TRIGGERED");

    expect(monitor.ingestQuote(makeQuote(99.8, now + 200))).toEqual([]);
    expect(notify).toHaveBeenCalledTimes(2);
    const firstTarget = monitor.ingestQuote(makeQuote(102.2, now + 300));
    expect(firstTarget.map((event) => event.milestone)).toEqual(["TP1"]);
    expect(notify).toHaveBeenCalledTimes(3);
  });

  it("sends setup-sent and entry-triggered alerts separately for a SELL LIMIT", async () => {
    const notify = vi.fn();
    const monitor = new OutcomeMonitor({
      now: () => now,
      maxQuoteAgeMs: () => 5_000,
      notification: { notify },
    });
    const signal = makeSignal({
      id: "XAUUSD:SELL:pending:1",
      side: "SELL",
      entry: 100,
      stopLoss: 102,
      takeProfits: { tp1: 98, tp2: 96, tp3: 94, tp4: 92 },
      invalidationPrice: 102,
    });
    const initialQuote = makeQuote(99.8, now - 500); // bid 99.75: SELL LIMIT at 100.
    expect(await monitor.registerPersisted(signal, initialQuote)).toBe(true);
    expect(notify).toHaveBeenCalledTimes(1);
    expect(notify.mock.calls[0][0].milestone).toBe("SENT");
    expect(monitor.ingestQuote(makeQuote(99.9, now))).toEqual([]);
    expect(notify).toHaveBeenCalledTimes(1);

    const triggered = monitor.ingestQuote(makeQuote(100.1, now + 100)); // bid 100.05 reaches entry.
    expect(triggered.map((event) => event.milestone)).toEqual(["TRIGGERED"]);
    expect(triggered[0].observedPriceBasis).toBe("bid");
    expect(notify).toHaveBeenCalledTimes(2);
    expect(notify.mock.calls[1][0].milestone).toBe("TRIGGERED");
  });

  it("triggers BUY STOP and SELL STOP only after the executable quote crosses entry", async () => {
    const buyNotify = vi.fn();
    const buyMonitor = new OutcomeMonitor({
      now: () => now,
      maxQuoteAgeMs: () => 5_000,
      notification: { notify: buyNotify },
    });
    const buySignal = makeSignal({
      id: "XAUUSD:BUY:stop:1",
      entry: 100,
      stopLoss: 98,
      takeProfits: { tp1: 102, tp2: 104, tp3: 106, tp4: 108 },
    });
    expect(await buyMonitor.registerPersisted(buySignal, makeQuote(99.4, now - 500))).toBe(true);
    expect(buyMonitor.ingestQuote(makeQuote(99.8, now))).toEqual([]);
    expect(buyNotify).toHaveBeenCalledTimes(1);
    expect(buyNotify.mock.calls[0][0].milestone).toBe("SENT");
    expect(buyMonitor.ingestQuote(makeQuote(100.1, now + 100)).map((event) => event.milestone)).toEqual(["TRIGGERED"]);
    expect(buyNotify).toHaveBeenCalledTimes(2);

    const sellNotify = vi.fn();
    const sellMonitor = new OutcomeMonitor({
      now: () => now,
      maxQuoteAgeMs: () => 5_000,
      notification: { notify: sellNotify },
    });
    const sellSignal = makeSignal({
      id: "XAUUSD:SELL:stop:1",
      side: "SELL",
      entry: 100,
      stopLoss: 102,
      takeProfits: { tp1: 98, tp2: 96, tp3: 94, tp4: 92 },
      invalidationPrice: 102,
    });
    expect(await sellMonitor.registerPersisted(sellSignal, makeQuote(100.4, now - 500))).toBe(true);
    expect(sellMonitor.ingestQuote(makeQuote(100.1, now))).toEqual([]);
    expect(sellNotify).toHaveBeenCalledTimes(1);
    expect(sellNotify.mock.calls[0][0].milestone).toBe("SENT");
    expect(sellMonitor.ingestQuote(makeQuote(99.9, now + 100)).map((event) => event.milestone)).toEqual(["TRIGGERED"]);
    expect(sellNotify).toHaveBeenCalledTimes(2);
  });

  it("emits TP1 and TP2 exactly once when a quote jumps across both", () => {
    const notify = vi.fn();
    const monitor = new OutcomeMonitor({
      now: () => now,
      maxQuoteAgeMs: () => 5_000,
      notification: { notify },
    });
    monitor.register(makeSignal());

    const first = monitor.ingestQuote(makeQuote(104.2, now));
    const duplicate = monitor.ingestQuote(makeQuote(105, now + 500));

    expect(first.map((event) => event.milestone)).toEqual(["TP1", "TP2"]);
    expect(first.every((event) => event.observedPriceBasis === "bid")).toBe(true);
    expect(first.every((event) => event.observedPrice === 104.15)).toBe(true);
    expect(duplicate).toEqual([]);
    expect(notify).toHaveBeenCalledTimes(2);
    expect(monitor.getSnapshot().setups[0].status).toBe("TP2_HIT");
  });

  it("does not evaluate targets when the executable exit-side price is missing", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    monitor.register(makeSignal());
    const quote = { ...makeQuote(110, now), bid: null };
    expect(monitor.ingestQuote(quote)).toEqual([]);
    expect(monitor.getSnapshot().setups[0].reachedTargets).toEqual([]);
  });

  it("emits an SL event and closes the setup", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    monitor.register(makeSignal());

    const events = monitor.ingestQuote(makeQuote(97.9, now));
    const snapshot = monitor.getSnapshot();

    expect(events.map((event) => event.milestone)).toEqual(["SL"]);
    expect(events[0].observedPriceBasis).toBe("bid");
    expect(snapshot.setups[0].status).toBe("SL_HIT");
    expect(snapshot.setups[0].closedAt).toBe(now);
  });

  it("does not monitor another provider's quote or an older quote", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    monitor.register(makeSignal());

    expect(monitor.ingestQuote({ ...makeQuote(105), provider: "different-feed" })).toEqual([]);
    expect(monitor.ingestQuote(makeQuote(105, now - 2_000))).toEqual([]);
  });

  it("rejects stale quotes and closes only after TP4", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 1_000 });
    monitor.register(makeSignal());

    expect(monitor.ingestQuote(makeQuote(109, now - 2_000), now)).toEqual([]);
    expect(monitor.ingestQuote(makeQuote(109, now), now)).toHaveLength(4);
    expect(monitor.getSnapshot().setups[0].status).toBe("TP4_HIT");
    expect(monitor.ingestQuote(makeQuote(97, now + 100), now + 100)).toEqual([]);
  });

  it("records TP3 progress but keeps a four-target setup active until TP4", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    monitor.register(makeSignal());

    const tp3Events = monitor.ingestQuote(makeQuote(106.2, now));
    expect(tp3Events.map((event) => event.milestone)).toEqual(["TP1", "TP2", "TP3"]);
    expect(monitor.getSnapshot().setups[0].status).toBe("TP3_HIT");
    expect(monitor.getSnapshot().setups[0].closedAt).toBeNull();
    expect(monitor.getSnapshot().setups[0].reachedTargets).toEqual(["TP1", "TP2", "TP3"]);

    const tp4Events = monitor.ingestQuote(makeQuote(108.2, now + 100));
    expect(tp4Events.map((event) => event.milestone)).toEqual(["TP4"]);
    expect(monitor.getSnapshot().setups[0].status).toBe("TP4_HIT");
  });

  it("handles sell targets and stops in the opposite direction", () => {
    const monitor = new OutcomeMonitor({ now: () => now, maxQuoteAgeMs: () => 5_000 });
    monitor.register(makeSignal({
      id: "XAUUSD:SELL:test:1",
      side: "SELL",
      entry: 100,
      stopLoss: 102,
      takeProfits: { tp1: 98, tp2: 96, tp3: 94, tp4: 92 },
      invalidationPrice: 102,
    }));

    const events = monitor.ingestQuote(makeQuote(91, now));
    expect(events.map((event) => event.milestone)).toEqual(["TP1", "TP2", "TP3", "TP4"]);
    expect(events.every((event) => event.observedPriceBasis === "ask")).toBe(true);
  });
});
