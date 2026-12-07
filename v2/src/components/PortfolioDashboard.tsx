import { useMemo, useState, useSyncExternalStore } from "react";
import { demoTradingEngine } from "../domain/market-data/runtime";
import {
  getDemoTradeResultR,
  selectClosedDemoPositions,
  summarizeDemoTrades,
} from "../domain/trades/demo-portfolio";
import { useVisibleInstrumentSymbols } from "../hooks/use-visible-instruments";
import DemoAccountPanel from "./DemoAccountPanel";
import DemoExecutionSettings from "./DemoExecutionSettings";
import BrokerExecutionSettings from "./BrokerExecutionSettings";
import LiveBrokerPositions from "./LiveBrokerPositions";
import { formatInstrumentPrice } from "../domain/market-data/instrument-price-format";

function formatNgn(value: number): string {
  return new Intl.NumberFormat("en-NG", {
    style: "currency",
    currency: "NGN",
    maximumFractionDigits: 2,
  }).format(value);
}

function formatPrice(value: number, instrumentId: string): string {
  return formatInstrumentPrice(value, instrumentId);
}

function formatDate(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return "—";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(value);
}

function closeReasonLabel(reason: "TP4" | "TP3" | "SL" | "MANUAL" | null): string {
  switch (reason) {
    case "TP4": return "TAKE PROFIT 4";
    case "TP3": return "TAKE PROFIT 3";
    case "SL": return "STOP LOSS";
    case "MANUAL": return "MANUAL EXIT";
    default: return "CLOSED";
  }
}

