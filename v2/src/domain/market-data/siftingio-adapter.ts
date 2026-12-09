import { COMMODITY_SYMBOLS, SIFTING_IO_FOREX_SYMBOLS } from "./instrument-catalog";
import type { CanonicalQuote } from "./types";
import type { FeedCallbacks, FeedConnection, HistoricalCandle, MarketFeedAdapter } from "./feed-adapter";
import {
  aggregateFixedTimeframeCandles,
  aggregateMonthlyCandles,
  MARKET_TIMEFRAME_SECONDS,
} from "./historical-candle-aggregation";

interface SiftingFrame {
  f?: string;
  s?: string;
  p?: string | number;
  b?: string | number;
  B?: string | number;
  a?: string | number;
  A?: string | number;
  t?: string | number;
  op?: string;
  product?: string;
  symbols?: string[];
  code?: string | number;
  message?: string;
  tier?: string;
  max_subs?: number;
  max_conn?: number;
  active_conn?: number;
  initial?: boolean;
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "https://goldsight-ai-api.onrender.com").replace(/\/$/, "");

export class SiftingIoHttpError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly retryAfterMs: number,
  ) {
    super(message);
    this.name = "SiftingIoHttpError";
  }
}

export function isSiftingIoMonthlyRestQuotaError(error: unknown): boolean {
  return error instanceof SiftingIoHttpError &&
    error.status === 429 &&
    /monthly rest quota exhausted/i.test(error.message);
}

/** Respect the provider's actual quota reset time instead of probing every day. */
export function getSiftingIoRestCooldownMs(
  error: unknown,
  previousDelayMs = 6 * 60_000,
): number {
  if (!(error instanceof SiftingIoHttpError) || error.status !== 429) return 0;
  if (isSiftingIoMonthlyRestQuotaError(error)) {
    return Math.max(24 * 60 * 60_000, error.retryAfterMs);
  }
  return Math.max(6 * 60_000, error.retryAfterMs, previousDelayMs);
}

const HISTORY_CACHE_TTL_MS = 5 * 60_000;
const HISTORY_REQUEST_SPACING_MS = 1_000;
const DEFAULT_HISTORY_RATE_LIMIT_MS = 15 * 60_000;
const MONTHLY_HISTORY_QUOTA_COOLDOWN_MS = 24 * 60 * 60_000;
const MAX_HISTORY_RATE_LIMIT_MS = 6 * 60 * 60_000;

/** Convert a provider HTTP 429 into a shared, conservative history cooldown. */
export function getSiftingIoHistoryCooldownMs(
  error: unknown,
  previousDelayMs = DEFAULT_HISTORY_RATE_LIMIT_MS,
): number {
  if (!(error instanceof SiftingIoHttpError) || error.status !== 429) return 0;
  if (/monthly rest quota exhausted/i.test(error.message)) {
    return Math.max(MONTHLY_HISTORY_QUOTA_COOLDOWN_MS, error.retryAfterMs);
  }
  return Math.min(
    MAX_HISTORY_RATE_LIMIT_MS,
    Math.max(DEFAULT_HISTORY_RATE_LIMIT_MS, previousDelayMs, error.retryAfterMs),
  );
}

export function parseSiftingIoRetryAfter(
  header: string | null,
  nowMs = Date.now(),
): number {
  if (!header) return 0;
  const seconds = Number(header);
  if (Number.isFinite(seconds) && seconds > 0) return Math.ceil(seconds * 1_000);
  const retryAt = Date.parse(header);
  return Number.isFinite(retryAt) ? Math.max(0, retryAt - nowMs) : 0;
}

const DEFAULT_STREAM_SESSION_RATE_LIMIT_MS = 60_000;
const MAX_STREAM_SESSION_BACKOFF_MS = 10 * 60_000;

/** Parse relay-session errors without applying the much longer REST/history cooldown. */
export async function siftingIoStreamSessionResponseError(response: Response): Promise<SiftingIoHttpError> {
  let detail = "";
  try {
    const payload: unknown = await response.json();
    if (payload && typeof payload === "object") {
      const record = payload as Record<string, unknown>;
      const candidate = record.detail ?? record.message ?? record.error;
      if (typeof candidate === "string") detail = candidate.slice(0, 220);
      else if (candidate !== undefined) detail = (JSON.stringify(candidate) ?? "").slice(0, 220);
    }
  } catch {
    // Preserve the HTTP status when the backend/proxy response is not JSON.
  }

  const message = "backend stream session returned HTTP " + response.status +
    (detail ? ": " + detail : ".");
  const retryAfterMs = response.status === 429
    ? Math.max(
        DEFAULT_STREAM_SESSION_RATE_LIMIT_MS,
        parseSiftingIoRetryAfter(response.headers.get("Retry-After")),
      )
    : 0;
  return new SiftingIoHttpError(message, response.status, retryAfterMs);
}

/** Apply bounded exponential retry to temporary relay-session rate limits. */
export function getSiftingIoStreamSessionCooldownMs(
  error: unknown,
  previousDelayMs = DEFAULT_STREAM_SESSION_RATE_LIMIT_MS,
): number {
  if (!(error instanceof SiftingIoHttpError) || error.status !== 429) return 0;
  const previous = Number.isFinite(previousDelayMs)
    ? Math.min(MAX_STREAM_SESSION_BACKOFF_MS, Math.max(DEFAULT_STREAM_SESSION_RATE_LIMIT_MS, previousDelayMs))
    : DEFAULT_STREAM_SESSION_RATE_LIMIT_MS;
  return Math.max(error.retryAfterMs, previous);
}

/** Honor a server rate-limit cooldown instead of retrying a relay session too early. */
export function getSiftingIoReconnectDelayMs(
  baseDelayMs: number,
  minimumDelayMs = 0,
): number {
  const base = Number.isFinite(baseDelayMs) ? Math.max(0, baseDelayMs) : 0;
  const minimum = Number.isFinite(minimumDelayMs) ? Math.max(0, minimumDelayMs) : 0;
  return Math.ceil(Math.max(base, minimum));
}

