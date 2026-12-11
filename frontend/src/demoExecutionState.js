const PAPER_DEMO_QUOTE_TYPES = new Set([
  "broker_quote",
  "reference_quote",
  "aggregated_reference_quote",
  "market_reference",
  "fx_reference",
  "live_websocket_tick",
]);

/**
 * Only allow known quote products that are expected to carry a real,
 * two-sided bid/ask. INDICATIVE_REFERENCE and candle/history snapshots are
 * deliberately excluded. This policy is for local paper simulation only.
 */
export function isSupportedPaperDemoQuoteType(value) {
  return PAPER_DEMO_QUOTE_TYPES.has(String(value || "").trim().toLowerCase());
}

export function assessDemoExecutionReadiness({
  quoteFresh,
  providerMatches,
  hasExecutablePrices,
  entryTriggered,
  autoTradeEnabled,
  quoteType,
}) {
  if (!quoteFresh) {
    return {
      status: "WAITING_FOR_LIVE_QUOTE",
      reason: "Waiting for a fresh live quote before this setup can be evaluated for demo execution.",
    };
  }
  if (!providerMatches) {
    return {
      status: "WAITING_FOR_MATCHING_PROVIDER",
      reason: "The live quote provider does not match the provider recorded for this setup.",
    };
  }
  if (!hasExecutablePrices) {
    return {
      status: "WAITING_FOR_EXECUTABLE_QUOTE",
      reason: "The current feed has no valid two-sided bid/ask price. No demo entry was attempted.",
    };
  }
  if (!isSupportedPaperDemoQuoteType(quoteType)) {
    return {
      status: "WAITING_FOR_SUPPORTED_MARKET_QUOTE",
      reason: "This source is not approved for paper fills. V1 needs a fresh two-sided quote from a supported market or broker feed; indicative prices and candle closes are not sufficient.",
    };
  }
  if (!entryTriggered) {
    return {
      status: "WAITING_FOR_ENTRY",
      reason: "Auto Trade is armed. Waiting for the fresh bid/ask price to reach this setup's entry level. Any resulting fill is simulated in this device-local demo account.",
    };
  }
  if (!autoTradeEnabled) {
    return {
      status: "MANUAL_APPROVAL_REQUIRED",
      reason: "The entry price has triggered. Auto Trade is off, so this setup is waiting for manual approval.",
    };
  }
  return {
    status: "AUTO_EXECUTION_READY",
    reason: "The entry has triggered on a supported fresh two-sided market quote. Running V1 paper-fill, demo risk and execution checks; no broker order will be sent.",
  };
}
