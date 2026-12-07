import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { demoTradingEngine } from "../domain/market-data/runtime";
import {
  DEMO_MAX_OPEN_POSITIONS,
  DEMO_MAX_RISK_PERCENT,
} from "../domain/trades/demo-trading";
import type { DemoPosition } from "../domain/trades/demo-trading";
import { calculateDemoTradePnl, calculateTodayDemoPnl } from "../domain/trades/demo-portfolio";
import TradeSetupChart from "./TradeSetupChart";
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
          {position.status === "OPEN" ? "OPEN" : position.closeReason === "MANUAL" ? "MANUALLY CLOSED" : position.closeReason === "TP4" ? "TP4 CLOSED" : position.closeReason === "TP3" ? "TP3 CLOSED" : "STOP LOSS"}
        </span>
      </div>
      <div className="demo-position-metrics">
        <div><small>ENTRY</small><b>{formatPrice(position.entryPrice, signal.instrumentId)}</b></div>
        <div><small>STOP LOSS</small><b>{formatPrice(position.stopLoss, signal.instrumentId)}</b></div>
        <div><small>RISK BUDGET</small><b>{formatNgn(position.riskAmount)}</b></div>
      </div>
      <div className="demo-target-progress">
        {(["TP1", "TP2", "TP3", "TP4"] as const).map((target) => (
          <span key={target} className={position.reachedTargets.includes(target) ? "reached" : ""}>
            {target} {position.reachedTargets.includes(target) ? "✓" : ""}
          </span>
        ))}
      </div>
      <div className="demo-position-foot">
        <span>{position.status === "OPEN"
          ? "Open R: " + (openR > 0 ? "+" : "") + openR.toFixed(2) + "R"
          : position.closeReason === "TP3" || position.closeReason === "TP4"
            ? "All targets reached"
            : position.closeReason === "MANUAL"
              ? "Manually exited"
              : "Remaining position stopped"}</span>
        <strong className={pnlClass}>{pnl > 0 ? "+" : ""}{formatNgn(pnl)}</strong>
      </div>
      {onOpen ? <div className="demo-position-view-hint">VIEW CURRENT CHART <span>↗</span></div> : null}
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
  const hydrationState = useSyncExternalStore(
    demoTradingEngine.subscribeHydration,
    demoTradingEngine.getHydrationState,
    demoTradingEngine.getHydrationState,
  );
  const hydrationError = demoTradingEngine.getHydrationError();
  const [startingBalance, setStartingBalance] = useState("300000");
  const [fundAmount, setFundAmount] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selectedPositionId, setSelectedPositionId] = useState<string | null>(null);
  const [riskDraft, setRiskDraft] = useState(account?.riskPercent ?? 1);
  const [riskDirty, setRiskDirty] = useState(false);

  useEffect(() => {
    if (!riskDirty && account) setRiskDraft(account.riskPercent);
  }, [account?.riskPercent, riskDirty]);

  const openPositions = useMemo(
    () => snapshot.positions.filter((position) => position.status === "OPEN"),
    [snapshot.positions],
  );
  const selectedPosition = useMemo(
    () => openPositions.find((position) => position.id === selectedPositionId) ?? null,
    [openPositions, selectedPositionId],
  );
  const unrealizedPnl = openPositions.reduce((sum, position) => sum + position.unrealizedPnl, 0);
  const equity = (account?.balance ?? 0) + unrealizedPnl;
  const netTradePnl = calculateDemoTradePnl(snapshot.positions);
  const todayPnl = calculateTodayDemoPnl(snapshot.positions);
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
          <p>Track simulated balance, open positions and results. Demo Auto Trading is controlled separately below this account.</p>
        </div>
        <span className="demo-account-chip">SIMULATED</span>
      </div>

      {hydrationState !== "READY" ? (
        <div className="demo-create-account demo-account-restore-state" role="status" aria-live="polite">
          {hydrationState === "ERROR" ? (
            <>
              <strong>Could not restore your existing demo account</strong>
              <p>{hydrationError || "Your saved demo data could not be loaded."} No new account has been created and existing records have not been overwritten.</p>
              <button
                className="primary-btn"
                type="button"
                disabled={busy}
                onClick={() => void runAction(
                  () => demoTradingEngine.hydrate(),
                  "Your saved demo account has been restored.",
                )}
              >
                {busy ? "Checking saved data…" : "Retry loading existing account"}
              </button>
            </>
          ) : (
            <>
              <strong>Restoring your demo account…</strong>
              <p>TradeSight is loading your saved balance and positions. Account creation is locked until this check is complete.</p>
            </>
          )}
        </div>
      ) : !account ? (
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
              "Demo account created. Configure Auto Trade in Settings.",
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
            <article><small>TODAY’S P&amp;L</small><strong className={todayPnl > 0 ? "is-positive" : todayPnl < 0 ? "is-negative" : ""}>{todayPnl > 0 ? "+" : ""}{formatNgn(todayPnl)}</strong></article>
            <article><small>NET TRADE P&amp;L</small><strong className={netTradePnl > 0 ? "is-positive" : netTradePnl < 0 ? "is-negative" : ""}>{netTradePnl > 0 ? "+" : ""}{formatNgn(netTradePnl)}</strong></article>
          </div>

          <div className="demo-controls">
            <div className="demo-control-row demo-risk-control">
              <div>
                <strong>Risk per trade <b>{riskDraft.toFixed(2)}%</b></strong>
                <small>Currently saved: {account.riskPercent.toFixed(2)}% · Hard maximum: 5%.</small>
              </div>
              <input
                aria-label="Demo risk per trade"
                type="range"
                min="0.25"
                max={DEMO_MAX_RISK_PERCENT}
                step="0.25"
                value={riskDraft}
                disabled={busy}
                onChange={(event) => {
                  setRiskDraft(Number(event.target.value));
                  setRiskDirty(true);
                  setError(null);
                  setMessage(null);
                }}
              />
              <button
                type="button"
                className="demo-risk-apply"
                disabled={busy || !riskDirty}
                onClick={() => void runAction(
                  async () => {
                    await demoTradingEngine.setRiskPercent(riskDraft);
                    setRiskDirty(false);
                  },
                  "Demo risk saved at " + riskDraft.toFixed(2) + "% per new trade.",
                )}
              >
                {busy ? "Saving…" : riskDirty ? "Apply " + riskDraft.toFixed(2) + "%" : "Risk saved"}
              </button>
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
            <div className="journal-history-heading"><div><span className="card-kicker">PAPER POSITIONS</span><h3>Open trades</h3></div><span>{openPositions.length} open</span></div>
            {openPositions.length ? (
              <div className="demo-position-list">
                {openPositions.map((position) => (
                  <div className="demo-position-action-group" key={position.id}>
                    <DemoPositionCard
                      position={position}
                      onOpen={() => setSelectedPositionId((current) => current === position.id ? null : position.id)}
                    />
                    <button type="button" className="secondary-btn" disabled={busy} onClick={() => void runAction(() => demoTradingEngine.closeTrade(position.id), "Demo trade exited at the latest simulated price.")}>Exit Trade</button>
                  </div>
                ))}
                {selectedPosition ? (
                  <TradeSetupChart
                    key={selectedPosition.id}
                    signal={selectedPosition.signal}
                    entryPrice={selectedPosition.entryPrice}
                    contextLabel="TRADE VIEW"
                    onClose={() => setSelectedPositionId(null)}
                  />
                ) : null}
              </div>
            ) : (
              <p className="journal-empty">No open demo positions. Open a validated setup from Signals by selecting “Take This Trade”.</p>
            )}
          </div>

        </>
      )}

      {message ? <p className="demo-message success" role="status">{message}</p> : null}
      {error ? <p className="demo-message error" role="alert">{error}</p> : null}
      <details className="demo-disclaimer-details">
        <summary>Demo account details</summary>
        <p className="demo-disclaimer">Simulation only; no broker orders are sent. Risk is capped at 5% per position and three positions can be open at once. New four-target positions close 0% at TP1, 0% at TP2, 50% at TP3 and the final 50% at TP4. Positions opened before this plan keep their original scale-out behaviour. Spread, commission, swap, slippage, contract-size and currency-conversion differences are not modeled. Auto Trade is controlled in Settings.</p>
      </details>
    </section>
  );
}
