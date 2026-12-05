import type { MarketDataEngine } from "../market-data/market-data-engine";
import type { QuoteStore } from "../market-data/quote-store";
import type { CanonicalQuote } from "../market-data/types";
import { isSnapshotQuote } from "../market-data/types";
import { getMarketSessionStatus } from "../market-data/market-session";
import { SIFTING_IO_INSTRUMENTS } from "../market-data/instrument-catalog";
import {
  FEED_SELECTION_CHANGED_EVENT,
  readVisibleInstrumentSymbols,
} from "../market-data/feed-preferences";
import type { OutcomeMonitor } from "./outcome-monitor";
import { notifySignalSetups } from "./notification-service";
import {
  analyzeTradingSignal,
  SIGNAL_TIMEFRAMES,
  type SignalEngineInput,
  type SignalEngineResult,
  type SignalRejectionCode,
  type SignalTimeframe,
  type TradingSignal,
} from "./signal-engine";

export interface SignalTimeframeScan {
  readonly timeframe: SignalTimeframe;
  readonly status: "SIGNAL" | "NO_SETUP";
  readonly signalId: string | null;
  readonly rejectionCodes: readonly SignalRejectionCode[];
}

export interface SignalScanRecord {
  readonly instrumentId: string;
  readonly scannedAt: number;
  readonly quoteTimeMs: number;
  readonly provider: string;
  readonly freshness: string;
  readonly status: "SIGNAL" | "NO_SETUP" | "MARKET_CLOSED" | "WAITING_FOR_TICK";
  readonly signalId: string | null;
  readonly signalIds: readonly string[];
  readonly timeframeResults: readonly SignalTimeframeScan[];
  readonly rejectionCodes: readonly SignalRejectionCode[];
  readonly scanCount: number;
  readonly generatedCount: number;
  readonly sessionDetail: string | null;
}

export interface SignalScannerSnapshot {
  readonly records: readonly SignalScanRecord[];
  readonly totalScans: number;
  readonly totalSignals: number;
}

type ScannerListener = (snapshot: SignalScannerSnapshot) => void;
type NewSignalListener = (signal: TradingSignal) => void;
type SignalAnalyzer = (input: SignalEngineInput) => SignalEngineResult;
type SetupNotifier = (signals: readonly TradingSignal[]) => void | Promise<void>;

const SCANNER_CACHE_KEY = "tradesight-v2-signal-scanner-records-v1";

function readCachedScannerRecords(): SignalScanRecord[] {
  if (typeof window === "undefined") return [];
  try {
    const parsed: unknown = JSON.parse(window.localStorage.getItem(SCANNER_CACHE_KEY) || "[]");
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((item): item is SignalScanRecord =>
      Boolean(item) &&
      typeof item === "object" &&
      typeof item.instrumentId === "string" &&
      typeof item.scannedAt === "number" &&
      Number.isFinite(item.scannedAt) &&
      typeof item.scanCount === "number" &&
      typeof item.generatedCount === "number" &&
      Array.isArray(item.timeframeResults) &&
      Array.isArray(item.rejectionCodes),
    ).slice(-100);
  } catch {
    return [];
  }
}

const SCANNED_INSTRUMENTS = [
  { instrumentId: "BTCUSD", provider: "Binance Spot" },
  ...SIFTING_IO_INSTRUMENTS.map((instrumentId) => ({
    instrumentId,
    provider: "SiftingIO Market Data",
  })),
] as const;

export class SignalScanner {
  // Keep the latest generated scan snapshot across reloads. Live quote freshness
  // is recalculated after reconnect; this cache is historical display data only.
  private readonly records = new Map<string, SignalScanRecord>(
    readCachedScannerRecords().map((record) => [record.instrumentId, Object.freeze(record)]),
  );
  private readonly listeners = new Set<ScannerListener>();
  private readonly newSignalListeners = new Set<NewSignalListener>();
  private removeQuoteObserver: (() => void) | null = null;
  private sessionCheckTimer: ReturnType<typeof setInterval> | null = null;
  private enabledInstrumentIds = new Set<string>(readVisibleInstrumentSymbols());
  private readonly handleSelectionChanged = () => this.refreshVisibleInstrumentSelection();

  constructor(
    private readonly market: MarketDataEngine,
    private readonly quotes: QuoteStore,
    private readonly outcomes: OutcomeMonitor,
    private readonly now: () => number = Date.now,
    private readonly analyze: SignalAnalyzer = analyzeTradingSignal,
    private readonly notifySetup: SetupNotifier = notifySignalSetups,
  ) {}

