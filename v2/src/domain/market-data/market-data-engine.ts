import type { ActiveCandle } from "./candle-aggregator";
import { updateActiveCandle } from "./candle-aggregator";
import type { CandlePersistence, FeedConnection, FeedStatus, HistoricalCandle, MarketFeedAdapter } from "./feed-adapter";
import type { CanonicalQuote, InstrumentQuoteState } from "./types";
import { isSnapshotQuote } from "./types";
import { isMarketSessionOpen } from "./market-session";
import { QuoteStore } from "./quote-store";
import {
  candleBucketStartTimeMs,
  candleCloseTimeMs,
  MARKET_TIMEFRAME_SECONDS,
  type MarketTimeframe,
} from "./historical-candle-aggregation";

export type SupportedTimeframe = MarketTimeframe;
const TIMEFRAME_SECONDS: Record<SupportedTimeframe, number> = { ...MARKET_TIMEFRAME_SECONDS };

// Fetch the largest source range first so 1W/1D/1M and 1H/2H/4H can
// reuse one provider response per source interval inside SiftingIoAdapter.
const HISTORY_BOOTSTRAP_TIMEFRAMES: readonly SupportedTimeframe[] = [
  "1M", "1w", "1d", "4h", "2h", "1h", "45m", "15m", "30m", "5m", "1m",
];

function historyRetryAfterMs(error: unknown): number {
  if (!error || typeof error !== "object") return 0;
  const candidate = error as { status?: unknown; retryAfterMs?: unknown };
  if (candidate.status !== 429 || typeof candidate.retryAfterMs !== "number" ||
      !Number.isFinite(candidate.retryAfterMs) || candidate.retryAfterMs <= 0) return 0;
  return candidate.retryAfterMs;
}

export interface InstrumentMarketState {
  readonly quote: InstrumentQuoteState;
  readonly feedStatus: FeedStatus;
  readonly detail: string | null;
}

export interface CachedFeedSource {
  readonly instrumentId: string;
  readonly providerId: string;
}

type MarketListener = (state: InstrumentMarketState) => void;
type AcceptedQuoteListener = (quote: CanonicalQuote) => void;

export class MarketDataEngine {
  private readonly adapters = new Map<string, MarketFeedAdapter>();
  private readonly connections = new Map<string, FeedConnection>();
  /** Reject delayed callbacks from sockets that were replaced during recovery. */
  private readonly connectionGenerations = new Map<string, number>();
  private readonly feedStates = new Map<string, { status: FeedStatus; detail: string | null }>();
  private readonly activeCandles = new Map<string, ActiveCandle>();
  private readonly history = new Map<string, readonly HistoricalCandle[]>();
  private readonly listeners = new Map<string, Set<MarketListener>>();
  private readonly timeframeListeners = new Map<string, Set<() => void>>();
  private readonly quoteObservers = new Set<AcceptedQuoteListener>();
  private readonly historyBootstraps = new Map<string, { running: boolean; retryAtMs: number }>();
  /** Coalesce chart, signal-panel and background bootstrap history requests per source/timeframe. */
  private readonly historyRequests = new Map<string, Promise<readonly HistoricalCandle[]>>();

  constructor(
    readonly quotes: QuoteStore,
    private readonly candlePersistence?: CandlePersistence,
    private readonly now: () => number = Date.now,
  ) {}

  addQuoteObserver(listener: AcceptedQuoteListener): () => void {
    this.quoteObservers.add(listener);
    return () => this.quoteObservers.delete(listener);
  }

  registerAdapter(adapter: MarketFeedAdapter): void {
    this.adapters.set(adapter.providerId, adapter);
  }

  unregisterAdapter(providerId: string): void {
    const adapter = this.adapters.get(providerId);
    if (!adapter) return;
    for (const instrumentId of adapter.supportedInstrumentIds) {
      this.disconnect(instrumentId);
    }
    this.adapters.delete(providerId);
  }

  subscribe(instrumentId: string, listener: MarketListener): () => void {
    const set = this.listeners.get(instrumentId) ?? new Set<MarketListener>();
    set.add(listener);
    this.listeners.set(instrumentId, set);
    listener(this.getState(instrumentId));
    return () => {
      set.delete(listener);
      if (!set.size) this.listeners.delete(instrumentId);
    };
  }

