import { describe, expect, it } from "vitest";
import type { HistoricalCandle } from "../market-data/feed-adapter";
import { analyzeZoneContext } from "./zone-analysis";

const step = 300;
const pattern = [
  { open: 100.5, high: 102, low: 99.5, close: 101 },
  { open: 101, high: 103, low: 100.5, close: 102 },
  { open: 102, high: 103, low: 100, close: 101.5 },
  { open: 101.5, high: 102, low: 99, close: 100.5 },
  { open: 100.5, high: 101, low: 98, close: 99.5 },
  { open: 99.5, high: 101, low: 98.8, close: 100.5 },
  { open: 100.5, high: 102, low: 100, close: 101.5 },
  { open: 101.5, high: 104, low: 101, close: 102.5 },
  { open: 102.5, high: 103, low: 100.5, close: 101.5 },
  { open: 101.5, high: 102, low: 99, close: 100.5 },
];

function candles(side: "BUY" | "SELL", reaction = true): HistoricalCandle[] {
  const result: HistoricalCandle[] = Array.from({ length: 6 }, (_, cycle) =>
    pattern.map((bar, index) => ({
      ...bar,
      time: (cycle * pattern.length + index) * step,
      closed: true,
    })),
  ).flat();

  const index = result.length;
  const finalBar = side === "BUY"
    ? reaction
      ? { open: 98.6, high: 100.3, low: 97.7, close: 100.1 }
      : { open: 100.2, high: 101.2, low: 99.6, close: 100.4 }
    : reaction
      ? { open: 103.4, high: 104.5, low: 101.7, close: 102.0 }
      : { open: 101.0, high: 102.0, low: 100.4, close: 100.8 };
  result.push({ ...finalBar, time: index * step, closed: true });
  return result;
}

describe("supply, demand, support and resistance zone analysis", () => {
  it("identifies a completed demand/support rejection as a BUY candidate", () => {
    const result = analyzeZoneContext(candles("BUY"), 99.5);
    expect(result.candidateSide).toBe("BUY");
    expect(result.selected?.kind).toBe("DEMAND_SUPPORT");
    expect(result.selected?.status).toBe("NEAR_ZONE");
    expect(result.selected?.rejectionConfirmed).toBe(true);
    expect(result.selected?.zone?.invalidated).toBe(false);
    expect(result.selected?.zone?.upper).toBeGreaterThan(result.selected?.zone?.lower ?? Number.POSITIVE_INFINITY);
  });

  it("identifies a completed supply/resistance rejection as a SELL candidate", () => {
    const result = analyzeZoneContext(candles("SELL"), 102.5);
    expect(result.candidateSide).toBe("SELL");
    expect(result.selected?.kind).toBe("SUPPLY_RESISTANCE");
    expect(result.selected?.rejectionConfirmed).toBe(true);
    expect(result.selected?.zone?.upper).toBeGreaterThan(result.selected?.zone?.lower ?? Number.POSITIVE_INFINITY);
  });

  it("keeps a zone touch visible as a candidate while waiting for rejection", () => {
    const result = analyzeZoneContext(candles("BUY", false), 99.5);
    expect(result.candidateSide).toBe("BUY");
    expect(result.selected?.rejectionConfirmed).toBe(false);
    expect(result.pendingConditions.some((item) => item.includes("completed-candle rejection"))).toBe(true);
  });

  it("ignores a demand zone after a completed close invalidates it", () => {
    const bars = candles("BUY");
    const index = bars.length;
    bars.push({
      time: index * step,
      open: 98,
      high: 99,
      low: 96,
      close: 97,
      closed: true,
    });
    const result = analyzeZoneContext(bars, 97);
    expect(result.demandSupport.status).toBe("NO_ZONE");
    expect(result.demandSupport.zone).toBeNull();
  });

  it("does not choose a side when price is equally close to demand and supply", () => {
    const bars = candles("BUY", false);
    for (let index = 0; index < 14; index += 1) {
      const stamp = bars.length * step;
      bars.push({
        time: stamp,
        open: 100,
        high: 106,
        low: 96,
        close: 101,
        closed: true,
      });
    }
    const result = analyzeZoneContext(bars, 101);
    expect(result.ambiguous).toBe(true);
    expect(result.candidateSide).toBeNull();
    expect(result.pendingConditions.some((item) => item.includes("similarly close"))).toBe(true);
  });
});
