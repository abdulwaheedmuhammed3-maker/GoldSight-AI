import { afterEach, describe, expect, it, vi } from "vitest";
import {
  BinanceSpotAdapter,
  buildBinanceWebSocketUrls,
  BINANCE_REST_REQUEST_TIMEOUT_MS,
  BINANCE_REST_FALLBACK_INITIAL_RETRY_MS,
  BINANCE_REST_FALLBACK_MAX_RETRY_MS,
  BINANCE_REST_FALLBACK_REFRESH_MS,
  fetchBinanceJson,
  getBinanceRestFallbackRetryDelayMs,
  normalizeBinanceRestPrice,
  normalizeBinanceRestTicker,
  normalizeBinanceTicker,
} from "./binance-spot-adapter";

describe("Binance REST fallback backoff", () => {
  it("refreshes successful reference snapshots less frequently than the former ten-second loop", () => {
    expect(BINANCE_REST_FALLBACK_REFRESH_MS).toBe(30_000);
  });

  it("backs off repeated all-host failures from one minute to a five-minute cap", () => {
    expect(BINANCE_REST_FALLBACK_INITIAL_RETRY_MS).toBe(60_000);
    expect(getBinanceRestFallbackRetryDelayMs(BINANCE_REST_FALLBACK_REFRESH_MS)).toBe(60_000);
    expect(getBinanceRestFallbackRetryDelayMs(60_000)).toBe(120_000);
    expect(getBinanceRestFallbackRetryDelayMs(120_000)).toBe(240_000);
    expect(getBinanceRestFallbackRetryDelayMs(240_000)).toBe(BINANCE_REST_FALLBACK_MAX_RETRY_MS);
    expect(getBinanceRestFallbackRetryDelayMs(BINANCE_REST_FALLBACK_MAX_RETRY_MS))
      .toBe(BINANCE_REST_FALLBACK_MAX_RETRY_MS);
  });
});

describe("Binance BTC spot ticker normalization", () => {
  it("maps last, bid, ask, event time and trade sequence into a canonical quote", () => {
    const quote = normalizeBinanceTicker("BTCUSD", {
      e: "24hrTicker",
      E: 1_800_000_000_000,
      s: "BTCUSDT",
      c: "74500.12000000",
      b: "74499.90000000",
      a: "74500.30000000",
      L: 123_456_789,
    }, 1_800_000_000_200);

    expect(quote).not.toBeNull();
    expect(quote?.instrumentId).toBe("BTCUSD");
    expect(quote?.providerSymbol).toBe("BTCUSDT");
    expect(quote?.priceBasis).toBe("last");
    expect(quote?.transport).toBe("WEBSOCKET");
    expect(quote?.price).toBe(74_500.12);
    expect(quote?.last).toBe(74_500.12);
    expect(quote?.bid).toBe(74_499.9);
    expect(quote?.ask).toBe(74_500.3);
    expect(quote?.sourceTimeMs).toBe(1_800_000_000_000);
    expect(quote?.sequence).toBe(123_456_789);
  });

  it("rejects an unexpected instrument or ticker event", () => {
    expect(normalizeBinanceTicker("XAUUSD", {
      e: "24hrTicker", E: 1_800_000_000_000, s: "BTCUSDT",
      c: "74500", b: "74499", a: "74501", L: 1,
    }, 1_800_000_000_100)).toBeNull();

    expect(normalizeBinanceTicker("BTCUSD", {
      e: "trade", E: 1_800_000_000_000, s: "BTCUSDT",
      c: "74500", b: "74499", a: "74501", L: 1,
    }, 1_800_000_000_100)).toBeNull();
  });

  it("rejects invalid bid/ask geometry and future provider time", () => {
    expect(normalizeBinanceTicker("BTCUSD", {
      e: "24hrTicker", E: 1_800_000_000_000, s: "BTCUSDT",
      c: "74500", b: "74501", a: "74500", L: 1,
    }, 1_800_000_000_100)).toBeNull();

    expect(normalizeBinanceTicker("BTCUSD", {
      e: "24hrTicker", E: 1_800_000_010_000, s: "BTCUSDT",
      c: "74500", b: "74499", a: "74501", L: 1,
    }, 1_800_000_000_100)).toBeNull();
  });
});

 
describe("Official Binance BTC market-data failover hosts", () => {
  it("tries multiple official public market-data WebSocket endpoints in order", () => {
    expect(buildBinanceWebSocketUrls("BTCUSD")).toEqual([
      "wss://goldsight-ai-api.onrender.com/api/v1/direct-feed/binance/btc/stream",
      "wss://data-stream.binance.vision/ws/btcusdt@ticker",
      "wss://stream.binance.com:9443/ws/btcusdt@ticker",
      "wss://stream.binance.com:443/ws/btcusdt@ticker",
    ]);
  });

  it("does not build a feed URL for unsupported instruments", () => {
    expect(buildBinanceWebSocketUrls("XAUUSD")).toEqual([]);
  });
});


