import { BinanceSpotAdapter } from "./binance-spot-adapter";
import { IndexedDbQuotePersistence } from "./indexeddb-quote-persistence";
import { MarketDataEngine } from "./market-data-engine";
import { QuoteStore } from "./quote-store";
import { isSnapshotQuote } from "./types";
import { OutcomeMonitor } from "../signals/outcome-monitor";
import { isSetupActive } from "../signals/setup-history";
import { DeviceOutcomeNotification } from "../signals/notification-service";
import { SignalScanner } from "../signals/signal-scanner";
import { SiftingIoAdapter } from "./siftingio-adapter";
import {
  MAX_FREE_LIVE_SUBSCRIPTIONS,
  hasSameSymbolPriority,
  readSelectedSiftingIoSymbols,
} from "./feed-preferences";
import { readSiftingIoCredential } from "./secure-credentials";
import { isMarketSessionOpen } from "./market-session";
import { shouldRecoverFeed, shouldRecoverSharedFeed } from "./feed-recovery";
import { SIFTING_IO_INSTRUMENTS, type SiftingIoInstrument } from "./instrument-catalog";
import { DemoTradingEngine } from "../trades/demo-trading";
export { SIFTING_IO_INSTRUMENTS };
export type { SiftingIoInstrument };

function readSavedSiftingIoSelection(): SiftingIoInstrument[] {
  return readSelectedSiftingIoSymbols();
}

/** The symbols used by the currently applied SiftingIO connection, not just saved preferences. */
export const FEED_CONNECTION_CHANGED_EVENT = "tradesight:feed-connection-changed";
let appliedSiftingIoSymbols: SiftingIoInstrument[] = [];
// Keep the applied key in memory only so repeated lifecycle/settings callbacks
// do not replace a healthy adapter and create a second temporary relay session.
let activeSiftingIoKey: string | null = null;
let runtimeRecoveryListenersInstalled = false;
let runtimeRecoveryInFlight: Promise<void> | null = null;
let lastRuntimeRecoveryAtMs = 0;
let runtimePaused = false;

export function getAppliedSiftingIoSymbols(): SiftingIoInstrument[] {
  return [...appliedSiftingIoSymbols];
}

function announceFeedConnectionChanged(): void {
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(FEED_CONNECTION_CHANGED_EVENT));
  }
}

export const marketDataPersistence = typeof indexedDB === "undefined"
  ? undefined
  : new IndexedDbQuotePersistence();

export const quoteStore = new QuoteStore({
  maxAgeMs: (instrumentId, provider) => {
    if (provider === "Binance Spot" && instrumentId === "BTCUSD") return 5_000;
    if (provider === "SiftingIO Market Data") return 30_000;
    return 15_000;
  },
  persistence: marketDataPersistence,
});

export const marketEngine = new MarketDataEngine(quoteStore, marketDataPersistence);
marketEngine.registerAdapter(new BinanceSpotAdapter());

export const outcomeMonitor = new OutcomeMonitor({
  persistence: marketDataPersistence,
  notification: new DeviceOutcomeNotification(),
  maxQuoteAgeMs: (instrumentId, provider) => {
    if (provider === "Binance Spot" && instrumentId === "BTCUSD") return 5_000;
    if (provider === "SiftingIO Market Data") return 30_000;
    return 15_000;
  },
});

marketEngine.addQuoteObserver((quote) => {
  if (isSnapshotQuote(quote)) return;
  outcomeMonitor.ingestQuote(quote, quote.receivedTimeMs);
});

export const signalScanner = new SignalScanner(marketEngine, quoteStore, outcomeMonitor);
signalScanner.start();

export const demoTradingEngine = new DemoTradingEngine();

// Demo execution follows OutcomeMonitor's persisted entry state. A setup is
// eligible only after its executable bid/ask entry has triggered; each fresh
// live tick can then complete the simulated fill while price remains inside
// the approved entry zone. This also handles foreground/background WebViews
// and an Auto Trade toggle enabled while a recently triggered setup is active.
marketEngine.addQuoteObserver((quote) => {
  const state = quoteStore.getSnapshot(quote.instrumentId);
  const now = Date.now();
  const setups = outcomeMonitor.getSnapshot().setups;

  for (const setup of setups) {
    if (
      !isSetupActive(setup) ||
      setup.triggeredAtMs == null ||
      setup.signal.instrumentId !== quote.instrumentId ||
      setup.signal.source !== quote.provider ||
      setup.signal.priceBasis !== quote.priceBasis
    ) continue;

    const maximumAgeMs = quote.instrumentId === "BTCUSD" ? 5_000 : 30_000;
    const triggerAgeMs = now - setup.triggeredAtMs;
    if (triggerAgeMs < -5_000 || triggerAgeMs > maximumAgeMs) continue;

    void demoTradingEngine.onValidatedSignal(setup.signal, state)
      .catch((error: unknown) => console.error("TradeSight automatic demo entry failed", error));
  }

  void demoTradingEngine.onQuote(quote, state)
    .catch((error: unknown) => console.error("TradeSight demo position update failed", error));
});

