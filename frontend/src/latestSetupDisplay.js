import { marketHasActionableSetup } from "./marketDisplayState.js";

const EXECUTION_TIMEFRAMES = [
  "1M", "1w", "1d", "4h", "2h", "1h", "45m", "30m", "15m", "5m", "1m",
];

const UNRESOLVED_SETUP_STATUSES = new Set([
  "DETECTED",
  "ACTIVE",
  "TP1_HIT",
  "TP2_HIT",
  "TP3_HIT",
]);
const TERMINAL_SETUP_STATUSES = new Set(["TP4_HIT", "SL_HIT", "VOID", "EXPIRED"]);

function timestampOf(value) {
  if (typeof value === "number" && Number.isFinite(value)) {
    return value > 10_000_000_000 ? value : value * 1000;
  }
  const parsed = Date.parse(String(value ?? ""));
  return Number.isFinite(parsed) ? parsed : 0;
}

function historySignal(item) {
  const side = String(item.side ?? "").toUpperCase();
  const timeframe = item.tf ?? item.timeframe ?? "15m";
  const targets = Array.isArray(item.take_profits) ? item.take_profits.map(Number).filter(Number.isFinite) : [];
  return {
    status: side,
    side,
    timeframe,
    signal_time: item.candleTime || item.signal_time || item.time || null,
    signal_fresh: true,
    entry: item.entry,
    stop_loss: item.stop_loss,
    take_profits: targets,
    rr: Array.isArray(item.rr) ? item.rr : null,
    confidence: item.confidence,
    confidence_label: item.confidence_label,
    reasons: Array.isArray(item.reasons) ? item.reasons : [],
    invalidation: item.invalidation || "This confirmed setup remains tracked until TP4, Stop Loss or invalidation.",
    trend: item.trend || "UNKNOWN",
    trade_type: item.trade_type || "TECHNICAL TRADE",
    entry_style: item.entry_style,
    supply_demand_context: item.supply_demand_context || null,
    support_resistance_context: item.support_resistance_context || null,
    retained_from_history: true,
    lifecycle_status: String(item.status || "DETECTED").toUpperCase(),
  };
}

/**
 * Select the newest confirmed V1 setup. Live scan results win on an equal
 * timestamp; otherwise an unresolved device-local history record survives
 * transient quote/feed refreshes that temporarily remove the live snapshot.
 */
export function selectLatestSetupForUi({
  symbol,
  allTf = {},
  history = [],
  marketClosed = false,
  emptySignal,
}) {
  const wantedSymbol = String(symbol ?? "").toUpperCase();
  const candidates = [];

  if (!marketClosed) {
    EXECUTION_TIMEFRAMES.forEach((timeframe, priority) => {
      const market = allTf[timeframe];
      const signal = market?.signal;
      const side = String(signal?.status || signal?.side || "").toUpperCase();
      if (
        !marketHasActionableSetup(market) ||
        !signal ||
        (side !== "BUY" && side !== "SELL")
      ) return;

      const signalTime = timestampOf(signal.signal_time);
      const signalTimeframe = signal.timeframe || timeframe;
      const alreadyTerminal = history.some(item =>
        String(item?.symbol ?? "").toUpperCase() === wantedSymbol &&
        String(item?.side ?? "").toUpperCase() === side &&
        String(item?.tf ?? item?.timeframe ?? "") === String(signalTimeframe) &&
        TERMINAL_SETUP_STATUSES.has(String(item?.status ?? "").toUpperCase()) &&
        timestampOf(item?.candleTime || item?.signal_time || item?.time) === signalTime
      );
      if (alreadyTerminal) return;

      candidates.push({
        signal,
        timeframe: signalTimeframe,
        timestamp: signalTime,
        sourcePriority: 1,
        priority,
      });
    });
  }

  history.forEach((item, priority) => {
    const side = String(item?.side ?? "").toUpperCase();
    const status = String(item?.status || "DETECTED").toUpperCase();
    const targets = Array.isArray(item?.take_profits) ? item.take_profits : [];
    if (
      String(item?.symbol ?? "").toUpperCase() !== wantedSymbol ||
      (side !== "BUY" && side !== "SELL") ||
      !UNRESOLVED_SETUP_STATUSES.has(status) ||
      !Number.isFinite(Number(item.entry)) ||
      Number(item.entry) <= 0 ||
      !Number.isFinite(Number(item.stop_loss)) ||
      Number(item.stop_loss) <= 0 ||
      targets.length < 4 ||
      !targets.slice(0, 4).every(value => Number.isFinite(Number(value)) && Number(value) > 0)
    ) return;

    const timeframe = item.tf ?? item.timeframe ?? "15m";
    candidates.push({
      signal: historySignal(item),
      timeframe,
      timestamp: timestampOf(item.candleTime || item.signal_time || item.time),
      sourcePriority: 0,
      priority,
    });
  });

  candidates.sort((a, b) =>
    b.timestamp - a.timestamp ||
    b.sourcePriority - a.sourcePriority ||
    a.priority - b.priority
  );
  const latest = candidates[0];
  if (latest) return { signal: latest.signal, timeframe: latest.timeframe };

  return {
    signal: {
      ...emptySignal,
      signal_fresh: !marketClosed,
      trend: "UNKNOWN",
      reasons: [
        marketClosed
          ? `${wantedSymbol} market is closed. Existing unresolved setups remain available from device history.`
          : `No confirmed setup across the 11 chart and setup timeframes.`,
      ],
    },
    timeframe: null,
  };
}
