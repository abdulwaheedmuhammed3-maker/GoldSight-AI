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
  })();
  return startup;
}
