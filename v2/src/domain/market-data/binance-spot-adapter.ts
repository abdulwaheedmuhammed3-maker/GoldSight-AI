import type { CanonicalQuote } from "./types";
import type { FeedCallbacks, FeedConnection, HistoricalCandle, MarketFeedAdapter } from "./feed-adapter";
import { aggregateFixedTimeframeCandles } from "./historical-candle-aggregation";

interface BinanceTickerMessage {
  e?: string;
  E?: number;
  s?: string;
  c?: string;
  b?: string;
  a?: string;
  L?: number;
}

const SYMBOLS: Record<string, string> = { BTCUSD: "BTCUSDT" };
const DIGITS = 2;
const API_BASE = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");
const BINANCE_BACKEND_QUOTE_URL = API_BASE + "/api/v1/direct-feed/binance/btc/quote";

/** Prefer the backend-owned shared Binance socket, then fail over to official public hosts. */
export function buildBinanceWebSocketUrls(instrumentId: string): string[] {
  const providerSymbol = SYMBOLS[instrumentId];
  if (!providerSymbol) return [];
  const stream = providerSymbol.toLowerCase() + "@ticker";
  const backendUrl = new URL(API_BASE + "/api/v1/direct-feed/binance/btc/stream");
  backendUrl.protocol = backendUrl.protocol === "https:" ? "wss:" : "ws:";
  return [
    backendUrl.toString(),
    "wss://data-stream.binance.vision/ws/" + stream,
    "wss://stream.binance.com:9443/ws/" + stream,
    "wss://stream.binance.com:443/ws/" + stream,
  ];
}

const REST_BASE_URLS = [
  // This is the official GCP endpoint confirmed reachable on the user's mobile network.
  "https://api-gcp.binance.com",
  "https://data-api.binance.vision",
  "https://api.binance.com",
] as const;

export const BINANCE_REST_REQUEST_TIMEOUT_MS = 5_000;
export const BINANCE_REST_FALLBACK_REFRESH_MS = 30_000;
export const BINANCE_REST_FALLBACK_INITIAL_RETRY_MS = 60_000;
export const BINANCE_REST_FALLBACK_MAX_RETRY_MS = 5 * 60_000;

export function getBinanceRestFallbackRetryDelayMs(previousDelayMs: number): number {
  const previous = Number.isFinite(previousDelayMs) ? Math.max(0, previousDelayMs) : 0;
  return Math.min(
    BINANCE_REST_FALLBACK_MAX_RETRY_MS,
    Math.max(BINANCE_REST_FALLBACK_INITIAL_RETRY_MS, previous * 2),
  );
}

/**
 * Binance's first REST host can stall on some mobile networks without
 * rejecting the request. Bound each attempt so the next official host is
 * actually tried instead of leaving BTCUSD without its reference quote.
 */
export async function fetchBinanceJson(
  path: string,
  params: URLSearchParams,
  signal?: AbortSignal,
): Promise<unknown> {
  const failures: string[] = [];
  const targets: Array<{ url: string; host: string; timeoutMs: number }> = [];
  // Price snapshots go through the backend first. This avoids relying on a
  // handset's ability to reach Binance REST domains; candles still use the
  // official public REST hosts directly and remain provider-pure.
  if (path === "/api/v3/ticker/price" && params.get("symbol") === "BTCUSDT") {
    targets.push({
      url: BINANCE_BACKEND_QUOTE_URL,
      host: "TradeSight Binance relay",
      timeoutMs: 3_000,
    });
  }
  for (const baseUrl of REST_BASE_URLS) {
    const url = new URL(path, baseUrl);
    params.forEach((value, key) => url.searchParams.set(key, value));
    targets.push({ url: url.toString(), host: new URL(baseUrl).hostname, timeoutMs: BINANCE_REST_REQUEST_TIMEOUT_MS });
  }

  for (const target of targets) {
    if (signal?.aborted) throw new Error("Binance request was cancelled.");
    const requestController = new AbortController();
    const forwardAbort = () => requestController.abort();
    signal?.addEventListener("abort", forwardAbort, { once: true });
    const timeout = setTimeout(() => requestController.abort(), target.timeoutMs);

    try {
      const response = await fetch(target.url, {
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: requestController.signal,
      });
      if (!response.ok) throw new Error("HTTP " + response.status + " from " + target.host + ".");
      return await response.json();
    } catch (error) {
      if (signal?.aborted) throw new Error("Binance request was cancelled.");
      failures.push(
        (requestController.signal.aborted ? "Request timed out at " : "") +
        (error instanceof Error ? error.message : "Unknown Binance request failure."),
      );
    } finally {
      clearTimeout(timeout);
      signal?.removeEventListener("abort", forwardAbort);
    }
  }
  throw new Error("All Binance backend/public REST hosts failed: " + failures.join(" · "));
}

