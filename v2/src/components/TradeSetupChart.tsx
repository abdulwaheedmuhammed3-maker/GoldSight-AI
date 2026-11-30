import { useEffect, useMemo, useState } from "react";
import { marketEngine } from "../domain/market-data/runtime";
import { useCanonicalQuote } from "../hooks/use-market-data";
import { getQuoteDisplayFreshness } from "../domain/market-data/quote-store";
import type { SupportedTimeframe } from "../domain/market-data/market-data-engine";
import type { TradingSignal } from "../domain/signals/signal-engine";
import PriceChart, { type PriceChartLevel } from "./PriceChart";

function formatPrice(value: number, digits: number): string {
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

export interface TradeSetupChartProps {
  signal: TradingSignal;
  /** Actual simulated fill when opened as a demo position; defaults to signal entry for setup history. */
  entryPrice?: number;
  contextLabel?: string;
  onClose: () => void;
}

/** Reusable market-move view for open demo positions and historical signal setups. */
export default function TradeSetupChart({
  signal,
  entryPrice = signal.entry,
  contextLabel = "TRADE VIEW",
  onClose,
}: TradeSetupChartProps) {
  const [timeframe, setTimeframe] = useState<SupportedTimeframe>(signal.timeframe);
  const [historyMessage, setHistoryMessage] = useState<string | null>(null);
  const providerId = signal.source;
  const quote = useCanonicalQuote(signal.instrumentId);
  const matchingQuote = quote.quote?.provider === providerId ? quote.quote : null;
  const quoteStatus = matchingQuote ? getQuoteDisplayFreshness(quote) : "OFFLINE";
  const digits = signal.instrumentId === "BTCUSD" || signal.instrumentId === "XAUUSD" ? 2 : 5;

  const levels = useMemo<readonly PriceChartLevel[]>(() => [
    { label: "ENTRY", price: entryPrice, color: "#8b83f6" },
    { label: "STOP LOSS", price: signal.stopLoss, color: "#f06b78" },
    { label: "TP1", price: signal.takeProfits.tp1, color: "#41bb93" },
    { label: "TP2", price: signal.takeProfits.tp2, color: "#32a9a0" },
    { label: "TP3", price: signal.takeProfits.tp3, color: "#218c79" },
  ], [
    entryPrice,
    signal.stopLoss,
    signal.takeProfits.tp1,
    signal.takeProfits.tp2,
    signal.takeProfits.tp3,
  ]);

  useEffect(() => {
    let active = true;
    setHistoryMessage(null);
    void marketEngine.loadHistory(signal.instrumentId, providerId, timeframe, 240)
      .catch((error: unknown) => {
        if (active) {
          setHistoryMessage(error instanceof Error
            ? error.message
            : "Historical candles are temporarily unavailable.");
        }
      });
    return () => { active = false; };
  }, [signal.instrumentId, providerId, timeframe]);

  return (
    <section className="surface demo-trade-chart-panel" aria-label={signal.instrumentId + " trade setup chart"}>
      <div className="demo-trade-chart-heading">
        <div>
          <span className="card-kicker">{contextLabel} · {signal.source}</span>
          <h3>{signal.instrumentId} · {signal.side} · {signal.timeframe.toUpperCase()} SETUP</h3>
          <p>{matchingQuote
            ? quoteStatus + " price · " + formatPrice(matchingQuote.price, digits) + " · " + new Date(matchingQuote.sourceTimeMs).toLocaleTimeString()
            : "Waiting for a matching live quote from " + providerId + ". Cached candles may still be shown."}</p>
        </div>
        <button type="button" className="demo-chart-close" onClick={onClose} aria-label="Close setup chart">✕</button>
      </div>

      <div className="demo-trade-level-grid">
        {levels.map((level) => (
          <div className="demo-trade-level" key={level.label}>
            <span><i style={{ background: level.color }} />{level.label}</span>
            <strong>{formatPrice(level.price, digits)}</strong>
          </div>
        ))}
      </div>

      <div className="demo-trade-chart-tools">
        <span>PRICE MOVEMENT</span>
        <div className="timeframe-list">
          {(["5m", "15m", "1h", "4h"] as const).map((item) => (
            <button
              className={timeframe === item ? "selected" : ""}
              type="button"
              key={item}
              onClick={() => setTimeframe(item)}
            >
              {item.toUpperCase()}
            </button>
          ))}
        </div>
      </div>

      <PriceChart
        instrumentId={signal.instrumentId}
        timeframe={timeframe}
        providerId={providerId}
        levels={levels}
      />
      {historyMessage ? (
        <div className="chart-error" role="status">
          Candle history could not be refreshed: {historyMessage}
        </div>
      ) : null}
      <p className="demo-trade-chart-note">
        The chart uses {providerId} candles. Entry is the {entryPrice === signal.entry ? "validated setup entry" : "simulated fill price"}; the other horizontal lines show the exact locked setup levels. The live-price line appears only when the matching provider quote is available.
      </p>
    </section>
  );
}