/** Apply the selected SiftingIO feeds without churning an already healthy adapter. */
export function connectSiftingIoFeeds(
  apiKey: string,
  selectedSymbols: readonly string[],
  options: { forceReconnect?: boolean } = {},
): void {
  const normalizedKey = apiKey.trim();
  const validSelection = selectedSymbols
    .filter((symbol): symbol is SiftingIoInstrument =>
      (SIFTING_IO_INSTRUMENTS as readonly string[]).includes(symbol),
    )
    .slice(0, MAX_FREE_LIVE_SUBSCRIPTIONS);
  const unchanged = activeSiftingIoKey === normalizedKey &&
    hasSameSymbolPriority(validSelection, appliedSiftingIoSymbols);
  if (unchanged && !options.forceReconnect) return;

  marketEngine.unregisterAdapter("SiftingIO Market Data");
  const adapter = new SiftingIoAdapter(normalizedKey, validSelection);
  marketEngine.registerAdapter(adapter);

  activeSiftingIoKey = normalizedKey;
  appliedSiftingIoSymbols = [...validSelection];
  for (const symbol of validSelection) {
    marketEngine.connect(symbol, adapter.providerId);
  }
  announceFeedConnectionChanged();
}

/** A deliberate disconnect also prevents automatic reconnect on the next app launch. */
export function disconnectSiftingIoFeeds(): void {
  marketEngine.unregisterAdapter("SiftingIO Market Data");
  activeSiftingIoKey = null;
  appliedSiftingIoSymbols = [];
  announceFeedConnectionChanged();
}

function feedNeedsRecovery(
  instrumentId: string,
  maxLiveQuoteAgeMs: number,
  noQuoteGraceMs: number,
  snapshotGraceMs: number,
  allowDisconnectedRetry = true,
): boolean {
  const now = Date.now();
  // Closed FX and commodity sessions should retain their last accepted price
  // without reconnect loops. BTCUSD remains checked continuously.
  if (!isMarketSessionOpen(instrumentId, now)) return false;
  const state = marketEngine.getState(instrumentId);
  // Adapters already retry after explicit socket errors. The periodic
  // watchdog only repairs a socket that claims CONNECTED but stopped ticking;
  // foreground/network-resume events may also force a disconnected feed.
  if (!allowDisconnectedRetry &&
      (state.feedStatus === "DISCONNECTED" || state.feedStatus === "ERROR")) return false;
  return shouldRecoverFeed(state.feedStatus, state.quote, now, {
    maxLiveQuoteAgeMs,
    noQuoteGraceMs,
    snapshotGraceMs,
  });
}

/**
 * Browser and Android WebView timers/sockets can be suspended while the app is
 * backgrounded. Reconcile active feeds on return instead of trusting an old
 * CONNECTED flag. Cached quotes remain visible but cannot be used as live input.
 */
export function recoverMarketDataConnections(reason = "app resumed"): Promise<void> {
  if (runtimePaused) return Promise.resolve();
  if (typeof window === "undefined" || typeof navigator !== "undefined" && navigator.onLine === false) {
    return Promise.resolve();
  }
  if (runtimeRecoveryInFlight) return runtimeRecoveryInFlight;

  const now = Date.now();
  if (now - lastRuntimeRecoveryAtMs < 10_000) return Promise.resolve();
  lastRuntimeRecoveryAtMs = now;

  runtimeRecoveryInFlight = (async () => {
    const restarted: string[] = [];

    const allowDisconnectedRetry = reason !== "feed freshness watchdog";
    if (feedNeedsRecovery("BTCUSD", 5_000, 15_000, 20_000, allowDisconnectedRetry)) {
      marketEngine.connect("BTCUSD", "Binance Spot");
      restarted.push("BTCUSD");
    }

    const selectedSymbols = [...appliedSiftingIoSymbols];
    const recoveryNow = Date.now();
    const sharedFeedCandidates = selectedSymbols
      .filter((symbol) => isMarketSessionOpen(symbol, recoveryNow))
      .map((symbol) => {
        const state = marketEngine.getState(symbol);
        const snapshotGrace = state.quote.quote?.transport === "REST_SNAPSHOT"
          ? 6 * 60_000 + 30_000
          : 45_000;
        return {
          status: state.feedStatus,
          quoteState: state.quote,
          policy: {
            maxLiveQuoteAgeMs: 30_000,
            noQuoteGraceMs: 30_000,
            snapshotGraceMs: snapshotGrace,
          },
        };
      });
    if (shouldRecoverSharedFeed(sharedFeedCandidates, recoveryNow, allowDisconnectedRetry)) {
      try {
        const savedKey = await readSiftingIoCredential();
        if (savedKey && selectedSymbols.length > 0) {
          // Recreate the shared provider adapter/socket once, rather than
          // attempting to reuse a possibly half-open WebSocket after Doze.
          connectSiftingIoFeeds(savedKey, selectedSymbols, { forceReconnect: true });
          restarted.push(...selectedSymbols);
        }
      } catch (error) {
        console.warn("TradeSight could not restore SiftingIO after app resume.", error);
      }
    }

    if (restarted.length > 0) {
      console.info("TradeSight feed recovery requested:", reason, restarted.join(", "));
    }
  })().finally(() => {
    runtimeRecoveryInFlight = null;
  });

  return runtimeRecoveryInFlight;
}