describe("Binance live connection status", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("keeps REST snapshots and socket-open events unconnected until a live ticker arrives", async () => {
    const sockets: MockBinanceWebSocket[] = [];
    class MockBinanceWebSocket {
      static readonly CONNECTING = 0;
      static readonly OPEN = 1;
      static readonly CLOSING = 2;
      static readonly CLOSED = 3;
      readyState = MockBinanceWebSocket.CONNECTING;
      onopen: ((event: Event) => void) | null = null;
      onmessage: ((event: MessageEvent<string>) => void) | null = null;
      onerror: ((event: Event) => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;

      constructor(readonly url: string) {
        sockets.push(this);
      }

      open() {
        this.readyState = MockBinanceWebSocket.OPEN;
        this.onopen?.(new Event("open"));
      }

      sendTicker(payload: object) {
        this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent<string>);
      }

      close() {
        this.readyState = MockBinanceWebSocket.CLOSED;
        this.onclose?.({} as CloseEvent);
      }
    }
    vi.stubGlobal("WebSocket", MockBinanceWebSocket);
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 451 })
      .mockResolvedValue({
        ok: true,
        json: async () => ({
          symbol: "BTCUSDT",
          price: "74500.12000000",
        }),
      });
    vi.stubGlobal("fetch", fetchMock);

    const statuses: string[] = [];
    const quotes: unknown[] = [];
    const connection = new BinanceSpotAdapter().connect("BTCUSD", {
      onQuote: (quote) => quotes.push(quote),
      onStatus: (status) => statuses.push(status),
    });

    expect(sockets).toHaveLength(1);
    const socket = sockets[0];
    if (!socket) throw new Error("Mock Binance socket was not constructed.");

    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    expect(quotes).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect((quotes[0] as { transport?: string }).transport).toBe("REST_SNAPSHOT");
    expect(statuses).not.toContain("CONNECTED");

    socket.open();
    expect(statuses.at(-1)).toBe("CONNECTING");
    expect(statuses).not.toContain("CONNECTED");

    const now = Date.now();
    socket.sendTicker({
      e: "24hrTicker",
      E: now,
      s: "BTCUSDT",
      c: "74500.12000000",
      b: "74499.90000000",
      a: "74500.30000000",
      L: 123_456_789,
    });

    expect(quotes).toHaveLength(2);
    expect((quotes[1] as { transport?: string }).transport).toBe("WEBSOCKET");
    expect(statuses.at(-1)).toBe("CONNECTED");
    connection.close();
  });

  it("cycles to the next official WebSocket host after a failed connection", async () => {
    vi.useFakeTimers();
    const sockets: MockFailoverSocket[] = [];
    class MockFailoverSocket {
      static readonly CONNECTING = 0;
      static readonly OPEN = 1;
      static readonly CLOSING = 2;
      static readonly CLOSED = 3;
      readyState = MockFailoverSocket.CONNECTING;
      onopen: ((event: Event) => void) | null = null;
      onmessage: ((event: MessageEvent<string>) => void) | null = null;
      onerror: ((event: Event) => void) | null = null;
      onclose: ((event: CloseEvent) => void) | null = null;
      constructor(readonly url: string) { sockets.push(this); }
      close() {
        this.readyState = MockFailoverSocket.CLOSED;
        this.onclose?.({} as CloseEvent);
      }
    }
    vi.stubGlobal("WebSocket", MockFailoverSocket);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        symbol: "BTCUSDT",
        price: "74500.12",
      }),
    }));

    const connection = new BinanceSpotAdapter().connect("BTCUSD", {
      onQuote: () => undefined,
      onStatus: () => undefined,
    });
    expect(sockets[0]?.url).toBe("wss://goldsight-ai-api.onrender.com/api/v1/direct-feed/binance/btc/stream");

    sockets[0]?.close();
    await vi.advanceTimersByTimeAsync(1_000);

    expect(sockets[1]?.url).toBe("wss://data-stream.binance.vision/ws/btcusdt@ticker");
    connection.close();
  });
});


