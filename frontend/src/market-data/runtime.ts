import { BinanceSpotAdapter } from "./binance-spot-adapter";
import type { FeedConnection, FeedStatus, MarketFeedAdapter } from "./feed-adapter";
import { IndexedDbQuotePersistence } from "./quote-persistence";
import { QuoteStore } from "./quote-store";
import { clearSiftingIoCredential } from "./secure-credentials";

const LEGACY_SIFTINGIO_SELECTION_KEY = "tradesight-v1-sifting-symbols";
const persistence = typeof indexedDB === "undefined" ? undefined : new IndexedDbQuotePersistence();
export const quoteStore = new QuoteStore({
  maxAgeMs: (symbol, provider) => provider === "Binance Spot" && symbol === "BTCUSD" ? 5_000 : 15_000,
  persistence,
});
const binance = new BinanceSpotAdapter();
const connections = new Map<string, FeedConnection>();
let startup: Promise<void> | null = null;

function attach(adapter: MarketFeedAdapter, symbol: string): void {
  connections.get(symbol)?.close();
  quoteStore.setActiveProvider(symbol, adapter.providerId);
  quoteStore.beginRefresh(symbol);
  const connection = adapter.connect(symbol, {
    onQuote: quote => { quoteStore.ingest(quote); },
    onStatus: (status: FeedStatus, detail?: string) => {
      if (status === "CONNECTED") quoteStore.setConnection(symbol, true);
      if (status === "DISCONNECTED" || status === "ERROR") {
        quoteStore.setConnection(symbol, false);
        if (detail) quoteStore.failRefresh(symbol, detail);
      }
    },
  });
  connections.set(symbol, connection);
}

/** BTCUSD is the only V1 instrument using a direct client-side price stream. */
export function isDirectFeedConfigured(symbol: string): boolean {
  return symbol === "BTCUSD";
}

export function connectBitcoinFeed(): void {
  attach(binance, "BTCUSD");
}

let recoveryListenersInstalled = false;
let lastRecoveryAttemptAtMs = 0;

/**
 * Android Chrome can suspend WebSockets and JavaScript timers while TradeSight
 * is backgrounded. Reopen the same Binance stream when the app returns unless
 * the quote store already contains a fresh validated tick.
 */
function recoverBitcoinFeed(reason: string): void {
  if (typeof window === "undefined") return;
  if (typeof navigator !== "undefined" && navigator.onLine === false) return;
  if (typeof document !== "undefined" && document.visibilityState !== "visible") return;

  const now = Date.now();
  if (now - lastRecoveryAttemptAtMs < 10_000) return;

  const state = quoteStore.getSnapshot("BTCUSD");
  const feedIsFresh = state.freshness === "LIVE" &&
    state.quote !== null &&
    state.quoteAgeMs !== null &&
    state.quoteAgeMs <= 5_000;
  if (feedIsFresh) return;

  lastRecoveryAttemptAtMs = now;
  console.info("TradeSight is restoring the Binance BTC feed:", reason);
  connectBitcoinFeed();
}

function installRuntimeRecoveryListeners(): void {
  if (recoveryListenersInstalled || typeof window === "undefined") return;
  recoveryListenersInstalled = true;

  const recoverOnResume = () => {
    if (typeof document === "undefined" || document.visibilityState === "visible") {
      recoverBitcoinFeed("app foregrounded");
    }
  };

  window.addEventListener("online", () => recoverBitcoinFeed("network restored"));
  window.addEventListener("focus", recoverOnResume);
  window.addEventListener("pageshow", recoverOnResume);
  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", recoverOnResume);
  }
}

/** Hydrate cached quotes, remove retired SiftingIO credentials, then start Binance. */
export function startMarketDataRuntime(): Promise<void> {
  if (startup) return startup;
  startup = (async () => {
    try {
      await quoteStore.hydrate();
    } catch (error) {
      console.warn("Could not restore V1 quote cache.", error);
    }
    try {
      if (typeof localStorage !== "undefined") localStorage.removeItem(LEGACY_SIFTINGIO_SELECTION_KEY);
      await clearSiftingIoCredential();
    } catch (error) {
      // The old encrypted credential is never read or used. Keep startup healthy if
      // an older Android installation cannot complete the one-time cleanup.
      console.warn("Could not clear the retired SiftingIO credential.", error);
    }
    connectBitcoinFeed();
    installRuntimeRecoveryListeners();
  })();
  return startup;
}