function parsePrice(value: unknown): number | null {
  if (typeof value !== "string" || !value.trim()) return null;
  const price = Number(value);
  return Number.isFinite(price) && price > 0 ? price : null;
}

function sourceDigits(value: string): number {
  const decimal = value.indexOf(".");
  return decimal < 0 ? 0 : Math.min(12, value.length - decimal - 1);
}

interface BinanceRestTicker {
  symbol?: string;
  lastPrice?: string;
  bidPrice?: string;
  askPrice?: string;
  closeTime?: number;
}

interface BinanceRestPrice {
  symbol?: string;
  price?: string;
}

/**
 * The public ticker/price response has no provider timestamp. We timestamp
 * the successful observation locally and keep it explicitly REST_SNAPSHOT,
 * so it can populate Market Watch but never drive signals or trade outcomes.
 */
export function normalizeBinanceRestPrice(
  instrumentId: string,
  message: BinanceRestPrice,
  receivedTimeMs: number,
): CanonicalQuote | null {
  const providerSymbol = SYMBOLS[instrumentId];
  const price = parsePrice(message.price);
  if (
    !providerSymbol ||
    message.symbol !== providerSymbol ||
    !price ||
    !Number.isSafeInteger(receivedTimeMs) ||
    receivedTimeMs <= 0
  ) return null;

  return Object.freeze({
    instrumentId,
    provider: "Binance Spot",
    providerSymbol,
    transport: "REST_SNAPSHOT",
    priceBasis: "last",
    price,
    bid: null,
    ask: null,
    last: price,
    sourceTimeMs: receivedTimeMs,
    receivedTimeMs,
    sequence: null,
    digits: Math.max(DIGITS, sourceDigits(message.price ?? "")),
  });
}

export function normalizeBinanceRestTicker(
  instrumentId: string,
  message: BinanceRestTicker,
  receivedTimeMs: number,
): CanonicalQuote | null {
  const providerSymbol = SYMBOLS[instrumentId];
  if (!providerSymbol || message.symbol !== providerSymbol) return null;
  const price = parsePrice(message.lastPrice);
  const bid = parsePrice(message.bidPrice);
  const ask = parsePrice(message.askPrice);
  const sourceTimeMs = message.closeTime;

  if (
    !price || !bid || !ask || ask < bid ||
    typeof sourceTimeMs !== "number" || !Number.isSafeInteger(sourceTimeMs) ||
    sourceTimeMs <= 0 || sourceTimeMs > receivedTimeMs + 5_000 ||
    receivedTimeMs - sourceTimeMs > 30_000
  ) return null;

  return Object.freeze({
    instrumentId,
    provider: "Binance Spot",
    providerSymbol,
    transport: "REST_SNAPSHOT",
    priceBasis: "last",
    price,
    bid,
    ask,
    last: price,
    sourceTimeMs,
    receivedTimeMs,
    sequence: null,
    digits: Math.max(DIGITS, sourceDigits(message.lastPrice ?? "")),
  });
}

