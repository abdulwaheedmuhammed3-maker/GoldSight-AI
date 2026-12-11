import { API_BASE_URL, getActiveWorkspaceId } from "./authClient";
import { v1DeviceData, type LocalDemoAccount, type LocalSetupRecord, type LocalTradeRecord } from "./deviceDataStore";
import { assessDemoExecutionReadiness } from "./demoExecutionState.js";
import { isSupportedPaperDemoQuoteType } from "./demoExecutionState.js";
import { classifyUnenteredDemoOutcome } from "./demoExecutionState.js";
import { sameMarketProviderFamily } from "./marketChartConsistency.js";

type Quote = { symbol?: string; status?: string; price?: number; bid?: number; ask?: number; spread?: number; updated_at?: string; provider?: string; quote_type?: string };
const now = () => Date.now();
const accountKey = () => getActiveWorkspaceId() || "";

function emitLocalAlert(title: string, body: string, type = "TRADE"): void {
  if (typeof window === "undefined") return;
  try {
    const preferences = JSON.parse(window.localStorage.getItem("tradesight-push-preferences") || "{}");
    if (preferences.setups !== true) return;
    window.dispatchEvent(new CustomEvent("tradesight-local-alert", {
      detail: { title, body, type },
    }));
  } catch {
    // A notification preference read must never interrupt trade accounting.
  }
}

