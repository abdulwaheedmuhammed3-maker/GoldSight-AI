import { describe, expect, it } from "vitest";
import type { DemoPosition } from "./demo-trading";
import {
  getDemoTradeResultR,
  calculateDemoTradePnl,
  calculateTodayDemoPnl,
  selectClosedDemoPositions,
  summarizeDemoTrades,
} from "./demo-portfolio";

function makePosition(
  id: string,
  overrides: Partial<DemoPosition> = {},
): DemoPosition {
  return {
    id,
    signal: {
      id,
      instrumentId: "XAUUSD",
      side: "BUY",
      timeframe: "15m",
    } as DemoPosition["signal"],
    status: "CLOSED",
    entryPrice: 2_000,
    stopLoss: 1_990,
    takeProfits: { tp1: 2_010, tp2: 2_020, tp3: 2_030, tp4: 2_040 },
    riskPercent: 1,
    riskAmount: 100,
    realizedPnl: 200,
    remainingFraction: 0,
    reachedTargets: ["TP1", "TP2", "TP3", "TP4"],
    openedAtMs: 1_000,
    closedAtMs: 2_000,
    exitPrice: 2_040,
    closeReason: "TP4",
    lastMarkPrice: 2_040,
    unrealizedPnl: 0,
    ...overrides,
  };
}

describe("demo portfolio selectors", () => {
  it("shows only closed demo positions and sorts by close time newest first", () => {
    const older = makePosition("older", { closedAtMs: 1_500 });
    const newest = makePosition("newest", { closedAtMs: 3_000 });
    const open = makePosition("open", { status: "OPEN", closedAtMs: null });

    expect(selectClosedDemoPositions([older, open, newest]).map((position) => position.id))
      .toEqual(["newest", "older"]);
  });

  it("filters completed demo positions by the selected instruments", () => {
    const gold = makePosition("gold");
    const bitcoin = makePosition("bitcoin", {
      signal: { ...gold.signal, id: "bitcoin", instrumentId: "BTCUSD" },
    });

    expect(selectClosedDemoPositions([gold, bitcoin], new Set(["BTCUSD"])).map((position) => position.id))
      .toEqual(["bitcoin"]);
  });

  it("calculates R from the actual demo realized result and original risk", () => {
    expect(getDemoTradeResultR(makePosition("winner"))).toBe(2);
    expect(getDemoTradeResultR(makePosition("no-risk", { riskAmount: 0 }))).toBe(0);
  });

  it("summarizes closed demo P&L, win rate, profit factor and R multiples", () => {
    const winner = makePosition("winner", { realizedPnl: 200, riskAmount: 100 });
    const loser = makePosition("loser", { realizedPnl: -100, riskAmount: 100, closeReason: "SL" });
    const flat = makePosition("flat", { realizedPnl: 0, riskAmount: 100, closeReason: "MANUAL" });
    const open = makePosition("open", {
      status: "OPEN",
      realizedPnl: 9_999,
      closedAtMs: null,
    });

    const summary = summarizeDemoTrades([winner, loser, flat]);

    expect(summary.count).toBe(3);
    expect(summary.wins).toBe(1);
    expect(summary.losses).toBe(1);
    expect(summary.breakeven).toBe(1);
    expect(summary.winRate).toBeCloseTo(100 / 3);
    expect(summary.netPnl).toBe(100);
    expect(summary.grossProfit).toBe(200);
    expect(summary.grossLoss).toBe(100);
    expect(summary.profitFactor).toBe(2);
    expect(summary.averageR).toBeCloseTo(1 / 3);
    expect(summary.bestR).toBe(2);
    expect(summary.worstR).toBe(-1);
    expect(summarizeDemoTrades([open]).count).toBe(0);
  });

  it("calculates account trade P&L from demo positions without including cash deposits", () => {
    const partiallyRealizedOpen = makePosition("partial-open", {
      status: "OPEN",
      realizedPnl: 50,
      unrealizedPnl: 25,
      closedAtMs: null,
    });
    const closed = makePosition("closed", { realizedPnl: -10 });
    expect(calculateDemoTradePnl([partiallyRealizedOpen, closed])).toBe(65);
  });

  it("calculates today's P&L from trades closed or opened during the local day", () => {
    const now = new Date(2026, 11, 6, 15, 30, 0).getTime();
    const todayStart = new Date(2026, 11, 6, 0, 0, 0).getTime();
    const yesterday = new Date(2026, 11, 5, 10, 0, 0).getTime();
    const tomorrow = new Date(2026, 11, 7, 0, 0, 0).getTime();

    const closedToday = makePosition("closed-today", {
      openedAtMs: yesterday,
      closedAtMs: now,
      realizedPnl: 120,
    });
    const openedToday = makePosition("open-today", {
      status: "OPEN",
      openedAtMs: todayStart,
      closedAtMs: null,
      realizedPnl: 30,
      unrealizedPnl: 20,
    });
    const closedYesterday = makePosition("closed-yesterday", {
      openedAtMs: yesterday,
      closedAtMs: yesterday,
      realizedPnl: 900,
    });
    const openFromYesterday = makePosition("open-yesterday", {
      status: "OPEN",
      openedAtMs: yesterday,
      closedAtMs: null,
      realizedPnl: 800,
      unrealizedPnl: 700,
    });
    const closesTomorrow = makePosition("closes-tomorrow", {
      status: "CLOSED",
      openedAtMs: todayStart,
      closedAtMs: tomorrow,
      realizedPnl: 500,
    });

    expect(calculateTodayDemoPnl([
      closedToday,
      openedToday,
      closedYesterday,
      openFromYesterday,
      closesTomorrow,
    ], now)).toBe(170);
  });

  it("returns zero today's P&L when no demo positions qualify for the local day", () => {
    const now = new Date(2026, 11, 6, 15, 30, 0).getTime();
    const yesterday = new Date(2026, 11, 5, 10, 0, 0).getTime();
    const closedYesterday = makePosition("closed-yesterday", {
      openedAtMs: yesterday,
      closedAtMs: yesterday,
      realizedPnl: 400,
    });
    expect(calculateTodayDemoPnl([closedYesterday], now)).toBe(0);
  });

  it("returns an empty summary when no demo trades have closed", () => {
    const summary = summarizeDemoTrades([]);
    expect(summary).toMatchObject({
      count: 0,
      wins: 0,
      losses: 0,
      breakeven: 0,
      winRate: 0,
      netPnl: 0,
      grossProfit: 0,
      grossLoss: 0,
      profitFactor: 0,
      averageR: 0,
      bestR: null,
      worstR: null,
    });
  });
});
