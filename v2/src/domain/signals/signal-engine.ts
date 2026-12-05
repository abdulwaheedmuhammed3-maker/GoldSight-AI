import type { CanonicalQuote, InstrumentQuoteState, PriceBasis } from "../market-data/types";
import type { HistoricalCandle } from "../market-data/feed-adapter";
import { analyzeStructure } from "./structure-analysis";
import { isMarketSessionOpen } from "../market-data/market-session";
import {
  candleCloseTimeMs,
  MARKET_TIMEFRAME_SECONDS,
  type MarketTimeframe,
} from "../market-data/historical-candle-aggregation";

export type SignalSide = "BUY" | "SELL";
export type SignalTimeframe = MarketTimeframe;
export type SignalContextTimeframe = "1M" | "1w" | "1d" | "4h";
export type MarketTrend = "BULLISH" | "BEARISH" | "RANGE";
export function formatSignalTimeframe(timeframe: SignalTimeframe): string {
  return timeframe.endsWith("m") ? timeframe : timeframe.toUpperCase();
}


export type SignalTrend = MarketTrend | "UNKNOWN";

export const SIGNAL_TIMEFRAMES: readonly SignalTimeframe[] = [
  "1M", "1w", "1d", "4h", "2h", "1h", "45m", "30m", "15m", "5m", "1m",
];
export const SIGNAL_CONTEXT_TIMEFRAMES: readonly SignalContextTimeframe[] = ["1M", "1w", "1d", "4h"];

export type SignalCandles = Readonly<Partial<Record<SignalTimeframe, readonly HistoricalCandle[]>>>;

export interface SignalEngineInput {
  readonly instrumentId: string;
  readonly quoteState: InstrumentQuoteState;
  readonly candles: SignalCandles;
  readonly candleProvider: string;
  readonly candlePriceBasis: PriceBasis;
  readonly nowMs: number;
  /** A scan target. Defaults to 5m for backwards-compatible callers. */
  readonly targetTimeframe?: SignalTimeframe;
}

export type SignalRejectionCode =
  | "MARKET_CLOSED"
  | "NO_LIVE_QUOTE"
  | "SOURCE_MISMATCH"
  | "INVALID_QUOTE"
  | "INSUFFICIENT_HISTORY"
  | "STALE_CANDLES"
  | "WEEKLY_TREND_CONFLICT"
  | "INSUFFICIENT_TIMEFRAME_ALIGNMENT"
  | "HIGHER_TIMEFRAME_CONFLICT"
  | "NO_TIMEFRAME_TRIGGER"
  | "NO_15M_CONFIRMATION"
  | "NO_5M_TRIGGER"
  | "INVALID_RISK"
  | "RISK_TOO_LARGE"
  | "INVALID_TARGETS";

export interface SignalCandleDiagnostics {
  readonly timeframe: SignalTimeframe;
  readonly required: boolean;
  readonly receivedCount: number;
  readonly completedCount: number;
  readonly minimumRequired: number;
  readonly latestCloseTimeMs: number | null;
  readonly latestAgeMs: number | null;
  readonly sufficientHistory: boolean;
  readonly fresh: boolean;
}

export interface SignalDiagnostics {
  readonly instrumentId: string;
  readonly quoteFreshness: InstrumentQuoteState["freshness"];
  readonly quoteConnected: boolean;
  readonly quoteTransport: CanonicalQuote["transport"] | null;
  readonly requiredTimeframes: readonly SignalTimeframe[];
  readonly candles: Readonly<Record<SignalTimeframe, SignalCandleDiagnostics>>;
  readonly targetTimeframe: SignalTimeframe;
  readonly scannedAt: number;
  readonly quoteAgeMs: number | null;
  readonly provider: string | null;
  readonly priceBasis: PriceBasis | null;
  readonly trend1M: SignalTrend;
  readonly trend1w: SignalTrend;
  readonly trend1d: SignalTrend;
  readonly trend4h: SignalTrend;
  readonly alignedTimeframes: readonly SignalContextTimeframe[];
  readonly alignmentCount: number;
  readonly structure1h: string;
  readonly structure15m: string;
  readonly structure5m: string;
  readonly rejectionCodes: readonly SignalRejectionCode[];
  readonly rejected: boolean;
}