export async function siftingIoResponseError(response: Response, operation: string): Promise<Error> {
  let detail = "";
  try {
    const payload: unknown = await response.json();
    if (payload && typeof payload === "object") {
      const record = payload as Record<string, unknown>;
      const candidate = record.detail ?? record.message ?? record.error;
      if (typeof candidate === "string") detail = candidate.slice(0, 220);
      else if (candidate !== undefined) detail = (JSON.stringify(candidate) ?? "").slice(0, 220);
    }
  } catch {
    // Keep the HTTP status even when the proxy/provider response is not JSON.
  }
  const message = operation + " returned HTTP " + response.status + (detail ? ": " + detail : ".");
  if (response.status === 429) {
    // History requests are account-quota backed. Use a longer default cooldown
    // and honour an explicit provider Retry-After when it is longer.
    const monthlyQuotaExhausted = /monthly rest quota exhausted/i.test(message);
    const minimumDelayMs = monthlyQuotaExhausted
      ? MONTHLY_HISTORY_QUOTA_COOLDOWN_MS
      : DEFAULT_HISTORY_RATE_LIMIT_MS;
    const retryAfterMs = Math.max(minimumDelayMs, parseSiftingIoRetryAfter(response.headers.get("Retry-After")));
    return new SiftingIoHttpError(message, response.status, retryAfterMs);
  }
  return new SiftingIoHttpError(message, response.status, 0);
}


const PRODUCT_BY_SYMBOL: Record<string, "com" | "fx"> = Object.fromEntries([
  ...COMMODITY_SYMBOLS.map((symbol) => [symbol, "com"] as const),
  ...SIFTING_IO_FOREX_SYMBOLS.map((symbol) => [symbol, "fx"] as const),
]);

/**
 * SiftingIO's max_subs acknowledgement is the total subscription allowance
 * for the WebSocket connection, shared by every product. Preserve the user's
 * selection order when allocating that connection-wide capacity, then group
 * accepted symbols into the product-specific subscribe messages.
 */
export function resolveSiftingIoErrorSymbols(
  message: Pick<SiftingFrame, "symbols" | "product">,
  activeStreamSymbols: readonly string[],
  subscribedKeys: ReadonlySet<string>,
): string[] {
  if (Array.isArray(message.symbols)) {
    const reported = new Set(message.symbols.map((symbol) => String(symbol).toUpperCase()));
    return activeStreamSymbols.filter((symbol) => reported.has(symbol));
  }

  if (message.product === "com" || message.product === "fx") {
    return activeStreamSymbols.filter((symbol) => PRODUCT_BY_SYMBOL[symbol] === message.product);
  }

  // The protocol's generic error example does not include product/symbols.
  // Attribute it only to unacknowledged subscriptions so a successful earlier
  // batch (for example XAUUSD) is not incorrectly marked as failed.
  return activeStreamSymbols.filter((symbol) =>
    !subscribedKeys.has(PRODUCT_BY_SYMBOL[symbol] + ":" + symbol),
  );
}

export function buildSiftingIoSubscriptionPlan(
  symbols: readonly string[],
  maxSubscriptions: number | null,
): {
  batches: Array<{ product: "com" | "fx"; symbols: string[] }>;
  rejectedSymbols: string[];
} {
  const grouped = new Map<"com" | "fx", string[]>();
  const rejectedSymbols: string[] = [];
  let remaining = maxSubscriptions === null
    ? Number.POSITIVE_INFINITY
    : Math.max(0, Math.trunc(maxSubscriptions));

  for (const symbol of symbols) {
    const product = PRODUCT_BY_SYMBOL[symbol];
    if (!product) continue;
    if (remaining <= 0) {
      rejectedSymbols.push(symbol);
      continue;
    }

    const group = grouped.get(product) ?? [];
    group.push(symbol);
    grouped.set(product, group);
    remaining -= 1;
  }

  const batches = [...grouped.entries()].map(([product, marketSymbols]) => ({
    product,
    symbols: marketSymbols,
  }));
  return { batches, rejectedSymbols };
}

/** Consume the one cached quote frame emitted when a WebSocket subscription starts. */
export function consumeSiftingIoInitialSnapshot(symbol: string, pendingSymbols: Set<string>): boolean {
  if (!pendingSymbols.has(symbol)) return false;
  pendingSymbols.delete(symbol);
  return true;
}

const TIMEFRAME_SECONDS: Record<string, number> = { ...MARKET_TIMEFRAME_SECONDS };

function positiveNumber(value: unknown): number | null {
  if (typeof value !== "string" && typeof value !== "number") return null;
  if (typeof value === "boolean" || String(value).trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function parseTimestampMs(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value) && value > 0) return Math.trunc(value);
  if (typeof value === "string" && value.trim()) {
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
  }
  return null;
}

function decimalPlaces(value: unknown): number {
  const raw = String(value ?? "");
  const dot = raw.indexOf(".");
  return dot < 0 ? 2 : Math.min(12, raw.length - dot - 1);
}

export function describeSiftingIoRequestError(error: unknown, operation: string): string {
  if (
    error instanceof TypeError &&
    /failed to fetch|networkerror|load failed/i.test(error.message)
  ) {
    return "SiftingIO " + operation +
      " failed before an HTTP response. Check device internet access and the TradeSight market-data API.";
  }
  return error instanceof Error
    ? error.message
    : "SiftingIO " + operation + " request failed.";
}

export function normalizeSiftingIoTick(
  message: SiftingFrame,
  receivedTimeMs: number,
  expectedInstrumentId?: string,
  transport: "WEBSOCKET" | "WEBSOCKET_SNAPSHOT" | "REST_SNAPSHOT" = "WEBSOCKET",
): CanonicalQuote | null {
  const instrumentId = String(message.s ?? "").toUpperCase();
  if (message.f !== "tick" || !(instrumentId in PRODUCT_BY_SYMBOL)) return null;
  if (expectedInstrumentId && instrumentId !== expectedInstrumentId) return null;

  const price = positiveNumber(message.p);
  const bid = positiveNumber(message.b);
  const ask = positiveNumber(message.a);
  const sourceTimeMs = parseTimestampMs(message.t);

  if (
    price === null || bid === null || ask === null || ask < bid ||
    sourceTimeMs === null ||
    sourceTimeMs > receivedTimeMs + 5_000 ||
    receivedTimeMs - sourceTimeMs > 30_000
  ) return null;

  return Object.freeze({
    instrumentId,
    provider: "SiftingIO Market Data",
    providerSymbol: instrumentId,
    transport,
    priceBasis: "last",
    price,
    bid,
    ask,
    last: price,
    sourceTimeMs,
    receivedTimeMs,
    sequence: null,
    digits: decimalPlaces(message.p),
  });
}