  subscribeCandles(
    instrumentId: string,
    timeframe: SupportedTimeframe,
    providerId: string,
    listener: () => void,
  ): () => void {
    const key = this.key(instrumentId, timeframe, providerId);
    const set = this.timeframeListeners.get(key) ?? new Set<() => void>();
    set.add(listener);
    this.timeframeListeners.set(key, set);
    return () => {
      set.delete(listener);
      if (!set.size) this.timeframeListeners.delete(key);
    };
  }

  private key(instrumentId: string, timeframe: SupportedTimeframe, providerId: string): string {
    return instrumentId + ":" + timeframe + ":" + providerId;
  }

  private publish(instrumentId: string): void {
    const state = this.getState(instrumentId);
    for (const listener of this.listeners.get(instrumentId) ?? []) listener(state);
  }

  private publishCandles(instrumentId: string, timeframe: SupportedTimeframe, providerId: string): void {
    for (const listener of this.timeframeListeners.get(this.key(instrumentId, timeframe, providerId)) ?? []) listener();
  }

  getState(instrumentId: string): InstrumentMarketState {
    const state = this.feedStates.get(instrumentId) ?? { status: "DISCONNECTED" as const, detail: null };
    return {
      quote: this.quotes.getSnapshot(instrumentId),
      feedStatus: state.status,
      detail: state.detail,
    };
  }

  getCandles(
    instrumentId: string,
    timeframe: SupportedTimeframe,
    providerId: string,
  ): readonly HistoricalCandle[] {
    const key = this.key(instrumentId, timeframe, providerId);
    const historical = this.history.get(key) ?? [];
    const active = this.activeCandles.get(key);
    if (!active) return historical;
    const activeBar: HistoricalCandle = {
      time: Math.floor(active.timeMs / 1_000),
      open: active.open,
      high: active.high,
      low: active.low,
      close: active.close,
      closed: false,
    };
    const withoutActive = historical.filter((bar) => bar.time !== activeBar.time);
    return [...withoutActive, activeBar].sort((a, b) => a.time - b.time);
  }

  async hydrateCachedHistory(sources: readonly CachedFeedSource[]): Promise<void> {
    if (!this.candlePersistence) return;
    for (const { instrumentId, providerId } of sources) {
      for (const timeframe of Object.keys(TIMEFRAME_SECONDS) as SupportedTimeframe[]) {
        try {
          const cached = await this.candlePersistence.loadCandles(instrumentId, timeframe, providerId);
          if (cached.length === 0) continue;
          const valid = [...cached]
            .filter((bar) => Number.isFinite(bar.time) && Number.isFinite(bar.open) &&
              Number.isFinite(bar.high) && Number.isFinite(bar.low) && Number.isFinite(bar.close) &&
              bar.open > 0 && bar.high > 0 && bar.low > 0 && bar.close > 0 &&
              bar.high >= Math.max(bar.open, bar.close, bar.low) &&
              bar.low <= Math.min(bar.open, bar.close, bar.high))
            .map((bar) => ({ ...bar, closed: true }))
            .sort((a, b) => a.time - b.time);
          if (valid.length > 0) {
            this.history.set(this.key(instrumentId, timeframe, providerId), valid.slice(-1_000));
            this.publishCandles(instrumentId, timeframe, providerId);
          }
        } catch (error) {
          console.warn("TradeSight could not restore cached candles", instrumentId, timeframe, providerId, error);
        }
      }
    }
  }

  private persistCompletedCandles(
    instrumentId: string,
    timeframe: SupportedTimeframe,
    providerId: string,
  ): void {
    if (!this.candlePersistence) return;
    const candles = this.history.get(this.key(instrumentId, timeframe, providerId)) ?? [];
    void this.candlePersistence.saveCandles(instrumentId, timeframe, providerId, candles).catch((error: unknown) => {
      console.warn("TradeSight could not persist candle history", instrumentId, timeframe, providerId, error);
    });
  }