export interface TradingSignal {
  readonly id: string;
  readonly instrumentId: string;
  readonly side: SignalSide;
  readonly timeframe: SignalTimeframe;
  readonly generatedAt: number;
  readonly source: string;
  readonly priceBasis: PriceBasis;
  readonly quoteTimeMs: number;
  readonly entry: number;
  readonly entryZone: { readonly low: number; readonly high: number };
  readonly stopLoss: number;
  readonly takeProfits: {
    readonly tp1: number;
    readonly tp2: number;
    readonly tp3: number;
    readonly tp4: number;
  };
  readonly riskReward: { readonly tp1: 1; readonly tp2: 2; readonly tp3: 3; readonly tp4: 4 };
  readonly invalidationPrice: number;
  readonly confidence: number;
  readonly structure: "BOS" | "CHoCH" | "LIQUIDITY_SWEEP";
  readonly trends: Readonly<Record<SignalContextTimeframe, SignalTrend>>;
  readonly reasoning: readonly string[];
}

export interface SignalEngineResult {
  readonly status: "SIGNAL" | "NO_SETUP";
  readonly signal: TradingSignal | null;
  readonly diagnostics: SignalDiagnostics;
}

const TF_SECONDS: Record<SignalTimeframe, number> = { ...MARKET_TIMEFRAME_SECONDS };

const MIN_HISTORY = 40;

interface StructureEvidence {
  readonly trend: MarketTrend;
  readonly bos: SignalSide | null;
  readonly choch: SignalSide | null;
  readonly sweep: SignalSide | null;
  readonly swingHigh: number | null;
  readonly swingLow: number | null;
}