/**
 * REST /v1/last/quote response for Forex or commodities. SiftingIO returns
 * bid/ask, not a last trade, so use the explicit midpoint price basis.
 */
export function normalizeSiftingIoTopOfBookQuote(
  message: SiftingFrame,
  receivedTimeMs: number,
  expectedInstrumentId: string,
): CanonicalQuote | null {
  const instrumentId = String(message.s ?? "").toUpperCase();
  if (instrumentId !== expectedInstrumentId || !(instrumentId in PRODUCT_BY_SYMBOL)) return null;
  const bid = positiveNumber(message.b);
  const ask = positiveNumber(message.a);
  const sourceTimeMs = parseTimestampMs(message.t);
  if (
    bid === null || ask === null || ask < bid || sourceTimeMs === null ||
    sourceTimeMs > receivedTimeMs + 5_000 ||
    receivedTimeMs - sourceTimeMs > 30_000
  ) return null;

  const price = (bid + ask) / 2;
  return Object.freeze({
    instrumentId,
    provider: "SiftingIO Market Data",
    providerSymbol: instrumentId,
    transport: "REST_SNAPSHOT",
    priceBasis: "mid",
    price,
    bid,
    ask,
    last: null,
    sourceTimeMs,
    receivedTimeMs,
    sequence: null,
    digits: Math.max(decimalPlaces(message.b), decimalPlaces(message.a)),
  });
}

function normalizeCandle(
  row: unknown,
  timeframeSeconds: number,
  nowMs: number,
): HistoricalCandle | null {
  if (!row || typeof row !== "object") return null;
  const item = row as Record<string, unknown>;
  const rawTime = parseTimestampMs(item.t);
  const open = positiveNumber(item.o);
  const high = positiveNumber(item.h);
  const low = positiveNumber(item.l);
  const close = positiveNumber(item.c);
  const rawVolume = item.v === undefined ? 0 : Number(item.v);
  if (
    rawTime === null || open === null || high === null || low === null || close === null ||
    !Number.isFinite(rawVolume) || rawVolume < 0 ||
    high < Math.max(open, close, low) || low > Math.min(open, close) ||
    rawTime > nowMs + 5_000
  ) return null;

  const openTimeSeconds = Math.floor(rawTime / 1_000);
  return {
    time: openTimeSeconds,
    open,
    high,
    low,
    close,
    volume: rawVolume,
    closed: rawTime + timeframeSeconds * 1_000 <= nowMs,
  };
}

export function aggregateWeeklyCandles(
  daily: readonly HistoricalCandle[],
  nowMs: number,
): readonly HistoricalCandle[] {
  const grouped = new Map<number, HistoricalCandle[]>();
  for (const candle of daily) {
    if (candle.closed === false) continue;
    const date = new Date(candle.time * 1_000);
    const mondayUtc = Date.UTC(
      date.getUTCFullYear(),
      date.getUTCMonth(),
      date.getUTCDate() - ((date.getUTCDay() + 6) % 7),
    );
    const bucket = Math.floor(mondayUtc / 1_000);
    if (bucket * 1_000 + 604_800_000 > nowMs) continue;
    const group = grouped.get(bucket) ?? [];
    group.push(candle);
    grouped.set(bucket, group);
  }

  return [...grouped.entries()]
    // FX and commodity sessions normally contribute five daily bars per week.
    // Accept four-bar holiday weeks, but never count a one-to-three-day partial
    // provider response as a complete weekly directional candle.
    .filter(([, parts]) => parts.length >= 4)
    .sort((a, b) => a[0] - b[0])
    .map(([time, unsorted]) => {
      const parts = [...unsorted].sort((a, b) => a.time - b.time);
      return {
        time,
        open: parts[0].open,
        high: Math.max(...parts.map((part) => part.high)),
        low: Math.min(...parts.map((part) => part.low)),
        close: parts[parts.length - 1].close,
        volume: parts.reduce((sum, part) => sum + (part.volume ?? 0), 0),
        closed: true,
      };
    });
}

/**
 * Shared SiftingIO stream adapter. Multiple instruments share one WebSocket,
 * which matters for tiers that permit only one concurrent connection.
 *
 * API key is kept in this instance only. The server requires it in the WS URL.
 */
export class SiftingIoAdapter implements MarketFeedAdapter {
  readonly providerId = "SiftingIO Market Data";
  readonly supportedInstrumentIds = Object.keys(PRODUCT_BY_SYMBOL);

  private readonly apiKey: string;
  private readonly streamSymbols: Set<string>;
  private socket: WebSocket | null = null;
  private stopped = true;
  private authenticated = false;
  private relaySessionOpening = false;
  private relayBlockedDetail: string | null = null;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private connectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private restPollTimer: ReturnType<typeof setInterval> | null = null;
  private restRequest: AbortController | null = null;
  private readonly restRequestSymbols = new Set<string>();
  private restPollRequested = false;
  private restBackoffUntilMs = 0;
  private restRateLimitDelayMs = 6 * 60_000;
  private relayRateLimitDelayMs = DEFAULT_STREAM_SESSION_RATE_LIMIT_MS;
  private retryDelayMs = 1_000;
  private readonly restFallbackSymbols = new Set<string>();
  private maxSubscriptions: number | null = null;
  private readonly callbacks = new Map<string, Set<FeedCallbacks>>();
  private readonly subscribed = new Set<string>();
  private readonly pendingInitialSnapshots = new Set<string>();
  private readonly lastTickTime = new Map<string, number>();
  /** Reuse large source intervals to derive smaller and aggregated chart timeframes. */
  private readonly sourceHistoryCache = new Map<string, {
    bars: readonly HistoricalCandle[];
    fetchedAtMs: number;
    limit: number;
  }>();
  /** Serialize history calls across all symbols using this adapter instance. */
  private historyRequestQueue: Promise<void> = Promise.resolve();
  private nextHistoryRequestAtMs = 0;
  private historyBackoffUntilMs = 0;
  private historyRateLimitDelayMs = DEFAULT_HISTORY_RATE_LIMIT_MS;


