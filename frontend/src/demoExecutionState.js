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
  if (!entryTriggered) {
    return {
      status: quoteType === "broker_quote" ? "WAITING_FOR_ENTRY" : "WAITING_FOR_BROKER_QUOTE",
      reason: quoteType === "broker_quote"
        ? "Auto Trade is armed. Waiting for the executable entry price to reach this setup's entry level."
        : "The entry has not triggered. This feed is not an approved broker-executable quote; a validated broker quote is required for automatic demo entry.",
    };
  }
  if (!autoTradeEnabled) {
    return {
      status: "MANUAL_APPROVAL_REQUIRED",
      reason: "The entry price has triggered. Auto Trade is off, so this setup is waiting for manual approval.",
    };
  }
  if (quoteType !== "broker_quote") {
    return {
      status: "WAITING_FOR_BROKER_QUOTE",
      reason: "The entry price has triggered, but this source is a reference feed rather than a broker-executable quote. No demo position was opened.",
    };
  }
  return {
    status: "AUTO_EXECUTION_READY",
    reason: "The entry has triggered on a fresh broker-executable quote. Running the V1 demo risk and execution checks.",
  };
}
