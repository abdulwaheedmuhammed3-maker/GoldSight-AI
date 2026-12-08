import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getSiftingIoHistoryCooldownMs,
  SiftingIoAdapter,
  SiftingIoHttpError,
} from "./siftingio-adapter";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("SiftingIO history protection", () => {
  it("reuses a larger hourly source response for 4H and 1H candles", async () => {
    const now = Math.floor(Date.now() / 3_600_000) * 3_600_000;
    const rows = Array.from({ length: 208 }, (_, index) => ({
      t: new Date(now - (208 - index) * 3_600_000).toISOString(),
      o: "1.1000",
      h: "1.1020",
      l: "1.0990",
      c: "1.1010",
    }));
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ data: rows }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }));
    vi.stubGlobal("fetch", fetchMock);

    const adapter = new SiftingIoAdapter("test-key", []);
    const fourHour = await adapter.loadCandles("EURUSD", "4h", 50);
    const oneHour = await adapter.loadCandles("EURUSD", "1h", 50);

    expect(fourHour.length).toBeGreaterThanOrEqual(40);
    expect(oneHour.length).toBeGreaterThanOrEqual(50);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("applies a long shared cooldown after an upstream history 429", async () => {
    const fetchMock = vi.fn(async () => new Response(
      JSON.stringify({ detail: "SiftingIO monthly REST quota exhausted." }),
      { status: 429, headers: { "Content-Type": "application/json" } },
    ));
    vi.stubGlobal("fetch", fetchMock);

    const adapter = new SiftingIoAdapter("test-key", []);
    await expect(adapter.loadCandles("EURUSD", "5m", 50)).rejects.toMatchObject({
      status: 429,
      retryAfterMs: 24 * 60 * 60_000,
    });
    await expect(adapter.loadCandles("GBPUSD", "5m", 50)).rejects.toMatchObject({
      status: 429,
    });

    // The second symbol is stopped locally; it does not hit SiftingIO again.
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("uses a conservative cooldown when the provider reports a burst rate limit", () => {
    const error = new SiftingIoHttpError("SiftingIO REST rate limit reached.", 429, 60_000);
    expect(getSiftingIoHistoryCooldownMs(error)).toBe(15 * 60_000);
    expect(getSiftingIoHistoryCooldownMs(new Error("network failure"))).toBe(0);
  });
});