  /**
   * Selected symbols are the high-frequency WebSocket watchlist. Only active
   * selected symbols that exceed the provider's subscription cap fall back to
   * REST snapshots; unselected catalogue instruments are not polled.
   */
  constructor(apiKey: string, streamSymbols: readonly string[] = []) {
    this.apiKey = apiKey.trim();
    this.streamSymbols = new Set(streamSymbols.filter((symbol) => symbol in PRODUCT_BY_SYMBOL));
  }

  private activeSymbols(): string[] {
    return [...this.callbacks.entries()]
      .filter(([, listeners]) => listeners.size > 0)
      .map(([symbol]) => symbol);
  }

  private notify(symbol: string, status: "CONNECTING" | "CONNECTED" | "DISCONNECTED" | "ERROR", detail?: string): void {
    for (const listener of this.callbacks.get(symbol) ?? []) listener.onStatus(status, detail);
  }

  private notifyStreamSymbols(status: "CONNECTING" | "CONNECTED" | "DISCONNECTED" | "ERROR", detail?: string): void {
    for (const symbol of this.activeStreamSymbols()) this.notify(symbol, status, detail);
  }

  private clearPing(): void {
    if (this.pingTimer !== null) clearInterval(this.pingTimer);
    this.pingTimer = null;
  }

  private subscriptionKey(symbol: string): string {
    return PRODUCT_BY_SYMBOL[symbol] + ":" + symbol;
  }

  private activeStreamSymbols(): string[] {
    return this.activeSymbols().filter((symbol) => this.streamSymbols.has(symbol));
  }

  private isStreamingSymbol(symbol: string): boolean {
    return this.streamSymbols.has(symbol) &&
      this.authenticated &&
      this.socket?.readyState === WebSocket.OPEN &&
      this.subscribed.has(this.subscriptionKey(symbol));
  }

  private sendSubscriptions(): void {
    if (!this.socket || this.socket.readyState !== WebSocket.OPEN || !this.authenticated) return;
    const plan = buildSiftingIoSubscriptionPlan(this.activeStreamSymbols(), this.maxSubscriptions);

    for (const symbol of plan.rejectedSymbols) {
      this.restFallbackSymbols.add(symbol);
      this.notify(symbol, "ERROR", "WebSocket limit reached. Falling back to SiftingIO REST snapshots.");
      this.subscribed.delete(this.subscriptionKey(symbol));
    }
    if (plan.rejectedSymbols.length > 0) void this.pollRestSnapshots();

    for (const batch of plan.batches) {
      const symbols = batch.symbols.filter((symbol) =>
        !this.subscribed.has(this.subscriptionKey(symbol)) && !this.pendingInitialSnapshots.has(symbol),
      );
      if (symbols.length === 0) continue;
      // SiftingIO sends one cached quote for every symbol immediately after
      // subscribe. Mark them before send because that frame can precede the ACK.
      for (const symbol of symbols) this.pendingInitialSnapshots.add(symbol);
      this.socket.send(JSON.stringify({ op: "subscribe", product: batch.product, symbols }));
    }
  }

  private startRestSnapshotPolling(): void {
    if (this.stopped || this.restPollTimer !== null) return;
    // Defer the first batch until Settings has attached all instrument listeners.
    void Promise.resolve().then(() => this.pollRestSnapshots());
    this.restPollTimer = setInterval(() => void this.pollRestSnapshots(), 6 * 60_000);
  }

  private applyRestRateLimit(error: unknown): boolean {
    const delayMs = getSiftingIoRestCooldownMs(error, this.restRateLimitDelayMs);
    if (delayMs <= 0) return false;
    const monthlyQuotaExhausted = isSiftingIoMonthlyRestQuotaError(error);
    this.restBackoffUntilMs = Math.max(this.restBackoffUntilMs, Date.now() + delayMs);
    if (!monthlyQuotaExhausted) {
      this.restRateLimitDelayMs = Math.min(delayMs * 2, 6 * 60 * 60_000);
    }
    return true;
  }

