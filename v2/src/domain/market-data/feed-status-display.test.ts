import { describe, expect, it } from "vitest";
import type { InstrumentQuoteState } from "./types";
import { getFeedStatusDetail, getFeedStatusLabel } from "./feed-status-display";

const now = Date.parse("2026-12-07T12:00:00Z");

function quoteState(transport: "WEBSOCKET" | "WEBSOCKET_SNAPSHOT" | "REST_SNAPSHOT" | null, ageMs = 1_000): InstrumentQuoteState {
  const quote = transport ? {
    instrumentId: "EURUSD",
    provider: "SiftingIO Market Data",
    providerSymbol: "EURUSD",
    transport,
    priceBasis: "mid" as const,
    price: 1.08425,
    bid: 1.08420,
    ask: 1.08430,
    last: null,
    sourceTimeMs: now - ageMs,
    receivedTimeMs: now - ageMs,
    sequence: null,
    digits: 5,
  } : null;
  return {
    instrumentId: "EURUSD",
    quote,
    freshness: transport === "WEBSOCKET" ? "LIVE" : transport ? "STALE" : "WAITING",
    connected: transport === "WEBSOCKET",
    connectionStartedAtMs: transport === "WEBSOCKET" ? now - ageMs : null,
    refreshing: false,
    version: 1,
    lastError: null,
    persistenceError: null,
    activeProvider: "SiftingIO Market Data",
    quoteAgeMs: transport ? ageMs : null,
  };
}

const reservedDetail = "This one-connection SiftingIO tier is reserved for TradeSight's backend XAUUSD signal feed. REST snapshots remain active in this client.";

function input(overrides: Partial<Parameters<typeof getFeedStatusLabel>[0]> = {}) {
  return {
    symbol: "EURUSD",
    isSelected: true,
    requiresKey: true,
    hasKey: true,
    feedStatus: "CONNECTING" as const,
    detail: reservedDetail,
    quoteState: quoteState("REST_SNAPSHOT"),
    ...overrides,
  };
}

describe("V2 feed status presentation", () => {
  it("shows a recent REST quote as SNAPSHOT even while the socket status is CONNECTING", () => {
    const state = input();
    expect(getFeedStatusLabel(state)).toBe("SNAPSHOT");
    expect(getFeedStatusDetail(state, "SNAPSHOT")).toContain("REST reference snapshot");
    expect(getFeedStatusDetail(state, "SNAPSHOT")).toContain("not a live tick");
  });

  it("shows REST ONLY rather than CONNECTING when the backend owns the single WebSocket slot and no snapshot has arrived yet", () => {
    const state = input({ quoteState: quoteState(null) });
    expect(getFeedStatusLabel(state)).toBe("REST ONLY");
    expect(getFeedStatusDetail(state, "REST ONLY")).toContain("reserved for TradeSight's backend XAUUSD feed");
  });

  it("marks an old snapshot as STALE SNAPSHOT", () => {
    const state = input({ quoteState: quoteState("REST_SNAPSHOT", 8 * 60_000) });
    expect(getFeedStatusLabel(state)).toBe("STALE SNAPSHOT");
    expect(getFeedStatusDetail(state, "STALE SNAPSHOT")).toContain("is stale");
  });

  it("does not mislabel the initial cached WebSocket frame as live", () => {
    const state = input({ quoteState: quoteState("WEBSOCKET_SNAPSHOT") });
    expect(getFeedStatusLabel(state)).toBe("SNAPSHOT");
    expect(getFeedStatusDetail(state, "SNAPSHOT")).toContain("Initial cached WebSocket frame");
  });

  it("shows LIVE when a fresh validated tick arrives before the adapter status callback", () => {
    const state = input({
      feedStatus: "CONNECTING",
      detail: "Connecting selected pair through the shared backend SiftingIO stream.",
      quoteState: quoteState("WEBSOCKET"),
    });
    expect(getFeedStatusLabel(state)).toBe("LIVE");
  });

  it("shows LIVE only for a fresh validated WebSocket quote", () => {
    const state = input({
      feedStatus: "CONNECTED",
      detail: "WebSocket · tick-by-tick streaming.",
      quoteState: quoteState("WEBSOCKET"),
    });
    expect(getFeedStatusLabel(state)).toBe("LIVE");
  });

  it("keeps unselected and missing-key states explicit", () => {
    expect(getFeedStatusLabel(input({ isSelected: false }))).toBe("NOT SELECTED");
    expect(getFeedStatusLabel(input({ detail: null, feedStatus: "DISCONNECTED", hasKey: false, quoteState: quoteState(null) })))
      .toBe("KEY REQUIRED");
  });

  it("retains a real connection error when no snapshot is available", () => {
    expect(getFeedStatusLabel(input({
      detail: "SiftingIO Forex snapshot returned HTTP 401.",
      feedStatus: "ERROR",
      quoteState: quoteState(null),
    }))).toBe("ERROR");
  });
});