  private appendCompletedCandle(
    instrumentId: string,
    timeframe: SupportedTimeframe,
    providerId: string,
    candle: ActiveCandle,
  ): void {
    const key = this.key(instrumentId, timeframe, providerId);
    const history = [...(this.history.get(key) ?? [])];
    const completed: HistoricalCandle = {
      time: Math.floor(candle.timeMs / 1_000),
      open: candle.open,
      high: candle.high,
      low: candle.low,
      close: candle.close,
      closed: true,
    };
    const index = history.findIndex((bar) => bar.time === completed.time);
    if (index >= 0) history[index] = completed;
    else history.push(completed);
    history.sort((a, b) => a.time - b.time);
    this.history.set(key, history.slice(-1_000));
    this.persistCompletedCandles(instrumentId, timeframe, providerId);
  }

  private applyQuote(quote: CanonicalQuote): void {
    const accepted = this.quotes.ingest(quote);
    if (!accepted) return;

    // A newly accepted real tick proves this instrument is live even if the
    // adapter's separate CONNECTED callback was delayed or missed.
    if (!isSnapshotQuote(quote)) {
      this.feedStates.set(quote.instrumentId, {
        status: "CONNECTED",
        detail: "Fresh validated market tick received.",
      });
    }

    // Provider snapshots populate the canonical price store only. Keep them
    // out of tick observers, signal evaluation, outcome monitoring and candles.
    if (isSnapshotQuote(quote)) {
      this.publish(quote.instrumentId);
      return;
    }

    // Retain the accepted quote for price display, but never turn off-session
    // updates into strategy candles, signal scans or trade outcome evaluations.
    if (!isMarketSessionOpen(quote.instrumentId, quote.receivedTimeMs)) {
      this.publish(quote.instrumentId);
      return;
    }

    // Only accepted in-session streaming ticks reach observers and candle aggregation.
    for (const observer of this.quoteObservers) observer(quote);

    const bootstrapKey = quote.instrumentId + ":" + quote.provider;
    const bootstrap = this.historyBootstraps.get(bootstrapKey);
    if (!bootstrap || (!bootstrap.running && Date.now() >= bootstrap.retryAtMs)) {
      void this.bootstrapHistory(quote.instrumentId, quote.provider);
    }

    for (const [timeframe, seconds] of Object.entries(TIMEFRAME_SECONDS) as [SupportedTimeframe, number][]) {
      const key = this.key(quote.instrumentId, timeframe, quote.provider);
      const current = this.activeCandles.get(key) ?? null;
      const update = updateActiveCandle(current, quote, seconds);
      if (!update.accepted || !update.candle) continue;
      if (update.rolledOver && current) {
        this.appendCompletedCandle(quote.instrumentId, timeframe, quote.provider, current);
      }
      this.activeCandles.set(key, update.candle);
      this.publishCandles(quote.instrumentId, timeframe, quote.provider);
    }
    this.publish(quote.instrumentId);
  }

  connect(instrumentId: string, providerId: string): void {
    const adapter = this.adapters.get(providerId);
    if (!adapter || !adapter.supportedInstrumentIds.includes(instrumentId)) {
      this.feedStates.set(instrumentId, { status: "ERROR", detail: "No configured provider supports this instrument." });
      this.publish(instrumentId);
      return;
    }

    // Increment before closing the old socket so even synchronous or delayed
    // close/error callbacks from that connection cannot overwrite new state.
    const generation = (this.connectionGenerations.get(instrumentId) ?? 0) + 1;
    this.connectionGenerations.set(instrumentId, generation);
    this.connections.get(instrumentId)?.close();
    this.connections.delete(instrumentId);
    this.historyBootstraps.delete(instrumentId + ":" + adapter.providerId);
    this.quotes.setActiveProvider(instrumentId, adapter.providerId);
    this.quotes.beginRefresh(instrumentId);
    this.feedStates.set(instrumentId, { status: "CONNECTING", detail: null });
    this.publish(instrumentId);

    const isCurrentConnection = () => this.connectionGenerations.get(instrumentId) === generation;
    try {
      const connection = adapter.connect(instrumentId, {
        onQuote: (quote) => {
          if (isCurrentConnection()) this.applyQuote(quote);
        },
        onStatus: (status, detail) => {
          if (!isCurrentConnection()) return;
          this.feedStates.set(instrumentId, { status, detail: detail ?? null });
          if (status === "CONNECTED") {
            this.quotes.setConnection(instrumentId, true);
            if (isMarketSessionOpen(instrumentId, this.now())) {
              void this.bootstrapHistory(instrumentId, adapter.providerId);
            }
          } else if (status === "DISCONNECTED" || status === "ERROR") {
            this.quotes.setConnection(instrumentId, false);
          }
          this.publish(instrumentId);
        },
      });
      if (isCurrentConnection()) this.connections.set(instrumentId, connection);
      else connection.close();
    } catch (error) {
      if (!isCurrentConnection()) return;
      const detail = error instanceof Error ? error.message : "Market feed connection failed.";
      this.feedStates.set(instrumentId, { status: "ERROR", detail });
      this.quotes.failRefresh(instrumentId, detail);
      this.publish(instrumentId);
    }
  }