function fail(message: string): never { throw new Error(message); }
function round(value: number): number { return Math.round((value + Number.EPSILON) * 100) / 100; }
function signalKey(symbol: string, timeframe: string, side: string, candleTime: string): string {
  return [symbol.toUpperCase(), timeframe, side.toUpperCase(), candleTime].join(":");
}
function stableId(key: string): number {
  let hash = 2166136261;
  for (let index = 0; index < key.length; index += 1) {
    hash ^= key.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return (hash >>> 0) || 1;
}
function targetsFrom(value: unknown): number[] {
  if (Array.isArray(value)) return value.map(Number).filter(item => Number.isFinite(item) && item > 0).slice(0, 4);
  if (typeof value === "string") {
    try { return targetsFrom(JSON.parse(value)); } catch { return []; }
  }
  if (value && typeof value === "object") {
    const item = value as Record<string, unknown>;
    return ["tp1","tp2","tp3","tp4"].map(key => Number(item[key])).filter(item => Number.isFinite(item) && item > 0);
  }
  return [];
}
function getQuoteAge(quote: Quote): number {
  const stamp = Date.parse(String(quote.updated_at || ""));
  return Number.isFinite(stamp) ? now() - stamp : Number.POSITIVE_INFINITY;
}
function executablePrice(side: string, quote: Quote): number | null {
  const value = side === "BUY" ? quote.ask : quote.bid;
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
}
function executableExitPrice(side: string, quote: Quote): number | null {
  const value = side === "BUY" ? quote.bid : quote.ask;
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
}
function getFloating(trade: LocalTradeRecord, quote: Quote | null): number {
  if (!quote || quote.status !== "LIVE" || getQuoteAge(quote) > (String(trade.symbol) === "BTCUSD" ? 5_000 : 30_000)) return 0;
  const price = executableExitPrice(String(trade.side), quote);
  if (price === null) return 0;
  const entry = Number(trade.entry), stop = Number(trade.stop_loss);
  const risk = Math.abs(entry - stop);
  if (!(risk > 0)) return 0;
  const direction = trade.side === "BUY" ? 1 : -1;
  const rMultiple = ((price - entry) * direction) / risk;
  const remaining = Number(trade.remaining_fraction ?? 1);
  return round(Number(trade.risk_amount) * rMultiple * remaining);
}

async function requireAccount(): Promise<LocalDemoAccount> {
  const workspaceId = accountKey();
  if (!workspaceId) fail("Select a local workspace first.");
  const account = await v1DeviceData.getAccount(workspaceId);
  if (!account) fail("No demo account exists in this workspace. Create a new local workspace.");
  return account;
}
async function listSetups(): Promise<LocalSetupRecord[]> {
  const workspaceId = accountKey();
  return workspaceId ? v1DeviceData.listSetups(workspaceId) : [];
}
async function latestQuote(symbol: string): Promise<Quote | null> {
  return v1DeviceData.getMeta<Quote>("quote:" + symbol.toUpperCase());
}
async function saveQuote(symbol: string, quote: Quote): Promise<void> {
  if (quote.status !== "LIVE" || typeof quote.price !== "number" || !Number.isFinite(quote.price)) return;
  await v1DeviceData.saveMeta("quote:" + symbol.toUpperCase(), { ...quote, symbol: symbol.toUpperCase() });
  await evaluateOpenTrades(symbol.toUpperCase(), quote);
  await evaluateSetups(symbol.toUpperCase(), quote);
}

async function evaluateOpenTrades(symbol: string, quote: Quote): Promise<void> {
  if (quote.status !== "LIVE" || getQuoteAge(quote) > (symbol === "BTCUSD" ? 5_000 : 30_000)) return;
  const workspaceId = accountKey();
  const account = await v1DeviceData.getAccount(workspaceId);
  if (!account) return;
  const trades = (await v1DeviceData.listTrades(workspaceId)).filter(item => item.status === "OPEN" && String(item.symbol).toUpperCase() === symbol);
  let balance = account.balance;
  let balanceChanged = false;
  for (const original of trades) {
    if (original.provider && quote.provider && original.provider !== quote.provider) continue;
    const mark = executableExitPrice(String(original.side), quote);
    if (mark === null) continue;
    const entry = Number(original.entry), stop = Number(original.stop_loss), riskDistance = Math.abs(entry - stop);
    if (!(riskDistance > 0)) continue;
    const direction = original.side === "BUY" ? 1 : -1;
    let remaining = Number(original.remaining_fraction ?? 1);
    let partialPnl = Number(original.partial_pnl ?? 0);
    const events = Array.isArray(original.tp_events) ? [...original.tp_events] : [];
    const reached = new Set<number>(Array.isArray(original.targets_hit) ? original.targets_hit.map(Number) : []);
    const levels = targetsFrom(original.target_levels || original.take_profits);
    const stamp = quote.updated_at || new Date().toISOString();
    const stopHit = direction > 0 ? mark <= stop : mark >= stop;
    let status = "OPEN", closeReason = "", pnl = Number(original.pnl ?? 0), closedAt: string | null = null;
    if (stopHit) {
      const loss = -Number(original.risk_amount) * remaining;
      partialPnl += loss;
      balance += loss;
      remaining = 0;
      status = "CLOSED";
      closeReason = "SL";
      pnl = partialPnl;
      closedAt = stamp;
      events.push({ event_type: "SL", price: stop, pnl: round(loss), occurred_at: stamp });
      emitLocalAlert(symbol + " Stop Loss hit", "The local demo position was closed at its saved Stop Loss.", "TRADE");
      balanceChanged = true;
    } else {
      for (let index = 0; index < levels.length; index += 1) {
        const levelNumber = index + 1;
        if (reached.has(levelNumber)) continue;
        const target = levels[index];
        const hit = direction > 0 ? mark >= target : mark <= target;
        if (!hit) break;
        reached.add(levelNumber);
        events.push({ event_type: "TP" + levelNumber, price: target, pnl: 0, occurred_at: stamp });
        emitLocalAlert(symbol + " TP" + levelNumber + " hit", "The local demo position reached its saved take-profit level.", "TRADE");
        if (levelNumber === 3 || levelNumber === 4) {
          const fraction = levelNumber === 3 ? Math.min(0.5, remaining) : remaining;
          const rMultiple = levelNumber;
          const realised = Number(original.risk_amount) * rMultiple * fraction;
          partialPnl += realised;
          balance += realised;
          remaining = round(remaining - fraction);
          events[events.length - 1] = { event_type: "TP" + levelNumber, price: target, pnl: round(realised), occurred_at: stamp };
          balanceChanged = true;
          if (remaining <= 0) {
            status = "CLOSED";
            closeReason = "TP4";
            pnl = partialPnl;
            closedAt = stamp;
            break;
          }
        }
      }
    }
    await v1DeviceData.saveTrade({
      ...original,
      status,
      mark_price: mark,
      floating_pnl: getFloating({ ...original, remaining_fraction: remaining } as LocalTradeRecord, quote),
      partial_pnl: round(partialPnl),
      pnl: status === "CLOSED" ? round(pnl) : null,
      remaining_fraction: remaining,
      targets_hit: [...reached],
      tp1_done: reached.has(1), tp2_done: reached.has(2), tp3_done: reached.has(3), tp4_done: reached.has(4),
      tp_events: events,
      close_reason: closeReason || original.close_reason || null,
      closed_at: closedAt,
      last_quote_at: stamp,
      updatedAt: now(),
    } as LocalTradeRecord);
  }
  if (balanceChanged) await v1DeviceData.saveAccount({ ...account, balance: round(balance), updatedAt: now() });
}

function dispatchLocalDemoUpdated(detail: Record<string, unknown> = {}): void {
  if (typeof window === "undefined") return;
  window.dispatchEvent(new CustomEvent("tradesight-local-demo-updated", { detail }));
}

async function saveDemoExecutionState(
  setup: LocalSetupRecord,
  state: string,
  reason: string,
  quote: Quote,
): Promise<LocalSetupRecord> {
  const nextReason = reason || null;
  if (
    String(setup.demoExecutionStatus || "NOT_EVALUATED").toUpperCase() === state &&
    (setup.demoExecutionReason || null) === nextReason
  ) return setup;

  const updated: LocalSetupRecord = {
    ...setup,
    demoExecutionStatus: state,
    demoExecutionReason: nextReason,
    demoExecutionUpdatedAt: quote.updated_at || new Date().toISOString(),
    updatedAt: now(),
  };
  await v1DeviceData.saveSetup(updated);
  dispatchLocalDemoUpdated({
    symbol: String(setup.symbol || "").toUpperCase(),
    setupId: setup.id,
    executionStatus: state,
  });
  return updated;
}

const setupEvaluationInFlight = new Map<string, Promise<void>>()

async function evaluateSetups(symbol: string, quote: Quote): Promise<void> {
  const workspaceId = accountKey()
  if (!workspaceId) return
  const key = workspaceId + ":" + symbol.toUpperCase()
  if (setupEvaluationInFlight.has(key)) return
  const pending = runEvaluateSetups(symbol, quote)
  setupEvaluationInFlight.set(key, pending)
  try {
    await pending
  } finally {
    if (setupEvaluationInFlight.get(key) === pending) setupEvaluationInFlight.delete(key)
  }
}

async function runEvaluateSetups(symbol: string, quote: Quote): Promise<void> {
  const workspaceId = accountKey();
  if (!workspaceId) return;

  const normalizedSymbol = symbol.toUpperCase();
  const setups = (await v1DeviceData.listSetups(workspaceId))
    .filter(item => String(item.symbol).toUpperCase() === normalizedSymbol);
  if (!setups.length) return;

  const [account, trades] = await Promise.all([
    v1DeviceData.getAccount(workspaceId),
    v1DeviceData.listTrades(workspaceId),
  ]);
  const maximumQuoteAge = normalizedSymbol === "BTCUSD" ? 5_000 : 30_000;
  const quoteAge = getQuoteAge(quote);
  const quoteFresh = quote.status === "LIVE" &&
    typeof quote.price === "number" &&
    Number.isFinite(quote.price) &&
    quote.price > 0 &&
    Number.isFinite(quoteAge) &&
    quoteAge >= -5_000 &&
    quoteAge <= maximumQuoteAge;

  for (const original of setups) {
    let setup = original;
    let status = String(setup.status || "DETECTED").toUpperCase();
    if (!["DETECTED", "ACTIVE", "TP1_HIT", "TP2_HIT", "TP3_HIT"].includes(status)) continue;

    const side = String(setup.side).toUpperCase();
    if (side !== "BUY" && side !== "SELL") continue;

    const matchingTrade = trades.find(trade => trade.signalKey === setup.signalKey);
    const hasExecutionRecord = Boolean(matchingTrade);

    // Recover a trade that committed successfully if the companion setup
    // update was interrupted; this prevents a duplicate auto-entry attempt.
    const recordedEntry = Boolean(setup.enteredAt || setup.entered_at);
    if (matchingTrade && !recordedEntry) {
      setup = {
        ...setup,
        status: status === "DETECTED" ? "ACTIVE" : status,
        enteredAt: matchingTrade.opened_at || new Date().toISOString(),
        entered_at: matchingTrade.opened_at || new Date().toISOString(),
        demoExecutionStatus: "OPENED",
        demoExecutionReason: "A saved local demo position exists for this setup and is being monitored.",
        demoExecutionUpdatedAt: matchingTrade.opened_at || new Date().toISOString(),
        updatedAt: now(),
      } as LocalSetupRecord;
      status = String(setup.status || "ACTIVE").toUpperCase();
      await v1DeviceData.saveSetup(setup);
    }

    // Older V1 builds stamped enteredAt before a demo position had actually
    // opened. Recover those phantom entries instead of monitoring them as trades.
    const hasRecordedEntry = Boolean(setup.enteredAt || setup.entered_at);
    if (hasRecordedEntry && !hasExecutionRecord &&
        String(setup.demoExecutionStatus || "").toUpperCase() !== "OPENED") {
      setup = {
        ...setup,
        status: "DETECTED",
        enteredAt: null,
        entered_at: null,
        targetsHit: [],
        reachedTarget: null,
        reached_target: null,
        outcomeAt: null,
        outcomePrice: null,
        updatedAt: now(),
      } as LocalSetupRecord;
      status = "DETECTED";
      await v1DeviceData.saveSetup(setup);
    }

    const entered = Boolean(setup.enteredAt || setup.entered_at);
    if (!quoteFresh) {
      if (!entered) {
        await saveDemoExecutionState(
          setup,
          "WAITING_FOR_LIVE_QUOTE",
          "No sufficiently fresh live quote is available. V1 will retry when a verified quote arrives.",
          quote,
        );
      }
      continue;
    }

    const setupProvider = typeof setup.provider === "string" ? setup.provider : ""
    const quoteProvider = typeof quote.provider === "string" ? quote.provider : ""
    const providerMatches = !setupProvider || !quoteProvider ||
      setupProvider === quoteProvider ||
      sameMarketProviderFamily(quoteProvider, setupProvider)
    if (!providerMatches) {
      if (!entered) {
        await saveDemoExecutionState(
          setup,
          "WAITING_FOR_MATCHING_PROVIDER",
          "The current quote provider differs from the provider recorded for this setup. Execution is paused to avoid mixing feeds.",
          quote,
        );
      }
      continue;
    }

    const entryQuotePrice = executablePrice(side, quote);
    const exitQuotePrice = executableExitPrice(side, quote);
    if (entryQuotePrice === null || exitQuotePrice === null) {
      if (!entered) {
        await saveDemoExecutionState(
          setup,
          "WAITING_FOR_EXECUTABLE_QUOTE",
          "The current quote has no valid two-sided bid/ask price. A midpoint or candle close cannot trigger a demo entry.",
          quote,
        );
      }
      continue;
    }

    const entry = Number(setup.entry);
    const stop = Number(setup.stop_loss);
    const targets = targetsFrom(setup.take_profits);
    if (!(entry > 0 && stop > 0 && targets.length >= 4)) {
      if (!entered) {
        await saveDemoExecutionState(
          setup,
          "REJECTED",
          "The saved setup is missing a valid entry, stop loss or four target levels.",
          quote,
        );
      }
      continue;
    }

    const direction = side === "BUY" ? 1 : -1;
    const triggered = direction > 0 ? entryQuotePrice >= entry : entryQuotePrice <= entry;
    const stopHit = direction > 0 ? exitQuotePrice <= stop : exitQuotePrice >= stop;
    const firstTargetBeforeEntry = direction > 0
      ? exitQuotePrice >= targets[0]
      : exitQuotePrice <= targets[0];

    if (!entered) {
      const pendingOutcome = classifyUnenteredDemoOutcome({
        entryTriggered: triggered,
        stopHit,
        firstTargetHit: firstTargetBeforeEntry,
      });
      if (pendingOutcome) {
        const invalidated: LocalSetupRecord = {
          ...setup,
          status: pendingOutcome.setupStatus,
          invalidation: pendingOutcome.reason,
          outcomeAt: quote.updated_at || new Date().toISOString(),
          outcomePrice: exitQuotePrice,
          demoExecutionStatus: pendingOutcome.executionStatus,
          demoExecutionReason: pendingOutcome.reason,
          demoExecutionUpdatedAt: quote.updated_at || new Date().toISOString(),
          updatedAt: now(),
        } as LocalSetupRecord;
        await v1DeviceData.saveSetup(invalidated);
        dispatchLocalDemoUpdated({
          symbol: normalizedSymbol,
          setupId: setup.id,
          executionStatus: pendingOutcome.executionStatus,
        });
        continue;
      }

      const readiness = assessDemoExecutionReadiness({
        quoteFresh,
        providerMatches,
        hasExecutablePrices: entryQuotePrice !== null && exitQuotePrice !== null,
        entryTriggered: triggered,
        autoTradeEnabled: Boolean(account?.autoTrade),
        quoteType: String(quote.quote_type || ""),
      });

      if (readiness.status !== "AUTO_EXECUTION_READY") {
        await saveDemoExecutionState(setup, readiness.status, readiness.reason, quote);
        continue;
      }

      // Do not mark the setup entered/ACTIVE until openLocalTrade has passed
      // the broker quote, signal-age, drift, reward, capacity and risk checks.
      try {
        await openLocalTrade(setup.id, quote, true);
        dispatchLocalDemoUpdated({
          symbol: normalizedSymbol,
          setupId: setup.id,
          executionStatus: "OPENED",
        });
      } catch (error) {
        const message = error instanceof Error ? error.message : "V1 demo execution could not complete.";
        const nextState = /broker executable quote|broker quote/i.test(message)
          ? "WAITING_FOR_BROKER_QUOTE"
          : /fresh live market quote|post-signal executable quote/i.test(message)
            ? "WAITING_FOR_LIVE_QUOTE"
            : /Auto Trade is disabled/i.test(message)
              ? "MANUAL_APPROVAL_REQUIRED"
              : "QUEUED";
        await saveDemoExecutionState(setup, nextState, message, quote);
      }
      continue;
    }

    // A saved local trade exists. Track its setup outcome from the executable
    // quote, without attempting to open a second position for the same signal.
    let nextStatus = status;
    let reason: string | null = null;
    let highestTarget = 0;

    if (stopHit) {
      nextStatus = "SL_HIT";
      highestTarget = Number(setup.reachedTarget || 0);
    } else {
      const previousReached = Array.isArray(setup.targetsHit) ? setup.targetsHit : [];
      highestTarget = previousReached.length
        ? Math.max(...previousReached.map(value => Number(value) + 1))
        : Number(setup.reachedTarget || 0);
      targets.forEach((target, index) => {
        const hit = direction > 0 ? exitQuotePrice >= target : exitQuotePrice <= target;
        if (hit) highestTarget = Math.max(highestTarget, index + 1);
      });
      if (highestTarget > 0) {
        setup.targetsHit = Array.from({ length: highestTarget }, (_value, index) => index);
        setup.reachedTarget = highestTarget;
        nextStatus = highestTarget === 4 ? "TP4_HIT" : "TP" + highestTarget + "_HIT";
      }
    }

    if (nextStatus !== status || reason) {
      await v1DeviceData.saveSetup({
        ...setup,
        status: nextStatus,
        invalidation: reason || setup.invalidation,
        outcomeAt: quote.updated_at || new Date().toISOString(),
        outcomePrice: exitQuotePrice,
        demoExecutionStatus: "OPENED",
        demoExecutionReason: "A local demo position was opened and is being monitored.",
        demoExecutionUpdatedAt: quote.updated_at || new Date().toISOString(),
        updatedAt: now(),
      } as LocalSetupRecord);
      dispatchLocalDemoUpdated({
        symbol: normalizedSymbol,
        setupId: setup.id,
        executionStatus: "OPENED",
      });
    } else if (String(setup.demoExecutionStatus || "").toUpperCase() !== "OPENED") {
      await saveDemoExecutionState(
        setup,
        "OPENED",
        "A local demo position exists for this setup and is being monitored.",
        quote,
      );
    }
  }
}

export async function recordLocalSetup(item: Record<string, any>): Promise<LocalSetupRecord | null> {
  const workspaceId = accountKey();
  if (!workspaceId) return null;
  const symbol = String(item.symbol || "").toUpperCase();
  const timeframe = String(item.timeframe || item.tf || "15m").toLowerCase();
  const side = String(item.side || item.status || "").toUpperCase();
  if (!symbol || !["BUY", "SELL"].includes(side)) return null;
  const rawSignalTime = item.signal_time ?? item.candleTime ?? item.candle_time ?? item.time ?? new Date().toISOString();
  const numericSignalTime = typeof rawSignalTime === "number" || /^\d{10,13}$/.test(String(rawSignalTime).trim())
    ? Number(rawSignalTime)
    : Number.NaN;
  const signalTimeMs = Number.isFinite(numericSignalTime)
    ? (numericSignalTime > 10_000_000_000 ? numericSignalTime : numericSignalTime * 1000)
    : Date.parse(String(rawSignalTime));
  const candleTime = Number.isFinite(signalTimeMs) ? new Date(signalTimeMs).toISOString() : String(rawSignalTime);
  const key = signalKey(symbol, timeframe, side, candleTime);
  const existing = (await v1DeviceData.listSetups(workspaceId)).find(setup => setup.signalKey === key);
  const takeProfits = targetsFrom(item.take_profits || item.takeProfits);
  const id = existing?.id ?? stableId(workspaceId + ":" + key);
  const createdAt = existing?.createdAt ?? (Date.parse(String(item.detected_at || candleTime)) || now());
  const setup: LocalSetupRecord = {
    ...(existing || {}),
    ...item,
    id,
    workspaceId,
    signalKey: key,
    symbol,
    timeframe,
    side,
    time: item.detected_at || candleTime,
    candleTime,
    signal_time: candleTime,
    entry: Number(item.entry),
    stop_loss: Number(item.stop_loss ?? item.stopLoss),
    take_profits: takeProfits,
    confidence: Number(item.confidence),
    // Signal direction (BUY/SELL) is not the setup lifecycle status.
    status: existing?.status || (
      ["DETECTED", "ACTIVE"].includes(String(item.lifecycle_status || item.setup_status || "").toUpperCase())
        ? String(item.lifecycle_status || item.setup_status).toUpperCase()
        : "DETECTED"
    ),
    targetsHit: existing?.targetsHit || [],
    demoExecutionStatus: existing?.demoExecutionStatus || "NOT_EVALUATED",
    createdAt,
    updatedAt: now(),
  };
  await v1DeviceData.saveSetup(setup);
  if (!existing && Number(setup.confidence) >= 80) {
    emitLocalAlert("New TradeSight setup", side + " " + symbol + " · " + timeframe, "TRADE");
  }
  const quote = await latestQuote(symbol);
  if (quote) await evaluateSetups(symbol, quote);
  return setup;
}

export async function listLocalSetupHistory(): Promise<any[]> {
  return v1DeviceData.listSetups(accountKey()).then(items => items);
}
export async function listLocalTradeHistory(): Promise<any[]> {
  return v1DeviceData.listTrades(accountKey()).then(items => items);
}


const FIXED_LOTS: Record<string, number> = {
  XAUUSD: 0.01,
  BTCUSD: 0.03,
  EURUSD: 0.08,
  GBPUSD: 0.08,
};
const DYNAMIC_FOREX = new Set(["USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP"]);
const QUOTE_CURRENCY: Record<string, string> = {
  XAUUSD: "USD", BTCUSD: "USD", EURUSD: "USD", GBPUSD: "USD",
  USDJPY: "JPY", AUDUSD: "USD", USDCAD: "CAD", USDCHF: "CHF",
  NZDUSD: "USD", EURGBP: "GBP",
};
const MIN_DYNAMIC_LOT = 0.01;
const MAX_DYNAMIC_LOT = 1000;
const LOT_STEP = 0.01;
const MAX_MARGIN_UTILIZATION = 0.5;
const MAX_TOTAL_OPEN_RISK_PCT = 10;
const DEMO_LEVERAGE = 200;

async function quoteToNgnRate(symbol: string): Promise<number> {
  const currency = QUOTE_CURRENCY[symbol];
  if (!currency) fail("This instrument is not supported by the V1 demo sizing engine.");
  const cached = await v1DeviceData.getMeta<{ rates?: Record<string, number>; status?: string; savedAt?: number }>("usd-currency-rates");
  let payload = cached && cached.savedAt && now() - cached.savedAt < 15 * 60_000 ? cached : null;
  if (!payload || payload.status !== "LIVE") {
    const response = await fetch(API_BASE_URL + "/api/v1/currencies/USD", { cache: "no-store" });
    const json = await response.json().catch(() => ({}));
    if (!response.ok || json?.base !== "USD" || json?.status !== "LIVE" || !json?.rates || typeof json.rates !== "object") {
      fail("A fresh USD currency-conversion reference is required before this demo trade can be sized.");
    }
    payload = { rates: json.rates, status: json.status, savedAt: now() };
    await v1DeviceData.saveMeta("usd-currency-rates", payload);
  }
  if (currency === "USD") {
    const ngn = Number(payload.rates?.NGN);
    if (Number.isFinite(ngn) && ngn > 0) return ngn;
  }
  const usdToNgn = Number(payload.rates?.NGN);
  const usdToQuote = Number(payload.rates?.[currency]);
  if (Number.isFinite(usdToNgn) && usdToNgn > 0 && Number.isFinite(usdToQuote) && usdToQuote > 0) {
    return usdToNgn / usdToQuote;
  }
  fail("The " + currency + "/NGN reference rate is unavailable.");
}

async function calculateLocalDemoSize(
  symbol: string, side: string, entry: number, stop: number,
  account: LocalDemoAccount, openTrades: LocalTradeRecord[],
): Promise<{ lot: number; riskAmount: number; margin: number; quoteRate: number; effectiveRiskPct: number }> {
  if (!FIXED_LOTS[symbol] && !DYNAMIC_FOREX.has(symbol)) fail("This symbol is not supported by the V1 demo account.");
  if (side !== "BUY" && side !== "SELL") fail("Side must be BUY or SELL.");
  if ((side === "BUY" && stop >= entry) || (side === "SELL" && stop <= entry)) fail("Stop Loss must be below entry for BUY and above entry for SELL.");
  if (!Number.isFinite(account.riskPerTradePct) || account.riskPerTradePct < 0.25 || account.riskPerTradePct > 5) fail("Demo risk must be between 0.25% and 5%.");
  const quoteRate = await quoteToNgnRate(symbol);
  const contractSize = symbol === "XAUUSD" ? 100 : symbol === "BTCUSD" ? 1 : 100_000;
  const stopDistance = Math.abs(entry - stop);
  if (!Number.isFinite(stopDistance) || stopDistance <= 0) fail("Stop distance is invalid.");
  const remainingRisk = openTrades
    .filter(item => item.status === "OPEN")
    .reduce((total, item) => total + Math.max(0, Number(item.risk_amount) * Number(item.remaining_fraction ?? 1)), 0);
  const remainingAccountRiskBudget = account.balance * MAX_TOTAL_OPEN_RISK_PCT / 100 - remainingRisk;
  const minimumRiskBudget = account.balance * 0.25 / 100;
  if (remainingAccountRiskBudget + 1e-8 < minimumRiskBudget) {
    fail("The account-wide 10% open-risk limit has been reached.");
  }
  const effectiveRiskPct = Math.min(account.riskPerTradePct, remainingAccountRiskBudget / account.balance * 100);
  const riskBudget = account.balance * effectiveRiskPct / 100;
  const lossPerLot = stopDistance * contractSize * quoteRate;
  if (!Number.isFinite(lossPerLot) || lossPerLot <= 0) fail("The quote-to-NGN stop-loss estimate is invalid.");
  const fixedLot = FIXED_LOTS[symbol];
  let lot: number;
  if (fixedLot !== undefined) {
    lot = fixedLot;
  } else {
    const rawLots = riskBudget / lossPerLot;
    lot = Math.floor((rawLots + 1e-12) / LOT_STEP) * LOT_STEP;
    lot = Math.min(MAX_DYNAMIC_LOT, Number(lot.toFixed(8)));
    if (!Number.isFinite(lot) || lot < MIN_DYNAMIC_LOT) {
      fail("Risk-based Forex sizing is below the minimum 0.01 lot for this risk budget.");
    }
  }
  const riskAmount = lot * lossPerLot;
  if (!Number.isFinite(riskAmount) || riskAmount <= 0 || riskAmount > riskBudget + 1e-8) {
    fail(
      "Fixed " + lot.toFixed(2) + " lot volume exceeds the " + effectiveRiskPct.toFixed(2) +
      "% demo risk budget. Estimated loss " + round(riskAmount) + " NGN; budget " + round(riskBudget) + " NGN."
    );
  }
  const marginPerLotQuote = symbol === "BTCUSD" ? entry * 0.005 : null;
  const estimatedMargin = marginPerLotQuote !== null
    ? lot * marginPerLotQuote * quoteRate
    : lot * contractSize * entry * quoteRate / DEMO_LEVERAGE;
  const usedMargin = openTrades
    .filter(item => item.status === "OPEN")
    .reduce((total, item) => total + Math.max(0, Number(item.estimated_margin ?? 0)), 0);
  if (!Number.isFinite(estimatedMargin) || usedMargin + estimatedMargin > account.balance * MAX_MARGIN_UTILIZATION + 1e-8) {
    fail("Estimated margin would exceed the 50% demo-account margin-utilization cap.");
  }
  return { lot, riskAmount: round(riskAmount), margin: round(estimatedMargin), quoteRate, effectiveRiskPct };
}

async function openLocalTrade(setupId: string | number, quote: Quote, automatic: boolean): Promise<any> {
  const workspaceId = accountKey();
  const account = await requireAccount();
  const setups = await v1DeviceData.listSetups(workspaceId);
  const setup = setups.find(item => String(item.id) === String(setupId));
  if (!setup) fail("This setup is not saved in this device workspace.");
  const status = String(setup.status || "DETECTED").toUpperCase();
  if (!["DETECTED", "ACTIVE"].includes(status)) fail("This setup has already reached TP/SL or was invalidated.");
  const symbol = String(setup.symbol).toUpperCase(), side = String(setup.side).toUpperCase();
  const timeframe = String(setup.timeframe || "").toLowerCase();
  const maxSignalAgeSeconds: Record<string, number> = {
    "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1w": 604800,
  };
  const signalStamp = Date.parse(String(setup.signal_time || setup.candleTime || setup.time || ""));
  const signalAge = (now() - signalStamp) / 1000;
  const maxSignalAge = maxSignalAgeSeconds[timeframe];
  if (!Number.isFinite(signalStamp) || maxSignalAge === undefined || signalAge < 0 || signalAge > maxSignalAge * 2) {
    fail("This setup has expired. Take a current validated setup instead.");
  }
  if (!Number.isFinite(Number(setup.confidence)) || Number(setup.confidence) < 80) fail("This setup's signal score must be at least 80 to enter the V1 Trading Account.");
  if (quote.status !== "LIVE" || getQuoteAge(quote) > 60_000) fail("A fresh live market quote is required.");
  if (!isSupportedPaperDemoQuoteType(quote.quote_type)) {
    fail("A supported live two-sided market quote is required for simulated paper execution. Indicative-only prices and candle closes are not accepted.");
  }
  const quoteStamp = Date.parse(String(quote.updated_at || ""));
  if (!Number.isFinite(quoteStamp) || quoteStamp <= signalStamp) fail("A fresh post-signal executable quote is required.");
  const setupProvider = typeof setup.provider === "string" ? setup.provider : ""
  const quoteProvider = typeof quote.provider === "string" ? quote.provider : ""
  if (setupProvider && quoteProvider && setupProvider !== quoteProvider &&
      !sameMarketProviderFamily(quoteProvider, setupProvider)) {
    fail("The live quote provider does not match this setup's market-data provider.");
  }
  const bid = Number(quote.bid), ask = Number(quote.ask), spread = Number(quote.spread);
  if (
    !Number.isFinite(bid) || bid <= 0 || !Number.isFinite(ask) || ask <= 0 ||
    !Number.isFinite(spread) || spread < 0 || ask < bid ||
    Math.abs((ask - bid) - spread) > Math.max(1e-8, Math.abs(spread) * 1e-6)
  ) fail("The broker quote has missing or inconsistent bid, ask or spread values.");
  const entry = Number(setup.entry), stop = Number(setup.stop_loss);
  const targets = targetsFrom(setup.take_profits);
  if (!(entry > 0 && stop > 0 && targets.length >= 4)) fail("This setup does not have four valid target levels.");
  const fill = executablePrice(side, quote);
  if (fill === null) fail("The live quote has no valid executable bid/ask price.");
  const risk = Math.abs(entry - stop);
  const drift = Math.abs(fill - entry) / risk;
  if (!(risk > 0) || drift > 0.2) fail("The executable price moved more than 0.20R from entry; this setup will not be chased.");
  const valid = side === "BUY" ? stop < fill && fill < targets[0] : stop > fill && fill > targets[0];
  if (!valid) fail("The current price has invalidated the original stop-loss and TP1 levels.");
  const reward = Math.abs(targets[0] - fill) / Math.abs(fill - stop);
  if (reward < 0.75) fail("Less than 0.75R remains to TP1; the setup was skipped.");
  const trades = await v1DeviceData.listTrades(workspaceId);
  if (trades.some(trade => trade.signalKey === setup.signalKey)) fail("This setup has already been taken.");
  const open = trades.filter(trade => trade.status === "OPEN");
  if (open.length >= account.maxOpenTrades) fail("The demo account has reached its maximum open-trade limit.");
  if (open.some(trade => String(trade.symbol).toUpperCase() === symbol)) fail("A demo trade is already open for this instrument.");
  if (automatic && !account.autoTrade) fail("Auto Trade is disabled for this workspace.");
  const sizing = await calculateLocalDemoSize(symbol, side, fill, stop, account, open);
  const id = (await v1DeviceData.getMeta<number>("next-trade-id") || 0) + 1;
  await v1DeviceData.saveMeta("next-trade-id", id);
  const stamp = quote.updated_at || new Date().toISOString();
  const trade: LocalTradeRecord = {
    id, workspaceId, setupId: Number(setup.id), signalKey: setup.signalKey,
    symbol, timeframe: setup.timeframe, side,
    status: "OPEN", entry: fill, stop_loss: stop, take_profit: targets[3], target_levels: targets,
    risk_amount: sizing.riskAmount, lot_size: sizing.lot, estimated_margin: sizing.margin,
    quote_to_ngn_rate: sizing.quoteRate, risk_per_trade_pct: sizing.effectiveRiskPct,
    pnl: null, partial_pnl: 0, remaining_fraction: 1,
    targets_hit: [], tp1_done: false, tp2_done: false, tp3_done: false,
    tp4_done: false, tp_events: [], close_reason: null,
    provider: quote.provider || setup.provider || null,
    quote_type: quote.quote_type || null,
    execution_mode: "LOCAL_PAPER",
    simulated_fill_basis: side === "BUY" ? "ASK" : "BID",
    opened_at: stamp, closed_at: null, mark_price: fill, floating_pnl: 0,
    createdAt: now(), openedAt: now(), updatedAt: now(),
  } as LocalTradeRecord;
  await v1DeviceData.saveTrade(trade);
  await v1DeviceData.saveSetup({
    ...setup,
    status: "ACTIVE",
    enteredAt: stamp,
    entered_at: stamp,
    demoExecutionStatus: "OPENED",
    demoExecutionReason: automatic
      ? "Simulated automatically in this device-local paper account using the fresh " + String(quote.quote_type || "market") + " quote and " + (side === "BUY" ? "Ask" : "Bid") + " fill. No broker order was sent."
      : "Simulated manually in this device-local paper account using the fresh " + String(quote.quote_type || "market") + " quote. No broker order was sent.",
    demoExecutionUpdatedAt: stamp,
    updatedAt: now(),
  } as LocalSetupRecord);
  return trade;
}

async function updateRisk(riskPct: number): Promise<any> {
  if (!Number.isFinite(riskPct) || riskPct < 0.25 || riskPct > 5) fail("Risk must be between 0.25% and 5%.");
  const account = await requireAccount();
  const updated = { ...account, riskPerTradePct: riskPct, updatedAt: now() };
  await v1DeviceData.saveAccount(updated);
  return snapshot();
}
async function updateMaxOpenTrades(maxOpen: number): Promise<any> {
  if (!Number.isInteger(maxOpen) || maxOpen < 1 || maxOpen > 3) fail("Maximum open trades must be from 1 to 3.");
  const account = await requireAccount();
  await v1DeviceData.saveAccount({ ...account, maxOpenTrades: maxOpen, updatedAt: now() });
  return snapshot();
}
async function updateAutoTrade(enabled: boolean): Promise<any> {
  const account = await requireAccount();
  await v1DeviceData.saveAccount({ ...account, autoTrade: enabled, updatedAt: now() });
  return snapshot();
}
async function closeLocalTrade(id: number): Promise<any> {
  const workspaceId = accountKey();
  const account = await requireAccount();
  const trade = (await v1DeviceData.listTrades(workspaceId)).find(item => Number(item.id) === id);
  if (!trade || trade.status !== "OPEN") fail("This demo position is no longer open.");
  const quote = await latestQuote(String(trade.symbol));
  const exit = quote ? executableExitPrice(String(trade.side), quote) : Number(trade.mark_price || trade.entry);
  const price = exit && Number.isFinite(exit) ? exit : Number(trade.entry);
  const floating = getFloating(trade, quote);
  const pnl = round(Number(trade.partial_pnl || 0) + floating);
  await v1DeviceData.saveTrade({
    ...trade, status: "CLOSED", pnl, partial_pnl: pnl, floating_pnl: 0, remaining_fraction: 0,
    close_reason: "MANUAL", closed_at: new Date().toISOString(), exit_price: price, updatedAt: now(),
  } as LocalTradeRecord);
  await v1DeviceData.saveAccount({ ...account, balance: round(account.balance + floating), updatedAt: now() });
  return snapshot();
}
async function resetLocalAccount(): Promise<any> {
  const workspaceId = accountKey();
  const account = await requireAccount();
  const trades = await v1DeviceData.listTrades(workspaceId);
  for (const trade of trades) await v1DeviceData.deleteTrade(trade.id);
  await v1DeviceData.saveAccount({
    ...account, balance: account.startingBalance, autoTrade: false, updatedAt: now(),
  });
  const setups = await v1DeviceData.listSetups(workspaceId);
  for (const setup of setups) await v1DeviceData.deleteSetup(setup.id);
  return snapshot();
}
async function snapshot(): Promise<any> {
  const workspaceId = accountKey();
  const account = await requireAccount();
  const trades = await v1DeviceData.listTrades(workspaceId);
  let floating = 0;
  let realized = 0;
  let todayRealized = 0;
  const today = new Date().toISOString().slice(0, 10);
  for (const trade of trades) {
    const pnl = Number(trade.pnl ?? trade.partial_pnl ?? 0);
    realized += pnl;
    if (String(trade.closed_at || trade.last_quote_at || "").startsWith(today)) todayRealized += pnl;
    if (trade.status === "OPEN") {
      const quote = await latestQuote(String(trade.symbol));
      const openPnl = getFloating(trade, quote);
      floating += openPnl;
      trade.mark_price = quote ? executablePrice(String(trade.side), quote) ?? trade.mark_price : trade.mark_price;
      trade.floating_pnl = openPnl;
    }
  }
  const openCount = trades.filter(trade => trade.status === "OPEN").length;
  return {
    status: "ok", currency: "NGN",
    balance: round(account.balance), starting_balance: account.startingBalance,
    equity: round(account.balance + floating), realized_pnl: round(realized),
    today_realized_pnl: round(todayRealized), open_count: openCount,
    max_open_trades: account.maxOpenTrades, risk_per_trade_pct: account.riskPerTradePct,
    max_total_open_risk_pct: MAX_TOTAL_OPEN_RISK_PCT,
    open_risk_ngn: round(trades.filter(trade => trade.status === "OPEN").reduce((sum, trade) => sum + Number(trade.risk_amount) * Number(trade.remaining_fraction ?? 1), 0)),
    max_margin_utilization_pct: 50, auto_trade: account.autoTrade,
    management: "Local paper trading only. TP1/TP2 are tracked; 50% is realized at TP3 and the remaining 50% at TP4. Stop Loss closes remaining volume. No broker orders are submitted.",
    sizing_note: "This demo account is stored only in this device's private app storage. Android Clear storage deletes it.",
    trades,
    trades_count: trades.length,
    supported_demo_symbols: ["XAUUSD","BTCUSD","EURUSD","GBPUSD","USDJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","EURGBP"],
    fx_rate_configured: false,
  };
}

function response(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
}

export async function localDemoFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  try {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url;
    const url = new URL(raw, window.location.origin);
    const path = url.pathname;
    const method = (init.method || "GET").toUpperCase();

    if (path.endsWith("/api/v1/setups/history") && method === "GET") {
      const items = await listLocalSetupHistory();
      const limit = Number(url.searchParams.get("limit") || 200), offset = Number(url.searchParams.get("offset") || 0);
      return response({ status: "ok", count: items.length, items: items.slice(offset, offset + limit) });
    }
    if (path.endsWith("/api/v1/demo/trades/history") && method === "GET") {
      const items = await listLocalTradeHistory();
      const limit = Number(url.searchParams.get("limit") || 200), offset = Number(url.searchParams.get("offset") || 0);
      return response({ status: "ok", count: items.length, items: items.slice(offset, offset + limit) });
    }
    if (path.endsWith("/api/v1/demo/account") && method === "GET") return response(await snapshot());
    if (path.endsWith("/api/v1/demo/risk") && method === "POST") return response(await updateRisk(Number(url.searchParams.get("risk_pct"))));
    if (path.endsWith("/api/v1/demo/max-open-trades") && method === "POST") return response(await updateMaxOpenTrades(Number(url.searchParams.get("max_open_trades"))));
    if (path.endsWith("/api/v1/demo/automation") && method === "POST") return response(await updateAutoTrade(url.searchParams.get("enabled") === "true"));
    if (path.endsWith("/api/v1/demo/reset") && method === "POST") return response(await resetLocalAccount());

    const take = path.match(/\/api\/v1\/demo\/trades\/(\d+)\/take$/);
    if (take && method === "POST") {
      const setupId = Number(take[1]);
      const setup = (await listSetups()).find(item => Number(item.id) === setupId);
      if (!setup) fail("This setup is not saved in this device workspace.");
      const quote = await latestQuote(String(setup.symbol));
      if (!quote) fail("No live price is saved for this setup yet. Refresh the market and try again.");
      await openLocalTrade(setupId, quote, false);
      return response(await snapshot());
    }
    const exit = path.match(/\/api\/v1\/demo\/trades\/(\d+)\/exit$/);
    if (exit && method === "POST") return response(await closeLocalTrade(Number(exit[1])));

    if (path.includes("/api/v1/push/")) {
      return response({ detail: "Remote push registration is disabled in device-local mode. Local Android notifications remain available." }, 503);
    }
    return response({ detail: "This V1 personal-data endpoint is disabled. Personal data is stored locally on this device." }, 410);
  } catch (error) {
    return response({ detail: error instanceof Error ? error.message : "Local demo operation failed." }, 400);
  }
}

export async function fetchLocalAccount(): Promise<any> { return snapshot(); }
export async function saveLocalQuote(symbol: string, quote: Quote): Promise<void> { await saveQuote(symbol, quote); }