  private alertNewSetups(signals: readonly TradingSignal[]): void {
    if (signals.length === 0) return;
    try {
      void Promise.resolve(this.notifySetup(signals)).catch((error: unknown) => {
        console.error("TradeSight could not notify newly validated setups", error);
      });
    } catch (error) {
      console.error("TradeSight could not notify newly validated setups", error);
    }
  }

  start(): void {
    if (this.removeQuoteObserver) return;
    this.refreshVisibleInstrumentSelection();
    if (typeof window !== "undefined") {
      window.addEventListener(FEED_SELECTION_CHANGED_EVENT, this.handleSelectionChanged);
    }
    this.refreshMarketSessions();
    this.sessionCheckTimer = setInterval(() => this.refreshMarketSessions(), 15_000);
    this.removeQuoteObserver = this.market.addQuoteObserver((quote) => {
      // Provider snapshots keep the watchlist populated, but are not
      // suitable for tick-driven signal generation or trade outcome monitoring.
      if (isSnapshotQuote(quote)) return;
      this.scanQuote(quote);
    });
  }

  stop(): void {
    this.removeQuoteObserver?.();
    this.removeQuoteObserver = null;
    if (this.sessionCheckTimer !== null) clearInterval(this.sessionCheckTimer);
    this.sessionCheckTimer = null;
    if (typeof window !== "undefined") {
      window.removeEventListener(FEED_SELECTION_CHANGED_EVENT, this.handleSelectionChanged);
    }
  }

  /** Remove scanner rows for symbols no longer selected, while pinning Gold and BTC. */
  private refreshVisibleInstrumentSelection(): void {
    this.enabledInstrumentIds = new Set<string>(readVisibleInstrumentSymbols());
    for (const instrumentId of this.records.keys()) {
      if (!this.enabledInstrumentIds.has(instrumentId)) this.records.delete(instrumentId);
    }
    this.refreshMarketSessions();
    this.publish();
  }

  /** Keep open/closed/waiting labels current even when a provider sends no ticks. */
  private refreshMarketSessions(): void {
    const checkedAt = this.now();
    let changed = false;
    for (const instrument of SCANNED_INSTRUMENTS) {
      if (!this.enabledInstrumentIds.has(instrument.instrumentId)) continue;
      const session = getMarketSessionStatus(instrument.instrumentId, checkedAt);
      const previous = this.records.get(instrument.instrumentId);
      if (session.isOpen && previous && previous.status !== "MARKET_CLOSED" &&
          previous.status !== "WAITING_FOR_TICK") continue;

      const status = session.isOpen ? "WAITING_FOR_TICK" : "MARKET_CLOSED";
      const detail = session.isOpen
        ? "Market session is open. Waiting for the next fresh live tick."
        : session.detail;
      if (previous?.status === status && previous.sessionDetail === detail) continue;

      this.records.set(instrument.instrumentId, Object.freeze({
        instrumentId: instrument.instrumentId,
        scannedAt: checkedAt,
        quoteTimeMs: previous?.quoteTimeMs ?? 0,
        provider: previous?.provider ?? instrument.provider,
        freshness: previous?.freshness ?? "WAITING",
        status,
        signalId: null,
        signalIds: [],
        timeframeResults: [],
        rejectionCodes: [],
        scanCount: previous?.scanCount ?? 0,
        generatedCount: previous?.generatedCount ?? 0,
        sessionDetail: detail,
      }));
      changed = true;
    }
    if (changed) this.publish();
  }

  subscribe(listener: ScannerListener): () => void {
    this.listeners.add(listener);
    listener(this.getSnapshot());
    return () => this.listeners.delete(listener);
  }

  /** Called only once for each newly registered, fully validated setup. */
  subscribeNewSignals(listener: NewSignalListener): () => void {
    this.newSignalListeners.add(listener);
    return () => this.newSignalListeners.delete(listener);
  }

  private publishNewSignal(signal: TradingSignal): void {
    for (const listener of this.newSignalListeners) listener(signal);
  }

  getSnapshot(): SignalScannerSnapshot {
    const records = [...this.records.values()]
      .filter((record) => this.enabledInstrumentIds.has(record.instrumentId))
      .sort((a, b) => b.scannedAt - a.scannedAt);
    return {
      records,
      totalScans: records.reduce((total, record) => total + record.scanCount, 0),
      totalSignals: records.reduce((total, record) => total + record.generatedCount, 0),
    };
  }

  private publish(): void {
    const snapshot = this.getSnapshot();
    if (typeof window !== "undefined") {
      try {
        window.localStorage.setItem(SCANNER_CACHE_KEY, JSON.stringify(snapshot.records.slice(0, 100)));
      } catch {
        // The scanner continues when local storage is unavailable or full.
      }
    }
    for (const listener of this.listeners) listener(snapshot);
  }

