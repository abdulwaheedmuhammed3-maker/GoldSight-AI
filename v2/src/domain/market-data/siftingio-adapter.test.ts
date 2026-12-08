import { describe, expect, it } from "vitest";
import {
  aggregateWeeklyCandles,
  consumeSiftingIoInitialSnapshot,
  describeSiftingIoRequestError,
  getSiftingIoReconnectDelayMs,
  getSiftingIoStreamSessionCooldownMs,
  normalizeSiftingIoTick,
  normalizeSiftingIoTopOfBookQuote,
  parseSiftingIoRetryAfter,
  resolveSiftingIoErrorSymbols,
  siftingIoResponseError,
  SiftingIoHttpError,
} from "./siftingio-adapter";

describe("SiftingIO relay reconnect backoff", () => {
  it("honours a server Retry-After cooldown over the normal retry delay", () => {
    expect(getSiftingIoReconnectDelayMs(2_000, 60_000)).toBe(60_000);
    expect(getSiftingIoReconnectDelayMs(4_000, 120_000)).toBe(120_000);
  });

  it("keeps the normal exponential retry delay when no server cooldown is supplied", () => {
    expect(getSiftingIoReconnectDelayMs(8_000)).toBe(8_000);
    expect(getSiftingIoReconnectDelayMs(8_000, 0)).toBe(8_000);
  });
});

describe("SiftingIO backend relay-session rate-limit backoff", () => {
  it("waits at least one minute after a backend session HTTP 429", () => {
    const error = new SiftingIoHttpError("backend stream session returned HTTP 429.", 429, 0);
    expect(getSiftingIoStreamSessionCooldownMs(error)).toBe(60_000);
  });

  it("honours the growing retry delay and any longer server Retry-After value", () => {
    const rateLimited = new SiftingIoHttpError("backend stream session returned HTTP 429.", 429, 0);
    const withRetryAfter = new SiftingIoHttpError("backend stream session returned HTTP 429.", 429, 900_000);
    expect(getSiftingIoStreamSessionCooldownMs(rateLimited, 120_000)).toBe(120_000);
    expect(getSiftingIoStreamSessionCooldownMs(withRetryAfter, 60_000)).toBe(900_000);
  });
});

describe("SiftingIO weekly candle aggregation", () => {
  it("builds forty complete weekly candles from daily source bars", () => {
    const start = Date.parse("2020-01-06T00:00:00Z") / 1_000;
    const now = Date.parse("2022-01-01T00:00:00Z");
    const daily = Array.from({ length: 280 }, (_, index) => ({
      time: start + index * 86_400,
      open: 100 + index,
      high: 102 + index,
      low: 99 + index,
      close: 101 + index,
      volume: 10,
      closed: true,
    }));

    const weekly = aggregateWeeklyCandles(daily, now);

    expect(weekly).toHaveLength(40);
    expect(weekly[0].time).toBe(start);
    expect(weekly[0].open).toBe(100);
    expect(weekly[0].close).toBe(107);
    expect(weekly.every((bar) => bar.closed === true)).toBe(true);
  });

  it("does not count a one-to-three-day partial source week as completed", () => {
    const start = Date.parse("2024-01-01T00:00:00Z") / 1_000;
    const now = Date.parse("2024-01-15T00:00:00Z");
    const daily = [
      ...Array.from({ length: 3 }, (_, index) => ({
        time: start + index * 86_400,
        open: 100,
        high: 102,
        low: 99,
        close: 101 + index,
        volume: 1,
        closed: true,
      })),
      ...Array.from({ length: 5 }, (_, index) => ({
        time: start + 7 * 86_400 + index * 86_400,
        open: 110,
        high: 112,
        low: 109,
        close: 111 + index,
        volume: 1,
        closed: true,
      })),
    ];

    const weekly = aggregateWeeklyCandles(daily, now);

    expect(weekly).toHaveLength(1);
    expect(weekly[0].time).toBe(start + 7 * 86_400);
  });

  it("does not publish the current unfinished week", () => {
    const start = Date.parse("2024-01-01T00:00:00Z") / 1_000;
    const now = Date.parse("2024-01-10T00:00:00Z");
    const daily = Array.from({ length: 10 }, (_, index) => ({
      time: start + index * 86_400,
      open: 100,
      high: 102,
      low: 99,
      close: 101 + index,
      volume: 1,
      closed: true,
    }));

    expect(aggregateWeeklyCandles(daily, now)).toHaveLength(1);
  });
});

