import { useEffect, useState } from "react";
import type { HistoricalCandle } from "../domain/market-data/feed-adapter";
import type { InstrumentMarketState, SupportedTimeframe } from "../domain/market-data/market-data-engine";
import { marketEngine, quoteStore } from "../domain/market-data/runtime";
import type { InstrumentQuoteState } from "../domain/market-data/types";

export function useInstrumentMarketState(instrumentId: string): InstrumentMarketState {
  const [state, setState] = useState<InstrumentMarketState>(() => marketEngine.getState(instrumentId));
  useEffect(() => marketEngine.subscribe(instrumentId, setState), [instrumentId]);
  return state;
}

export function useCanonicalQuote(instrumentId: string): InstrumentQuoteState {
  const [state, setState] = useState<InstrumentQuoteState>(() => quoteStore.getSnapshot(instrumentId));
  useEffect(() => {
    const refresh = () => {
      const next = quoteStore.getSnapshot(instrumentId);
      setState((current) =>
        current.version === next.version &&
        current.freshness === next.freshness &&
        current.quoteAgeMs === next.quoteAgeMs
          ? current
          : next,
      );
    };
    const unsubscribe = quoteStore.subscribe(instrumentId, refresh);
    const timer = window.setInterval(refresh, 1_000);
    return () => {
      window.clearInterval(timer);
      unsubscribe();
    };
  }, [instrumentId]);
  return state;
}

export function useCandles(
  instrumentId: string,
  timeframe: SupportedTimeframe,
  providerId: string,
): readonly HistoricalCandle[] {
  const [candles, setCandles] = useState<readonly HistoricalCandle[]>(
    () => marketEngine.getCandles(instrumentId, timeframe, providerId),
  );

  useEffect(() => {
    const refresh = () => setCandles(marketEngine.getCandles(instrumentId, timeframe, providerId));
    const unsubscribe = marketEngine.subscribeCandles(instrumentId, timeframe, providerId, refresh);
    refresh();
    return unsubscribe;
  }, [instrumentId, timeframe, providerId]);

  return candles;
}
