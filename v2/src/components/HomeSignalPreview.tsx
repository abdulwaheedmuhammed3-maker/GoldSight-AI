import { useEffect, useMemo, useState } from "react";
import { outcomeMonitor } from "../domain/market-data/runtime";
import type { OutcomeMonitorSnapshot } from "../domain/signals/outcome-monitor";
import { useVisibleInstrumentSymbols } from "../hooks/use-visible-instruments";

const TWO_DIGIT_INSTRUMENTS = new Set([
  "BTCUSD", "XAUUSD", "XPTUSD", "XPDUSD", "XALUSD", "XCUUSD",
  "XNIUSD", "XPBUSD", "XZNUSD", "WTIUSD", "UKOUSD",
]);
const THREE_DIGIT_INSTRUMENTS = new Set(["XAGUSD", "NATGAS"]);

function formatPrice(value: number, instrumentId: string): string {
  const digits = TWO_DIGIT_INSTRUMENTS.has(instrumentId)
    ? 2
    : THREE_DIGIT_INSTRUMENTS.has(instrumentId)
      ? 3
      : 5;
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

export default function HomeSignalPreview({ onOpenSignals }: { onOpenSignals: () => void }) {
  const visibleInstrumentSymbols = useVisibleInstrumentSymbols();
  const [snapshot, setSnapshot] = useState<OutcomeMonitorSnapshot>(() => outcomeMonitor.getSnapshot());
  const visibleSymbolSet = useMemo(
    () => new Set<string>(visibleInstrumentSymbols),
    [visibleInstrumentSymbols],
  );

  useEffect(() => outcomeMonitor.subscribe(setSnapshot), []);

  const activeSetups = useMemo(
    () => snapshot.setups.filter((setup) =>
      setup.status === "ACTIVE" && visibleSymbolSet.has(setup.signal.instrumentId),
    ),
    [snapshot.setups, visibleSymbolSet],
  );

  return (
    <article className="surface home-signal-preview">
      <div className="surface-heading home-signal-preview-heading">
        <div>
          <span className="card-kicker">VALIDATED OPPORTUNITIES</span>
          <h2>Active setups</h2>
          <p>Recent confirmed opportunities across your selected instruments.</p>
        </div>
        <button className="text-action" type="button" onClick={onOpenSignals}>
          All signals <span>↗</span>
        </button>
      </div>

      <div className="home-signal-preview-count">
        {activeSetups.length} active {activeSetups.length === 1 ? "setup" : "setups"}
      </div>

      {activeSetups.length === 0 ? (
        <p className="home-signal-preview-empty">No active validated setups right now.</p>
      ) : (
        <div className="home-signal-preview-list">
          {activeSetups.slice(0, 3).map((setup) => {
            const signal = setup.signal;
            return (
              <article className="home-signal-preview-card" key={signal.id}>
                <div className="home-signal-preview-top">
                  <div className="home-signal-preview-identity">
                    <strong>{signal.instrumentId}</strong>
                    <span className={"signal-side signal-side-" + signal.side.toLowerCase()}>{signal.side}</span>
                  </div>
                  <span className="home-signal-preview-time">
                    {signal.timeframe.toUpperCase()} · {new Date(setup.createdAt).toLocaleTimeString([], {
                      hour: "2-digit",
                      minute: "2-digit",
                    })}
                  </span>
                </div>
                <div className="home-signal-preview-prices">
                  <div><small>ENTRY</small><b>{formatPrice(signal.entry, signal.instrumentId)}</b></div>
                  <div><small>STOP LOSS</small><b className="signal-price-down">{formatPrice(signal.stopLoss, signal.instrumentId)}</b></div>
                  <div><small>TP1</small><b>{formatPrice(signal.takeProfits.tp1, signal.instrumentId)}</b></div>
                </div>
              </article>
            );
          })}
        </div>
      )}

      <button className="home-signal-preview-action" type="button" onClick={onOpenSignals}>
        Open signal centre <span>↗</span>
      </button>
    </article>
  );
}