function installRuntimeRecoveryListeners(): void {
  if (runtimeRecoveryListenersInstalled || typeof window === "undefined") return;
  runtimeRecoveryListenersInstalled = true;

  const recoverOnResume = () => {
    if (typeof document !== "undefined" && document.visibilityState !== "visible") return;
    void recoverMarketDataConnections("app foregrounded");
  };

  // WebSockets can remain technically connected after ticks stop arriving.
  // Recheck freshness while the app is in use, not only after a resume event.
  window.setInterval(() => {
    if (typeof document !== "undefined" && document.visibilityState !== "visible") return;
    void recoverMarketDataConnections("feed freshness watchdog");
  }, 5_000);

  window.addEventListener("offline", () => {
    // Stop retry loops while the device has no network. The cached last-known-good
    // quote remains visible as OFFLINE and online/resume events start feeds again.
    marketEngine.disconnectAll();
    console.info("TradeSight market feeds paused while the device is offline.");
  });
  window.addEventListener("online", () => {
    void recoverMarketDataConnections("network restored");
  });
  window.addEventListener("focus", recoverOnResume);
  window.addEventListener("pageshow", recoverOnResume);
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", recoverOnResume);
  }
}

let startup: Promise<void> | null = null;

export function startMarketDataRuntime(): Promise<void> {
  if (startup) return startup;
  startup = (async () => {
    try {
      await demoTradingEngine.hydrate();
    } catch (error) {
      console.error("TradeSight could not restore its demo account", error);
    }

    try {
      await quoteStore.hydrate();
    } catch (error) {
      console.error("TradeSight could not restore cached quotes", error);
    }

    try {
      await marketEngine.hydrateCachedHistory([
        { instrumentId: "BTCUSD", providerId: "Binance Spot" },
        ...SIFTING_IO_INSTRUMENTS.map((instrumentId) => ({
          instrumentId,
          providerId: "SiftingIO Market Data",
        })),
      ]);
    } catch (error) {
      console.error("TradeSight could not restore cached candle history", error);
    }

    try {
      await outcomeMonitor.hydrate();
    } catch (error) {
      console.error("TradeSight could not restore saved setup outcomes", error);
    }

    if (!runtimePaused) marketEngine.connect("BTCUSD", "Binance Spot");

    // The key is retrieved only from Android Keystore-backed storage.
    // Browser/PWA sessions intentionally do not persist this credential.
    try {
      const savedKey = await readSiftingIoCredential();
      if (savedKey && !runtimePaused) {
        connectSiftingIoFeeds(savedKey, readSavedSiftingIoSelection());
        console.info("TradeSight restored the saved SiftingIO feed connection.");
      }
    } catch (error) {
      console.warn("TradeSight could not restore the saved SiftingIO connection.", error);
    }

    installRuntimeRecoveryListeners();
  })();
  return startup;
}


/**
 * Hand feed ownership to the Android headless WebView before the app is hidden.
 * Closing every active connection here prevents two V2 runtimes from sharing
 * the account's single SiftingIO WebSocket allowance.
 */
export function pauseMarketDataRuntime(): void {
  if (runtimePaused) return;
  runtimePaused = true;
  marketEngine.disconnectAll();
}

/** Reclaim feed ownership after the Android background WebView has stopped. */
export async function resumeMarketDataRuntime(): Promise<void> {
  if (!startup) await startMarketDataRuntime();
  if (!runtimePaused) return;
  runtimePaused = false;

  marketEngine.connect("BTCUSD", "Binance Spot");
  try {
    const savedKey = await readSiftingIoCredential();
    if (savedKey) {
      connectSiftingIoFeeds(savedKey, readSavedSiftingIoSelection(), { forceReconnect: true });
    }
  } catch (error) {
    console.warn("TradeSight could not reclaim its SiftingIO connection after background monitoring.", error);
  }
}