describe("Binance REST snapshot normalization", () => {
  it("normalizes a fresh public ticker snapshot to the same Binance Spot source", () => {
    const quote = normalizeBinanceRestTicker("BTCUSD", {
      symbol: "BTCUSDT",
      lastPrice: "74500.12000000",
      bidPrice: "74499.90000000",
      askPrice: "74500.30000000",
      closeTime: 1_800_000_000_000,
    }, 1_800_000_000_200);

    expect(quote?.provider).toBe("Binance Spot");
    expect(quote?.instrumentId).toBe("BTCUSD");
    expect(quote?.transport).toBe("REST_SNAPSHOT");
    expect(quote?.price).toBe(74_500.12);
    expect(quote?.bid).toBe(74_499.9);
    expect(quote?.ask).toBe(74_500.3);
  });

  it("rejects invalid, stale, wrong-symbol and crossed ticker snapshots", () => {
    const valid = {
      symbol: "BTCUSDT",
      lastPrice: "74500",
      bidPrice: "74499",
      askPrice: "74501",
      closeTime: 1_800_000_000_000,
    };
    const now = 1_800_000_000_200;
    expect(normalizeBinanceRestTicker("XAUUSD", valid, now)).toBeNull();
    expect(normalizeBinanceRestTicker("BTCUSD", { ...valid, symbol: "ETHUSDT" }, now)).toBeNull();
    expect(normalizeBinanceRestTicker("BTCUSD", { ...valid, askPrice: "74498" }, now)).toBeNull();
    expect(normalizeBinanceRestTicker("BTCUSD", { ...valid, closeTime: now - 31_000 }, now)).toBeNull();
  });
});


describe("Binance REST host timeout and failover", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("abandons a stalled host and reaches the next official REST host", async () => {
    vi.useFakeTimers();
    const requestedHosts: string[] = [];
    const fetchMock = vi.fn((input: URL | RequestInfo, init?: RequestInit) => {
      const url = new URL(String(input));
      requestedHosts.push(url.hostname);
      if (requestedHosts.length === 1) {
        return new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The operation was aborted.", "AbortError"));
          }, { once: true });
        });
      }
      return Promise.resolve({
        ok: true,
        json: async () => ({ serverTime: 1_800_000_000_000 }),
      } as Response);
    });
    vi.stubGlobal("fetch", fetchMock);

    const request = fetchBinanceJson("/api/v3/time", new URLSearchParams());
    await vi.advanceTimersByTimeAsync(BINANCE_REST_REQUEST_TIMEOUT_MS);
    await expect(request).resolves.toEqual({ serverTime: 1_800_000_000_000 });

    expect(requestedHosts.slice(0, 2)).toEqual([
      "api-gcp.binance.com",
      "data-api.binance.vision",
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("stops trying hosts when the owning feed is deliberately closed", async () => {
    const controller = new AbortController();
    const fetchMock = vi.fn((_input: URL | RequestInfo, init?: RequestInit) =>
      new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => {
          reject(new DOMException("The operation was aborted.", "AbortError"));
        }, { once: true });
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const request = fetchBinanceJson("/api/v3/time", new URLSearchParams(), controller.signal);
    await Promise.resolve();
    controller.abort();
    await expect(request).rejects.toThrow("cancelled");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});


describe("Binance latest-price REST snapshot normalization", () => {
  it("accepts the public latest-price payload without relying on the 24-hour window closeTime", () => {
    const receivedAt = 1_800_000_000_200;
    const quote = normalizeBinanceRestPrice("BTCUSD", {
      symbol: "BTCUSDT",
      price: "74500.12000000",
    }, receivedAt);

    expect(quote).not.toBeNull();
    expect(quote?.provider).toBe("Binance Spot");
    expect(quote?.transport).toBe("REST_SNAPSHOT");
    expect(quote?.priceBasis).toBe("last");
    expect(quote?.price).toBe(74_500.12);
    expect(quote?.last).toBe(74_500.12);
    expect(quote?.bid).toBeNull();
    expect(quote?.ask).toBeNull();
    expect(quote?.sourceTimeMs).toBe(receivedAt);
    expect(quote?.receivedTimeMs).toBe(receivedAt);
  });

  it("rejects a wrong symbol, invalid price and invalid receipt timestamp", () => {
    const receivedAt = 1_800_000_000_200;
    expect(normalizeBinanceRestPrice("BTCUSD", {
      symbol: "ETHUSDT",
      price: "74500.12",
    }, receivedAt)).toBeNull();
    expect(normalizeBinanceRestPrice("BTCUSD", {
      symbol: "BTCUSDT",
      price: "0",
    }, receivedAt)).toBeNull();
    expect(normalizeBinanceRestPrice("BTCUSD", {
      symbol: "BTCUSDT",
      price: "NaN",
    }, receivedAt)).toBeNull();
    expect(normalizeBinanceRestPrice("BTCUSD", {
      symbol: "BTCUSDT",
      price: "74500.12",
    }, Number.NaN)).toBeNull();
  });
});
