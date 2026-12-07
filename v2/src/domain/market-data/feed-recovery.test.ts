import { describe, expect, it } from "vitest";
import type { FeedStatus } from "./feed-adapter";
import type { CanonicalQuote, InstrumentQuoteState } from "./types";
import { shouldRecoverFeed, shouldRecoverSharedFeed } from "./feed-recovery";

const now = 1_800_000_000_000;
const liveQuote: CanonicalQuote = {
  instrumentId: "BTCUSD",
  provider: "Binance Spot",
  providerSymbol: "BTCUSDT",
  transport: "WEBSOCKET",
  priceBasis: "last",
  price: 74_500,
  bid: 74_499,
  ask: 74_501,
  last: 74_500,
  sourceTimeMs: now - 1_000,
  receivedTimeMs: now - 1_000,
  sequence: 10,
  digits: 2,
};
const snapshotQuote: CanonicalQuote = {
  ...liveQuote,
  transport: "REST_SNAPSHOT",
  sourceTimeMs: now - 4_000,
  receivedTimeMs: now - 4_000,
  sequence: null,
};

function quoteState(overrides: Partial<InstrumentQuoteState> = {}): InstrumentQuoteState {
  return {
    instrumentId: "BTCUSD",
    quote: liveQuote,
    freshness: "LIVE",
    connected: true,
    connectionStartedAtMs: now - 10_000,
    refreshing: false,
    version: 1,
    lastError: null,
    persistenceError: null,
    activeProvider: "Binance Spot",
    quoteAgeMs: 1_000,
    ...overrides,
  };
}

function needs(status: FeedStatus, state: InstrumentQuoteState, policy = {
  maxLiveQuoteAgeMs: 5_000,
  noQuoteGraceMs: 15_000,
  snapshotGraceMs: 20_000,
}) {
  return shouldRecoverFeed(status, state, now, policy);
}

describe("market feed freshness recovery policy", () => {
  it("keeps a recent live quote connected", () => {
    expect(needs("CONNECTED", quoteState())).toBe(false);
  });

  it("reconnects a stream whose accepted live quote has gone stale", () => {
    expect(needs("CONNECTED", quoteState({ freshness: "STALE", quoteAgeMs: 20_000 }))).toBe(true);
  });

  it("does not confuse a recent REST reference snapshot with a failed live stream", () => {
    expect(needs("CONNECTING", quoteState({
      quote: snapshotQuote,
      freshness: "STALE",
      quoteAgeMs: 4_000,
      connected: false,
    }))).toBe(false);
  });

  it("does not recycle a connected shared socket while waiting for the first live tick after its WebSocket snapshot", () => {
    const websocketSnapshot: CanonicalQuote = {
      ...liveQuote,
      transport: "WEBSOCKET_SNAPSHOT",
      sourceTimeMs: now - 120_000,
      receivedTimeMs: now - 120_000,
    };
    expect(needs("CONNECTED", quoteState({
      quote: websocketSnapshot,
      freshness: "STALE",
      quoteAgeMs: 120_000,
    }), {
      maxLiveQuoteAgeMs: 30_000,
      noQuoteGraceMs: 30_000,
      snapshotGraceMs: 45_000,
    })).toBe(false);
  });

  it("keeps a recent SiftingIO REST fallback snapshot available during its polling window", () => {
    expect(needs("CONNECTED", quoteState({
      quote: snapshotQuote,
      freshness: "STALE",
      quoteAgeMs: 300_000,
    }), {
      maxLiveQuoteAgeMs: 30_000,
      noQuoteGraceMs: 30_000,
      snapshotGraceMs: 390_000,
    })).toBe(false);
  });

  it("recovers an expired reference snapshot", () => {
    expect(needs("CONNECTED", quoteState({
      quote: snapshotQuote,
      freshness: "STALE",
      quoteAgeMs: 25_000,
    }))).toBe(true);
  });

  it("waits for a newly connected feed to produce its first quote", () => {
    expect(needs("CONNECTED", quoteState({
      quote: null,
      freshness: "WAITING",
      connected: true,
      quoteAgeMs: null,
      connectionStartedAtMs: now - 2_000,
    }))).toBe(false);
  });

  it("reconnects when an acknowledged feed never supplies its first quote", () => {
    expect(needs("CONNECTED", quoteState({
      quote: null,
      freshness: "WAITING",
      connected: true,
      quoteAgeMs: null,
      connectionStartedAtMs: now - 40_000,
    }))).toBe(true);
  });

  it("does not race an adapter's own CONNECTING timeout and retry", () => {
    expect(needs("CONNECTING", quoteState({
      quote: null,
      freshness: "WAITING",
      connected: false,
      quoteAgeMs: null,
      connectionStartedAtMs: null,
    }))).toBe(false);
  });

  it("retries immediately after a definitive disconnect", () => {
    expect(needs("DISCONNECTED", quoteState({ connected: false }))).toBe(true);
  });
});