export function normalizeBinanceTicker(
  instrumentId: string,
  message: BinanceTickerMessage,
  receivedTimeMs: number,
): CanonicalQuote | null {
  const providerSymbol = SYMBOLS[instrumentId];
  if (!providerSymbol || message.e !== "24hrTicker" || message.s !== providerSymbol) return null;
  const price = parsePrice(message.c);
  const bid = parsePrice(message.b);
  const ask = parsePrice(message.a);
  const sourceTimeMs = message.E;

  if (!price || !bid || !ask || ask < bid ||
      typeof sourceTimeMs !== "number" || !Number.isSafeInteger(sourceTimeMs) ||
      sourceTimeMs <= 0 || sourceTimeMs > receivedTimeMs + 5_000) {
    return null;
  }

  return Object.freeze({
    instrumentId,
    provider: "Binance Spot",
    providerSymbol,
    transport: "WEBSOCKET",
    priceBasis: "last",
    price,
    bid,
    ask,
    last: price,
    sourceTimeMs,
    receivedTimeMs,
    sequence: Number.isSafeInteger(message.L) && Number(message.L) >= 0 ? Number(message.L) : null,
    digits: Math.max(DIGITS, sourceDigits(message.c ?? "")),
  });
}

function normalizeHistoryRow(row: unknown): HistoricalCandle | null {
  if (!Array.isArray(row) || row.length < 7) return null;
  const [rawTime, rawOpen, rawHigh, rawLow, rawClose, rawVolume, rawCloseTime] = row;
  const timeMs = Number(rawTime);
  const closeTime = Number(rawCloseTime);
  const open = parsePrice(String(rawOpen));
  const high = parsePrice(String(rawHigh));
  const low = parsePrice(String(rawLow));
  const close = parsePrice(String(rawClose));
  const volume = Number(rawVolume);
  const now = Date.now();

  if (!Number.isSafeInteger(timeMs) || !Number.isSafeInteger(closeTime) ||
      timeMs <= 0 || closeTime >= now || !open || !high || !low || !close ||
      !Number.isFinite(volume) || volume < 0 ||
      high < Math.max(open, close, low) || low > Math.min(open, close)) {
    return null;
  }
  return {
    time: Math.floor(timeMs / 1_000),
    open,
    high,
    low,
    close,
    volume,
    closed: closeTime < now,
  };
}

/**
 * Public BTCUSDT spot data. WebSocket is preferred; the public latest-price
 * REST endpoint is polled as a display-only reference while the stream is unavailable.
 */
export class BinanceSpotAdapter implements MarketFeedAdapter {
  readonly providerId = "Binance Spot";
  readonly supportedInstrumentIds = ["BTCUSD"] as const;

