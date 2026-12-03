import { BinanceSpotAdapter } from "./binance-spot-adapter";
import type { FeedConnection, FeedStatus, MarketFeedAdapter } from "./feed-adapter";
import { SiftingIoAdapter } from "./siftingio-adapter";
import { MAX_FREE_LIVE_SUBSCRIPTIONS, readSelectedSiftingIoSymbols } from "./feed-preferences";
import { SIFTING_IO_INSTRUMENTS } from "./instrument-catalog";
import { IndexedDbQuotePersistence } from "./quote-persistence";
import { QuoteStore } from "./quote-store";
import { readSiftingIoCredential } from "./secure-credentials";

export const FEED_CONNECTION_CHANGED_EVENT = "tradesight:v1-feed-connection-changed";
const persistence = typeof indexedDB === "undefined" ? undefined : new IndexedDbQuotePersistence();
export const quoteStore = new QuoteStore({
  maxAgeMs: (symbol, provider) => provider === "Binance Spot" && symbol === "BTCUSD" ? 5_000
    : provider === "SiftingIO Market Data" ? 30_000 : 15_000,
  persistence,
});
const binance = new BinanceSpotAdapter();
const connections = new Map<string, FeedConnection>();
let activeSiftingSymbols: string[] = [];
let startup: Promise<void> | null = null;

function notifyConnectionChange(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(FEED_CONNECTION_CHANGED_EVENT));
}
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
      notifyConnectionChange();
    },
  });
  connections.set(symbol, connection);
}
export function getAppliedSiftingIoSymbols(): string[] { return [...activeSiftingSymbols]; }
export function isDirectFeedConfigured(symbol: string): boolean {
  return symbol === "BTCUSD" || activeSiftingSymbols.includes(symbol);
}
export function connectBitcoinFeed(): void { attach(binance, "BTCUSD"); }
export function connectSiftingIoFeeds(apiKey: string, symbols: readonly string[]): void {
  const key = apiKey.trim();
  if (!key) throw new Error("A SiftingIO market-data API key is required.");
  const supported = new Set<string>(SIFTING_IO_INSTRUMENTS);
  const selection = [...new Set(symbols.filter(symbol => symbol !== "XAUUSD" && supported.has(symbol)))].slice(0, MAX_FREE_LIVE_SUBSCRIPTIONS);
  if (!selection.length) throw new Error("Select at least one supported instrument.");
  disconnectSiftingIoFeeds();
  const adapter = new SiftingIoAdapter(key, selection);
  activeSiftingSymbols = selection;
  for (const symbol of selection) attach(adapter, symbol);
  notifyConnectionChange();
}
export function disconnectSiftingIoFeeds(): void {
  for (const symbol of activeSiftingSymbols) {
    connections.get(symbol)?.close();
    connections.delete(symbol);
    quoteStore.setConnection(symbol, false);
  }
  activeSiftingSymbols = [];
  notifyConnectionChange();
}
export function startMarketDataRuntime(): Promise<void> {
  if (startup) return startup;
  startup = (async () => {
    try { await quoteStore.hydrate(); } catch (error) { console.warn("Could not restore V1 quote cache.", error); }
    connectBitcoinFeed();
    try {
      const key = await readSiftingIoCredential();
      if (key) connectSiftingIoFeeds(key, readSelectedSiftingIoSymbols());
    } catch (error) { console.warn("Could not restore V1 SiftingIO connection.", error); }
  })();
  return startup;
}