describe("shared SiftingIO feed recovery", () => {
  const groupPolicy = {
    maxLiveQuoteAgeMs: 30_000,
    noQuoteGraceMs: 30_000,
    snapshotGraceMs: 45_000,
  };

  function candidate(
    status: FeedStatus,
    state: InstrumentQuoteState,
  ) {
    return { status, quoteState: state, policy: groupPolicy };
  }

  it("does not restart all selected symbols because one pair has an expired REST snapshot", () => {
    const goldSnapshot: CanonicalQuote = {
      ...snapshotQuote,
      instrumentId: "XAUUSD",
      provider: "SiftingIO Market Data",
      providerSymbol: "XAUUSD",
      sourceTimeMs: now - 20 * 60_000,
      receivedTimeMs: now - 20 * 60_000,
    };
    const staleGold = quoteState({
      instrumentId: "XAUUSD",
      quote: goldSnapshot,
      freshness: "STALE",
      quoteAgeMs: 20 * 60_000,
      activeProvider: "SiftingIO Market Data",
    });
    const freshFx = (symbol: string): InstrumentQuoteState => quoteState({
      instrumentId: symbol,
      quote: {
        ...liveQuote,
        instrumentId: symbol,
        provider: "SiftingIO Market Data",
        providerSymbol: symbol,
      },
      freshness: "LIVE",
      quoteAgeMs: 500,
      activeProvider: "SiftingIO Market Data",
    });

    expect(shouldRecoverSharedFeed([
      candidate("CONNECTED", staleGold),
      candidate("CONNECTED", freshFx("EURUSD")),
      candidate("CONNECTED", freshFx("GBPUSD")),
      candidate("CONNECTED", freshFx("USDJPY")),
      candidate("CONNECTED", freshFx("EURGBP")),
    ], now)).toBe(false);
  });

  it("restarts the shared socket only when every active selected symbol needs recovery", () => {
    const expired = (symbol: string): InstrumentQuoteState => quoteState({
      instrumentId: symbol,
      quote: {
        ...snapshotQuote,
        instrumentId: symbol,
        provider: "SiftingIO Market Data",
        providerSymbol: symbol,
        sourceTimeMs: now - 20 * 60_000,
        receivedTimeMs: now - 20 * 60_000,
      },
      freshness: "STALE",
      quoteAgeMs: 20 * 60_000,
      activeProvider: "SiftingIO Market Data",
    });
    expect(shouldRecoverSharedFeed(
      ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "EURGBP"]
        .map((symbol) => candidate("CONNECTED", expired(symbol))),
      now,
    )).toBe(true);
  });

  it("does not override an adapter's own CONNECTING or retry cycle", () => {
    const stale = quoteState({
      quote: snapshotQuote,
      freshness: "STALE",
      quoteAgeMs: 20 * 60_000,
      activeProvider: "SiftingIO Market Data",
    });
    expect(shouldRecoverSharedFeed([
      candidate("CONNECTING", stale),
      candidate("CONNECTED", stale),
    ], now)).toBe(false);
  });

  it("does not force a retry for explicit errors during the periodic freshness watchdog", () => {
    expect(shouldRecoverSharedFeed([
      candidate("ERROR", quoteState({ connected: false })),
      candidate("DISCONNECTED", quoteState({ connected: false })),
    ], now, false)).toBe(false);
  });
});
