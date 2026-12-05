import { BinanceSpotAdapter } from "./binance-spot-adapter";
import { IndexedDbQuotePersistence } from "./indexeddb-quote-persistence";
import { MarketDataEngine } from "./market-data-engine";
import { QuoteStore } from "./quote-store";
import { isSnapshotQuote } from "./types";
import { OutcomeMonitor } from "../signals/outcome-monitor";
import { DeviceOutcomeNotification } from "../signals/notification-service";
import { SignalScanner } from "../signals/signal-scanner";
import { SiftingIoAdapter } from "./siftingio-adapter";
import {
  MAX_FREE_LIVE_SUBSCRIPTIONS,
  readSelectedSiftingIoSymbols,
} from "./feed-preferences";
import { readSiftingIoCredential } from "./secure-credentials";
import { isMarketSessionOpen } from "./market-session";
import { shouldRecoverFeed } from "./feed-recovery";
import { shouldForceResumeRecovery } from "./resume-recovery";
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
let runtimeRecoveryListenersInstalled = false;
let runtimeRecoveryInFlight: Promise<void> | null = null;
let runtimeRecoveryInFlightForced = false;
let lastRuntimeRecoveryAtMs = 0;
let lastForegroundHeartbeatAtMs = Date.now();
let lastHiddenAtMs: number | null = null;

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
signalScanner.subscribeNewSignals((signal) => {
  void demoTradingEngine.onValidatedSignal(signal, quoteStore.getSnapshot(signal.instrumentId))
    .catch((error: unknown) => console.error("TradeSight demo entry was rejected", error));
});
marketEngine.addQuoteObserver((quote) => {
  void demoTradingEngine.onQuote(quote, quoteStore.getSnapshot(quote.instrumentId))
    .catch((error: unknown) => console.error("TradeSight demo position update failed", error));
});

/** Replace the SiftingIO adapter and connect the user's selected instruments only. */
export function connectSiftingIoFeeds(apiKey: string, selectedSymbols: readonly string[]): void {
  const validSelection = selectedSymbols
    .filter((symbol): symbol is SiftingIoInstrument =>
      (SIFTING_IO_INSTRUMENTS as readonly string[]).includes(symbol),
    )
    .slice(0, MAX_FREE_LIVE_SUBSCRIPTIONS);
  marketEngine.unregisterAdapter("SiftingIO Market Data");
  const adapter = new SiftingIoAdapter(apiKey, validSelection);
  marketEngine.registerAdapter(adapter);

  const connectionOrder = validSelection;
  appliedSiftingIoSymbols = [...validSelection];
  for (const symbol of connectionOrder) {
    marketEngine.connect(symbol, adapter.providerId);
  }
  announceFeedConnectionChanged();
}

