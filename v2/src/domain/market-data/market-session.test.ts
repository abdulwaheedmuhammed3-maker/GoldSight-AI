import { describe, expect, it } from "vitest";
import { getMarketSessionStatus, isMarketSessionOpen } from "./market-session";

describe("TradeSight market sessions", () => {
  it("keeps BTCUSD open 24/7, including weekends and rollover hours", () => {
    expect(isMarketSessionOpen("BTCUSD", Date.parse("2026-11-28T12:00:00Z"))).toBe(true);
    expect(isMarketSessionOpen("BTCUSD", Date.parse("2026-11-30T22:00:00Z"))).toBe(true);
  });

  it("uses SiftingIO's 17:00 New York Sunday-to-Friday Forex schedule", () => {
    expect(isMarketSessionOpen("EURUSD", Date.parse("2026-11-28T12:00:00Z"))).toBe(false);
    // New York is on EST on November 29, 2026: 17:00 local is 22:00 UTC.
    expect(isMarketSessionOpen("EURUSD", Date.parse("2026-11-29T21:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("EURUSD", Date.parse("2026-11-29T22:00:00Z"))).toBe(true);
    expect(isMarketSessionOpen("EURUSD", Date.parse("2026-11-30T22:30:00Z"))).toBe(true);
    expect(isMarketSessionOpen("EURUSD", Date.parse("2026-12-04T21:59:00Z"))).toBe(true);
    expect(isMarketSessionOpen("EURUSD", Date.parse("2026-12-04T22:00:00Z"))).toBe(false);
  });

  it("converts Forex weekly boundaries correctly across US daylight-saving changes", () => {
    // New York is on EDT on March 15, 2026: 17:00 local is 21:00 UTC.
    expect(isMarketSessionOpen("GBPUSD", Date.parse("2026-03-15T20:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("GBPUSD", Date.parse("2026-03-15T21:00:00Z"))).toBe(true);
    // New York is on EST on November 29, 2026: 17:00 local is 22:00 UTC.
    expect(isMarketSessionOpen("GBPUSD", Date.parse("2026-11-29T21:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("GBPUSD", Date.parse("2026-11-29T22:00:00Z"))).toBe(true);
  });

  it("applies the spot-gold weekday maintenance break and weekly closure", () => {
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-29T22:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-29T23:00:00Z"))).toBe(true);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-30T21:59:00Z"))).toBe(true);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-30T22:00:00Z"))).toBe(false);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-30T22:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-30T23:00:00Z"))).toBe(true);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-12-04T21:59:00Z"))).toBe(true);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-12-04T22:00:00Z"))).toBe(false);
  });

  it("applies the commodity reference schedule to silver, platinum, palladium and energy", () => {
    const saturday = Date.parse("2026-11-28T12:00:00Z");
    const sundayBeforeOpen = Date.parse("2026-11-29T22:59:00Z");
    const sundayOpen = Date.parse("2026-11-29T23:00:00Z");
    const weekdayMaintenance = Date.parse("2026-11-30T22:30:00Z");
    const weekdayReopen = Date.parse("2026-11-30T23:00:00Z");
    for (const symbol of [
      "XAGUSD", "XPTUSD", "XPDUSD",
      "XALUSD", "XCUUSD", "XNIUSD", "XPBUSD", "XZNUSD",
      "WTIUSD", "UKOUSD", "NATGAS",
    ]) {
      expect(isMarketSessionOpen(symbol, saturday), symbol + " weekend closure").toBe(false);
      expect(isMarketSessionOpen(symbol, sundayBeforeOpen), symbol + " Sunday pre-open").toBe(false);
      expect(isMarketSessionOpen(symbol, sundayOpen), symbol + " Sunday open").toBe(true);
      expect(isMarketSessionOpen(symbol, weekdayMaintenance), symbol + " daily break").toBe(false);
      expect(isMarketSessionOpen(symbol, weekdayReopen), symbol + " daily reopen").toBe(true);
    }
    expect(getMarketSessionStatus("XAGUSD", saturday).kind).toBe("COMMODITY_CFD");
  });

  it("uses New York daylight-saving time for gold's reference schedule", () => {
    // New York changes from EST to EDT; 18:00 local therefore maps to 23:00Z then 22:00Z.
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-03-15T21:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-03-15T22:00:00Z"))).toBe(true);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-29T22:59:00Z"))).toBe(false);
    expect(isMarketSessionOpen("XAUUSD", Date.parse("2026-11-29T23:00:00Z"))).toBe(true);
  });

  it("fails closed for unknown instruments and invalid timestamps", () => {
    const unknown = getMarketSessionStatus("UNKNOWN", Date.parse("2026-11-30T12:00:00Z"));
    expect(unknown.isOpen).toBe(false);
    expect(unknown.kind).toBe("UNCONFIGURED");
    expect(isMarketSessionOpen("EURUSD", Number.NaN)).toBe(false);
  });
});
