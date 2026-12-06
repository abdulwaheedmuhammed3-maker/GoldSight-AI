import { describe, expect, it } from "vitest";
import type { SetupOutcome } from "./outcome-monitor";
import {
  getSetupHistoryOutcomeLabel,
  getSetupReachedTargets,
  isSetupActive,
  matchesSetupHistoryFilter,
} from "./setup-history";

function setup(overrides: Partial<SetupOutcome> = {}): SetupOutcome {
  return {
    signal: {
      id: "XAUUSD:BUY:test:1",
      instrumentId: "XAUUSD",
      side: "BUY",
      timeframe: "15m",
      takeProfits: { tp1: 101, tp2: 102, tp3: 103, tp4: 104 },
    } as SetupOutcome["signal"],
    status: "ACTIVE",
    reachedTargets: [],
    lastEvaluatedSourceTimeMs: 2_000,
    createdAt: 1_000,
    closedAt: null,
    triggeredAtMs: 1_000,
    ...overrides,
  };
}

describe("setup history filters", () => {
  it("includes every saved status in All", () => {
    for (const item of [
      setup(),
      setup({ status: "VOID", closedAt: 3_000 }),
      setup({ status: "SL_HIT", closedAt: 3_000 }),
      setup({ status: "TP4_HIT", closedAt: 3_000 }),
    ]) {
      expect(matchesSetupHistoryFilter(item, "ALL")).toBe(true);
    }
  });

  it("keeps TP1–TP3 progress active until the four-target setup closes", () => {
    for (const status of ["TP1_HIT", "TP2_HIT", "TP3_HIT"] as const) {
      expect(isSetupActive(setup({
        status,
        reachedTargets: [status.replace("_HIT", "") as "TP1" | "TP2" | "TP3"],
      }))).toBe(true);
    }
    expect(isSetupActive(setup({
      status: "TP3_HIT",
      signal: { takeProfits: { tp1: 101, tp2: 102, tp3: 103 } } as SetupOutcome["signal"],
      closedAt: 3_000,
    }))).toBe(false);
  });

  it("filters active, void, SL and TP outcomes independently", () => {
    const active = setup();
    const voided = setup({ status: "VOID", closedAt: 3_000 });
    const stopped = setup({ status: "SL_HIT", closedAt: 3_000 });
    const targetOnly = setup({ status: "TP2_HIT", reachedTargets: ["TP1", "TP2"] });
    const targetThenStopped = setup({
      status: "SL_HIT",
      reachedTargets: ["TP1", "TP2"],
      closedAt: 3_000,
    });

    expect(matchesSetupHistoryFilter(active, "ACTIVE")).toBe(true);
    expect(matchesSetupHistoryFilter(voided, "VOID")).toBe(true);
    expect(matchesSetupHistoryFilter(stopped, "SL_HIT")).toBe(true);
    expect(matchesSetupHistoryFilter(targetOnly, "TP_HIT")).toBe(true);
    expect(matchesSetupHistoryFilter(targetThenStopped, "TP_HIT")).toBe(true);
    expect(matchesSetupHistoryFilter(voided, "ACTIVE")).toBe(false);
  });

  it("recovers TP progress from a saved TP status when the target list is empty", () => {
    const stored = setup({ status: "TP2_HIT", reachedTargets: [] });
    expect(getSetupHistoryOutcomeLabel(stored)).toBe("TP2 HIT");
    expect(getSetupReachedTargets(stored)).toEqual(["TP1", "TP2"]);
  });

  it("shows combined TP and SL results in the history label", () => {
    expect(getSetupHistoryOutcomeLabel(setup({
      status: "SL_HIT",
      reachedTargets: ["TP1", "TP2", "TP3"],
      closedAt: 3_000,
    }))).toBe("TP3 + SL");
    expect(getSetupHistoryOutcomeLabel(setup({
      status: "VOID",
      closedAt: 3_000,
      voidReason: "Price reached TP1 before entry.",
    }))).toBe("VOID");
  });
});
