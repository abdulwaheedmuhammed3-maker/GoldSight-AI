import { COMMODITY_SYMBOLS, type SiftingIoInstrument } from "./instrument-catalog";

export const FEED_SELECTION_STORAGE_KEY = "tradesight-v1-sifting-symbols";
export const FEED_SELECTION_CHANGED_EVENT = "tradesight:v1-feed-selection-changed";
export const SUPPORTED_FOREX_SYMBOLS = ["EURUSD","GBPUSD","USDJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","EURGBP"] as const;
export const MAX_FREE_LIVE_SUBSCRIPTIONS = 5;
const ALL_SYMBOLS: readonly string[] = [
  ...COMMODITY_SYMBOLS.filter((symbol) => symbol !== "XAUUSD"),
  ...SUPPORTED_FOREX_SYMBOLS,
];
const DEFAULT_SELECTION: SiftingIoInstrument[] = ["EURUSD","GBPUSD","USDJPY","AUDUSD"];

export function readSelectedSiftingIoSymbols(): SiftingIoInstrument[] {
  if (typeof window === "undefined") return [...DEFAULT_SELECTION];
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(FEED_SELECTION_STORAGE_KEY) || "null");
    if (!Array.isArray(parsed)) return [...DEFAULT_SELECTION];
    const selected: SiftingIoInstrument[] = [];
    for (const value of parsed) {
      if (typeof value === "string" && value !== "XAUUSD" && ALL_SYMBOLS.includes(value) &&
          !selected.includes(value as SiftingIoInstrument)) selected.push(value as SiftingIoInstrument);
    }
    const capped = selected.slice(0, MAX_FREE_LIVE_SUBSCRIPTIONS);
    return capped.length ? capped : [...DEFAULT_SELECTION];
  } catch {
    return [...DEFAULT_SELECTION];
  }
}

export function announceFeedSelectionChanged(): void {
  if (typeof window !== "undefined") window.dispatchEvent(new Event(FEED_SELECTION_CHANGED_EVENT));
}
