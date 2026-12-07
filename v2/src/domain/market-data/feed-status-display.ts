import type { FeedStatus } from "./feed-adapter";
import { getQuoteDisplayFreshness } from "./quote-store";
import type { InstrumentQuoteState } from "./types";
import { isSnapshotQuote } from "./types";

export type FeedStatusLabel =
  | "NOT SELECTED"
  | "ERROR"
  | "CONNECTING"
  | "KEY REQUIRED"
  | "SNAPSHOT"
  | "STALE SNAPSHOT"
  | "REST ONLY"
  | "LIVE"
  | "STALE"
  | "CONNECTED"
  | "OFFLINE";

export interface FeedStatusDisplayInput {
  readonly symbol: string;
  readonly isSelected: boolean;
  readonly requiresKey: boolean;
  readonly hasKey: boolean;
  readonly feedStatus: FeedStatus;
  readonly detail: string | null;
  readonly quoteState: InstrumentQuoteState;
}

function backendReservedSingleConnection(detail: string | null): boolean {
  return Boolean(detail && /one-connection|reserved.*backend|concurrent-connection limit|final siftingio websocket slot/i.test(detail));
}

/** Resolve a truthful screen label without ever upgrading a reference snapshot to LIVE. */
export function getFeedStatusLabel(input: FeedStatusDisplayInput): FeedStatusLabel {
  if (input.requiresKey && !input.isSelected) return "NOT SELECTED";

  const quote = input.quoteState.quote;
  const displayFreshness = getQuoteDisplayFreshness(input.quoteState);
  // A failed relay authentication or upstream connection must remain visible
  // even while the last-known REST snapshot is still on screen.
  if (input.feedStatus === "ERROR") return "ERROR";
  if (quote && isSnapshotQuote(quote)) {
    return displayFreshness === "SNAPSHOT" ? "SNAPSHOT" : "STALE SNAPSHOT";
  }

  if (backendReservedSingleConnection(input.detail)) return "REST ONLY";
  // A fresh validated WebSocket quote is stronger evidence than a stale
  // adapter status callback. Never promote snapshots through this path.
  if (displayFreshness === "LIVE") return "LIVE";
  if (input.feedStatus === "CONNECTING") return "CONNECTING";
  if (input.feedStatus === "DISCONNECTED" && input.requiresKey && !input.hasKey) {
    return "KEY REQUIRED";
  }
  if (displayFreshness === "STALE") return "STALE";
  if (input.feedStatus === "CONNECTED") return "CONNECTED";
  return "OFFLINE";
}

/** Human-readable source explanation for the Settings feed list. */
export function getFeedStatusDetail(
  input: FeedStatusDisplayInput,
  label: FeedStatusLabel,
): string {
  if (label === "NOT SELECTED") {
    return "This instrument is not in your five selected SiftingIO subscriptions. Select it above and reconnect.";
  }
  if (label === "SNAPSHOT") {
    if (input.quoteState.quote?.transport === "WEBSOCKET_SNAPSHOT") {
      return "Initial cached WebSocket frame only. Waiting for a validated live tick; this snapshot is not used for live signals or TP/SL monitoring.";
    }
    return "REST reference snapshot · refreshes about every 6 minutes. It is not a live tick and cannot drive live signals or TP/SL monitoring.";
  }
  if (label === "STALE SNAPSHOT") {
    return "The last REST/WebSocket reference snapshot is stale. Waiting for a fresh snapshot; no live tick is connected.";
  }
  if (label === "REST ONLY") {
    return "The SiftingIO key allows one WebSocket connection, reserved for TradeSight's backend XAUUSD feed. This client is in REST-snapshot mode, not waiting for a WebSocket connection.";
  }
  if (label === "KEY REQUIRED") {
    return "Add your SiftingIO API key below, then connect the selected instruments.";
  }
  if (input.detail) return input.detail;
  if (label === "LIVE") return input.quoteState.quote?.provider ?? "Validated live market-data ticks are arriving.";
  if (label === "CONNECTED") return "Provider request completed; waiting for the next validated update.";
  if (label === "CONNECTING") return "Establishing the selected live market-data connection.";
  if (label === "STALE") return "The last live quote is stale. TradeSight will reconnect before using new market data.";
  if (label === "ERROR") return "The selected market-data feed returned an error.";
  if (input.symbol === "BTCUSD") return "Public Binance market-data feed.";
  if (!input.hasKey) return "SiftingIO key required for Forex and commodity prices.";
  return "No fresh price source is currently available.";
}
