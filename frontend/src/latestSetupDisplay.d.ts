export type LatestSetupDisplayResult = {
  signal: any;
  timeframe: any;
};

export function selectLatestSetupForUi(args: {
  symbol: string;
  allTf?: Record<string, any>;
  history?: readonly any[];
  marketClosed?: boolean;
  emptySignal: any;
}): LatestSetupDisplayResult;
