import { useEffect, useMemo, useRef, useState } from "react";
import { marketEngine } from "../domain/market-data/runtime";
import type { SupportedTimeframe } from "../domain/market-data/market-data-engine";
import type { TradingSignal } from "../domain/signals/signal-engine";
import PriceChart, { type PriceChartLevel } from "./PriceChart";

export interface TradeSetupChartProps {
  signal: TradingSignal;
  /** Actual simulated fill when opened as a demo position; defaults to signal entry for setup history. */
  entryPrice?: number;
  contextLabel?: string;
  onClose: () => void;
}

/** Reusable market-move view for open demo positions and historical signal setups. */
function formatTimeframeLabel(timeframe: string): string {
  return timeframe.endsWith("m") ? timeframe : timeframe.toUpperCase();
}


export default function TradeSetupChart({
  signal,
  entryPrice = signal.entry,
  contextLabel = "TRADE VIEW",
  onClose,
}: TradeSetupChartProps) {
  const [timeframe, setTimeframe] = useState<SupportedTimeframe>(() => {
    const key = "tradesight-v2-trade-chart-timeframe:" + signal.id;
    try {
      const saved = window.localStorage.getItem(key);
      const allowed: readonly string[] = ["1m", "5m", "15m", "30m", "45m", "1h", "2h", "4h", "1d", "1w", "1M"];
      return saved && allowed.includes(saved) ? saved as SupportedTimeframe : signal.timeframe;
    } catch {
      return signal.timeframe;
    }
  });
  const [historyLoading, setHistoryLoading] = useState(true);
  const historyRequestVersion = useRef(0);
  const providerId = signal.source;

  const levels = useMemo<readonly PriceChartLevel[]>(() => [
    { label: signal.zone.kind === "DEMAND_SUPPORT" ? "DEMAND LOWER" : "SUPPLY LOWER", price: signal.zone.lower, color: "#e4a34a" },
    { label: signal.zone.kind === "DEMAND_SUPPORT" ? "DEMAND UPPER" : "SUPPLY UPPER", price: signal.zone.upper, color: "#e4a34a" },
    { label: "ENTRY", price: entryPrice, color: "#8b83f6" },
    { label: "STOP LOSS", price: signal.stopLoss, color: "#f06b78" },
    { label: "TP1", price: signal.takeProfits.tp1, color: "#41bb93" },
    { label: "TP2", price: signal.takeProfits.tp2, color: "#32a9a0" },
    { label: "TP3", price: signal.takeProfits.tp3, color: "#218c79" },
    { label: "TP4", price: signal.takeProfits.tp4, color: "#16715f" },
  ], [
    signal.zone.kind,
    signal.zone.lower,
    signal.zone.upper,
    entryPrice,
    signal.stopLoss,
    signal.takeProfits.tp1,
    signal.takeProfits.tp2,
    signal.takeProfits.tp3,
    signal.takeProfits.tp4,
  ]);

  useEffect(() => {
    try {
      window.localStorage.setItem("tradesight-v2-trade-chart-timeframe:" + signal.id, timeframe);
    } catch {
      // Keep the chart usable when device storage is unavailable.
    }
  }, [signal.id, timeframe]);

  useEffect(() => {
    const requestVersion = ++historyRequestVersion.current;
    setHistoryLoading(true);
    void marketEngine.loadHistory(signal.instrumentId, providerId, timeframe, 240)
      .catch(() => undefined)
      .finally(() => {
        if (historyRequestVersion.current === requestVersion) setHistoryLoading(false);
      });
    return () => {
      // Ignore history requests belonging to an older timeframe or closed chart.
      historyRequestVersion.current += 1;
    };
  }, [signal.instrumentId, providerId, timeframe]);

  const retryHistory = () => {
    const requestVersion = ++historyRequestVersion.current;
    setHistoryLoading(true);
    void marketEngine.loadHistory(signal.instrumentId, providerId, timeframe, 240)
      .catch(() => undefined)
      .finally(() => {
        if (historyRequestVersion.current === requestVersion) setHistoryLoading(false);
      });
  };

  return (
    <section className="surface demo-trade-chart-panel" aria-label={signal.instrumentId + " trade setup chart"}>
      <div className="demo-trade-chart-heading">
        <div>
          <span className="card-kicker">{contextLabel} · {signal.source}</span>
          <h3>{signal.instrumentId} · {signal.side} · {formatTimeframeLabel(signal.timeframe)} SETUP</h3>

        </div>
        <button type="button" className="demo-chart-close" onClick={onClose} aria-label="Close setup chart">✕</button>
      </div>

      <label className="chart-timeframe-select demo-trade-chart-timeframe">
        <span>TIMEFRAME</span>
        <select
          aria-label="Trade chart timeframe"
          value={timeframe}
          onChange={(event) => setTimeframe(event.target.value as SupportedTimeframe)}
        >
          {(["1m", "5m", "15m", "30m", "45m", "1h", "2h", "4h", "1d", "1w", "1M"] as const).map((item) => (
            <option key={item} value={item}>{formatTimeframeLabel(item)}</option>
          ))}
        </select>
        <i aria-hidden="true">⌄</i>
      </label>

      <PriceChart
        instrumentId={signal.instrumentId}
        timeframe={timeframe}
        providerId={providerId}
        levels={levels}
        historyLoading={historyLoading}
        onRetryHistory={retryHistory}
      />
    </section>
  );
}
