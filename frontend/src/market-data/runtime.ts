import { IndexedDbQuotePersistence } from "./quote-persistence";
import { QuoteStore } from "./quote-store";
import { clearSiftingIoCredential } from "./secure-credentials";

const LEGACY_SIFTINGIO_SELECTION_KEY = "tradesight-v1-sifting-symbols";
const persistence = typeof indexedDB === "undefined" ? undefined : new IndexedDbQuotePersistence();

/**
 * Kept for older V1 consumers, but V1 no longer opens browser-owned market
 * connections. All visible quotes come from the shared backend quote tracker.
 */
export const quoteStore = new QuoteStore({
  maxAgeMs: () => 15_000,
  persistence,
});

let startup: Promise<void> | null = null;

export function isDirectFeedConfigured(_symbol: string): boolean {
  return false;
}

/** Client-side connections are disabled; the backend owns the single BTC feed. */
export function connectBitcoinFeed(): void {
  // Intentionally empty.
}

/** Restore local storage housekeeping without starting per-browser price feeds. */
export function startMarketDataRuntime(): Promise<void> {
  if (startup) return startup;
  startup = (async () => {
    try {
      await quoteStore.hydrate();
    } catch (error) {
      console.warn("Could not restore retired V1 quote cache.", error);
    }

    try {
      if (typeof localStorage !== "undefined") localStorage.removeItem(LEGACY_SIFTINGIO_SELECTION_KEY);
      await clearSiftingIoCredential();
    } catch (error) {
      console.warn("Could not clear the retired SiftingIO credential.", error);
    }
  })();
  return startup;
}
