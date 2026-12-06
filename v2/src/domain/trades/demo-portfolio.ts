import type { DemoPosition } from "./demo-trading";

export interface DemoPortfolioSummary {
  readonly count: number;
  readonly wins: number;
  readonly losses: number;
  readonly breakeven: number;
  readonly winRate: number;
  readonly netPnl: number;
  readonly grossProfit: number;
  readonly grossLoss: number;
  /** null means there were profits but no realized losses. */
  readonly profitFactor: number | null;
  readonly averageR: number;
  readonly bestR: number | null;
  readonly worstR: number | null;
}

/** The R result of a fully closed demo position, using its original risk budget. */
export function getDemoTradeResultR(position: DemoPosition): number {
  if (!Number.isFinite(position.riskAmount) || position.riskAmount <= 0) return 0;
  if (!Number.isFinite(position.realizedPnl)) return 0;
  return position.realizedPnl / position.riskAmount;
}

/** Sum realized results plus floating P&L on open demo positions; deposits are never included. */
export function calculateDemoTradePnl(positions: readonly DemoPosition[]): number {
  return positions.reduce((sum, position) => {
    const realized = Number.isFinite(position.realizedPnl) ? position.realizedPnl : 0;
    const floating = position.status === "OPEN" && Number.isFinite(position.unrealizedPnl)
      ? position.unrealizedPnl
      : 0;
    return sum + realized + floating;
  }, 0);
}

/**
 * Today's demo P&L uses the device's local calendar day:
 * - closed positions count when they were closed today;
 * - open positions count when they were opened today, including their
 *   realized partial exits and current floating P&L.
 *
 * Cash deposits and starting balance are never included. The position model
 * does not timestamp partial exits individually, so partial exits on older
 * still-open positions cannot be attributed to a specific day.
 */
export function calculateTodayDemoPnl(
  positions: readonly DemoPosition[],
  nowMs = Date.now(),
): number {
  const dayStart = new Date(nowMs);
  dayStart.setHours(0, 0, 0, 0);
  const startMs = dayStart.getTime();
  const nextDay = new Date(dayStart);
  nextDay.setDate(nextDay.getDate() + 1);
  const endMs = nextDay.getTime();

  return positions.reduce((total, position) => {
    if (position.status === "CLOSED") {
      const closedAt = position.closedAtMs;
      if (closedAt === null || closedAt < startMs || closedAt >= endMs) return total;
      return total + (Number.isFinite(position.realizedPnl) ? position.realizedPnl : 0);
    }

    if (position.openedAtMs < startMs || position.openedAtMs >= endMs) return total;
    const realized = Number.isFinite(position.realizedPnl) ? position.realizedPnl : 0;
    const floating = Number.isFinite(position.unrealizedPnl) ? position.unrealizedPnl : 0;
    return total + realized + floating;
  }, 0);
}

/** Return only completed demo positions, newest close first. */
export function selectClosedDemoPositions(
  positions: readonly DemoPosition[],
  visibleInstrumentIds?: ReadonlySet<string>,
): DemoPosition[] {
  return positions
    .filter((position) =>
      position.status === "CLOSED" &&
      (!visibleInstrumentIds || visibleInstrumentIds.has(position.signal.instrumentId)),
    )
    .sort((left, right) => (right.closedAtMs ?? 0) - (left.closedAtMs ?? 0));
}

/** Summarize realized demo results only. Floating P&L on open positions is excluded. */
export function summarizeDemoTrades(positions: readonly DemoPosition[]): DemoPortfolioSummary {
  const results = positions
    .filter((position) => position.status === "CLOSED")
    .map((position) => ({
      pnl: Number.isFinite(position.realizedPnl) ? position.realizedPnl : 0,
      resultR: getDemoTradeResultR(position),
    }));
  const wins = results.filter((result) => result.pnl > 0);
  const losses = results.filter((result) => result.pnl < 0);
  const breakeven = results.length - wins.length - losses.length;
  const netPnl = results.reduce((sum, result) => sum + result.pnl, 0);
  const grossProfit = wins.reduce((sum, result) => sum + result.pnl, 0);
  const grossLoss = Math.abs(losses.reduce((sum, result) => sum + result.pnl, 0));
  const netR = results.reduce((sum, result) => sum + result.resultR, 0);

  return {
    count: results.length,
    wins: wins.length,
    losses: losses.length,
    breakeven,
    winRate: results.length ? wins.length / results.length * 100 : 0,
    netPnl,
    grossProfit,
    grossLoss,
    profitFactor: grossLoss > 0 ? grossProfit / grossLoss : grossProfit > 0 ? null : 0,
    averageR: results.length ? netR / results.length : 0,
    bestR: results.length ? Math.max(...results.map((result) => result.resultR)) : null,
    worstR: results.length ? Math.min(...results.map((result) => result.resultR)) : null,
  };
}