  connect(instrumentId: string, callbacks: FeedCallbacks): FeedConnection {
    const urls = buildBinanceWebSocketUrls(instrumentId);
    const providerSymbol = SYMBOLS[instrumentId];
    if (urls.length === 0 || !providerSymbol) {
      callbacks.onStatus("ERROR", "Binance Spot does not support this instrument.");
      return { close: () => undefined };
    }

    let socket: WebSocket | null = null;
    let stopped = false;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let connectTimer: ReturnType<typeof setTimeout> | null = null;
    let watchdogTimer: ReturnType<typeof setInterval> | null = null;
    let restPollTimer: ReturnType<typeof setTimeout> | null = null;
    let restRequest: AbortController | null = null;
    let restRetryDelayMs = BINANCE_REST_FALLBACK_REFRESH_MS;
    let retryDelayMs = 1_000;
    let websocketUrlIndex = 0;
    let socketOpenedAt = 0;
    let lastValidTickAt = 0;

    const clearAttemptTimers = () => {
      if (connectTimer !== null) clearTimeout(connectTimer);
      if (watchdogTimer !== null) clearInterval(watchdogTimer);
      connectTimer = null;
      watchdogTimer = null;
    };

    const scheduleRestFallbackPoll = (delayMs: number) => {
      if (stopped || restPollTimer !== null) return;
      restPollTimer = setTimeout(() => {
        restPollTimer = null;
        void pollRestQuote();
      }, Math.max(0, delayMs));
    };

    const pollRestQuote = async () => {
      if (stopped || restRequest) return;
      const controller = new AbortController();
      restRequest = controller;
      let succeeded = false;

      try {
        const payload = await fetchBinanceJson(
          "/api/v3/ticker/price",
          new URLSearchParams({ symbol: providerSymbol }),
          controller.signal,
        );
        if (!payload || typeof payload !== "object") throw new Error("Binance returned an invalid price snapshot.");
        const quote = normalizeBinanceRestPrice(instrumentId, payload as BinanceRestPrice, Date.now());
        if (!quote) throw new Error("Binance returned an invalid BTC price snapshot.");
        if (stopped || controller.signal.aborted) return;

        callbacks.onQuote(quote);
        succeeded = true;
        // A REST snapshot is reference-only. It must never mark the live feed connected.
        callbacks.onStatus("CONNECTING", "Binance reference price is available; waiting for a validated live WebSocket tick.");
      } catch (error) {
        if (!controller.signal.aborted && !stopped) {
          const detail = error instanceof Error ? error.message : "Binance public REST snapshot is unavailable.";
          callbacks.onStatus("CONNECTING", "Waiting for live Binance WebSocket data. " + detail);
        }
      } finally {
        if (restRequest === controller) restRequest = null;
        if (!stopped && !controller.signal.aborted) {
          if (succeeded) {
            restRetryDelayMs = BINANCE_REST_FALLBACK_REFRESH_MS;
            scheduleRestFallbackPoll(BINANCE_REST_FALLBACK_REFRESH_MS);
          } else {
            restRetryDelayMs = getBinanceRestFallbackRetryDelayMs(restRetryDelayMs);
            scheduleRestFallbackPoll(restRetryDelayMs);
          }
        }
      }
    };

    const startRestFallback = () => {
      if (stopped || restPollTimer !== null || restRequest !== null) return;
      callbacks.onStatus("CONNECTING", "Loading a public BTC price snapshot while the live stream connects.");
      void pollRestQuote();
    };

    const stopRestFallback = () => {
      if (restPollTimer !== null) clearTimeout(restPollTimer);
      restPollTimer = null;
      restRequest?.abort();
      restRequest = null;
    };

    const open = () => {
      if (stopped || socket) return;
      const url = urls[websocketUrlIndex] ?? urls[0];
      let opened = false;
      const backendRelay = url.includes("/api/v1/direct-feed/binance/btc/stream");
      callbacks.onStatus(
        "CONNECTING",
        backendRelay
          ? "Connecting to the backend-owned Binance BTC spot stream."
          : "Connecting to Binance public BTC spot feed via " + new URL(url).hostname + ".",
      );

      let attempt: WebSocket;
      try {
        attempt = new WebSocket(url);
      } catch (error) {
        callbacks.onStatus("CONNECTING", error instanceof Error
          ? "Could not open the official Binance WebSocket: " + error.message
          : "Could not create the official Binance WebSocket.");
        websocketUrlIndex = (websocketUrlIndex + 1) % urls.length;
        retryTimer = setTimeout(open, retryDelayMs);
        retryDelayMs = Math.min(retryDelayMs * 2, 30_000);
        startRestFallback();
        return;
      }
      socket = attempt;

      connectTimer = setTimeout(() => {
        if (!opened && attempt.readyState === WebSocket.CONNECTING) {
          callbacks.onStatus("ERROR", "Binance WebSocket connection timed out; retrying the same official feed.");
          attempt.close();
        }
      }, 10_000);

      watchdogTimer = setInterval(() => {
        const lastActivityAt = lastValidTickAt || socketOpenedAt;
        if (attempt.readyState === WebSocket.OPEN &&
            lastActivityAt > 0 &&
            Date.now() - lastActivityAt > 15_000) {
          callbacks.onStatus("ERROR", "Binance stream stopped sending valid BTC ticks; reconnecting.");
          attempt.close();
        }
      }, 5_000);

      attempt.onopen = () => {
        opened = true;
        if (connectTimer !== null) clearTimeout(connectTimer);
        connectTimer = null;
        socketOpenedAt = Date.now();
        // Start the watchdog from this socket attempt, not the previous connection's last tick.
        lastValidTickAt = 0;
        callbacks.onStatus("CONNECTING", "Binance WebSocket opened; waiting for the first validated live BTC tick.");
      };

      attempt.onmessage = (event: MessageEvent<string>) => {
        try {
          const parsed: unknown = JSON.parse(event.data);
          if (!parsed || typeof parsed !== "object") return;
          const relayFrame = parsed as { f?: string; status?: string; detail?: string };
          if (relayFrame.f === "pong") return;
          if (relayFrame.f === "status") {
            const detail = String(relayFrame.detail ?? "Binance backend relay status changed.");
            callbacks.onStatus(
              relayFrame.status === "ERROR" || relayFrame.status === "DISCONNECTED"
                ? "ERROR"
                : "CONNECTING",
              detail,
            );
            return;
          }
          const quote = normalizeBinanceTicker(
            instrumentId,
            parsed as BinanceTickerMessage,
            Date.now(),
          );
          if (!quote) return;
          lastValidTickAt = Date.now();
          retryDelayMs = 1_000;
          stopRestFallback();
          callbacks.onQuote(quote);
          callbacks.onStatus("CONNECTED", "Live BTC spot price supplied by Binance WebSocket.");
        } catch {
          // A malformed provider frame is ignored; last-known-good quote is retained.
        }
      };

      attempt.onerror = () => {
        callbacks.onStatus("ERROR", "Binance WebSocket failed; TradeSight will try the next official market-data host.");
        try { attempt.close(); } catch { /* onclose schedules the same-feed reconnect */ }
      };

      attempt.onclose = () => {
        clearAttemptTimers();
        if (socket === attempt) socket = null;
        if (stopped) return;
        socketOpenedAt = 0;
        websocketUrlIndex = (websocketUrlIndex + 1) % urls.length;
        callbacks.onStatus(
          "DISCONNECTED",
          "Binance disconnected. Cycling to the next backend/public market-data endpoint.",
        );
        startRestFallback();
        retryTimer = setTimeout(open, retryDelayMs);
        retryDelayMs = Math.min(retryDelayMs * 2, 30_000);
      };
    };

    open();
    startRestFallback();

    return {
      close: () => {
        stopped = true;
        if (retryTimer !== null) clearTimeout(retryTimer);
        retryTimer = null;
        stopRestFallback();
        clearAttemptTimers();
        socket?.close();
        socket = null;
      },
    };
  }