function isFinitePositive(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function completedCandles(
  input: readonly HistoricalCandle[],
  timeframe: SignalTimeframe,
  nowMs: number,
): HistoricalCandle[] {
  const byTime = new Map<number, HistoricalCandle>();
  for (const candle of input) {
    if (
      !Number.isFinite(candle.time) ||
      !isFinitePositive(candle.open) ||
      !isFinitePositive(candle.high) ||
      !isFinitePositive(candle.low) ||
      !isFinitePositive(candle.close) ||
      candle.high < Math.max(candle.open, candle.close, candle.low) ||
      candle.low > Math.min(candle.open, candle.close) ||
      candle.closed === false ||
      candleCloseTimeMs(candle, timeframe) > nowMs
    ) continue;
    byTime.set(candle.time, candle);
  }
  return [...byTime.values()].sort((a, b) => a.time - b.time);
}

function structureOf(bars: readonly HistoricalCandle[]): StructureEvidence {
  const result = analyzeStructure(bars);
  return {
    trend: result.trend,
    bos: result.breakType === "BOS" ? result.breakSide : null,
    choch: result.breakType === "CHoCH" ? result.breakSide : null,
    sweep: result.sweepSide,
    swingHigh: result.swingHigh?.price ?? null,
    swingLow: result.swingLow?.price ?? null,
  };
}

function averageTrueRange(bars: readonly HistoricalCandle[], period = 14): number {
  if (bars.length < period + 1) return 0;
  const ranges: number[] = [];
  for (let index = bars.length - period; index < bars.length; index += 1) {
    const current = bars[index];
    const previous = bars[index - 1];
    ranges.push(Math.max(
      current.high - current.low,
      Math.abs(current.high - previous.close),
      Math.abs(current.low - previous.close),
    ));
  }
  return ranges.length ? ranges.reduce((sum, value) => sum + value, 0) / ranges.length : 0;
}

function addReason(codes: SignalRejectionCode[], code: SignalRejectionCode): void {
  if (!codes.includes(code)) codes.push(code);
}

function describeStructure(evidence: StructureEvidence | null): string {
  if (!evidence) return "NOT_REQUIRED";
  if (evidence.choch) return evidence.choch + "_CHoCH";
  if (evidence.bos) return evidence.bos + "_BOS";
  if (evidence.sweep) return evidence.sweep + "_LIQUIDITY_SWEEP";
  return "NO_TRIGGER";
}

function structureEventSide(evidence: StructureEvidence | null): SignalSide | null {
  return evidence?.choch ?? evidence?.bos ?? evidence?.sweep ?? null;
}

function requiredTimeframes(target: SignalTimeframe): readonly SignalTimeframe[] {
  // The scanner evaluates one execution timeframe at a time. Only its own
  // candles plus the existing 1W/4H directional context are mandatory.
  return [...new Set<SignalTimeframe>(["1w", "4h", target])];
}

function toSignalSide(trend: MarketTrend): SignalSide | null {
  return trend === "BULLISH" ? "BUY" : trend === "BEARISH" ? "SELL" : null;
}

type TrendContext = Readonly<Record<SignalContextTimeframe, SignalTrend>>;

function freshnessLimitMs(timeframe: SignalTimeframe): number {
  if (timeframe === "1w") return 10 * 24 * 60 * 60 * 1_000;
  if (timeframe === "1M") return 45 * 24 * 60 * 60 * 1_000;
  return TF_SECONDS[timeframe] * 2_000;
}

function buildDiagnostics(
  input: SignalEngineInput,
  targetTimeframe: SignalTimeframe,
  quote: CanonicalQuote | null,
  trends: TrendContext,
  structures: { "1h": string; "15m": string; "5m": string },
  rejectionCodes: readonly SignalRejectionCode[],
  bars: Readonly<Record<SignalTimeframe, readonly HistoricalCandle[]>>,
  needed: readonly SignalTimeframe[],
  alignedTimeframes: readonly SignalContextTimeframe[],
): SignalDiagnostics {
  const candleDiagnostics = Object.fromEntries(
    SIGNAL_TIMEFRAMES.map((timeframe) => {
      const completed = bars[timeframe];
      const latest = completed[completed.length - 1] ?? null;
      const latestCloseTimeMs = latest
        ? candleCloseTimeMs(latest, timeframe)
        : null;
      const latestAgeMs = latestCloseTimeMs === null
        ? null
        : Math.max(0, input.nowMs - latestCloseTimeMs);
      return [timeframe, {
        timeframe,
        required: needed.includes(timeframe),
        receivedCount: input.candles[timeframe]?.length ?? 0,
        completedCount: completed.length,
        minimumRequired: MIN_HISTORY,
        latestCloseTimeMs,
        latestAgeMs,
        sufficientHistory: completed.length >= MIN_HISTORY,
        fresh: latestAgeMs !== null && latestAgeMs <= freshnessLimitMs(timeframe),
      }];
    }),
  ) as Record<SignalTimeframe, SignalCandleDiagnostics>;

  return {
    instrumentId: input.instrumentId,
    quoteFreshness: input.quoteState.freshness,
    quoteConnected: input.quoteState.connected,
    quoteTransport: quote?.transport ?? null,
    requiredTimeframes: [...needed],
    candles: candleDiagnostics,
    targetTimeframe,
    scannedAt: input.nowMs,
    quoteAgeMs: quote ? Math.max(0, input.nowMs - quote.sourceTimeMs) : null,
    provider: quote?.provider ?? null,
    priceBasis: quote?.priceBasis ?? null,
    trend1M: trends["1M"],
    trend1w: trends["1w"],
    trend1d: trends["1d"],
    trend4h: trends["4h"],
    alignedTimeframes: [...alignedTimeframes],
    alignmentCount: alignedTimeframes.length,
    structure1h: structures["1h"],
    structure15m: structures["15m"],
    structure5m: structures["5m"],
    rejectionCodes: [...rejectionCodes],
    rejected: rejectionCodes.length > 0,
  };
}

/**
 * One independent candidate scan for the requested execution timeframe.
 *
 * 4H candidates need 4H context/structure; 1H candidates need 4H context and
 * a 1H trigger; 15M candidates need 4H/1H context plus a 15M trigger; 5M
 * candidates need 4H/1H bias, 15M confirmation and a 5M trigger.
 *
 * Each candidate retains the same provider/source checks and structural ATR
 * risk controls. This does not force every valid opportunity to be a 5M setup.
 */
export function analyzeTradingSignal(input: SignalEngineInput): SignalEngineResult {
  const targetTimeframe = input.targetTimeframe ?? "5m";
  const needed = requiredTimeframes(targetTimeframe);
  const rejectionCodes: SignalRejectionCode[] = [];
  const quote = input.quoteState.quote;
  if (!isMarketSessionOpen(input.instrumentId, input.nowMs)) addReason(rejectionCodes, "MARKET_CLOSED");

  const bars = Object.fromEntries(
    SIGNAL_TIMEFRAMES.map((timeframe) => [
      timeframe,
      completedCandles(input.candles[timeframe] ?? [], timeframe, input.nowMs),
    ]),
  ) as Record<SignalTimeframe, HistoricalCandle[]>;

  if (input.quoteState.freshness !== "LIVE" || !quote) addReason(rejectionCodes, "NO_LIVE_QUOTE");
  if (quote && (
    quote.instrumentId !== input.instrumentId ||
    quote.provider !== input.candleProvider ||
    quote.priceBasis !== input.candlePriceBasis
  )) addReason(rejectionCodes, "SOURCE_MISMATCH");
  if (quote && (
    !isFinitePositive(quote.price) ||
    !Number.isFinite(quote.sourceTimeMs) ||
    quote.sourceTimeMs > input.nowMs + 5_000 ||
    input.nowMs - quote.sourceTimeMs > 60_000
  )) addReason(rejectionCodes, "INVALID_QUOTE");

  const isFresh = (timeframe: SignalTimeframe): boolean => {
    const latest = bars[timeframe][bars[timeframe].length - 1];
    if (!latest) return false;
    const ageMs = input.nowMs - candleCloseTimeMs(latest, timeframe);
    return ageMs >= 0 && ageMs <= freshnessLimitMs(timeframe);
  };
  const hasContext = (timeframe: SignalContextTimeframe): boolean =>
    bars[timeframe].length >= MIN_HISTORY && isFresh(timeframe);
  const hasExecutionFrame = (timeframe: SignalTimeframe): boolean =>
    bars[timeframe].length >= MIN_HISTORY && isFresh(timeframe);

  // Weekly context is mandatory for every entry. Earlier execution frames are
  // also mandatory; other fresh frames are counted as confluence, not blockers.
  for (const timeframe of needed) {
    if (bars[timeframe].length < MIN_HISTORY) {
      addReason(rejectionCodes, "INSUFFICIENT_HISTORY");
      continue;
    }
    if (!isFresh(timeframe)) addReason(rejectionCodes, "STALE_CANDLES");
  }

  const monthly = hasContext("1M") ? structureOf(bars["1M"]) : null;
  const weekly = hasContext("1w") ? structureOf(bars["1w"]) : null;
  const daily = hasContext("1d") ? structureOf(bars["1d"]) : null;
  const fourHour = hasContext("4h") ? structureOf(bars["4h"]) : null;
  const oneHour = hasExecutionFrame("1h") ? structureOf(bars["1h"]) : null;
  const fifteenMinute = hasExecutionFrame("15m") ? structureOf(bars["15m"]) : null;
  const fiveMinute = hasExecutionFrame("5m") ? structureOf(bars["5m"]) : null;

  const trends: TrendContext = {
    "1M": monthly?.trend ?? "UNKNOWN",
    "1w": weekly?.trend ?? "UNKNOWN",
    "1d": daily?.trend ?? "UNKNOWN",
    "4h": fourHour?.trend ?? "UNKNOWN",
  };
  const structures = {
    "1h": describeStructure(oneHour),
    "15m": describeStructure(fifteenMinute),
    "5m": describeStructure(fiveMinute),
  };

  if (rejectionCodes.length > 0 || !weekly || !fourHour) {
    return {
      status: "NO_SETUP",
      signal: null,
      diagnostics: buildDiagnostics(input, targetTimeframe, quote, trends, structures, rejectionCodes, bars, needed, []),
    };
  }

  const bias = toSignalSide(fourHour.trend);
  const weeklyBias = toSignalSide(weekly.trend);
  const alignedTimeframes = bias
    ? SIGNAL_CONTEXT_TIMEFRAMES.filter((timeframe) =>
        hasContext(timeframe) && toSignalSide(trends[timeframe] as MarketTrend) === bias,
      )
    : [];

  let structure: TradingSignal["structure"] = "BOS";
  const contextReasons: string[] = [
    "1M context: " + trends["1M"],
    "1W mandatory directional context: " + weekly.trend,
    "1D context: " + trends["1d"],
    "4H structural bias: " + fourHour.trend,
  ];

  if (!bias) addReason(rejectionCodes, "HIGHER_TIMEFRAME_CONFLICT");
  if (!bias || weeklyBias !== bias) addReason(rejectionCodes, "WEEKLY_TREND_CONFLICT");
  // 1W and 4H are the mandatory directional pair. Monthly and daily context
  // enrich alignment/confidence when available; they do not delay an entry.
  if (alignedTimeframes.length < 2) addReason(rejectionCodes, "INSUFFICIENT_TIMEFRAME_ALIGNMENT");

  const trigger = hasExecutionFrame(targetTimeframe)
    ? structureOf(bars[targetTimeframe])
    : null;
  if (trigger && bias) {
    const triggerSide = structureEventSide(trigger);
    if (triggerSide !== bias) addReason(rejectionCodes, "NO_TIMEFRAME_TRIGGER");
  } else {
    addReason(rejectionCodes, "NO_TIMEFRAME_TRIGGER");
  }

  if (rejectionCodes.length > 0 || !bias || !trigger || !quote) {
    return {
      status: "NO_SETUP",
      signal: null,
      diagnostics: buildDiagnostics(input, targetTimeframe, quote, trends, structures, rejectionCodes, bars, needed, alignedTimeframes),
    };
  }

  const triggerBars = bars[targetTimeframe];
  const atr = averageTrueRange(triggerBars);
  const entry = bias === "BUY" ? quote.ask ?? quote.price : quote.bid ?? quote.price;
  const recent = triggerBars.slice(-4);
  const rawStop = bias === "BUY"
    ? Math.min(...recent.map((bar) => bar.low)) - atr * 0.2
    : Math.max(...recent.map((bar) => bar.high)) + atr * 0.2;
  const risk = Math.abs(entry - rawStop);
  const spread = quote.bid !== null && quote.ask !== null ? quote.ask - quote.bid : 0;

  if (!isFinitePositive(atr) || !isFinitePositive(risk) || rawStop <= 0 || rawStop === entry) {
    addReason(rejectionCodes, "INVALID_RISK");
  } else if (risk > atr * 6 || (spread > 0 && risk < spread * 1.5)) {
    addReason(rejectionCodes, "RISK_TOO_LARGE");
  }

  if (rejectionCodes.length > 0) {
    return {
      status: "NO_SETUP",
      signal: null,
      diagnostics: buildDiagnostics(input, targetTimeframe, quote, trends, structures, rejectionCodes, bars, needed, alignedTimeframes),
    };
  }

  const direction = bias === "BUY" ? 1 : -1;
  const takeProfits = {
    tp1: entry + direction * risk,
    tp2: entry + direction * risk * 2,
    tp3: entry + direction * risk * 3,
    tp4: entry + direction * risk * 4,
  };
  if (!Object.values(takeProfits).every(isFinitePositive)) addReason(rejectionCodes, "INVALID_TARGETS");

  if (rejectionCodes.length > 0) {
    return {
      status: "NO_SETUP",
      signal: null,
      diagnostics: buildDiagnostics(input, targetTimeframe, quote, trends, structures, rejectionCodes, bars, needed, alignedTimeframes),
    };
  }

  if (trigger.choch === bias) structure = "CHoCH";
  else if (trigger.bos === bias) structure = "BOS";
  else structure = "LIQUIDITY_SWEEP";

  const alignmentBonus = Math.max(0, alignedTimeframes.length - 3) * 4;
  const structureBonus = trigger.bos === bias ? 6 : trigger.choch === bias ? 4 : 2;
  const reversalPenalty = structure === "CHoCH" ? 4 : 0;
  const confidence = Math.max(50, Math.min(88, 62 + alignmentBonus + structureBonus - reversalPenalty));

  const signal: TradingSignal = Object.freeze({
    id: [
      input.instrumentId,
      bias,
      targetTimeframe,
      quote.provider,
      Math.floor(triggerBars[triggerBars.length - 1].time),
    ].join(":"),
    instrumentId: input.instrumentId,
    side: bias,
    timeframe: targetTimeframe,
    generatedAt: input.nowMs,
    source: quote.provider,
    priceBasis: quote.priceBasis,
    quoteTimeMs: quote.sourceTimeMs,
    entry,
    entryZone: {
      low: Math.min(entry, entry + direction * atr * 0.1),
      high: Math.max(entry, entry + direction * atr * 0.1),
    },
    stopLoss: rawStop,
    takeProfits,
    riskReward: { tp1: 1 as const, tp2: 2 as const, tp3: 3 as const, tp4: 4 as const },
    invalidationPrice: rawStop,
    confidence,
    structure,
    trends,
    reasoning: [
      ...contextReasons,
      "Higher-timeframe alignment: " + alignedTimeframes.length + "/4 (" + alignedTimeframes.map(formatSignalTimeframe).join(", ") + ")",
      formatSignalTimeframe(targetTimeframe) + " trigger: " + describeStructure(trigger),
      "Entry uses the current " + (bias === "BUY" ? "ask" : "bid") + " when supplied by the provider.",
      "Targets use 1R, 2R, 3R and 4R from the " + formatSignalTimeframe(targetTimeframe) + " structural stop.",
    ],
  });

  return {
    status: "SIGNAL",
    signal,
    diagnostics: buildDiagnostics(input, targetTimeframe, quote, trends, structures, [], bars, needed, alignedTimeframes),
  };
}

/** Allow a single market update to evaluate the full timeframe ladder. */
export function analyzeTradingSignals(input: SignalEngineInput): readonly SignalEngineResult[] {
  return SIGNAL_TIMEFRAMES.map((targetTimeframe) =>
    analyzeTradingSignal({ ...input, targetTimeframe }),
  );
}

