export function isSupportedPaperDemoQuoteType(value: string | null | undefined): boolean;
export function assessDemoExecutionReadiness(args: {
  quoteFresh: boolean;
  providerMatches: boolean;
  hasExecutablePrices: boolean;
  entryTriggered: boolean;
  autoTradeEnabled: boolean;
  quoteType: string;
}): { status: string; reason: string };

export function classifyUnenteredDemoOutcome(args: {
  entryTriggered: boolean;
  stopHit: boolean;
  firstTargetHit: boolean;
}): {
  setupStatus: "VOID";
  executionStatus: "MISSED_ENTRY_GAP" | "INVALIDATED_BEFORE_ENTRY";
  reason: string;
} | null;