  private async pollRestSnapshots(): Promise<void> {
    if (this.stopped) return;
    // Selected stream-priority symbols must not generate REST traffic merely
    // because their WebSocket is connecting or reconnecting. REST is reserved
    // for unselected active symbols and symbols explicitly rejected upstream.
    const restSymbols = this.activeSymbols().filter((symbol) =>
      !this.isStreamingSymbol(symbol) &&
      (!this.streamSymbols.has(symbol) || this.restFallbackSymbols.has(symbol)),
    );
    if (restSymbols.length === 0) return;
    if (Date.now() < this.restBackoffUntilMs) return;

    if (this.restRequest) {
      // A close/error callback can request fallback while an earlier snapshot
      // is still in flight. Queue only symbols not already covered by it.
      if (restSymbols.some((symbol) => !this.restRequestSymbols.has(symbol))) {
        this.restPollRequested = true;
      }
      return;
    }

    const controller = new AbortController();
    this.restRequest = controller;
    this.restRequestSymbols.clear();
    for (const symbol of restSymbols) this.restRequestSymbols.add(symbol);
    // A hung REST request must not lock the shared fallback forever.
    const requestTimeout = setTimeout(() => controller.abort(), 12_000);
    try {
      const fxSymbols = restSymbols.filter((symbol) => PRODUCT_BY_SYMBOL[symbol] === "fx");
      const commoditySymbols = restSymbols.filter((symbol) => PRODUCT_BY_SYMBOL[symbol] === "com");

      if (fxSymbols.length > 0) {
        try {
          const url = new URL(API_BASE + "/api/v1/direct-feed/siftingio/snapshot/forex");
          url.searchParams.set("symbols", fxSymbols.join(","));
          const response = await fetch(url, {
            headers: { "X-API-Key": this.apiKey, Accept: "application/json" },
            cache: "no-store",
            signal: controller.signal,
          });
          if (!response.ok) throw await siftingIoResponseError(response, "SiftingIO Forex snapshot");
          const payload: unknown = await response.json();
          const data = payload && typeof payload === "object" && Array.isArray((payload as { data?: unknown }).data)
            ? (payload as { data: SiftingFrame[] }).data
            : null;
          if (!data) throw new Error("SiftingIO returned an invalid Forex snapshot payload.");

          const receivedSymbols = new Set<string>();
          for (const item of data) {
            const symbol = String(item.s ?? "").toUpperCase();
            if (!fxSymbols.includes(symbol)) continue;
            // A WebSocket stream may have become active while this REST request
            // was in flight. Never let its older snapshot overwrite a live tick.
            if (this.isStreamingSymbol(symbol)) {
              receivedSymbols.add(symbol);
              continue;
            }
            const quote = normalizeSiftingIoTopOfBookQuote(item, Date.now(), symbol);
            if (!quote) continue;
            receivedSymbols.add(symbol);
            for (const listener of this.callbacks.get(symbol) ?? []) listener.onQuote(quote);
            this.notify(
              symbol,
              this.relayBlockedDetail ? "ERROR" : "CONNECTED",
              this.relayBlockedDetail ?? "REST midpoint snapshot · refreshes every 6 minutes.",
            );
          }
          const providerErrors = payload && typeof payload === "object" &&
            (payload as { errors?: unknown }).errors &&
            typeof (payload as { errors?: unknown }).errors === "object"
            ? (payload as { errors: Record<string, unknown> }).errors
            : {};
          for (const symbol of fxSymbols) {
            if (!receivedSymbols.has(symbol)) {
              const providerError = providerErrors[symbol];
              this.notify(
                symbol,
                "ERROR",
                typeof providerError === "string"
                  ? providerError
                  : "No fresh quote for this pair in the latest SiftingIO Forex snapshot.",
              );
            }
          }
        } catch (error) {
          if (controller.signal.aborted) return;
          const rateLimited = this.applyRestRateLimit(error);
          const monthlyQuotaExhausted = isSiftingIoMonthlyRestQuotaError(error);
          const detail = monthlyQuotaExhausted
            ? "SiftingIO monthly REST quota is exhausted. REST snapshots are paused until the provider reset; the last saved price is retained while WebSocket reconnection continues."
            : describeSiftingIoRequestError(error, "Forex snapshot");
          // A REST quota failure is not proof that the live WebSocket is invalid.
          // Show the retained quote as OFFLINE rather than a hard feed error.
          for (const symbol of fxSymbols) {
            if (!this.isStreamingSymbol(symbol)) {
              this.notify(symbol, monthlyQuotaExhausted ? "DISCONNECTED" : "ERROR", detail);
            }
          }
          // The account-wide REST allowance is shared by FX and commodities.
          // Do not make a second commodity request after the batch was rate-limited.
          if (rateLimited) return;
        }
      }

      // The commodity quote endpoint is one-symbol-per-request. Only selected
      // symbols rejected by the live subscription cap reach this fallback.
      for (const symbol of commoditySymbols) {
        if (controller.signal.aborted || this.stopped) return;
        if (this.isStreamingSymbol(symbol)) continue;
        try {
          const url = new URL(
            API_BASE + "/api/v1/direct-feed/siftingio/quote/commodities/" + encodeURIComponent(symbol),
          );
          const response = await fetch(url, {
            headers: { "X-API-Key": this.apiKey, Accept: "application/json" },
            cache: "no-store",
            signal: controller.signal,
          });
          if (!response.ok) throw await siftingIoResponseError(response, "SiftingIO " + symbol + " quote");
          const payload: unknown = await response.json();
          if (!payload || typeof payload !== "object") throw new Error("SiftingIO returned an invalid " + symbol + " quote.");
          // A live WebSocket subscription may have been acknowledged while this
          // REST request was in flight. Do not overwrite its quote or status detail.
          if (this.isStreamingSymbol(symbol)) continue;
          const quote = normalizeSiftingIoTopOfBookQuote(payload as SiftingFrame, Date.now(), symbol);
          if (!quote) throw new Error("SiftingIO returned a stale or invalid " + symbol + " quote.");
          for (const listener of this.callbacks.get(symbol) ?? []) listener.onQuote(quote);
          this.notify(
            symbol,
            this.relayBlockedDetail ? "ERROR" : "CONNECTED",
            this.relayBlockedDetail ?? "REST midpoint snapshot · refreshes every 6 minutes.",
          );
        } catch (error) {
          if (controller.signal.aborted) return;
          this.applyRestRateLimit(error);
          const monthlyQuotaExhausted = isSiftingIoMonthlyRestQuotaError(error);
          // Do not let a late REST failure overwrite an acknowledged live stream.
          // Monthly REST exhaustion leaves the last saved quote OFFLINE, not ERROR.
          if (!this.isStreamingSymbol(symbol)) {
            this.notify(
              symbol,
              monthlyQuotaExhausted ? "DISCONNECTED" : "ERROR",
              monthlyQuotaExhausted
                ? "SiftingIO monthly REST quota is exhausted. REST snapshots are paused until the provider reset; the last saved price is retained while WebSocket reconnection continues."
                : describeSiftingIoRequestError(error, symbol + " commodity quote"),
            );
          }
          if (error instanceof SiftingIoHttpError && error.status === 429) return;
        }
      }
    } finally {
      clearTimeout(requestTimeout);
      if (this.restRequest === controller) {
        this.restRequest = null;
        this.restRequestSymbols.clear();
      }
      const pollQueued = this.restPollRequested;
      this.restPollRequested = false;
      if (pollQueued && !this.stopped && Date.now() >= this.restBackoffUntilMs) {
        void Promise.resolve().then(() => this.pollRestSnapshots());
      }
    }
  }

  private openSocket(): void {
    if (this.stopped || !this.apiKey || this.socket || this.relaySessionOpening || this.reconnectTimer !== null) return;
    this.relaySessionOpening = true;
    this.notifyStreamSymbols("CONNECTING", "Requesting the backend-owned SiftingIO stream.");
    void this.openBackendRelay();
  }

