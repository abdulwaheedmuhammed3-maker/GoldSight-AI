import { useEffect, useState, useSyncExternalStore } from "react";
import {
  closeLivePosition,
  getLiveBrokerState,
  getLivePositionHistory,
  subscribeLiveBroker,
  waitForLiveCommand,
  type LiveBrokerPosition,
  type LivePositionPoint,
} from "../domain/trades/live-execution";

function sparkPath(points: LivePositionPoint[]): string {
  if (points.length < 2) return "";
  const prices = points.map((point) => point.price_current);
  const low = Math.min(...prices);
  const high = Math.max(...prices);
  const range = high - low || 1;
  return prices.map((price, index) => {
    const x = 2 + index * 96 / Math.max(1, prices.length - 1);
    const y = 27 - (price - low) * 23 / range;
    return (index === 0 ? "M" : "L") + x.toFixed(1) + " " + y.toFixed(1);
  }).join(" ");
}

export default function LiveBrokerPositions() {
  const state = useSyncExternalStore(subscribeLiveBroker, getLiveBrokerState, getLiveBrokerState);
  const positions = state.snapshot?.position_items || [];
  const [history, setHistory] = useState<Record<string, LivePositionPoint[]>>({});
  const [busyTicket, setBusyTicket] = useState<string | null>(null);
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!positions.length) {
      setHistory({});
      return;
    }
    let active = true;
    const load = async () => {
      const entries = await Promise.all(positions.map(async (position) => {
        const ticket = String(position.ticket || "");
        if (!ticket) return [ticket, []] as const;
        try {
          return [ticket, await getLivePositionHistory(ticket)] as const;
        } catch {
          return [ticket, []] as const;
        }
      }));
      if (active) setHistory(Object.fromEntries(entries.filter(([ticket]) => ticket)));
    };
    void load();
    const timer = window.setInterval(() => { void load(); }, 10_000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [positions.map((position) => position.ticket).join(",")]);

  const close = async (position: LiveBrokerPosition) => {
    if (!position.ticket) return;
    setBusyTicket(position.ticket);
    setMessage("Close request queued. Waiting for Exness MT5…");
    try {
      const command = await closeLivePosition(position);
      const result = await waitForLiveCommand(command.command_id);
      if (result?.status === "FILLED") setMessage("Exness confirmed the close. The final result will appear when the terminal updates.");
      else if (result?.status === "REJECTED" || result?.status === "EXPIRED") setMessage("Close was not completed: " + (result.result?.reason || result.status));
      else setMessage("Close is still awaiting broker confirmation. No position is marked closed yet.");
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "Could not request a close.");
    } finally {
      setBusyTicket(null);
    }
  };

  const totalPnl = positions.reduce((sum, position) => sum + (position.profit || 0) + (position.swap || 0), 0);
  return (
    <section className="live-broker-positions surface" aria-label="Exness live positions">
      <div className="section-heading">
        <div><span className="eyebrow">EXNESS MT5 · LIVE POSITIONS</span><h2>Open broker positions</h2>
          <p>Actual open positions, floating P/L and price movement from your paired MT5 terminal.</p></div>
        <span className="execution-state is-connected">{positions.length} OPEN</span>
      </div>
      <div className="live-broker-summary">
        <div><small>ACCOUNT</small><strong>{state.snapshot?.account_type || "—"}</strong></div>
        <div><small>BROKER</small><strong>{state.snapshot?.broker || "—"}</strong></div>
        <div><small>FLOATING P/L</small><strong className={totalPnl >= 0 ? "is-positive" : "is-negative"}>
          {(state.snapshot?.account_currency || "") + " " + totalPnl.toFixed(2)}
        </strong></div>
      </div>
      {!state.connected ? <p className="journal-empty">Connect Exness MT5 in Settings to view live positions here.</p> :
        !positions.length ? <p className="journal-empty">No open Exness positions. Trades opened from TradeSight appear here after MT5 confirms the fill.</p> :
        <div className="live-broker-position-list">
          {positions.map((position, index) => {
            const ticket = String(position.ticket || index);
            const pnl = (position.profit || 0) + (position.swap || 0);
            const points = history[ticket] || [];
            const hitTargets = new Set(position.reached_targets || []);
            return (
              <article className="live-broker-position" key={ticket}>
                <header><strong>{position.symbol} · {position.type}</strong><span>{position.volume ?? "—"} lots</span></header>
                <div className="live-broker-price-grid">
                  <div><small>ENTRY</small><b>{position.price_open ?? "—"}</b></div>
                  <div><small>CURRENT PRICE</small><b>{position.price_current ?? "—"}</b></div>
                  <div><small>STOP LOSS</small><b>{position.stop_loss ?? "—"}</b></div>
                  <div><small>FINAL TARGET</small><b>{position.take_profit ?? "—"}</b></div>
                </div>
                <div className="live-broker-chart">
                  <svg viewBox="0 0 100 30" role="img" aria-label={(position.symbol || "Position") + " price movement"}>
                    <path d={sparkPath(points)} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                  <span>{points.length ? points.length + " broker price samples" : "Waiting for chart samples…"}</span>
                </div>
                <div className="live-broker-targets">
                  {[1, 2, 3].map((target) => <span key={target} className={hitTargets.has(target) ? "hit" : ""}>TP{target} {position.trade_targets?.[target - 1] ?? "—"}{hitTargets.has(target) ? " ✓" : ""}</span>)}
                </div>
                <footer>
                  <div><small>FLOATING P/L</small><strong className={pnl >= 0 ? "is-positive" : "is-negative"}>
                    {(state.snapshot?.account_currency || "") + " " + pnl.toFixed(2)}
                  </strong></div>
                  {state.settings?.server_execution_available && state.settings?.terminal_ready ? <button type="button" className="secondary-btn" disabled={busyTicket !== null} onClick={() => void close(position)}>
                    {busyTicket === ticket ? "Closing…" : "Close position"}
                  </button> : null}
                </footer>
              </article>
            );
          })}
        </div>}
      {message ? <p className="execution-feedback" role="status">{message}</p> : null}
      <p className="muted">P/L and chart updates depend on the Exness terminal connection. A close request is not treated as complete until MT5 confirms it.</p>
    </section>
  );
}