describe("SiftingIO initial subscription snapshot", () => {
  it("classifies exactly the first frame after a subscription as a cached snapshot", () => {
    const pending = new Set(["XAUUSD"]);
    expect(consumeSiftingIoInitialSnapshot("XAUUSD", pending)).toBe(true);
    expect(consumeSiftingIoInitialSnapshot("XAUUSD", pending)).toBe(false);
    expect(pending.has("XAUUSD")).toBe(false);
  });

  it("keeps the following SiftingIO frames classified as live WebSocket ticks", () => {
    const now = 1_800_000_000_100;
    const quote = normalizeSiftingIoTick({
      f: "tick", s: "XAUUSD", p: "4073.45", b: "4073.40", a: "4073.50",
      t: 1_800_000_000_000,
    }, now, "XAUUSD", "WEBSOCKET_SNAPSHOT");
    expect(quote?.transport).toBe("WEBSOCKET_SNAPSHOT");
  });
});

describe("SiftingIO supported commodity symbols", () => {
  it("accepts all configured Exness-aligned commodity reference symbols on the com channel", async () => {
    const { COMMODITY_SYMBOLS } = await import("./instrument-catalog");
    const now = 1_800_000_000_100;
    for (const symbol of COMMODITY_SYMBOLS) {
      const quote = normalizeSiftingIoTick({
        f: "tick",
        s: symbol,
        p: "100.25",
        b: "100.20",
        a: "100.30",
        t: 1_800_000_000_000,
      }, now, symbol);
      expect(quote?.instrumentId).toBe(symbol);
      expect(quote?.provider).toBe("SiftingIO Market Data");
      expect(quote?.transport).toBe("WEBSOCKET");
    }
  });

  it("normalizes the single-symbol REST top-of-book for every supported commodity", async () => {
    const { COMMODITY_SYMBOLS } = await import("./instrument-catalog");
    const now = 1_800_000_000_100;
    for (const symbol of COMMODITY_SYMBOLS) {
      const quote = normalizeSiftingIoTopOfBookQuote({
        s: symbol,
        b: "100.20",
        a: "100.30",
        t: 1_800_000_000_000,
      }, now, symbol);
      expect(quote?.instrumentId).toBe(symbol);
      expect(quote?.priceBasis).toBe("mid");
      expect(quote?.price).toBe(100.25);
    }
  });
});

describe("SiftingIO XAUUSD tick normalization", () => {
  it("normalizes one valid timestamped Gold tick to a canonical quote", () => {
    const now = 1_800_000_000_100;
    const quote = normalizeSiftingIoTick({
      f: "tick",
      s: "XAUUSD",
      p: "4073.45",
      b: "4073.40",
      a: "4073.50",
      t: 1_800_000_000_000,
    }, now);

    expect(quote).not.toBeNull();
    expect(quote?.instrumentId).toBe("XAUUSD");
    expect(quote?.provider).toBe("SiftingIO Market Data");
    expect(quote?.priceBasis).toBe("last");
    expect(quote?.price).toBe(4_073.45);
    expect(quote?.bid).toBe(4_073.4);
    expect(quote?.ask).toBe(4_073.5);
    expect(quote?.sourceTimeMs).toBe(1_800_000_000_000);
  });

  it("normalizes a supported FX instrument from the shared FX channel", () => {
    const now = 1_800_000_000_100;
    const quote = normalizeSiftingIoTick({
      f: "tick",
      s: "EURUSD",
      p: "1.08425",
      b: "1.08420",
      a: "1.08430",
      t: 1_800_000_000_000,
    }, now, "EURUSD");

    expect(quote?.instrumentId).toBe("EURUSD");
    expect(quote?.provider).toBe("SiftingIO Market Data");
    expect(quote?.price).toBe(1.08425);
  });

  it("normalizes every supported Forex pair from the shared FX channel", async () => {
    const { SIFTING_IO_FOREX_SYMBOLS } = await import("./instrument-catalog");
    const now = 1_800_000_000_100;
    for (const symbol of SIFTING_IO_FOREX_SYMBOLS) {
      const quote = normalizeSiftingIoTick({
        f: "tick",
        s: symbol,
        p: "1.08425",
        b: "1.08420",
        a: "1.08430",
        t: 1_800_000_000_000,
      }, now, symbol);
      expect(quote?.instrumentId).toBe(symbol);
      expect(quote?.provider).toBe("SiftingIO Market Data");
      expect(quote?.transport).toBe("WEBSOCKET");
    }
  });

  it("rejects malformed, stale, future-dated and wrong-symbol ticks", () => {
    const now = 1_800_000_000_100;
    const valid = {
      f: "tick",
      s: "XAUUSD",
      p: "4073.45",
      b: "4073.40",
      a: "4073.50",
      t: 1_800_000_000_000,
    };

    expect(normalizeSiftingIoTick({ ...valid, s: "BTCUSD" }, now)).toBeNull();
    expect(normalizeSiftingIoTick({ ...valid, a: "4073.30" }, now)).toBeNull();
    expect(normalizeSiftingIoTick({ ...valid, t: now - 31_000 }, now)).toBeNull();
    expect(normalizeSiftingIoTick({ ...valid, t: now + 10_000 }, now)).toBeNull();
  });
});


