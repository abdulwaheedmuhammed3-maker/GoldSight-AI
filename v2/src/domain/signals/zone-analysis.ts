import type { HistoricalCandle } from "../market-data/feed-adapter";

export type ZoneSignalSide = "BUY" | "SELL";
export type ZoneKind = "DEMAND_SUPPORT" | "SUPPLY_RESISTANCE";
export type ZoneProximity = "IN_ZONE" | "NEAR_ZONE" | "DISTANT" | "NO_ZONE" | "WEAK_ZONE";

export interface PriceActionZone {
  readonly kind: ZoneKind;
  readonly lower: number;
  readonly upper: number;
  readonly midpoint: number;
  readonly pivotCount: number;
  readonly touchCount: number;
  readonly strengthScore: number;
  readonly lastSeen: number;
  readonly lastReaction: number | null;
  readonly invalidated: boolean;
}

export interface ZoneSideContext {
  readonly side: ZoneSignalSide;
  readonly kind: ZoneKind;
  readonly status: ZoneProximity;
  readonly zone: PriceActionZone | null;
  readonly distanceAtr: number | null;
  readonly candleTouched: boolean;
  readonly rejectionConfirmed: boolean;
  readonly sweepReclaimConfirmed: boolean;
  readonly reason: string;
}

export interface ZoneAnalysis {
  readonly atr: number;
  readonly demandSupport: ZoneSideContext;
  readonly supplyResistance: ZoneSideContext;
  readonly candidateSide: ZoneSignalSide | null;
  readonly selected: ZoneSideContext | null;
  readonly ambiguous: boolean;
  readonly pendingConditions: readonly string[];
}

const PIVOT_LEFT = 3;
const PIVOT_RIGHT = 3;
const MIN_ZONE_STRENGTH = 40;
const MAX_ZONE_DISTANCE_ATR = 1;
const CLUSTER_TOLERANCE_ATR = 0.5;

