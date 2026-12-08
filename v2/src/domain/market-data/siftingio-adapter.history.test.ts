import { afterEach, describe, expect, it, vi } from "vitest";
import {
  getSiftingIoHistoryCooldownMs,
  getSiftingIoRestCooldownMs,
  getSiftingIoStreamSessionCooldownMs,
  isSiftingIoMonthlyRestQuotaError,
  siftingIoResponseError,
  siftingIoStreamSessionResponseError,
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


describe("SiftingIO stream-session rate-limit handling", () => {
  it("uses a short reconnect cooldown instead of the REST/history 15-minute default", async () => {
    const response = new Response(JSON.stringify({ detail: "Temporary stream-session rate limit." }), {
      status: 429,
      headers: { "Content-Type": "application/json" },
    });
    const error = await siftingIoStreamSessionResponseError(response);

    expect(error.retryAfterMs).toBe(60_000);
    expect(getSiftingIoStreamSessionCooldownMs(error)).toBe(60_000);
    expect(getSiftingIoHistoryCooldownMs(error)).toBe(15 * 60_000);
  });

  it("honours a real Retry-After header and caps locally generated backoff", async () => {
    const response = new Response(JSON.stringify({ detail: "Temporary stream-session rate limit." }), {
      status: 429,
      headers: {
        "Content-Type": "application/json",
        "Retry-After": "120",
      },
    });
    const error = await siftingIoStreamSessionResponseError(response);

    expect(getSiftingIoStreamSessionCooldownMs(error)).toBe(120_000);
    expect(getSiftingIoStreamSessionCooldownMs(
      new SiftingIoHttpError("temporary", 429, 0),
      15 * 60_000,
    )).toBe(10 * 60_000);
  });
});

describe("SiftingIO monthly REST quota handling", () => {
  it("honours the provider's full monthly quota reset time", async () => {
    const retryAfterSeconds = 2_023_818;
    const response = new Response(JSON.stringify({
      detail: "SiftingIO monthly REST quota exhausted (10000/10000 calls used).",
    }), {
      status: 429,
      headers: {
        "Content-Type": "application/json",
        "Retry-After": String(retryAfterSeconds),
      },
    });
    const error = await siftingIoResponseError(response, "SiftingIO Forex snapshot");

    expect(isSiftingIoMonthlyRestQuotaError(error)).toBe(true);
    expect(getSiftingIoRestCooldownMs(error)).toBe(retryAfterSeconds * 1_000);
  });

  it("shows a monthly REST quota exhaustion as offline while retaining the quote", async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({
      detail: "SiftingIO monthly REST quota exhausted (10000/10000 calls used).",
    }), {
      status: 429,
      headers: {
        "Content-Type": "application/json",
        "Retry-After": "2023818",
      },
    }));
    vi.stubGlobal("fetch", fetchMock);

    const statuses: Array<{ status: string; detail?: string }> = [];
    const adapter = new SiftingIoAdapter("test-key", []);
    const connection = adapter.connect("EURUSD", {
      onQuote: () => undefined,
      onStatus: (status, detail) => statuses.push({ status, detail }),
    });

    await vi.waitFor(() => {
      expect(statuses.some((item) => item.status === "DISCONNECTED")).toBe(true);
    });

    const quotaStatus = statuses.find((item) => item.status === "DISCONNECTED");
    expect(quotaStatus?.detail).toContain("monthly REST quota is exhausted");
    expect(quotaStatus?.detail).toContain("last saved price is retained");
    expect(statuses.some((item) => item.status === "ERROR")).toBe(false);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    connection.close();
  });
});
