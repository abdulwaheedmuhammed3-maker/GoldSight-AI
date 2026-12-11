export type ChartCandleSnapshot = {
  time: number | string | { year: number; month: number; day: number };
};

export type ChartCandleFreshness = {
  lastCandleAt: string | null;
  ageSeconds: number | null;
  stale: boolean;
};

export function marketProviderFamily(provider: string | null | undefined): string | null;
export function sameMarketProviderFamily(
  quoteProvider: string | null | undefined,
  candleProvider: string | null | undefined,
): boolean;
export function inspectChartCandles(
  candles: ReadonlyArray<ChartCandleSnapshot> | null | undefined,
  timeframe: string,
  nowMs?: number,
): ChartCandleFreshness;