/** A deliberate disconnect also prevents automatic reconnect on the next app launch. */
export function disconnectSiftingIoFeeds(): void {
  marketEngine.unregisterAdapter("SiftingIO Market Data");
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
export function recoverMarketDataConnections(
  reason = "app resumed",
  forceReconnect = false,
): Promise<void> {
  if (typeof window === "undefined" || typeof navigator !== "undefined" && navigator.onLine === false) {
    return Promise.resolve();
  }

  if (runtimeRecoveryInFlight) {
    // If a foreground-resume event arrives during an ordinary watchdog check,
    // run the forced recovery immediately after that check completes.
    if (forceReconnect && !runtimeRecoveryInFlightForced) {
      return runtimeRecoveryInFlight.then(() => recoverMarketDataConnections(reason, true));
    }
    return runtimeRecoveryInFlight;
  }

  const now = Date.now();
  if (!forceReconnect && now - lastRuntimeRecoveryAtMs < 10_000) return Promise.resolve();
  lastRuntimeRecoveryAtMs = now;
  runtimeRecoveryInFlightForced = forceReconnect;

  runtimeRecoveryInFlight = (async () => {
    const restarted: string[] = [];
    const selectedSymbols = [...appliedSiftingIoSymbols];

    if (forceReconnect) {
      // Android can suspend JavaScript timers while another app is foregrounded.
      // An old WebSocket may still report CONNECTING/CONNECTED after resume even
      // though its adapter timeout and quote callbacks did not run. Replace the
      // active connections instead of waiting for those suspended timers.
      if (isMarketSessionOpen("BTCUSD", now)) {
        marketEngine.connect("BTCUSD", "Binance Spot");
        restarted.push("BTCUSD");
      }

      if (selectedSymbols.some((symbol) => isMarketSessionOpen(symbol, now))) {
        try {
          const savedKey = await readSiftingIoCredential();
          if (savedKey && selectedSymbols.length > 0) {
            connectSiftingIoFeeds(savedKey, selectedSymbols);
            restarted.push(...selectedSymbols);
          }
        } catch (error) {
          console.warn("TradeSight could not restore SiftingIO after app resume.", error);
        }
      }
    } else {
      const allowDisconnectedRetry = reason !== "feed freshness watchdog";
      if (feedNeedsRecovery("BTCUSD", 5_000, 15_000, 20_000, allowDisconnectedRetry)) {
        marketEngine.connect("BTCUSD", "Binance Spot");
        restarted.push("BTCUSD");
      }

      if (selectedSymbols.some((symbol) => {
        const state = marketEngine.getState(symbol);
        const snapshotGrace = state.quote.quote?.transport === "REST_SNAPSHOT"
          ? 6 * 60_000 + 30_000
          : 45_000;
        return feedNeedsRecovery(symbol, 30_000, 30_000, snapshotGrace, allowDisconnectedRetry);
      })) {
        try {
          const savedKey = await readSiftingIoCredential();
          if (savedKey && selectedSymbols.length > 0) {
            // Recreate the shared provider adapter/socket once, rather than
            // attempting to reuse a possibly half-open WebSocket after Doze.
            connectSiftingIoFeeds(savedKey, selectedSymbols);
            restarted.push(...selectedSymbols);
          }
        } catch (error) {
          console.warn("TradeSight could not restore SiftingIO after app resume.", error);
        }
      }
    }

    if (restarted.length > 0) {
      console.info("TradeSight feed recovery requested:", reason, restarted.join(", "));
    }
  })().finally(() => {
    runtimeRecoveryInFlight = null;
    runtimeRecoveryInFlightForced = false;
  });

  return runtimeRecoveryInFlight;
}

function installRuntimeRecoveryListeners(): void {
  if (runtimeRecoveryListenersInstalled || typeof window === "undefined") return;
  runtimeRecoveryListenersInstalled = true;

  const recoverOnResume = (reason: string) => {
    if (typeof document !== "undefined" && document.visibilityState !== "visible") return;
    const now = Date.now();
    const suspendedForMs = lastHiddenAtMs !== null
      ? now - lastHiddenAtMs
      : now - lastForegroundHeartbeatAtMs;
    const forceReconnect = shouldForceResumeRecovery(lastForegroundHeartbeatAtMs, now) ||
      lastHiddenAtMs !== null && shouldForceResumeRecovery(lastHiddenAtMs, now);
    lastHiddenAtMs = null;
    lastForegroundHeartbeatAtMs = now;
    void recoverMarketDataConnections(
      forceReconnect ? "long app suspension: " + reason : reason,
      forceReconnect,
    );
    void suspendedForMs;
  };

  // The regular heartbeat detects pauses even if Android omits one of the
  // browser focus/pageshow events. A long gap means WebView timers were frozen.
  window.setInterval(() => {
    if (typeof document !== "undefined" && document.visibilityState !== "visible") {
      if (lastHiddenAtMs === null) lastHiddenAtMs = Date.now();
      return;
    }
    lastForegroundHeartbeatAtMs = Date.now();
    void recoverMarketDataConnections("feed freshness watchdog");
  }, 5_000);

  window.addEventListener("offline", () => {
    // Stop retry loops while the device has no network. The cached last-known-good
    // quote remains visible as OFFLINE and online/resume events start feeds again.
    marketEngine.disconnectAll();
    console.info("TradeSight market feeds paused while the device is offline.");
  });
  window.addEventListener("online", () => {
    void recoverMarketDataConnections("network restored", true);
  });
  window.addEventListener("focus", () => recoverOnResume("window focus"));
  window.addEventListener("pageshow", () => recoverOnResume("page restored"));
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState !== "visible") {
        lastHiddenAtMs = Date.now();
        return;
      }
      recoverOnResume("visibility restored");
    });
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

    marketEngine.connect("BTCUSD", "Binance Spot");

    // The key is retrieved only from Android Keystore-backed storage.
    // Browser/PWA sessions intentionally do not persist this credential.
    try {
      const savedKey = await readSiftingIoCredential();
      if (savedKey) {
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