  /**
   * Reconnect only when the feed is not actively connecting and its live quote
   * is missing, stale, or disconnected. Cached prices remain visible as OFFLINE.
   */
  reconnectIfNeeded(instrumentId: string, providerId: string, maxQuoteAgeMs: number): boolean {
    const state = this.getState(instrumentId);
    if (state.feedStatus === "CONNECTING") return false;

    const quoteIsHealthy = state.feedStatus === "CONNECTED" &&
      state.quote.freshness === "LIVE" &&
      state.quote.quote !== null &&
      state.quote.quoteAgeMs !== null &&
      state.quote.quoteAgeMs <= Math.max(0, maxQuoteAgeMs);
    if (quoteIsHealthy) return false;

    this.connect(instrumentId, providerId);
    return true;
  }

  private async bootstrapHistory(instrumentId: string, providerId: string): Promise<void> {
    const bootstrapKey = instrumentId + ":" + providerId;
    const previous = this.historyBootstraps.get(bootstrapKey);
    const now = this.now();
    if (previous?.running || (previous && now < previous.retryAtMs)) return;
    this.historyBootstraps.set(bootstrapKey, { running: true, retryAtMs: 0 });

    let incomplete = false;
    // Fetch largest source ranges first; the adapter can then derive the
    // smaller related timeframes from one cached provider response.
    let retryAtMs = this.now() + 5 * 60_000;
    for (const timeframe of HISTORY_BOOTSTRAP_TIMEFRAMES) {
      try {
        const candles = await this.loadHistory(instrumentId, providerId, timeframe, 160);
        const completed = candles.filter((bar) => bar.closed !== false);
        const latest = completed[completed.length - 1];
        const timeframeSeconds = TIMEFRAME_SECONDS[timeframe];
        const latestAgeMs = latest
          ? this.now() - candleCloseTimeMs(latest, timeframe)
          : Number.POSITIVE_INFINITY;
        const minimumBars = 40;
        const freshnessLimitMs = timeframe === "1w"
          ? 10 * 24 * 60 * 60 * 1_000
          : timeframe === "1M"
            ? 45 * 24 * 60 * 60 * 1_000
            : timeframeSeconds * 2_000;
        const insufficient = completed.length < minimumBars;
        const stale = latestAgeMs > freshnessLimitMs;
        if (insufficient || stale) {
          incomplete = true;
          console.warn(
            "TradeSight candle history needs recovery",
            instrumentId,
            providerId,
            timeframe,
            insufficient ? "insufficient completed candles: " + completed.length + "/" + minimumBars : "latest completed candle is stale: " + Math.round(latestAgeMs / 1_000) + "s",
          );
        }
      } catch (error) {
        incomplete = true;
        const providerCooldownMs = historyRetryAfterMs(error);
        if (providerCooldownMs > 0) {
          // Stop the remaining timeframe requests for this symbol. The adapter
          // applies the same cooldown to every selected symbol and chart request.
          retryAtMs = Math.max(retryAtMs, this.now() + providerCooldownMs);
          console.warn(
            "TradeSight SiftingIO candle history is rate-limited; cached candles are retained until the cooldown expires.",
            instrumentId,
            timeframe,
            Math.ceil(providerCooldownMs / 60_000) + " minutes",
          );
          break;
        }
        // Cached candles remain in the store; the scanner will report insufficient history.
        console.warn("TradeSight initial candle history is unavailable", instrumentId, providerId, timeframe, error);
      }
    }

    this.historyBootstraps.set(bootstrapKey, {
      running: false,
      // Retry only after a quiet recovery window; current candles continue from
      // WebSocket ticks while the cached completed history remains available.
      retryAtMs: incomplete ? retryAtMs : Number.POSITIVE_INFINITY,
    });
  }