  private async openBackendRelay(): Promise<void> {
    try {
      const response = await fetch(API_BASE + "/api/v1/direct-feed/siftingio/stream-session", {
        method: "POST",
        headers: {
          "X-API-Key": this.apiKey,
          Accept: "application/json",
          "Content-Type": "application/json",
        },
        cache: "no-store",
        body: JSON.stringify({ symbols: [...this.streamSymbols] }),
      });
      if (!response.ok) {
        const error = await siftingIoStreamSessionResponseError(response);
        if (error instanceof SiftingIoHttpError && [401, 403, 422].includes(error.status)) {
          this.relayBlockedDetail = error.message;
        }
        const rateLimited = error instanceof SiftingIoHttpError && error.status === 429;
        const retryAfterMs = rateLimited
          ? getSiftingIoStreamSessionCooldownMs(error, this.relayRateLimitDelayMs)
          : 0;
        if (rateLimited) {
          this.relayRateLimitDelayMs = Math.min(
            Math.max(retryAfterMs * 2, DEFAULT_STREAM_SESSION_RATE_LIMIT_MS),
            MAX_STREAM_SESSION_BACKOFF_MS,
          );
          console.warn("TradeSight SiftingIO stream-session rate limited", {
            url: response.url,
            retryAfter: response.headers.get("Retry-After"),
            server: response.headers.get("Server"),
            via: response.headers.get("Via"),
            requestId: response.headers.get("x-request-id") ?? response.headers.get("cf-ray"),
          });
        }
        const detail = retryAfterMs > 0
          ? error.message + " Retrying after the rate-limit cooldown (" +
            Math.ceil(retryAfterMs / 1_000) + "s)."
          : error.message;
        // A 429 is a temporary retry state, not a permanently failed instrument.
        this.notifyStreamSymbols(rateLimited ? "CONNECTING" : "ERROR", detail);
        if (!(error instanceof SiftingIoHttpError) || ![401, 403, 422].includes(error.status)) {
          this.scheduleReconnect(retryAfterMs);
        }
        return;
      }

      const payload: unknown = await response.json();
      const ticket = payload && typeof payload === "object"
        ? (payload as { ticket?: unknown }).ticket
        : null;
      if (typeof ticket !== "string" || ticket.length < 20) {
        throw new Error("TradeSight backend returned an invalid SiftingIO relay ticket.");
      }
      this.relayBlockedDetail = null;
      if (this.stopped || this.activeStreamSymbols().length === 0) return;

      const url = new URL(API_BASE + "/api/v1/direct-feed/siftingio/stream");
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      // Keep the short-lived bearer ticket out of the URL so access logs
      // cannot capture it as a query parameter.
      const socket = new WebSocket(url.toString(), [
        "tradesight-relay",
        "tradesight-ticket." + ticket,
      ]);
      this.socket = socket;
      this.connectTimer = setTimeout(() => {
        if (this.socket === socket && socket.readyState === WebSocket.CONNECTING) {
          this.notifyStreamSymbols("ERROR", "TradeSight backend stream timed out; reconnecting.");
          try { socket.close(); } catch { /* onclose schedules the retry */ }
        }
      }, 12_000);

      socket.onopen = () => {
        if (this.connectTimer !== null) clearTimeout(this.connectTimer);
        this.connectTimer = null;
        this.authenticated = false;
        this.subscribed.clear();
        this.pendingInitialSnapshots.clear();
        this.clearPing();
        this.pingTimer = setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ op: "ping" }));
        }, 25_000);
      };

      socket.onmessage = (event: MessageEvent<string>) => {
        try {
          const parsed: unknown = JSON.parse(event.data);
          if (!parsed || typeof parsed !== "object") return;
          const message = parsed as SiftingFrame & {
            status?: string;
            detail?: string;
            relay?: boolean;
          };

          if (message.f === "status") {
            const status = message.status;
            if (status === "ERROR" || status === "DISCONNECTED") {
              this.relayBlockedDetail = message.detail || "Backend SiftingIO stream is unavailable.";
            } else if (status === "CONNECTED") {
              this.relayBlockedDetail = null;
            }
            if (status === "CONNECTING" || status === "CONNECTED" ||
                status === "DISCONNECTED" || status === "ERROR") {
              const affected = Array.isArray(message.symbols)
                ? message.symbols.map((item) => String(item).toUpperCase()).filter((item) => this.activeStreamSymbols().includes(item))
                : this.activeStreamSymbols();
              for (const symbol of affected) {
                if (status === "CONNECTED") {
                  this.subscribed.add(this.subscriptionKey(symbol));
                  this.restFallbackSymbols.delete(symbol);
                  this.relayBlockedDetail = null;
                } else if (status === "ERROR" || status === "DISCONNECTED") {
                  this.subscribed.delete(this.subscriptionKey(symbol));
                  this.pendingInitialSnapshots.delete(symbol);
                }
                this.notify(symbol, status, message.detail || "Backend SiftingIO stream status changed.");
              }
              if (status === "ERROR" || status === "DISCONNECTED") void this.pollRestSnapshots();
            }
            return;
          }

          if (message.f === "ack" && message.op === "auth") {
            this.authenticated = true;
            this.retryDelayMs = 1_000;
            this.relayRateLimitDelayMs = DEFAULT_STREAM_SESSION_RATE_LIMIT_MS;
            this.maxSubscriptions = Number.isSafeInteger(message.max_subs) && Number(message.max_subs) >= 0
              ? Number(message.max_subs)
              : null;
            // This is a browser-to-backend relay. The upstream SiftingIO socket
            // is owned by the backend, so provider max_conn does not apply here.
            this.sendSubscriptions();
            return;
          }

          if (message.f === "ack" && message.op === "subscribe" && Array.isArray(message.symbols)) {
            for (const rawSymbol of message.symbols) {
              const symbol = String(rawSymbol).toUpperCase();
              this.subscribed.add(this.subscriptionKey(symbol));
              this.restFallbackSymbols.delete(symbol);
              this.notify(symbol, "CONNECTED", "Backend relay · shared SiftingIO tick stream.");
            }
            return;
          }

          if (message.f === "error") {
            const detail = "SiftingIO relay: " + String(message.code ?? "provider_error") +
              " · " + String(message.message ?? "Upstream subscription rejected.");
            const affected = resolveSiftingIoErrorSymbols(
              message,
              this.activeStreamSymbols(),
              this.subscribed,
            );
            for (const rawSymbol of affected) {
              const symbol = String(rawSymbol).toUpperCase();
              this.subscribed.delete(this.subscriptionKey(symbol));
              this.pendingInitialSnapshots.delete(symbol);
              const rateLimited = /rate.?limit|quota|too many requests/i.test(detail);
              if (!rateLimited) this.restFallbackSymbols.add(symbol);
              this.notify(
                symbol,
                "ERROR",
                detail + (rateLimited
                  ? " Waiting for the provider cooldown; REST fallback is paused."
                  : " REST snapshot fallback remains available."),
              );
            }
            void this.pollRestSnapshots();
            return;
          }

          if (message.f === "tick") {
            this.relayBlockedDetail = null;
            const symbol = String(message.s ?? "").toUpperCase();
            const pendingInitial = consumeSiftingIoInitialSnapshot(symbol, this.pendingInitialSnapshots);
            const transport = message.initial === true || pendingInitial
              ? "WEBSOCKET_SNAPSHOT"
              : "WEBSOCKET";
            const quote = normalizeSiftingIoTick(message, Date.now(), symbol, transport);
            if (!quote) return;
            const previousTime = this.lastTickTime.get(symbol) ?? 0;
            if (quote.sourceTimeMs <= previousTime) return;
            this.lastTickTime.set(symbol, quote.sourceTimeMs);
            this.restFallbackSymbols.delete(symbol);
            for (const listener of this.callbacks.get(symbol) ?? []) listener.onQuote(quote);
          }
        } catch {
          // Malformed relay frames never clear the last-known-good quote.
        }
      };

      socket.onerror = () => {
        this.notifyStreamSymbols("ERROR", "TradeSight backend SiftingIO relay error.");
        try { socket.close(); } catch { /* onclose schedules the retry */ }
      };
      socket.onclose = (event: CloseEvent) => {
        if (this.connectTimer !== null) clearTimeout(this.connectTimer);
        this.connectTimer = null;
        const wasAuthenticated = this.authenticated;
        const closeCode = Number.isFinite(event.code) ? event.code : 0;
        const closeReason = String(event.reason || "").trim().slice(0, 120);
        const detail = "Backend SiftingIO relay closed (WebSocket " + closeCode +
          (closeReason ? ": " + closeReason : "") + ").";
        this.clearPing();
        this.socket = null;
        this.authenticated = false;
        this.subscribed.clear();
        this.pendingInitialSnapshots.clear();
        if (this.stopped || this.activeStreamSymbols().length === 0) return;
        this.notifyStreamSymbols("DISCONNECTED", detail + " REST snapshots continue while the relay reconnects.");
        void this.pollRestSnapshots();
        this.scheduleReconnect();
        if (!wasAuthenticated) this.retryDelayMs = Math.min(this.retryDelayMs * 2, 30_000);
      };
    } catch (error) {
      const detail = describeSiftingIoRequestError(error, "backend relay");
      this.notifyStreamSymbols("ERROR", detail);
      this.scheduleReconnect();
    } finally {
      this.relaySessionOpening = false;
    }
  }

  private scheduleReconnect(minimumDelayMs = 0): void {
    if (this.stopped || this.activeStreamSymbols().length === 0 || this.reconnectTimer !== null) return;
    const delay = getSiftingIoReconnectDelayMs(this.retryDelayMs, minimumDelayMs);
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      void this.openSocket();
    }, delay);
    this.retryDelayMs = Math.min(this.retryDelayMs * 2, 30_000);
  }

  connect(instrumentId: string, callbacks: FeedCallbacks): FeedConnection {
    if (!this.apiKey) {
      callbacks.onStatus("ERROR", "A SiftingIO API key is required.");
      return { close: () => undefined };
    }
    if (!(instrumentId in PRODUCT_BY_SYMBOL)) {
      callbacks.onStatus("ERROR", "SiftingIO does not list this instrument in the current adapter.");
      return { close: () => undefined };
    }

    this.stopped = false;
    const listeners = this.callbacks.get(instrumentId) ?? new Set<FeedCallbacks>();
    listeners.add(callbacks);
    this.callbacks.set(instrumentId, listeners);

    if (this.streamSymbols.has(instrumentId)) {
      this.pendingInitialSnapshots.add(instrumentId);
      callbacks.onStatus("CONNECTING", "Connecting selected pair through the shared backend SiftingIO stream.");
      if (this.socket && this.socket.readyState === WebSocket.OPEN && this.authenticated) {
        this.sendSubscriptions();
      } else if (!this.socket) {
        this.openSocket();
      }
    } else {
      callbacks.onStatus("CONNECTING", "Waiting for the next SiftingIO REST snapshot.");
    }
    this.startRestSnapshotPolling();

    return {
      close: () => {
        const current = this.callbacks.get(instrumentId);
        current?.delete(callbacks);
        if (current && current.size === 0) this.callbacks.delete(instrumentId);

        const stillNeeded = this.callbacks.has(instrumentId);
        const key = this.subscriptionKey(instrumentId);
        if (!stillNeeded) this.restFallbackSymbols.delete(instrumentId);
        if (!stillNeeded && this.subscribed.has(key) && this.socket?.readyState === WebSocket.OPEN) {
          this.socket.send(JSON.stringify({
            op: "unsubscribe",
            product: PRODUCT_BY_SYMBOL[instrumentId],
            symbols: [instrumentId],
          }));
          this.subscribed.delete(key);
          this.pendingInitialSnapshots.delete(instrumentId);
        }

        if (this.activeSymbols().length === 0) {
          this.stopped = true;
          if (this.reconnectTimer !== null) clearTimeout(this.reconnectTimer);
          this.reconnectTimer = null;
          if (this.restPollTimer !== null) clearInterval(this.restPollTimer);
          this.restPollTimer = null;
          this.restRequest?.abort();
          this.restRequest = null;
          this.restRequestSymbols.clear();
          this.restPollRequested = false;
          this.restFallbackSymbols.clear();
          if (this.connectTimer !== null) clearTimeout(this.connectTimer);
          this.connectTimer = null;
          this.clearPing();
          this.socket?.close();
          this.socket = null;
          this.authenticated = false;
          this.subscribed.clear();
          this.pendingInitialSnapshots.clear();
        }
      },
    };
  }


  private async fetchSourceHistory(
    instrumentId: string,
    sourceTimeframe: string,
    sourceSeconds: number,
    sourceLimit: number,
    url: URL,
  ): Promise<readonly HistoricalCandle[]> {
    const cacheKey = instrumentId + ":" + sourceTimeframe;
    const readCache = (): readonly HistoricalCandle[] | null => {
      const cached = this.sourceHistoryCache.get(cacheKey);
      if (
        cached &&
        cached.limit >= sourceLimit &&
        Date.now() - cached.fetchedAtMs <= HISTORY_CACHE_TTL_MS
      ) return cached.bars.slice(-sourceLimit);
      return null;
    };

    const cachedBeforeQueue = readCache();
    if (cachedBeforeQueue) return cachedBeforeQueue;

    let releaseQueue: () => void = () => undefined;
    const previousRequest = this.historyRequestQueue;
    this.historyRequestQueue = new Promise<void>((resolve) => { releaseQueue = resolve; });
    await previousRequest;

    try {
      // A different timeframe/symbol may have populated the same source cache
      // while this request waited in the queue.
      const cachedAfterQueue = readCache();
      if (cachedAfterQueue) return cachedAfterQueue;

      const remainingCooldownMs = this.historyBackoffUntilMs - Date.now();
      if (remainingCooldownMs > 0) {
        throw new SiftingIoHttpError(
          "SiftingIO candle history cooldown is active; the last-known-good candles are being retained.",
          429,
          remainingCooldownMs,
        );
      }

      const spacingMs = this.nextHistoryRequestAtMs - Date.now();
      if (spacingMs > 0) {
        await new Promise<void>((resolve) => setTimeout(resolve, spacingMs));
      }
      const cooldownAfterWaitMs = this.historyBackoffUntilMs - Date.now();
      if (cooldownAfterWaitMs > 0) {
        throw new SiftingIoHttpError(
          "SiftingIO candle history cooldown is active; the last-known-good candles are being retained.",
          429,
          cooldownAfterWaitMs,
        );
      }

      this.nextHistoryRequestAtMs = Date.now() + HISTORY_REQUEST_SPACING_MS;
      const response = await fetch(url, {
        headers: { "X-API-Key": this.apiKey, Accept: "application/json" },
        cache: "no-store",
      });
      if (!response.ok) throw await siftingIoResponseError(response, "SiftingIO candle history");

      const payload: unknown = await response.json();
      if (!payload || typeof payload !== "object" || !Array.isArray((payload as { data?: unknown }).data)) {
        throw new Error("SiftingIO returned an invalid candle history payload.");
      }

      const fetchedAtMs = Date.now();
      const sourceBars = (payload as { data: unknown[] }).data
        .map((row) => normalizeCandle(row, sourceSeconds, fetchedAtMs))
        .filter((bar): bar is HistoricalCandle => bar !== null)
        .sort((a, b) => a.time - b.time);
      this.sourceHistoryCache.set(cacheKey, {
        bars: sourceBars,
        fetchedAtMs,
        limit: sourceLimit,
      });
      return sourceBars.slice(-sourceLimit);
    } catch (error) {
      const localCooldown = error instanceof SiftingIoHttpError &&
        /candle history cooldown is active/i.test(error.message);
      if (!localCooldown) {
        const cooldownMs = getSiftingIoHistoryCooldownMs(error, this.historyRateLimitDelayMs);
        if (cooldownMs > 0) {
          this.historyBackoffUntilMs = Math.max(this.historyBackoffUntilMs, Date.now() + cooldownMs);
          if (!(error instanceof SiftingIoHttpError && /monthly rest quota exhausted/i.test(error.message))) {
            this.historyRateLimitDelayMs = Math.min(
              MAX_HISTORY_RATE_LIMIT_MS,
              Math.max(this.historyRateLimitDelayMs * 2, cooldownMs),
            );
          }
        }
      }
      throw error;
    } finally {
      releaseQueue();
    }
  }

  async loadCandles(
    instrumentId: string,
    timeframe: string,
    limit: number,
  ): Promise<readonly HistoricalCandle[]> {
    if (!(instrumentId in PRODUCT_BY_SYMBOL) || !(timeframe in TIMEFRAME_SECONDS)) {
      throw new Error("SiftingIO candle history does not support this symbol/timeframe.");
    }

    // Weekly context needs 40 completed bars. Pull daily source candles instead
    // of capping an hourly source at 2,000 rows (roughly twelve weeks).
    const sourceTimeframe = timeframe === "45m" ? "15m"
      : timeframe === "2h" || timeframe === "4h" ? "1h"
        : timeframe === "1w" || timeframe === "1M" ? "1d"
          : timeframe;
    const sourceSeconds = TIMEFRAME_SECONDS[sourceTimeframe];
    const multiplier = timeframe === "45m" ? 3
      : timeframe === "2h" ? 2
        : timeframe === "4h" ? 4
          : timeframe === "1w" ? 7
            : timeframe === "1M" ? 32
              : 1;
    const sourceLimit = Math.min(2_000, Math.max(45, limit * multiplier + 8));
    const requestTimeMs = Date.now();
    const start = new Date(requestTimeMs - sourceSeconds * sourceLimit * 2_000).toISOString();
    const end = new Date(requestTimeMs).toISOString();

    const url = new URL(API_BASE + "/api/v1/direct-feed/siftingio/history/" + encodeURIComponent(instrumentId));
    url.searchParams.set("start", start);
    url.searchParams.set("end", end);
    url.searchParams.set("interval", sourceTimeframe);
    url.searchParams.set("limit", String(sourceLimit));
    url.searchParams.set("order", "desc");

    const sourceBars = await this.fetchSourceHistory(
      instrumentId,
      sourceTimeframe,
      sourceSeconds,
      sourceLimit,
      url,
    );
    const now = Date.now();
    // A cached source candle can cross its close boundary while queued; refresh
    // its completed/active flag against the current time before aggregation.
    const freshSourceBars = sourceBars.map((bar) => ({
      ...bar,
      closed: (bar.time + sourceSeconds) * 1_000 <= now,
    }));

    const candles = timeframe === "45m" || timeframe === "2h"
      ? aggregateFixedTimeframeCandles(freshSourceBars, sourceSeconds, TIMEFRAME_SECONDS[timeframe], now)
      : timeframe === "4h"
        ? aggregateFixedTimeframeCandles(freshSourceBars, sourceSeconds, TIMEFRAME_SECONDS[timeframe], now)
        : timeframe === "1w"
          ? aggregateWeeklyCandles(freshSourceBars, now)
          : timeframe === "1M"
            ? aggregateMonthlyCandles(freshSourceBars, now)
            : freshSourceBars;
    if (!candles.length) throw new Error("SiftingIO returned no valid candles for " + instrumentId + ".");
    return candles;
  }
}