function finite(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function validBars(input: readonly HistoricalCandle[]): HistoricalCandle[] {
  const byTime = new Map<number, HistoricalCandle>();
  for (const candle of input) {
    if (
      !finite(candle.time) ||
      !finite(candle.open) || candle.open <= 0 ||
      !finite(candle.high) || candle.high <= 0 ||
      !finite(candle.low) || candle.low <= 0 ||
      !finite(candle.close) || candle.close <= 0 ||
      candle.closed === false ||
      candle.high < Math.max(candle.open, candle.close, candle.low) ||
      candle.low > Math.min(candle.open, candle.close)
    ) continue;
    byTime.set(candle.time, candle);
  }
  return [...byTime.values()].sort((a, b) => a.time - b.time);
}

export function calculateZoneAtr(bars: readonly HistoricalCandle[], period = 14): number {
  if (!Number.isInteger(period) || period < 2 || bars.length < period + 1) return 0;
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
  return ranges.every(finite)
    ? ranges.reduce((sum, value) => sum + value, 0) / ranges.length
    : 0;
}

function pivotPrices(
  bars: readonly HistoricalCandle[],
  side: "DEMAND" | "SUPPLY",
): Array<{ time: number; price: number; lower: number; upper: number }> {
  const pivots: Array<{ time: number; price: number; lower: number; upper: number }> = [];
  for (let index = PIVOT_LEFT; index < bars.length - PIVOT_RIGHT; index += 1) {
    const candidate = bars[index];
    let confirmed = true;
    for (let offset = 1; offset <= PIVOT_LEFT; offset += 1) {
      const before = bars[index - offset];
      const after = bars[index + offset];
      if (side === "SUPPLY" && (candidate.high <= before.high || candidate.high <= after.high)) {
        confirmed = false;
        break;
      }
      if (side === "DEMAND" && (candidate.low >= before.low || candidate.low >= after.low)) {
        confirmed = false;
        break;
      }
    }
    if (confirmed) {
      const bodyLow = Math.min(candidate.open, candidate.close);
      const bodyHigh = Math.max(candidate.open, candidate.close);
      // Supply is the upper wick plus candle body; demand is the lower wick
      // plus candle body. Keep the full candle range as a fallback for a
      // zero-height body-to-wick boundary (for example, an exact marubozu).
      let lower = side === "SUPPLY" ? bodyLow : candidate.low;
      let upper = side === "SUPPLY" ? candidate.high : bodyHigh;
      if (!(upper > lower)) {
        lower = candidate.low;
        upper = candidate.high;
      }
      pivots.push({
        time: candidate.time,
        price: side === "SUPPLY" ? candidate.high : candidate.low,
        lower,
        upper,
      });
    }
  }
  return pivots;
}

function buildZones(
  bars: readonly HistoricalCandle[],
  atr: number,
  side: "DEMAND" | "SUPPLY",
): PriceActionZone[] {
  const tolerance = atr * CLUSTER_TOLERANCE_ATR;
  if (!finite(tolerance) || tolerance <= 0) return [];
  const pivots = pivotPrices(bars, side).sort((a, b) => a.price - b.price);
  const groups: Array<Array<{ time: number; price: number; lower: number; upper: number }>> = [];
  for (const pivot of pivots) {
    const current = groups[groups.length - 1];
    if (!current || pivot.price - current[0].price > tolerance) groups.push([pivot]);
    else current.push(pivot);
  }

  return groups.map((group) => {
    const lower = Math.min(...group.map((pivot) => pivot.lower));
    const upper = Math.max(...group.map((pivot) => pivot.upper));
    const midpoint = (lower + upper) / 2;
    let touchCount = 0;
    let lastTouchIndex = -3;
    let lastReaction: number | null = null;
    bars.forEach((bar, index) => {
      const overlaps = bar.low <= upper && bar.high >= lower;
      const reaction = side === "DEMAND" ? bar.close > midpoint : bar.close < midpoint;
      if (overlaps && reaction && index - lastTouchIndex >= 3) {
        touchCount += 1;
        lastTouchIndex = index;
        lastReaction = bar.time;
      }
    });
    const lastSeen = Math.max(...group.map((pivot) => pivot.time));
    let invalidated = false;
    for (const bar of bars) {
      if (bar.time <= lastSeen) continue;
      if (side === "DEMAND" ? bar.close < lower : bar.close > upper) {
        invalidated = true;
        break;
      }
    }
    return {
      kind: side === "DEMAND" ? "DEMAND_SUPPORT" as const : "SUPPLY_RESISTANCE" as const,
      lower,
      upper,
      midpoint,
      pivotCount: group.length,
      touchCount,
      strengthScore: Math.min(100, group.length * 20 + touchCount * 10),
      lastSeen,
      lastReaction,
      invalidated,
    };
  });
}

function analyseSide(
  bars: readonly HistoricalCandle[],
  price: number,
  atr: number,
  side: "BUY" | "SELL",
): ZoneSideContext {
  const kind: ZoneKind = side === "BUY" ? "DEMAND_SUPPORT" : "SUPPLY_RESISTANCE";
  const zones = buildZones(bars, atr, side === "BUY" ? "DEMAND" : "SUPPLY")
    .filter((zone) => !zone.invalidated);
  if (!zones.length) {
    return {
      side, kind, status: "NO_ZONE", zone: null, distanceAtr: null,
      candleTouched: false, rejectionConfirmed: false, sweepReclaimConfirmed: false,
      reason: "No active confirmed " + (side === "BUY" ? "demand/support" : "supply/resistance") + " zone is available.",
    };
  }

  const distanceToZone = (zone: PriceActionZone) => (
    price >= zone.lower && price <= zone.upper
      ? 0
      : Math.min(Math.abs(price - zone.lower), Math.abs(price - zone.upper))
  );
  const nearest = [...zones].sort((a, b) => distanceToZone(a) - distanceToZone(b))[0];
  const distanceAtr = distanceToZone(nearest) / atr;
  const status: ZoneProximity = nearest.strengthScore < MIN_ZONE_STRENGTH
    ? "WEAK_ZONE"
    : distanceAtr === 0
      ? "IN_ZONE"
      : distanceAtr <= MAX_ZONE_DISTANCE_ATR
        ? "NEAR_ZONE"
        : "DISTANT";
  const last = bars[bars.length - 1];
  const candleTouched = last.low <= nearest.upper && last.high >= nearest.lower;
  const candleRange = Math.max(last.high - last.low, 1e-12);
  const bodyRatio = Math.abs(last.close - last.open) / candleRange;
  const closeLocation = (last.close - last.low) / candleRange;
  const rejectionConfirmed = side === "BUY"
    ? candleTouched && last.close > last.open && last.close >= nearest.midpoint &&
      bodyRatio >= 0.2 && closeLocation >= 0.6
    : candleTouched && last.close < last.open && last.close <= nearest.midpoint &&
      bodyRatio >= 0.2 && closeLocation <= 0.4;
  const sweepReclaimConfirmed = side === "BUY"
    ? last.low < nearest.lower && last.close > nearest.midpoint
    : last.high > nearest.upper && last.close < nearest.midpoint;

  const reason = status === "DISTANT"
    ? "Nearest active zone is " + distanceAtr.toFixed(2) + " ATR away."
    : status === "WEAK_ZONE"
      ? "Nearest zone is not strong enough yet (" + nearest.strengthScore + "/100; minimum " + MIN_ZONE_STRENGTH + ")."
      : rejectionConfirmed || sweepReclaimConfirmed
        ? "Completed candle rejected the " + (side === "BUY" ? "demand/support" : "supply/resistance") + " zone."
        : "Price is near the " + (side === "BUY" ? "demand/support" : "supply/resistance") + " zone; waiting for a completed rejection.";

  return {
    side, kind, status, zone: nearest,
    distanceAtr: Number(distanceAtr.toFixed(4)),
    candleTouched, rejectionConfirmed, sweepReclaimConfirmed, reason,
  };
}

export function analyzeZoneContext(
  input: readonly HistoricalCandle[],
  price: number,
): ZoneAnalysis {
  const bars = validBars(input);
  const atr = calculateZoneAtr(bars);
  const empty = (side: "BUY" | "SELL", kind: ZoneKind): ZoneSideContext => ({
    side, kind, status: "NO_ZONE", zone: null, distanceAtr: null,
    candleTouched: false, rejectionConfirmed: false, sweepReclaimConfirmed: false,
    reason: "Insufficient completed candles to map " + (side === "BUY" ? "demand/support" : "supply/resistance") + ".",
  });
  if (bars.length < 40 || !isFinitePositive(price) || !isFinitePositive(atr)) {
    return {
      atr: 0,
      demandSupport: empty("BUY", "DEMAND_SUPPORT"),
      supplyResistance: empty("SELL", "SUPPLY_RESISTANCE"),
      candidateSide: null,
      selected: null,
      ambiguous: false,
      pendingConditions: ["Need at least 40 completed candles to map reliable supply/demand and support/resistance zones."],
    };
  }

  const demandSupport = analyseSide(bars, price, atr, "BUY");
  const supplyResistance = analyseSide(bars, price, atr, "SELL");
  const eligible = [demandSupport, supplyResistance]
    .filter((item) => item.status !== "NO_ZONE" && item.status !== "DISTANT")
    .sort((a, b) => (a.distanceAtr ?? Infinity) - (b.distanceAtr ?? Infinity));
  const ambiguous = eligible.length === 2 &&
    Math.abs((eligible[0].distanceAtr ?? Infinity) - (eligible[1].distanceAtr ?? Infinity)) < 0.2;
  const selected = eligible.length > 0 && !ambiguous ? eligible[0] : null;
  const candidateSide = selected?.side ?? null;
  const pendingConditions: string[] = [];

  if (ambiguous) {
    pendingConditions.push("Price is similarly close to both demand/support and supply/resistance. Wait for a clearer zone reaction.");
  } else if (selected) {
    if (selected.status === "WEAK_ZONE") {
      pendingConditions.push("Wait for a stronger, better-tested " + (candidateSide === "BUY" ? "demand/support" : "supply/resistance") + " zone.");
    } else if (!selected.candleTouched) {
      pendingConditions.push("Wait for price to revisit the " + (candidateSide === "BUY" ? "demand/support" : "supply/resistance") + " zone.");
    }
    if (!selected.rejectionConfirmed && !selected.sweepReclaimConfirmed) {
      pendingConditions.push("Wait for a completed-candle rejection or sweep-and-reclaim at the zone.");
    }
  } else {
    pendingConditions.push("Wait for price to approach a confirmed demand/support or supply/resistance zone.");
  }

  return {
    atr,
    demandSupport,
    supplyResistance,
    candidateSide,
    selected,
    ambiguous,
    pendingConditions,
  };
}

function isFinitePositive(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}
