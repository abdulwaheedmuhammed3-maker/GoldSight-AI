import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { demoTradingEngine, marketEngine } from "../domain/market-data/runtime";
import { useCanonicalQuote } from "../hooks/use-market-data";
import { getQuoteDisplayFreshness } from "../domain/market-data/quote-store";
import {
  DEMO_MAX_OPEN_POSITIONS,
  DEMO_MAX_RISK_PERCENT,
} from "../domain/trades/demo-trading";
import type { DemoPosition } from "../domain/trades/demo-trading";
import type { SupportedTimeframe } from "../domain/market-data/market-data-engine";
import PriceChart, { type PriceChartLevel } from "./PriceChart";

function formatNgn(value: number): string {
  return new Intl.NumberFormat("en-NG", {
    style: "currency",
    currency: "NGN",
    maximumFractionDigits: 2,
  }).format(value);
}

function formatPrice(value: number, digits = 5): string {
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: Math.min(digits, 2),
    maximumFractionDigits: Math.min(Math.max(digits, 2), 8),
  }).format(value);
}

function DemoPositionChart({
  position,
  onClose,
}: {
  position: DemoPosition;
  onClose: () => void;
}) {
  const signal = position.signal;
  const [timeframe, setTimeframe] = useState<SupportedTimeframe>(signal.timeframe);
  const [historyMessage, setHistoryMessage] = useState<string | null>(null);
  const providerId = signal.source;
  const quote = useCanonicalQuote(signal.instrumentId);
  const matchingQuote = quote.quote?.provider === providerId ? quote.quote : null;
  const quoteStatus = matchingQuote ? getQuoteDisplayFreshness(quote) : "OFFLINE";
  const digits = signal.instrumentId === "BTCUSD" || signal.instrumentId === "XAUUSD" ? 2 : 5;

  const levels = useMemo<readonly PriceChartLevel[]>(() => [
    { label: "ENTRY", price: position.entryPrice, color: "#8b83f6" },
    { label: "STOP LOSS", price: position.stopLoss, color: "#f06b78" },
    { label: "TP1", price: position.takeProfits.tp1, color: "#41bb93" },
    { label: "TP2", price: position.takeProfits.tp2, color: "#32a9a0" },
    { label: "TP3", price: position.takeProfits.tp3, color: "#218c79" },
  ], [
    position.entryPrice,
    position.stopLoss,
    position.takeProfits.tp1,
    position.takeProfits.tp2,
    position.takeProfits.tp3,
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
    <section className="surface demo-trade-chart-panel" aria-label={signal.instrumentId + " open trade chart"}>
      <div className="demo-trade-chart-heading">
        <div>
          <span className="card-kicker">LIVE TRADE VIEW · {signal.source}</span>
          <h3>{signal.instrumentId} · {signal.side} · {signal.timeframe.toUpperCase()} SETUP</h3>
          <p>{matchingQuote
            ? quoteStatus + " price · " + formatPrice(matchingQuote.price, digits) + " · " + new Date(matchingQuote.sourceTimeMs).toLocaleTimeString()
            : "Waiting for a matching live quote from " + providerId + ". Cached candles may still be shown."}</p>
        </div>
        <button type="button" className="demo-chart-close" onClick={onClose} aria-label="Close trade chart">✕</button>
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
        The chart uses {providerId} candles. Entry is the simulated fill price; the other horizontal lines show the exact locked trade levels. The purple live-price line appears only when the matching provider quote is available.
      </p>
    </section>
  );
}

function DemoPositionCard({
  position,
  onOpen,
}: {
  position: DemoPosition;
  onOpen?: () => void;
}) {
  const signal = position.signal;
  const pnl = position.status === "OPEN"
    ? position.realizedPnl + position.unrealizedPnl
    : position.realizedPnl;
  const pnlClass = pnl > 0 ? "is-positive" : pnl < 0 ? "is-negative" : "";
  const riskDistance = Math.abs(position.entryPrice - position.stopLoss);
  const openR = riskDistance > 0
    ? ((position.lastMarkPrice - position.entryPrice) * (signal.side === "BUY" ? 1 : -1)) / riskDistance
    : 0;

  const card = (
    <article className="demo-position-card">
      <div className="demo-position-head">
        <div>
          <strong>{signal.instrumentId}</strong>
          <span className={signal.side === "BUY" ? "demo-side-buy" : "demo-side-sell"}>
            {signal.side} · {signal.timeframe.toUpperCase()}
          </span>
        </div>
        <span className={position.status === "OPEN" ? "demo-state-open" : "demo-state-closed"}>
          {position.status === "OPEN" ? "OPEN" : position.closeReason === "TP3" ? "TP3 CLOSED" : "STOP LOSS"}
        </span>
      </div>
      <div className="demo-position-metrics">
        <div><small>ENTRY</small><b>{formatPrice(position.entryPrice, signal.instrumentId === "BTCUSD" || signal.instrumentId === "XAUUSD" ? 2 : 5)}</b></div>
        <div><small>STOP LOSS</small><b>{formatPrice(position.stopLoss, signal.instrumentId === "BTCUSD" || signal.instrumentId === "XAUUSD" ? 2 : 5)}</b></div>
        <div><small>RISK BUDGET</small><b>{formatNgn(position.riskAmount)}</b></div>
      </div>
      <div className="demo-target-progress">
        {(["TP1", "TP2", "TP3"] as const).map((target) => (
          <span key={target} className={position.reachedTargets.includes(target) ? "reached" : ""}>
            {target} {position.reachedTargets.includes(target) ? "✓" : ""}
          </span>
        ))}
      </div>
      <div className="demo-position-foot">
        <span>{position.status === "OPEN" ? "Open R: " + (openR > 0 ? "+" : "") + openR.toFixed(2) + "R" : position.closeReason === "TP3" ? "All targets reached" : "Remaining risk stopped"}</span>
        <strong className={pnlClass}>{pnl > 0 ? "+" : ""}{formatNgn(pnl)}</strong>
      </div>
      {onOpen ? <div className="demo-position-view-hint">TAP TO VIEW LIVE CHART <span>↗</span></div> : null}
    </article>
  );

  return onOpen ? (
    <button
      type="button"
      className="demo-position-card-button"
      onClick={onOpen}
      aria-label={"View " + signal.instrumentId + " " + signal.side + " trade chart"}
    >
      {card}
    </button>
  ) : card;
}

export default function DemoAccountPanel() {
  const snapshot = useSyncExternalStore(
    demoTradingEngine.subscribe,
    demoTradingEngine.getSnapshot,
    demoTradingEngine.getSnapshot,
  );
  const account = snapshot.account;
  const [startingBalance, setStartingBalance] = useState("300000");
  const [fundAmount, setFundAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selectedPositionId, setSelectedPositionId] = useState<string | null>(null);

  const openPositions = useMemo(
    () => snapshot.positions.filter((position) => position.status === "OPEN"),
    [snapshot.positions],
  );
  const selectedPosition = useMemo(
    () => openPositions.find((position) => position.id === selectedPositionId) ?? null,
    [openPositions, selectedPositionId],
  );
  const closedPositions = useMemo(
    () => snapshot.positions.filter((position) => position.status === "CLOSED").slice(0, 6),
    [snapshot.positions],
  );
  const unrealizedPnl = openPositions.reduce((sum, position) => sum + position.unrealizedPnl, 0);
  const equity = (account?.balance ?? 0) + unrealizedPnl;
  const totalRisk = openPositions.reduce((sum, position) => sum + position.riskAmount * position.remainingFraction, 0);
  const availableSlots = DEMO_MAX_OPEN_POSITIONS - openPositions.length;

  const runAction = async (action: () => Promise<void>, success: string) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      await action();
      setMessage(success);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "The demo account action failed.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="surface demo-account-panel">
      <div className="surface-heading">
        <div>
          <span className="card-kicker">PAPER TRADING · NO BROKER ORDERS</span>
          <h2>Demo account</h2>
          <p>Automatic practice trades from newly validated TradeSight signals and fresh live prices.</p>
        </div>
        <span className="demo-account-chip">SIMULATED</span>
      </div>

      {!account ? (
        <div className="demo-create-account">
          <div>
            <strong>Create your demo balance</strong>
            <p>Choose any starting amount. This account is independent of your broker balance and uses NGN for simulated P&amp;L.</p>
          </div>
          <label htmlFor="demo-starting-balance">Starting balance (NGN)</label>
          <input
            id="demo-starting-balance"
            className="demo-amount-input"
            type="number"
            min="0.01"
            step="any"
            inputMode="decimal"
            value={startingBalance}
            onChange={(event) => setStartingBalance(event.target.value)}
            placeholder="Enter any amount"
          />
          <button
            className="primary-btn"
            type="button"
            disabled={busy || !Number.isFinite(Number(startingBalance)) || Number(startingBalance) <= 0}
            onClick={() => void runAction(
              () => demoTradingEngine.createAccount(Number(startingBalance)),
              "Demo account created. Automatic demo trading is enabled.",
            )}
          >
            {busy ? "Creating…" : "Create demo account"}
          </button>
          <div className="demo-rules-strip">
            <span>MAX RISK / TRADE <b>5%</b></span>
            <span>MAX OPEN POSITIONS <b>3</b></span>
          </div>
        </div>
      ) : (
        <>
          <div className="demo-account-balance-grid">
            <article className="demo-balance-main">
              <small>ACCOUNT EQUITY</small>
              <strong>{formatNgn(equity)}</strong>
              <span>Cash {formatNgn(account.balance)} · Floating {unrealizedPnl >= 0 ? "+" : ""}{formatNgn(unrealizedPnl)}</span>
            </article>
            <article><small>STARTING BALANCE</small><strong>{formatNgn(account.startingBalance)}</strong></article>
            <article><small>NET P&amp;L</small><strong className={(equity - account.startingBalance) > 0 ? "is-positive" : (equity - account.startingBalance) < 0 ? "is-negative" : ""}>{(equity - account.startingBalance) > 0 ? "+" : ""}{formatNgn(equity - account.startingBalance)}</strong></article>
          </div>

          <div className="demo-controls">
            <div className="demo-control-row">
              <div><strong>Automatic demo trading</strong><small>Only newly validated setups with a fresh live tick can open positions.</small></div>
              <button
                type="button"
                className={account.autoTrading ? "demo-toggle enabled" : "demo-toggle"}
                aria-pressed={account.autoTrading}
                disabled={busy}
                onClick={() => void runAction(
                  () => demoTradingEngine.setAutoTrading(!account.autoTrading),
                  account.autoTrading ? "Automatic demo trading paused." : "Automatic demo trading enabled.",
                )}
              >
                {account.autoTrading ? "ON" : "OFF"}
              </button>
            </div>
            <div className="demo-control-row demo-risk-control">
              <div><strong>Risk per trade <b>{account.riskPercent.toFixed(2)}%</b></strong><small>Hard maximum: 5% of the balance when the trade opens.</small></div>
              <input
                aria-label="Demo risk per trade"
                type="range"
                min="0.25"
                max={DEMO_MAX_RISK_PERCENT}
                step="0.25"
                value={account.riskPercent}
                disabled={busy}
                onChange={(event) => {
                  const value = Number(event.target.value);
                  void runAction(
                    () => demoTradingEngine.setRiskPercent(value),
                    "Demo risk updated to " + value.toFixed(2) + "% per trade.",
                  );
                }}
              />
            </div>
            <div className="demo-control-row">
              <div><strong>Add funds</strong><small>Add any positive amount to your simulated cash balance.</small></div>
              <div className="demo-add-funds">
                <input
                  aria-label="Amount to add to demo account"
                  type="number"
                  min="0.01"
                  step="any"
                  inputMode="decimal"
                  value={fundAmount}
                  onChange={(event) => setFundAmount(event.target.value)}
                  placeholder="Amount (NGN)"
                />
                <button
                  type="button"
                  disabled={busy || !Number.isFinite(Number(fundAmount)) || Number(fundAmount) <= 0}
                  onClick={() => void runAction(
                    async () => {
                      await demoTradingEngine.addFunds(Number(fundAmount));
                      setFundAmount("");
                    },
                    "Funds added to the demo account.",
                  )}
                >Add</button>
              </div>
            </div>
          </div>

          <div className="demo-capacity">
            <div><strong>Open demo positions</strong><b>{openPositions.length}/{DEMO_MAX_OPEN_POSITIONS}</b></div>
            <div className="demo-capacity-track"><span style={{ width: (openPositions.length / DEMO_MAX_OPEN_POSITIONS * 100) + "%" }} /></div>
            <small>{availableSlots} slot{availableSlots === 1 ? "" : "s"} available · {formatNgn(totalRisk)} remaining risk currently open</small>
          </div>

          <div className="demo-ledger-section">
            <div className="journal-history-heading"><div><span className="card-kicker">LIVE PAPER POSITIONS</span><h3>Open trades</h3></div><span>{openPositions.length} open</span></div>
            {openPositions.length ? (
              <div className="demo-position-list">
                {openPositions.map((position) => (
                  <DemoPositionCard
                    key={position.id}
                    position={position}
                    onOpen={() => setSelectedPositionId((current) => current === position.id ? null : position.id)}
                  />
                ))}
                {selectedPosition ? (
                  <DemoPositionChart
                    key={selectedPosition.id}
                    position={selectedPosition}
                    onClose={() => setSelectedPositionId(null)}
                  />
                ) : null}
              </div>
            ) : (
              <p className="journal-empty">No open demo positions. When auto trading is ON, TradeSight waits for a fresh, validated setup on a subscribed instrument.</p>
            )}
          </div>

          <div className="demo-ledger-section">
            <div className="journal-history-heading"><div><span className="card-kicker">RECENT RESULTS</span><h3>Closed trades</h3></div><span>{snapshot.positions.filter((position) => position.status === "CLOSED").length} closed</span></div>
            {closedPositions.length ? (
              <div className="demo-position-list">{closedPositions.map((position) => <DemoPositionCard key={position.id} position={position} />)}</div>
            ) : <p className="journal-empty">Closed demo positions will appear here after TP3 or Stop Loss.</p>}
          </div>
        </>
      )}

      {message ? <p className="demo-message success" role="status">{message}</p> : null}
      {error ? <p className="demo-message error" role="alert">{error}</p> : null}
      <p className="demo-disclaimer">
        Simulation only. No broker orders are sent. Risk is capped at 5% per position and three positions can be open at once; a single instrument cannot be stacked across multiple timeframes. Targets are simulated as one-third exits at 1R, 2R and 3R. Spread, commission, swap, slippage, contract-size and currency-conversion differences are not modeled. Auto trading requires TradeSight to be running and receiving fresh live WebSocket ticks.
      </p>
    </section>
  );
}