export default function PortfolioDashboard() {
  const visibleInstrumentSymbols = useVisibleInstrumentSymbols();
  const visibleInstrumentSet = useMemo(
    () => new Set<string>(visibleInstrumentSymbols),
    [visibleInstrumentSymbols],
  );
  const snapshot = useSyncExternalStore(
    demoTradingEngine.subscribe,
    demoTradingEngine.getSnapshot,
    demoTradingEngine.getSnapshot,
  );
  const [instrumentFilter, setInstrumentFilter] = useState("ALL");

  const closedPositions = useMemo(
    () => selectClosedDemoPositions(
      snapshot.positions,
      instrumentFilter === "ALL"
        ? visibleInstrumentSet
        : new Set([instrumentFilter]),
    ),
    [snapshot.positions, instrumentFilter, visibleInstrumentSet],
  );

  const stats = useMemo(
    () => summarizeDemoTrades(closedPositions),
    [closedPositions],
  );

  const instrumentBreakdown = useMemo(() => {
    const grouped = new Map<string, { count: number; wins: number; netPnl: number }>();
    for (const position of closedPositions) {
      const symbol = position.signal.instrumentId;
      const current = grouped.get(symbol) ?? { count: 0, wins: 0, netPnl: 0 };
      current.count += 1;
      current.netPnl += position.realizedPnl;
      if (position.realizedPnl > 0) current.wins += 1;
      grouped.set(symbol, current);
    }
    return [...grouped.entries()]
      .map(([symbol, value]) => ({ symbol, ...value }))
      .sort((a, b) => b.netPnl - a.netPnl);
  }, [closedPositions]);

  return (
    <div className="portfolio-dashboard">
      <BrokerExecutionSettings />
      <LiveBrokerPositions />
      <DemoAccountPanel />
      <DemoExecutionSettings />

      <section className="portfolio-intro surface">
        <div>
          <span className="card-kicker">DEMO TRADE PERFORMANCE</span>
          <h2>Your trading statistics</h2>
          <p>Automatically calculated from positions opened and closed by your V2 demo account. No manual trade entries.</p>
        </div>
        <span className="portfolio-r-unit">REALIZED P&amp;L · NGN / R</span>
      </section>

      <section className="portfolio-stat-grid">
        <article className="portfolio-stat-card surface">
          <small>COMPLETED DEMO TRADES</small>
          <strong>{stats.count}</strong>
          <span>Positions closed by TP, SL or exit</span>
        </article>
        <article className="portfolio-stat-card surface">
          <small>WIN RATE</small>
          <strong>{stats.count ? stats.winRate.toFixed(1) + "%" : "—"}</strong>
          <span>Winning ÷ completed demo trades</span>
        </article>
        <article className="portfolio-stat-card surface">
          <small>NET REALIZED P&amp;L</small>
          <strong className={stats.netPnl > 0 ? "is-positive" : stats.netPnl < 0 ? "is-negative" : ""}>
            {stats.count ? (stats.netPnl > 0 ? "+" : "") + formatNgn(stats.netPnl) : "—"}
          </strong>
          <span>Closed-position results only</span>
        </article>
        <article className="portfolio-stat-card surface">
          <small>AVERAGE RESULT</small>
          <strong>{stats.count ? (stats.averageR > 0 ? "+" : "") + stats.averageR.toFixed(2) + "R" : "—"}</strong>
          <span>Average realized R per trade</span>
        </article>
      </section>

      <section className="portfolio-detail-grid">
        <article className="surface portfolio-detail-card">
          <div className="journal-history-heading">
            <div><span className="card-kicker">RISK PERFORMANCE</span><h2>Trade quality</h2></div>
          </div>
          <div className="portfolio-metric-row">
            <span>Profit factor</span>
            <strong>{stats.profitFactor === null ? "∞" : stats.count ? stats.profitFactor.toFixed(2) : "—"}</strong>
          </div>
          <div className="portfolio-metric-row">
            <span>Best trade</span>
            <strong className="is-positive">{stats.bestR === null ? "—" : "+" + stats.bestR.toFixed(2) + "R"}</strong>
          </div>
          <div className="portfolio-metric-row">
            <span>Worst trade</span>
            <strong className="is-negative">{stats.worstR === null ? "—" : stats.worstR.toFixed(2) + "R"}</strong>
          </div>
          <details className="portfolio-disclaimer-details">
            <summary>Performance calculation details</summary>
            <p className="portfolio-disclaimer">Every result comes from the demo engine's realized P&amp;L divided by its original risk amount. Open positions and floating P&amp;L are excluded until the position closes. This is simulated NGN performance, not broker cash P&amp;L.</p>
          </details>
        </article>

        <article className="surface portfolio-detail-card">
          <div className="journal-history-heading">
            <div><span className="card-kicker">INSTRUMENTS</span><h2>By market</h2></div>
          </div>
          {instrumentBreakdown.length ? instrumentBreakdown.map((item) => (
            <div className="portfolio-instrument-row" key={item.symbol}>
              <div>
                <strong>{item.symbol}</strong>
                <small>{item.count} completed · {item.count ? (item.wins / item.count * 100).toFixed(0) : 0}% wins</small>
              </div>
              <b className={item.netPnl > 0 ? "is-positive" : item.netPnl < 0 ? "is-negative" : ""}>
                {item.netPnl > 0 ? "+" : ""}{formatNgn(item.netPnl)}
              </b>
            </div>
          )) : <p className="journal-empty">Instrument performance will appear after a demo position closes.</p>}
        </article>
      </section>

      <section className="journal-history-panel surface">
        <div className="journal-history-heading">
          <div>
            <span className="card-kicker">AUTOMATIC DEMO RECORDS</span>
            <h2>Trade history</h2>
          </div>
          <label className="journal-history-filter">
            <span>INSTRUMENT</span>
            <select
              id="demo-trade-history-filter"
              aria-label="Filter demo trade history by instrument"
              value={instrumentFilter}
              onChange={(event) => setInstrumentFilter(event.target.value)}
            >
              <option value="ALL">All instruments</option>
              {visibleInstrumentSymbols.map((symbol) => <option key={symbol} value={symbol}>{symbol}</option>)}
            </select>
          </label>
        </div>

        {closedPositions.length === 0 ? (
          <div className="journal-empty-state">
            <span>▤</span>
            <strong>{snapshot.account ? "No completed demo trades yet" : "Create your demo account to begin"}</strong>
            <p>{snapshot.account
              ? "Every demo position closed by Take Profit, Stop Loss or Exit Trade will appear here automatically."
              : "Once the demo account is active, trades taken from validated setups will be recorded here when they close."}</p>
          </div>
        ) : (
          <div className="journal-record-list">
            {closedPositions.map((position) => {
              const resultR = getDemoTradeResultR(position);
              const resultClass = position.realizedPnl > 0 ? "is-positive" : position.realizedPnl < 0 ? "is-negative" : "";
              const outcomeClass = position.realizedPnl > 0 ? "outcome-win" : position.realizedPnl < 0 ? "outcome-loss" : "outcome-breakeven";
              const reason = closeReasonLabel(position.closeReason);
              return (
                <article className="journal-record" key={position.id}>
                  <div className="journal-record-main">
                    <div className="journal-record-title">
                      <strong>{position.signal.instrumentId}</strong>
                      <span className={position.signal.side === "BUY" ? "journal-side-buy" : "journal-side-sell"}>{position.signal.side}</span>
                      <small>{position.signal.timeframe.toUpperCase()}</small>
                    </div>
                    <p>{formatDate(position.openedAtMs)} → {formatDate(position.closedAtMs)}</p>
                    <p className="journal-record-notes">
                      Entry {formatPrice(position.entryPrice, position.signal.instrumentId)}
                      {" · "}Exit {formatPrice(position.exitPrice ?? position.lastMarkPrice, position.signal.instrumentId)}
                      {" · "}SL {formatPrice(position.stopLoss, position.signal.instrumentId)}
                      {" · "}Targets {position.reachedTargets.length ? position.reachedTargets.join(", ") : "none"}
                    </p>
                  </div>
                  <div className="journal-record-result">
                    <strong className={resultClass}>
                      {position.realizedPnl > 0 ? "+" : ""}{formatNgn(position.realizedPnl)}
                    </strong>
                    <span className={"journal-outcome " + outcomeClass}>{reason}</span>
                    <small className={resultClass}>{resultR > 0 ? "+" : ""}{resultR.toFixed(2)}R</small>
                  </div>
                </article>
              );
            })}
          </div>
        )}
        <p className="journal-storage-note">
          {closedPositions.length} completed demo trade{closedPositions.length === 1 ? "" : "s"} shown. History updates automatically as the demo account closes trades.
        </p>
      </section>
    </div>
  );
}
