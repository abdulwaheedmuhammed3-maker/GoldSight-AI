export function isSupportedPaperDemoQuoteType(value: string | null | undefined): boolean;
export function assessDemoExecutionReadiness(args: {
  quoteFresh: boolean;
  providerMatches: boolean;
  hasExecutablePrices: boolean;
  entryTriggered: boolean;
  autoTradeEnabled: boolean;
  quoteType: string;
}): { status: string; reason: string };