  async loadCandles(
    instrumentId: string,
    timeframe: string,
    limit: number,
  ): Promise<readonly HistoricalCandle[]> {
    const providerSymbol = SYMBOLS[instrumentId];
    const interval = timeframe === "1M" ? "1M" : timeframe.toLowerCase();
    const supportedIntervals = ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "1d", "1w", "1M"];
    if (!providerSymbol || (timeframe !== "45m" && !supportedIntervals.includes(interval))) {
      throw new Error("Binance candle history does not support this instrument/timeframe.");
    }

    const sourceInterval = timeframe === "45m" ? "15m" : interval;
    const sourceLimit = timeframe === "45m" ? Math.min(1_000, Math.max(3, Math.trunc(limit) * 3 + 6))
      : Math.min(1_000, Math.max(1, Math.trunc(limit)));
    const body = await fetchBinanceJson(
      "/api/v3/klines",
      new URLSearchParams({
        symbol: providerSymbol,
        interval: sourceInterval,
        limit: String(sourceLimit),
      }),
    );
    if (!Array.isArray(body)) throw new Error("Binance returned an invalid candle history payload.");
    const candles = body
      .map(normalizeHistoryRow)
      .filter((item): item is HistoricalCandle => item !== null)
      .sort((a, b) => a.time - b.time);
    if (!candles.length) throw new Error("Binance returned no completed valid candles.");
    return timeframe === "45m"
      ? aggregateFixedTimeframeCandles(candles, 900, 2_700, Date.now())
      : candles;
  }
}
