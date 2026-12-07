import { describe, expect, it } from "vitest";
import type { FeedStatus } from "./feed-adapter";
import type { CanonicalQuote, InstrumentQuoteState } from "./types";
import { shouldRecoverFeed } from "./feed-recovery";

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