describe("SiftingIO connection-wide subscription capacity", () => {
  it("allocates one shared max_subs allowance across commodities and Forex", async () => {
    const { buildSiftingIoSubscriptionPlan } = await import("./siftingio-adapter");
    const plan = buildSiftingIoSubscriptionPlan(
      ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"],
      5,
    );

    expect(plan.batches).toEqual([
      { product: "com", symbols: ["XAUUSD"] },
      { product: "fx", symbols: ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"] },
    ]);
    expect(plan.rejectedSymbols).toEqual(["USDCAD"]);
  });

  it("preserves priority order and rejects every symbol after the shared limit", async () => {
    const { buildSiftingIoSubscriptionPlan } = await import("./siftingio-adapter");
    const plan = buildSiftingIoSubscriptionPlan(
      ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF"],
      5,
    );

    expect(plan.batches).toEqual([
      { product: "com", symbols: ["XAUUSD"] },
      { product: "fx", symbols: ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD"] },
    ]);
    expect(plan.rejectedSymbols).toEqual(["USDCAD", "USDCHF"]);
  });

  it("allocates all five free WebSocket slots across the selected commodity symbols", async () => {
    const { buildSiftingIoSubscriptionPlan } = await import("./siftingio-adapter");
    const plan = buildSiftingIoSubscriptionPlan(
      ["XAGUSD", "XPTUSD", "XPDUSD", "WTIUSD", "UKOUSD", "NATGAS", "EURUSD"],
      5,
    );

    expect(plan.batches).toEqual([
      { product: "com", symbols: ["XAGUSD", "XPTUSD", "XPDUSD", "WTIUSD", "UKOUSD"] },
    ]);
    expect(plan.rejectedSymbols).toEqual(["NATGAS", "EURUSD"]);
  });

  it("rejects every priority when the provider reports zero subscriptions", async () => {
    const { buildSiftingIoSubscriptionPlan } = await import("./siftingio-adapter");
    const plan = buildSiftingIoSubscriptionPlan(
      ["XAUUSD", "EURUSD"],
      0,
    );

    expect(plan.batches).toEqual([]);
    expect(plan.rejectedSymbols).toEqual(["XAUUSD", "EURUSD"]);
  });

  it("keeps all selected symbols when the provider does not report a limit", async () => {
    const { buildSiftingIoSubscriptionPlan } = await import("./siftingio-adapter");
    const plan = buildSiftingIoSubscriptionPlan(
      ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"],
      null,
    );

    expect(plan.batches).toEqual([
      { product: "com", symbols: ["XAUUSD"] },
      { product: "fx", symbols: ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"] },
    ]);
    expect(plan.rejectedSymbols).toEqual([]);
  });
});


describe("SiftingIO REST quote snapshots", () => {
  it("normalizes an unstreamed FX pair from the batched top-of-book snapshot", () => {
    const now = 1_800_000_000_100;
    const quote = normalizeSiftingIoTopOfBookQuote({
      s: "USDCHF",
      p: "0.81245",
      b: "0.81240",
      B: "1500000",
      a: "0.81250",
      A: "1200000",
      t: 1_800_000_000_000,
    }, now, "USDCHF");

    expect(quote?.provider).toBe("SiftingIO Market Data");
    expect(quote?.transport).toBe("REST_SNAPSHOT");
    expect(quote?.instrumentId).toBe("USDCHF");
    expect(quote?.price).toBe(0.81245);
    expect(quote?.priceBasis).toBe("mid");
    expect(quote?.bid).toBe(0.81240);
    expect(quote?.ask).toBe(0.81250);
    expect(quote?.last).toBeNull();
  });

  it("uses the actual bid/ask midpoint for an unstreamed commodity quote", () => {
    const now = 1_800_000_000_100;
    const quote = normalizeSiftingIoTopOfBookQuote({
      s: "XAUUSD",
      b: "4073.40",
      a: "4073.50",
      t: 1_800_000_000_000,
    }, now, "XAUUSD");

    expect(quote?.provider).toBe("SiftingIO Market Data");
    expect(quote?.priceBasis).toBe("mid");
    expect(quote?.price).toBe(4073.45);
    expect(quote?.bid).toBe(4073.40);
    expect(quote?.ask).toBe(4073.50);
    expect(quote?.last).toBeNull();
  });

  it("rejects stale, crossed and mismatched top-of-book snapshots", () => {
    const now = 1_800_000_000_100;
    const valid = { s: "XAUUSD", b: "4073.40", a: "4073.50", t: 1_800_000_000_000 };

    expect(normalizeSiftingIoTopOfBookQuote({ ...valid, s: "EURUSD" }, now, "XAUUSD")).toBeNull();
    expect(normalizeSiftingIoTopOfBookQuote({ ...valid, a: "4073.30" }, now, "XAUUSD")).toBeNull();
    expect(normalizeSiftingIoTopOfBookQuote({ ...valid, t: now - 31_000 }, now, "XAUUSD")).toBeNull();
  });
});

describe("SiftingIO REST quota retry handling", () => {
  it("parses Retry-After seconds and HTTP-date values", () => {
    const now = Date.parse("2026-12-07T10:00:00Z");
    expect(parseSiftingIoRetryAfter("17", now)).toBe(17_000);
    expect(parseSiftingIoRetryAfter("Mon, 07 Dec 2026 10:02:00 GMT", now)).toBe(120_000);
    expect(parseSiftingIoRetryAfter(null, now)).toBe(0);
    expect(parseSiftingIoRetryAfter("invalid", now)).toBe(0);
  });

  it("keeps the 429 response as a typed error with a retry delay", async () => {
    const response = new Response(
      JSON.stringify({ detail: "SiftingIO monthly REST quota exhausted (10000/10000 calls used)." }),
      { status: 429, headers: { "Content-Type": "application/json", "Retry-After": "86400" } },
    );
    const error = await siftingIoResponseError(response, "SiftingIO XAUUSD quote");
    expect(error).toBeInstanceOf(SiftingIoHttpError);
    expect((error as SiftingIoHttpError).status).toBe(429);
    expect((error as SiftingIoHttpError).retryAfterMs).toBe(86_400_000);
    expect(error.message).toContain("10000/10000");
  });
});

describe("SiftingIO request error diagnostics", () => {
  it("explains fetch failures without claiming whether network or CORS is responsible", () => {
    expect(describeSiftingIoRequestError(new TypeError("Failed to fetch"), "Forex snapshot"))
      .toContain("failed before an HTTP response");
    expect(describeSiftingIoRequestError(new TypeError("Failed to fetch"), "Forex snapshot"))
      .toContain("TradeSight market-data API");
  });

  it("preserves explicit provider and HTTP errors", () => {
    expect(describeSiftingIoRequestError(new Error("SiftingIO Forex snapshot returned HTTP 401."), "Forex snapshot"))
      .toBe("SiftingIO Forex snapshot returned HTTP 401.");
  });
});

describe("SiftingIO subscription error attribution", () => {
  const active = ["XAUUSD", "EURUSD", "GBPUSD"];
  const subscribed = new Set(["com:XAUUSD"]);

  it("does not demote an acknowledged commodity when a generic error rejects pending FX", () => {
    expect(resolveSiftingIoErrorSymbols(
      {},
      active,
      subscribed,
    )).toEqual(["EURUSD", "GBPUSD"]);
  });

  it("uses the product supplied in a provider error when available", () => {
    expect(resolveSiftingIoErrorSymbols(
      { product: "com" },
      active,
      subscribed,
    )).toEqual(["XAUUSD"]);
  });

  it("uses explicit symbols supplied in a provider error", () => {
    expect(resolveSiftingIoErrorSymbols(
      { symbols: ["GBPUSD"] },
      active,
      subscribed,
    )).toEqual(["GBPUSD"]);
  });
});