  async loadHistory(
    instrumentId: string,
    providerId: string,
    timeframe: SupportedTimeframe,
    limit = 240,
  ): Promise<readonly HistoricalCandle[]> {
    const key = this.key(instrumentId, timeframe, providerId);
    const existing = this.historyRequests.get(key);
    if (existing) return existing;

    const request = this.loadHistoryOnce(instrumentId, providerId, timeframe, limit);
    this.historyRequests.set(key, request);
    try {
      return await request;
    } finally {
      if (this.historyRequests.get(key) === request) this.historyRequests.delete(key);
    }
  }

  private async loadHistoryOnce(
    instrumentId: string,
    providerId: string,
    timeframe: SupportedTimeframe,
    limit: number,
  ): Promise<readonly HistoricalCandle[]> {
    const key = this.key(instrumentId, timeframe, providerId);
    const adapter = this.adapters.get(providerId);
    if (!adapter?.loadCandles) return this.getCandles(instrumentId, timeframe, providerId);

    // Keep prior history for this provider visible while a replacement batch loads.
    const loaded = await adapter.loadCandles(instrumentId, timeframe, limit);
    const activeBar = [...loaded].reverse().find((bar) => bar.closed === false);
    const completedBars = loaded.filter((bar) => bar.closed !== false);
    this.history.set(key, completedBars);
    this.persistCompletedCandles(instrumentId, timeframe, providerId);

    // Seed from the same provider's active candle, then apply only a matching quote.
    const latestQuote = this.quotes.getSnapshot(instrumentId).quote;
    if (
      activeBar &&
      latestQuote?.provider === providerId &&
      !isSnapshotQuote(latestQuote) &&
      isMarketSessionOpen(instrumentId, latestQuote.receivedTimeMs)
    ) {
      const seconds = TIMEFRAME_SECONDS[timeframe];
      const bucketTimeMs = candleBucketStartTimeMs(latestQuote.sourceTimeMs, timeframe);
      const historyBarTimeMs = activeBar.time * 1_000;
      if (bucketTimeMs === historyBarTimeMs) {
        const seed: ActiveCandle = {
          instrumentId,
          provider: latestQuote.provider,
          priceBasis: latestQuote.priceBasis,
          timeframeSeconds: seconds,
          timeMs: historyBarTimeMs,
          open: activeBar.open,
          high: activeBar.high,
          low: activeBar.low,
          close: activeBar.close,
          lastTickTimeMs: latestQuote.sourceTimeMs - 1,
          lastSequence: null,
          tickCount: 0,
        };
        const seeded = updateActiveCandle(seed, latestQuote, seconds);
        if (seeded.accepted && seeded.candle) this.activeCandles.set(key, seeded.candle);
      }
    }

    // Apply any newer quote that arrived during the history request, but never another provider's tick.
    const newestQuote = this.quotes.getSnapshot(instrumentId).quote;
    const currentActive = this.activeCandles.get(key) ?? null;
    if (
      newestQuote?.provider === providerId &&
      currentActive &&
      !isSnapshotQuote(newestQuote) &&
      isMarketSessionOpen(instrumentId, newestQuote.receivedTimeMs)
    ) {
      const newest = updateActiveCandle(currentActive, newestQuote, TIMEFRAME_SECONDS[timeframe]);
      if (newest.accepted && newest.candle) this.activeCandles.set(key, newest.candle);
    }

    this.publishCandles(instrumentId, timeframe, providerId);
    return this.getCandles(instrumentId, timeframe, providerId);
  }

  disconnect(instrumentId: string): void {
    // Invalidate callbacks before closing; some WebSocket implementations emit
    // close asynchronously after a replacement connection has already started.
    this.connectionGenerations.set(
      instrumentId,
      (this.connectionGenerations.get(instrumentId) ?? 0) + 1,
    );
    this.connections.get(instrumentId)?.close();
    this.connections.delete(instrumentId);
    this.quotes.setConnection(instrumentId, false);
    this.feedStates.set(instrumentId, { status: "DISCONNECTED", detail: "Feed disconnected; last valid price is retained." });
    this.publish(instrumentId);
  }

  disconnectAll(): void {
    for (const instrumentId of [...this.connections.keys()]) this.disconnect(instrumentId);
  }
}
