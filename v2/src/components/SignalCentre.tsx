import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { analyzeTradingSignal, SIGNAL_TIMEFRAMES } from "../domain/signals/signal-engine";
import type { TradingSignal, SignalTimeframe } from "../domain/signals/signal-engine";
import { isSnapshotQuote } from "../domain/market-data/types";
import { isMarketSessionOpen } from "../domain/market-data/market-session";
import type { VisibleInstrumentSymbol } from "../domain/market-data/feed-preferences";
import { useVisibleInstrumentSymbols } from "../hooks/use-visible-instruments";
import { quoteStore, marketEngine, outcomeMonitor, signalScanner, demoTradingEngine } from "../domain/market-data/runtime";
import {
  getOutcomeNotificationPermission,
  requestOutcomeNotificationPermission,
} from "../domain/signals/notification-service";
import type { OutcomeMonitorSnapshot } from "../domain/signals/outcome-monitor";
import {
  getSetupHistoryOutcomeLabel,
  getSetupReachedTargets,
  isSetupActive,
  matchesSetupHistoryFilter,
  SETUP_HISTORY_FILTERS,
  type SetupHistoryFilter,
} from "../domain/signals/setup-history";
import {
  formatInstrumentPrice,
} from "../domain/market-data/instrument-price-format";
import type { SignalScannerSnapshot } from "../domain/signals/signal-scanner";
import TradeSetupChart from "./TradeSetupChart";
import {
  getLiveBrokerState,
  subscribeLiveBroker,
  submitLiveOrder,
  waitForLiveCommand,
} from "../domain/trades/live-execution";
import { useCanonicalQuote, useCandles } from "../hooks/use-market-data";
import {
  getNativeMarketMonitorStatus,
  isNativeMarketMonitorAvailable,
  startNativeMarketMonitor,
  stopNativeMarketMonitor,
  type MarketMonitorStatus,
} from "../native/market-monitor";

type Instrument = VisibleInstrumentSymbol;
const TIMEFRAMES: SignalTimeframe[] = [...SIGNAL_TIMEFRAMES];
const HISTORY_TIMEFRAMES: SignalTimeframe[] = [...SIGNAL_TIMEFRAMES];
const TIMEFRAME_SECONDS: Record<SignalTimeframe, number> = {
  "1m": 60, "5m": 300, "15m": 900, "30m": 1_800, "45m": 2_700,
  "1h": 3_600, "2h": 7_200, "4h": 14_400, "1d": 86_400,
  "1w": 604_800, "1M": 2_592_000,
};

function formatTimeframeLabel(timeframe: string): string {
  return timeframe.endsWith("m") ? timeframe : timeframe.toUpperCase();
}


function formatPrice(value: number, instrumentId: string): string {
  return formatInstrumentPrice(value, instrumentId);
}

function formatAge(ageMs: number | null): string {
  if (ageMs === null) return "—";
  if (ageMs < 1_000) return ageMs + " ms";
  return (ageMs / 1_000).toFixed(1) + " s";
}

function TrendPill({ label, value }: { label: string; value: string }) {
  const trend = value === "BULLISH" || value.startsWith("BUY_")
    ? "BULLISH"
    : value === "BEARISH" || value.startsWith("SELL_")
      ? "BEARISH"
      : value === "RANGE" ? "RANGE" : "—";
  const tone = trend === "BULLISH" ? "bullish" : trend === "BEARISH" ? "bearish" : "neutral";
  return (
    <div className="signal-trend-cell">
      <span>{label}</span>
      <b className={"trend-" + tone}>{trend}</b>
    </div>
  );
}

function SignalResultCard({ signal }: { signal: TradingSignal }) {

  return (
    <div className="signal-result-card">
      <div className="signal-result-top">
        <div>
          <span className="signal-result-kicker">VALIDATED OPPORTUNITY</span>
          <strong>{signal.instrumentId}</strong>
        </div>
        <span className={"signal-side signal-side-" + signal.side.toLowerCase()}>{signal.side}</span>
      </div>
      <div className="signal-entry-row">
        <div><small>ENTRY</small><b>{formatPrice(signal.entry, signal.instrumentId)}</b></div>
        <div><small>STOP LOSS</small><b className="signal-price-down">{formatPrice(signal.stopLoss, signal.instrumentId)}</b></div>
        <div><small>RULE ALIGNMENT</small><b>{signal.confidence}/100</b></div>
      </div>
      <div className="signal-target-grid">
        <div><small>TP1 · 1R</small><b>{formatPrice(signal.takeProfits.tp1, signal.instrumentId)}</b></div>
        <div><small>TP2 · 2R</small><b>{formatPrice(signal.takeProfits.tp2, signal.instrumentId)}</b></div>
        <div><small>TP3 · 3R</small><b>{formatPrice(signal.takeProfits.tp3, signal.instrumentId)}</b></div>
        <div><small>TP4 · 4R</small><b>{formatPrice(signal.takeProfits.tp4, signal.instrumentId)}</b></div>
      </div>
      <div className="signal-zone-summary">
        <small>{signal.zone.kind === "DEMAND_SUPPORT" ? "DEMAND / SUPPORT ZONE" : "SUPPLY / RESISTANCE ZONE"}</small>
        <strong>{formatPrice(signal.zone.lower, signal.instrumentId)} – {formatPrice(signal.zone.upper, signal.instrumentId)}</strong>
        <span>Zone strength {signal.zone.strengthScore}/100 · {signal.zone.touchCount} reactions</span>
      </div>
      <details className="signal-setup-details">
        <summary>Setup details</summary>
        <div className="signal-setup-details-content">
          <div className="signal-meta-row">
            <span>{formatTimeframeLabel(signal.timeframe)} execution</span>
            <span>{signal.structure}</span>
            <span>{signal.source}</span>
          </div>
          <div className="signal-reasoning">
            {signal.reasoning.map((reason) => <p key={reason}>{reason}</p>)}
          </div>
        </div>
      </details>
    </div>
  );
}