  scanQuote(quote: CanonicalQuote): SignalScanRecord {
    if (!this.enabledInstrumentIds.has(quote.instrumentId)) {
      return Object.freeze({
        instrumentId: quote.instrumentId,
        scannedAt: this.now(),
        quoteTimeMs: quote.sourceTimeMs,
        provider: quote.provider,
        freshness: this.quotes.getSnapshot(quote.instrumentId).freshness,
        status: "WAITING_FOR_TICK",
        signalId: null,
        signalIds: [],
        timeframeResults: [],
        rejectionCodes: [],
        scanCount: 0,
        generatedCount: 0,
        sessionDetail: "Not selected in Settings. This instrument is excluded from signal scans.",
      });
    }
    const scannedAt = this.now();
    const quoteState = this.quotes.getSnapshot(quote.instrumentId);
    const previous = this.records.get(quote.instrumentId);
    const session = getMarketSessionStatus(quote.instrumentId, scannedAt);

    if (!session.isOpen) {
      const record: SignalScanRecord = Object.freeze({
        instrumentId: quote.instrumentId,
        scannedAt,
        quoteTimeMs: quote.sourceTimeMs,
        provider: quote.provider,
        freshness: quoteState.freshness,
        status: "MARKET_CLOSED",
        signalId: null,
        signalIds: [],
        timeframeResults: [],
        rejectionCodes: [],
        scanCount: previous?.scanCount ?? 0,
        generatedCount: previous?.generatedCount ?? 0,
        sessionDetail: session.detail,
      });
      this.records.set(quote.instrumentId, record);
      this.publish();
      return record;
    }

    const candles = {
      "1w": this.market.getCandles(quote.instrumentId, "1w", quote.provider),
      "4h": this.market.getCandles(quote.instrumentId, "4h", quote.provider),
      "1h": this.market.getCandles(quote.instrumentId, "1h", quote.provider),
      "15m": this.market.getCandles(quote.instrumentId, "15m", quote.provider),
      "5m": this.market.getCandles(quote.instrumentId, "5m", quote.provider),
    };

    const baseInput: SignalEngineInput = {
      instrumentId: quote.instrumentId,
      quoteState,
      candles,
      candleProvider: quote.provider,
      candlePriceBasis: quote.priceBasis,
      nowMs: scannedAt,
    };

    const results = SIGNAL_TIMEFRAMES.map((timeframe) => ({
      timeframe,
      result: this.analyze({ ...baseInput, targetTimeframe: timeframe }),
    }));

    const signalIds: string[] = [];
    const newlyRegisteredSignals: TradingSignal[] = [];
    let generatedNow = 0;

    for (const { result } of results) {
      if (!result.signal) continue;
      signalIds.push(result.signal.id);
      if (this.outcomes.register(result.signal)) {
        generatedNow += 1;
        newlyRegisteredSignals.push(result.signal);
        // Demo trading and other subscribers still receive each timeframe setup.
        this.publishNewSignal(result.signal);
      }
    }

    // The four timeframe candidates can validate on the same market tick.
    // Send one device alert per direction, containing every newly registered
    // timeframe setup, instead of vibrating once per timeframe.
    const bySide = new Map<TradingSignal["side"], TradingSignal[]>();
    for (const signal of newlyRegisteredSignals) {
      const group = bySide.get(signal.side) ?? [];
      group.push(signal);
      bySide.set(signal.side, group);
    }
    for (const group of bySide.values()) {
      this.alertNewSetups(group);
    }

    const timeframeResults: SignalTimeframeScan[] = results.map(({ timeframe, result }) => ({
      timeframe,
      status: result.status,
      signalId: result.signal?.id ?? null,
      rejectionCodes: result.diagnostics.rejectionCodes,
    }));
    const rejectionCodes = [...new Set(timeframeResults.flatMap((item) => item.rejectionCodes))];

    const record: SignalScanRecord = Object.freeze({
      instrumentId: quote.instrumentId,
      scannedAt,
      quoteTimeMs: quote.sourceTimeMs,
      provider: quote.provider,
      freshness: quoteState.freshness,
      status: signalIds.length > 0 ? "SIGNAL" : "NO_SETUP",
      signalId: signalIds[0] ?? null,
      signalIds,
      timeframeResults,
      rejectionCodes,
      scanCount: (previous?.scanCount ?? 0) + 1,
      generatedCount: (previous?.generatedCount ?? 0) + generatedNow,
      sessionDetail: null,
    });
    this.records.set(quote.instrumentId, record);
    this.publish();
    return record;
  }
}