export default function SignalCentre() {
  const visibleInstrumentSymbols = useVisibleInstrumentSymbols();
  const [instrumentId, setInstrumentId] = useState<Instrument>(() => {
    try {
      const saved = window.localStorage.getItem("tradesight-v2-signal-instrument-v1");
      return saved && visibleInstrumentSymbols.includes(saved as Instrument)
        ? saved as Instrument
        : "XAUUSD";
    } catch {
      return "XAUUSD";
    }
  });
  const [clock, setClock] = useState(() => Date.now());
  const [, setHistoryState] = useState<"IDLE" | "LOADING" | "READY" | "CACHED" | "ERROR">("IDLE");
  const [, setHistoryMessage] = useState<string | null>(null);
  const [outcomeSnapshot, setOutcomeSnapshot] = useState<OutcomeMonitorSnapshot>(() => outcomeMonitor.getSnapshot());
  const [selectedActiveSetupId, setSelectedActiveSetupId] = useState<string | null>(null);
  const [historyFilter, setHistoryFilter] = useState<SetupHistoryFilter>("ALL");
  const [scannerSnapshot, setScannerSnapshot] = useState<SignalScannerSnapshot>(() => signalScanner.getSnapshot());
  const [demoAccountSnapshot, setDemoAccountSnapshot] = useState(() => demoTradingEngine.getSnapshot());
  const [tradeActionMessage, setTradeActionMessage] = useState<string | null>(null);
  const [liveTradeMessage, setLiveTradeMessage] = useState<string | null>(null);
  const [liveTradeBusyId, setLiveTradeBusyId] = useState<string | null>(null);
  const liveBrokerState = useSyncExternalStore(subscribeLiveBroker, getLiveBrokerState, getLiveBrokerState);
  const autoLiveAttempted = useRef(new Set<string>());
  const [notificationPermission, setNotificationPermission] = useState<"unknown" | "granted" | "denied" | "unsupported">("unknown");
  const [nativeMonitor, setNativeMonitor] = useState<MarketMonitorStatus>({
    running: false,
    startedAtMs: null,
    stopReason: null,
  });
  const [monitorBusy, setMonitorBusy] = useState(false);
  const [monitorMessage, setMonitorMessage] = useState<string | null>(null);

  useEffect(() => {
    if (!visibleInstrumentSymbols.includes(instrumentId)) {
      setInstrumentId("XAUUSD");
      return;
    }
    try {
      window.localStorage.setItem("tradesight-v2-signal-instrument-v1", instrumentId);
    } catch {
      // Keep signal scanning available when local storage is unavailable.
    }
  }, [instrumentId, visibleInstrumentSymbols]);

  useEffect(() => demoTradingEngine.subscribe(setDemoAccountSnapshot), []);

  const visibleSymbolSet = new Set<string>(visibleInstrumentSymbols);
  const visibleScannerRecords = scannerSnapshot.records.filter((record) =>
    visibleSymbolSet.has(record.instrumentId),
  );
  const openDemoSignalIds = new Set(
    demoAccountSnapshot.positions
      .filter((position) => position.status === "OPEN")
      .map((position) => position.signal.id),
  );
  const allSetupHistory = outcomeSnapshot.setups
    .filter((setup) =>
      visibleSymbolSet.has(setup.signal.instrumentId) &&
      !openDemoSignalIds.has(setup.signal.id),
    )
    .sort((left, right) => right.createdAt - left.createdAt);
  const filteredSetupHistory = allSetupHistory.filter((setup) =>
    matchesSetupHistoryFilter(setup, historyFilter),
  );
  const setupHistoryCounts = {
    ALL: allSetupHistory.length,
    ACTIVE: allSetupHistory.filter((setup) => matchesSetupHistoryFilter(setup, "ACTIVE")).length,
    VOID: allSetupHistory.filter((setup) => setup.status === "VOID").length,
    SL_HIT: allSetupHistory.filter((setup) => setup.status === "SL_HIT").length,
    TP_HIT: allSetupHistory.filter((setup) => matchesSetupHistoryFilter(setup, "TP_HIT")).length,
  };
  const activeSetups = outcomeSnapshot.setups
    .filter((setup) =>
      isSetupActive(setup) &&
      visibleSymbolSet.has(setup.signal.instrumentId) &&
      !openDemoSignalIds.has(setup.signal.id),
    )
    .slice(0, 2);
  const activeSetupCounts = activeSetups.reduce<Record<string, number>>((counts, setup) => {
    counts[setup.signal.instrumentId] = (counts[setup.signal.instrumentId] ?? 0) + 1;
    return counts;
  }, {});
  const activeSetupBreakdown = Object.entries(activeSetupCounts)
    .map(([symbol, count]) => symbol + " " + count)
    .join(" · ");
  const providerId = instrumentId === "BTCUSD" ? "Binance Spot" : "SiftingIO Market Data";
  const quoteSubscription = useCanonicalQuote(instrumentId);

  const candles1M = useCandles(instrumentId, "1M", providerId);
  const candles1w = useCandles(instrumentId, "1w", providerId);
  const candles1d = useCandles(instrumentId, "1d", providerId);
  const candles4h = useCandles(instrumentId, "4h", providerId);
  const candles2h = useCandles(instrumentId, "2h", providerId);
  const candles1h = useCandles(instrumentId, "1h", providerId);
  const candles45m = useCandles(instrumentId, "45m", providerId);
  const candles30m = useCandles(instrumentId, "30m", providerId);
  const candles15m = useCandles(instrumentId, "15m", providerId);
  const candles5m = useCandles(instrumentId, "5m", providerId);
  const candles1m = useCandles(instrumentId, "1m", providerId);

  // Re-evaluate quote freshness even when the upstream provider pauses briefly.
  useEffect(() => {
    const timer = window.setInterval(() => setClock(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    let active = true;
    setHistoryState("LOADING");
    setHistoryMessage(null);

    Promise.allSettled(
      HISTORY_TIMEFRAMES.map((timeframe) => marketEngine.loadHistory(instrumentId, providerId, timeframe, 240)),
    ).then((results) => {
      if (!active) return;
      const failures = results
        .map((result, index) => ({
          timeframe: HISTORY_TIMEFRAMES[index],
          result,
        }))
        .filter((item): item is { timeframe: SignalTimeframe; result: PromiseRejectedResult } =>
          item.result.status === "rejected",
        );
      const historyIssues = results
        .map((result, index) => {
          if (result.status !== "fulfilled") return null;
          const timeframe = HISTORY_TIMEFRAMES[index];
          const seconds = TIMEFRAME_SECONDS[timeframe];
          const completed = result.value.filter((candle) => {
            const date = new Date(candle.time * 1_000);
            const closeTime = timeframe === "1M"
              ? Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 1)
              : (candle.time + seconds) * 1_000;
            return candle.closed !== false && closeTime <= Date.now();
          });
          if (completed.length < 40) {
            return formatTimeframeLabel(timeframe) + " (" + completed.length + "/40 completed)";
          }
          const latest = completed[completed.length - 1];
          const latestDate = new Date(latest.time * 1_000);
          const latestCloseMs = timeframe === "1M"
            ? Date.UTC(latestDate.getUTCFullYear(), latestDate.getUTCMonth() + 1, 1)
            : (latest.time + seconds) * 1_000;
          const latestAgeMs = Date.now() - latestCloseMs;
          const freshnessLimitMs = timeframe === "1w"
            ? 10 * 24 * 60 * 60 * 1_000
            : timeframe === "1M" ? 45 * 24 * 60 * 60 * 1_000 : seconds * 2_000;
          return latestAgeMs > freshnessLimitMs
            ? formatTimeframeLabel(timeframe) + " candles delayed (" + formatAge(latestAgeMs) + ")"
            : null;
        })
        .filter((item): item is string => item !== null);

      if (failures.length === HISTORY_TIMEFRAMES.length) {
        setHistoryState("ERROR");
        setHistoryMessage(failures[0].result.reason instanceof Error
          ? failures[0].result.reason.message
          : "Historical candle requests failed.");
      } else if (failures.length > 0 || historyIssues.length > 0) {
        setHistoryState("CACHED");
        const failedLabels = failures.map((item) => formatTimeframeLabel(item.timeframe));
        const issues = [
          ...failedLabels.map((timeframe) => timeframe + " history request failed"),
          ...historyIssues,
        ];
        setHistoryMessage(
          "Signal history is incomplete: " + issues.join("; ") +
          ". The engine requires at least 40 completed candles on each required timeframe.",
        );
      } else {
        setHistoryState("READY");
        setHistoryMessage(null);
      }
    });

    return () => { active = false; };
  }, [instrumentId, providerId]);

  const quoteState = quoteStore.getSnapshot(instrumentId);
  const marketOpen = isMarketSessionOpen(instrumentId, clock);
  const analysisQuoteState = !marketOpen || isSnapshotQuote(quoteState.quote)
    ? { ...quoteState, freshness: "STALE" as const }
    : quoteState;
  const timeframeResults = useMemo(() => TIMEFRAMES.map((timeframe) => ({
    timeframe,
    result: analyzeTradingSignal({
      instrumentId,
      quoteState: analysisQuoteState,
      candles: {
        "1M": candles1M,
        "1w": candles1w,
        "1d": candles1d,
        "4h": candles4h,
        "2h": candles2h,
        "1h": candles1h,
        "45m": candles45m,
        "30m": candles30m,
        "15m": candles15m,
        "5m": candles5m,
        "1m": candles1m,
      },
      candleProvider: providerId,
      candlePriceBasis: quoteState.quote?.priceBasis ?? "last",
      nowMs: clock,
      targetTimeframe: timeframe,
    }),
  })), [instrumentId, quoteSubscription.version, quoteState.freshness, quoteState.quote?.provider, quoteState.quote?.transport, candles1M, candles1w, candles1d, candles4h, candles2h, candles1h, candles45m, candles30m, candles15m, candles5m, candles1m, providerId, clock]);

  const topScannerCandidates = marketOpen
    ? timeframeResults
        .filter(({ result: scanResult }) => Boolean(scanResult.candidate) && !scanResult.signal)
        .sort((a, b) => {
          const left = a.result.candidate!;
          const right = b.result.candidate!;
          return right.zone.strengthScore - left.zone.strengthScore ||
            right.zone.touchCount - left.zone.touchCount ||
            left.distanceAtr - right.distanceAtr ||
            TIMEFRAMES.indexOf(a.timeframe) - TIMEFRAMES.indexOf(b.timeframe);
        })
        .slice(0, 3)
    : [];

  const result = timeframeResults.find((item) => item.timeframe === "5m")?.result ?? timeframeResults[0].result;
  const selectedQuote = quoteState.quote;

  useEffect(() => outcomeMonitor.subscribe(setOutcomeSnapshot), []);
  useEffect(() => signalScanner.subscribe(setScannerSnapshot), []);

  useEffect(() => {
    const settings = liveBrokerState.settings;
    if (!settings?.execution_enabled || !settings.auto_trade_enabled || !settings.terminal_ready) return;
    for (const setup of activeSetups) {
      const signal = setup.signal;
      if (setup.triggeredAtMs == null || autoLiveAttempted.current.has(signal.id)) continue;
      if (clock - setup.triggeredAtMs > 60_000 || !isMarketSessionOpen(signal.instrumentId, clock)) continue;
      const quote = quoteStore.getSnapshot(signal.instrumentId);
      if (!quote.quote || quote.freshness === "STALE" || isSnapshotQuote(quote.quote)) continue;
      autoLiveAttempted.current.add(signal.id);
      setLiveTradeBusyId(signal.id);
      setLiveTradeMessage("Auto Trade submitted " + signal.instrumentId + " " + signal.side + " for broker confirmation…");
      void submitLiveOrder({
        symbol: signal.instrumentId,
        side: signal.side,
        timeframe: signal.timeframe,
        entry: signal.entry,
        stop_loss: signal.stopLoss,
        take_profits: [signal.takeProfits.tp1, signal.takeProfits.tp2, signal.takeProfits.tp3, signal.takeProfits.tp4],
        confidence: signal.confidence,
        setup_id: signal.id,
        idempotency_key: ("v2-auto:" + signal.id).replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 120),
        automatic: true,
      }).then(async (command) => {
        const result = await waitForLiveCommand(command.command_id);
        if (result?.status === "FILLED") {
          setLiveTradeMessage("Auto Trade confirmed by Exness MT5 · " + signal.instrumentId + " " + signal.side);
        } else if (result?.status === "REJECTED" || result?.status === "EXPIRED") {
          setLiveTradeMessage("Auto Trade was not executed: " + (result.result?.reason || result.status));
        } else {
          setLiveTradeMessage("Auto Trade is waiting for Exness MT5 confirmation. No fill is assumed.");
        }
      }).catch((error: unknown) => {
        setLiveTradeMessage(error instanceof Error ? error.message : "Automatic broker order was rejected.");
      }).finally(() => setLiveTradeBusyId(null));
    }
  }, [liveBrokerState.settings?.execution_enabled, liveBrokerState.settings?.auto_trade_enabled, liveBrokerState.settings?.terminal_ready, activeSetups, clock]);

  useEffect(() => {
    let active = true;
    void getOutcomeNotificationPermission().then((permission) => {
      if (active) setNotificationPermission(permission);
    });
    if (isNativeMarketMonitorAvailable()) {
      void getNativeMarketMonitorStatus().then((status) => {
        if (active) setNativeMonitor(status);
      });
    }
    return () => { active = false; };
  }, []);

  useEffect(() => {
    for (const item of timeframeResults) {
      if (item.result.signal) outcomeMonitor.register(item.result.signal);
    }
  }, [timeframeResults]);

  const toggleBackgroundMonitoring = async () => {
    setMonitorBusy(true);
    setMonitorMessage(null);
    try {
      if (nativeMonitor.running) {
        const status = await stopNativeMarketMonitor();
        setNativeMonitor(status);
        setMonitorMessage("Background monitoring session stopped.");
        return;
      }

      let permission = notificationPermission;
      if (permission !== "granted") {
        permission = await requestOutcomeNotificationPermission();
        setNotificationPermission(permission);
      }
      if (permission !== "granted") return;

      const requested = await startNativeMarketMonitor();
      setNativeMonitor(requested);
      setMonitorMessage("Android accepted the monitoring-session request. Confirm the persistent TradeSight notification appears in the notification shade.");
      window.setTimeout(() => {
        void getNativeMarketMonitorStatus().then(setNativeMonitor);
      }, 750);
    } catch (error) {
      console.error("TradeSight could not start Android background monitoring", error);
      setMonitorMessage(null);
    } finally {
      setMonitorBusy(false);
    }
  };

  const takeLiveSignal = async (signal: TradingSignal) => {
    if (!liveBrokerState.settings?.execution_enabled || !liveBrokerState.settings.terminal_ready) {
      setLiveTradeMessage("Connect and arm Exness MT5 in Settings before taking a live trade.");
      return;
    }
    setLiveTradeBusyId(signal.id);
    setLiveTradeMessage("Live order queued. Waiting for Exness MT5 confirmation…");
    try {
      const command = await submitLiveOrder({
        symbol: signal.instrumentId,
        side: signal.side,
        timeframe: signal.timeframe,
        entry: signal.entry,
        stop_loss: signal.stopLoss,
        take_profits: [signal.takeProfits.tp1, signal.takeProfits.tp2, signal.takeProfits.tp3, signal.takeProfits.tp4],
        confidence: signal.confidence,
        setup_id: signal.id,
        idempotency_key: ("v2-manual:" + signal.id).replace(/[^A-Za-z0-9._:-]/g, "").slice(0, 120),
        automatic: false,
      });
      const result = await waitForLiveCommand(command.command_id);
      if (result?.status === "FILLED") {
        setLiveTradeMessage("Exness confirmed the live " + signal.side + " on " + signal.instrumentId + ".");
      } else if (result?.status === "REJECTED" || result?.status === "EXPIRED") {
        setLiveTradeMessage("Order was not executed: " + (result.result?.reason || result.status));
      } else {
        setLiveTradeMessage("Order is still waiting for Exness MT5. No fill is assumed.");
      }
    } catch (error) {
      setLiveTradeMessage(error instanceof Error ? error.message : "Live order could not be submitted.");
    } finally {
      setLiveTradeBusyId(null);
    }
  };

  const recentEvents = outcomeSnapshot.events
    .filter((event) => event.instrumentId === instrumentId)
    .slice(0, 5);

  return (
    <article className="surface signals-panel signal-centre-panel">
      <div className="surface-heading">
        <div>
          <span className="card-kicker">TRADE OPPORTUNITIES · MULTI-TIMEFRAME</span>
          <h2>Signal centre</h2>
          <p>Validated setups first, followed by the three strongest zone opportunities across all 11 timeframes.</p>
        </div>
      </div>

      <div className="signal-instrument-row">
        <label htmlFor="signal-instrument">INSTRUMENT</label>
        <select id="signal-instrument" value={instrumentId} onChange={(event) => setInstrumentId(event.target.value as Instrument)}>
          {visibleInstrumentSymbols.map((symbol) => (
            <option key={symbol} value={symbol}>{symbol}</option>
          ))}
        </select>
      </div>

      <div className="signal-market-reference">
        <div>
          <small>CANONICAL MARKET PRICE</small>
          <strong>{selectedQuote ? formatPrice(selectedQuote.price, instrumentId) : "—"}</strong>
          <span>{selectedQuote ? selectedQuote.providerSymbol + " · " + selectedQuote.provider + " · " + formatAge(quoteState.quoteAgeMs) : "—"}</span>
        </div>
        <div className="signal-quote-time">
          <small>SOURCE TIMESTAMP</small>
          <strong>{selectedQuote ? new Date(selectedQuote.sourceTimeMs).toLocaleTimeString() : "—"}</strong>
          <span>{selectedQuote ? new Date(selectedQuote.sourceTimeMs).toLocaleDateString() : "No source time"}</span>
        </div>
      </div>

      <div className="signal-trend-grid">
        <TrendPill label="1M" value={result.diagnostics.trend1M} />
        <TrendPill label="1W" value={result.diagnostics.trend1w} />
        <TrendPill label="1D" value={result.diagnostics.trend1d} />
        <TrendPill label="4H" value={result.diagnostics.trend4h} />
      </div>

      <section className="outcome-history signal-active-setups" aria-label="Active validated setups">
        <div className="outcome-history-heading">
          <strong>Active validated setups</strong>
          <span>{activeSetups.length} tracked{activeSetupBreakdown ? " · " + activeSetupBreakdown : ""}</span>
        </div>
        {activeSetups.length === 0 ? (
          <p className="outcome-history-empty">
            No active setups right now. TradeSight adds a setup after a validated market tick, sufficient 1W/4H context, selected-timeframe history and a confirmed structure trigger.
          </p>
        ) : (
          <>
            <p className="signal-active-setup-explainer">
              These are validated opportunities being monitored, not broker orders or automatically opened trades. Counts are broken down by instrument.
            </p>
            <div className="signal-active-setup-list">
            {activeSetups.map((setup) => {
              const signal = setup.signal;
              const selected = selectedActiveSetupId === signal.id;
              return (
                <article className="signal-active-setup" key={signal.id}>
                  <button
                    type="button"
                    className="signal-active-setup-button"
                    aria-expanded={selected}
                    aria-label={"View " + signal.instrumentId + " " + signal.side + " active setup chart"}
                    onClick={() => setSelectedActiveSetupId((current) => current === signal.id ? null : signal.id)}
                  >
                    <SignalResultCard signal={signal} />
                    <span className="signal-active-setup-meta">
                      <span>{setup.triggeredAtMs == null ? "PENDING ENTRY" : "TRIGGERED · " + new Date(setup.triggeredAtMs).toLocaleTimeString()}</span>
                      <span>{setup.reachedTargets.length ? "Reached " + setup.reachedTargets.join(" · ") : "No targets reached yet"}</span>
                    </span>
                    <span className="signal-active-setup-chart-hint">
                      {selected ? "HIDE MARKET CHART" : "TAP TO VIEW MARKET CHART"} <b>↗</b>
                    </span>
                  </button>
                  {demoAccountSnapshot.account?.autoTrading ? (
                    <span className="signal-auto-trade-note">AUTO TRADE ON · eligible setups are handled automatically</span>
                  ) : (
                    <button
                      type="button"
                      className="primary-btn signal-take-trade"
                      disabled={!demoAccountSnapshot.account}
                      title={!demoAccountSnapshot.account ? "Create your demo account in Portfolio first." : undefined}
                      onClick={() => {
                        setTradeActionMessage(null);
                        void demoTradingEngine.takeTrade(signal, quoteStore.getSnapshot(signal.instrumentId))
                          .then(() => setTradeActionMessage("Demo trade opened."))
                          .catch((error: unknown) => setTradeActionMessage(
                            error instanceof Error ? error.message : "Demo trade could not be opened.",
                          ));
                      }}
                    >Take This Trade</button>
                  )}
                  {liveBrokerState.settings?.auto_trade_enabled ? (
                    <span className="signal-auto-trade-note">LIVE AUTO TRADE ON · eligible triggered setups are sent to Exness MT5</span>
                  ) : (
                    <button
                      type="button"
                      className="primary-btn signal-take-trade"
                      disabled={liveTradeBusyId !== null || !liveBrokerState.settings?.execution_enabled || !liveBrokerState.settings?.terminal_ready}
                      title={!liveBrokerState.connected ? "Connect Exness MT5 in Settings first." : !liveBrokerState.settings?.execution_enabled ? "Turn on Broker execution in Settings first." : undefined}
                      onClick={() => void takeLiveSignal(signal)}
                    >{liveTradeBusyId === signal.id ? "Sending to Exness…" : "Take Live Trade"}</button>
                  )}
                  {selected && selectedActiveSetupId === signal.id ? (
                    <TradeSetupChart
                      key={signal.id}
                      signal={signal}
                      contextLabel="ACTIVE VALIDATED SETUP"
                      onClose={() => setSelectedActiveSetupId(null)}
                    />
                  ) : null}
                </article>
              );
            })}
            </div>
          </>
        )}
      </section>

      {tradeActionMessage ? <p className="signal-action-message" role="status">{tradeActionMessage}</p> : null}
      {liveTradeMessage ? <p className="signal-action-message" role="status">{liveTradeMessage}</p> : null}

      <section className="signal-best-candidates" aria-label="Top zone opportunities">
        <div className="signal-best-candidates-heading">
          <div>
            <span>ZONE-FIRST SCANNER</span>
            <strong>Top zone opportunities</strong>
          </div>
          <span>{topScannerCandidates.length}/3 strongest</span>
        </div>
        {!marketOpen ? (
          <p className="signal-best-candidates-empty">Candidates appear during the instrument's trading session.</p>
        ) : topScannerCandidates.length === 0 ? (
          <p className="signal-best-candidates-empty">No developing zone opportunities right now.</p>
        ) : (
          <div className="signal-best-candidate-list">
            {topScannerCandidates.map(({ timeframe, result: scanResult }, index) => {
              const candidate = scanResult.candidate!;
              const zoneLabel = candidate.zone.kind === "DEMAND_SUPPORT"
                ? "DEMAND / SUPPORT"
                : "SUPPLY / RESISTANCE";
              return (
                <article
                  className={"signal-best-candidate-card " + candidate.side.toLowerCase()}
                  key={timeframe}
                >
                  <div className="signal-best-candidate-head">
                    <strong><span>#{index + 1}</span> {formatTimeframeLabel(timeframe)} · {candidate.side}</strong>
                    <span>{candidate.state}</span>
                  </div>
                  <b className="signal-best-candidate-zone">
                    {zoneLabel} · {formatPrice(candidate.zone.lower, instrumentId)} – {formatPrice(candidate.zone.upper, instrumentId)}
                  </b>
                  <div className="signal-best-candidate-grade">
                    <span>Zone strength {candidate.zone.strengthScore}/100</span>
                    <span>{candidate.zone.touchCount} reactions</span>
                    <span>{candidate.distanceAtr.toFixed(2)} ATR away</span>
                  </div>
                  <div className="signal-best-candidate-pending">
                    {candidate.pendingConditions.slice(0, 2).map((condition) => (
                      <p key={condition}>{condition}</p>
                    ))}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <details className="signal-full-timeframe-scan">
        <summary>View all 11 timeframe zone scans</summary>
        <div className="signal-full-timeframe-list">
          {timeframeResults.map(({ timeframe, result: scanResult }) => {
            const registeredSetup = scanResult.signal
              ? outcomeSnapshot.setups.find((setup) =>
                  isSetupActive(setup) && setup.signal.id === scanResult.signal?.id,
                )
              : undefined;
            const signal = registeredSetup?.signal ?? scanResult.signal;
            const candidate = scanResult.candidate;
            const direction = candidate?.side ?? signal?.side ?? null;
            const zone = candidate?.zone ?? signal?.zone;
            const zoneLabel = zone
              ? zone.kind === "DEMAND_SUPPORT" ? "DEMAND / SUPPORT" : "SUPPLY / RESISTANCE"
              : null;
            const zoneSummary = candidate
              ? zoneLabel + " · " +
                formatPrice(candidate.zone.lower, instrumentId) + " – " +
                formatPrice(candidate.zone.upper, instrumentId) + " · " +
                candidate.zone.strengthScore + "/100 · " + candidate.zone.touchCount + " reactions"
              : signal && zone
                ? zoneLabel + " · VALIDATED"
                : scanResult.diagnostics.zoneAnalysis?.pendingConditions?.[0] ??
                  "No developing zone opportunity.";
            return (
              <div className="signal-full-timeframe-row" key={timeframe}>
                <div>
                  <strong>{formatTimeframeLabel(timeframe)}</strong>
                  <span className={"signal-full-timeframe-status " + (
                    direction === "BUY" ? "buy" : direction === "SELL" ? "sell" : "neutral"
                  )}>
                    {!marketOpen ? "MARKET CLOSED" : candidate
                      ? candidate.state + " · " + candidate.side
                      : signal ? "VALIDATED" : "NO CANDIDATE"}
                  </span>
                </div>
                <small>{zoneSummary}</small>
              </div>
            );
          })}
        </div>
      </details>


      <section className="outcome-history signal-setup-history" aria-label="Setup history">
        <div className="outcome-history-heading">
          <div>
            <span className="card-kicker">PAST SETUPS · PRICE-TRACKED</span>
            <strong>Setup history</strong>
          </div>
          <span>{allSetupHistory.length} saved</span>
        </div>

        <div className="setup-history-filters" role="group" aria-label="Filter setup history">
          {SETUP_HISTORY_FILTERS.map((filter) => (
            <button
              key={filter.id}
              type="button"
              className={historyFilter === filter.id ? "selected" : ""}
              aria-pressed={historyFilter === filter.id}
              onClick={() => {
                setHistoryFilter(filter.id);
                setSelectedActiveSetupId(null);
              }}
            >
              {filter.label} <span>{setupHistoryCounts[filter.id]}</span>
            </button>
          ))}
        </div>

        {filteredSetupHistory.length === 0 ? (
          <p className="outcome-history-empty">
            {historyFilter === "ALL"
              ? "No saved setups yet. Confirmed setups will appear here automatically."
              : "No " + (historyFilter === "SL_HIT" ? "stop-loss" : historyFilter === "TP_HIT" ? "take-profit" : historyFilter.toLowerCase()) + " setups recorded yet."}
          </p>
        ) : (
          <div className="setup-history-list">
            {filteredSetupHistory.map((setup) => {
              const signal = setup.signal;
              const selected = selectedActiveSetupId === signal.id;
              const outcomeLabel = getSetupHistoryOutcomeLabel(setup);
              const reachedTargets = getSetupReachedTargets(setup);
              const highestTarget = reachedTargets.reduce((highest, target) =>
                Math.max(highest, Number(target.slice(2))), 0);
              const statusTone = setup.status === "VOID"
                ? "void"
                : setup.status === "SL_HIT"
                  ? "stop"
                  : highestTarget > 0
                    ? "target"
                    : "active";
              const historyTime = setup.closedAt ??
                (setup.reachedTargets.length > 0 ? setup.lastEvaluatedSourceTimeMs : setup.createdAt);
              return (
                <article className="setup-history-card" key={signal.id}>
                  <button
                    type="button"
                    className="setup-history-card-button"
                    aria-expanded={selected}
                    aria-label={"View " + signal.instrumentId + " " + signal.side + " setup history chart"}
                    onClick={() => setSelectedActiveSetupId((current) => current === signal.id ? null : signal.id)}
                  >
                    <div className="setup-history-card-heading">
                      <div className="setup-history-identity">
                        <strong>{signal.instrumentId}</strong>
                        <span className={"signal-side signal-side-" + signal.side.toLowerCase()}>{signal.side}</span>
                        <small>{formatTimeframeLabel(signal.timeframe)}</small>
                      </div>
                      <span className={"setup-history-status " + statusTone}>{outcomeLabel}</span>
                    </div>
                    <SignalResultCard signal={signal} />
                    <div className="setup-history-target-progress" aria-label="Take-profit progress">
                      {(["TP1", "TP2", "TP3", "TP4"] as const).map((target) => {
                        const reached = reachedTargets.includes(target);
                        return (
                          <span key={target} className={reached ? "hit" : "pending"}>
                            <b>{target}{reached ? " ✓" : ""}</b>
                            <small>{formatPrice(signal.takeProfits[target.toLowerCase() as "tp1" | "tp2" | "tp3" | "tp4"], signal.instrumentId)}</small>
                          </span>
                        );
                      })}
                    </div>
                    <div className="setup-history-card-footer">
                      <span>{new Date(historyTime).toLocaleString()}</span>
                      <span className="setup-history-chart-hint">
                        {selected ? "HIDE MARKET CHART" : "VIEW SETUP CHART"} <b>↗</b>
                      </span>
                    </div>
                    {setup.voidReason ? <small className="setup-history-void-reason">{setup.voidReason}</small> : null}
                  </button>
                  {selected ? (
                    <TradeSetupChart
                      key={signal.id}
                      signal={signal}
                      contextLabel="SETUP HISTORY"
                      onClose={() => setSelectedActiveSetupId(null)}
                    />
                  ) : null}
                </article>
              );
            })}
          </div>
        )}
      </section>

      <div className="background-monitor-controls">
        <div className="background-monitor-heading">
          <div>
            <strong>Android background monitoring</strong>
            <span>
              {nativeMonitor.running
                ? "Foreground session active since " + (nativeMonitor.startedAtMs ? new Date(nativeMonitor.startedAtMs).toLocaleTimeString() : "recently")
                : "Manage the Android background monitoring session."}
            </span>
          </div>
          <span className={"monitor-state " + (nativeMonitor.running ? "monitor-active" : "monitor-stopped")}>
            {nativeMonitor.running ? "ACTIVE" : "STOPPED"}
          </span>
        </div>
        <button
          type="button"
          className={nativeMonitor.running ? "monitor-stop-button" : "monitor-start-button"}
          onClick={toggleBackgroundMonitoring}
          disabled={monitorBusy || !isNativeMarketMonitorAvailable()}
        >
          {monitorBusy ? "Please wait…" : nativeMonitor.running ? "Stop background monitoring" : "Start background monitoring"}
        </button>
        {monitorMessage ? <p className="monitor-message" role="status">{monitorMessage}</p> : null}
      </div>

      <div className="outcome-history">
        <div className="outcome-history-heading">
          <strong>Recent setup events</strong>
          <span>{recentEvents.length} shown</span>
        </div>
        {recentEvents.length === 0 ? (
          <p className="outcome-history-empty">TP1, TP2, TP3, TP4 and Stop Loss events will appear here.</p>
        ) : (
          recentEvents.map((event) => (
            <div className="outcome-history-row" key={event.id}>
              <span className={"outcome-event-dot " + (event.milestone === "SL" ? "is-stop" : "is-target")} />
              <div>
                <strong>{event.instrumentId} · {event.milestone === "SL" ? "Stop Loss hit" : event.milestone + " reached"}</strong>
                <small>{event.side} · {new Date(event.sourceTimeMs).toLocaleString()} · {event.provider}</small>
              </div>
              <b>{formatPrice(event.observedPrice, event.instrumentId)}</b>
            </div>
          ))
        )}
      </div>

      <div className="signal-scan-audit">
        <div className="signal-scan-audit-head">
          <div>
            <strong>Background instrument scanner</strong>
            <span>Scans only during each instrument's trading session; BTCUSD runs 24/7</span>
          </div>
          <div className="signal-scan-totals">
            <b>{scannerSnapshot.totalScans} <small>SCANS</small></b>
            <b>{scannerSnapshot.totalSignals} <small>NEW SETUPS</small></b>
          </div>
        </div>
        {visibleScannerRecords.length === 0 ? (
          <div className="signal-scan-records" aria-hidden="true" />
        ) : (
          <div className="signal-scan-records">
            {visibleScannerRecords.slice(0, 10).map((record) => (
              <div className="signal-scan-record" key={record.instrumentId}>
                <div className="signal-scan-name">
                  <strong>{record.instrumentId}</strong>
                  <small>{record.provider} · {new Date(record.scannedAt).toLocaleTimeString()}</small>
                </div>
                <span className={"signal-scan-status " + (
                  !isMarketSessionOpen(record.instrumentId, clock) || record.status === "MARKET_CLOSED"
                    ? "market-closed"
                    : record.status === "WAITING_FOR_TICK"
                      ? "waiting-for-tick"
                      : record.status === "SIGNAL"
                        ? "has-signal"
                        : "no-signal"
                )}>
                  {!isMarketSessionOpen(record.instrumentId, clock) || record.status === "MARKET_CLOSED"
                    ? "MARKET CLOSED"
                    : record.status === "WAITING_FOR_TICK"
                      ? "WAITING FOR TICK"
                      : record.status === "SIGNAL"
                        ? "SETUP"
                        : "NO SETUP"}
                </span>
                <div className="signal-scan-detail">
                  {record.status === "SIGNAL"
                    ? record.signalId
                    : (record.timeframeResults.filter((item) => item.candidate).slice(0, 3).map((item) => {
                        const candidate = item.candidate!;
                        const zoneLabel = candidate.zone.kind === "DEMAND_SUPPORT" ? "DEMAND/SUPPORT" : "SUPPLY/RESISTANCE";
                        return formatTimeframeLabel(item.timeframe) + " " + candidate.state + " " +
                          candidate.side + " · " + zoneLabel + " " +
                          formatPrice(candidate.zone.lower, instrumentId) + "–" +
                          formatPrice(candidate.zone.upper, instrumentId);
                      }).join(" | ") || "No active zone candidate on the last scan")}
                </div>
                <span className="signal-scan-count">
                  {!isMarketSessionOpen(record.instrumentId, clock) || record.status === "MARKET_CLOSED"
                    ? record.scanCount + " scans"
                    : record.status === "WAITING_FOR_TICK"
                      ? record.scanCount + " scans"
                      : record.scanCount + " scans · " + record.generatedCount + " new"}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="signal-foot">
        <span><i /> SIGNAL ENGINE</span>
        <b>{timeframeResults.filter((item) => item.result.signal).length} VALIDATED TIMEFRAME SETUPS</b>
      </div>
    </article>
  );
}
