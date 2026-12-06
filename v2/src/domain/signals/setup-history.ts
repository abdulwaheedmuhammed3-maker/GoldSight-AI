import type { SetupOutcome } from "./outcome-monitor";

export type SetupHistoryFilter = "ALL" | "ACTIVE" | "VOID" | "SL_HIT" | "TP_HIT";

export const SETUP_HISTORY_FILTERS: readonly {
  readonly id: SetupHistoryFilter;
  readonly label: string;
}[] = [
  { id: "ALL", label: "All" },
  { id: "ACTIVE", label: "Active" },
  { id: "VOID", label: "Void" },
  { id: "SL_HIT", label: "SL hit" },
  { id: "TP_HIT", label: "TP hit" },
];

export function isSetupActive(setup: SetupOutcome): boolean {
  if (setup.closedAt !== null) return false;
  if (setup.status === "VOID" || setup.status === "SL_HIT" || setup.status === "TP4_HIT") return false;
  if (setup.status === "TP3_HIT" && !Number.isFinite(setup.signal.takeProfits.tp4)) return false;
  return true;
}

export function matchesSetupHistoryFilter(
  setup: SetupOutcome,
  filter: SetupHistoryFilter,
): boolean {
  switch (filter) {
    case "ALL":
      return true;
    case "ACTIVE":
      return isSetupActive(setup);
    case "VOID":
      return setup.status === "VOID";
    case "SL_HIT":
      return setup.status === "SL_HIT";
    case "TP_HIT":
      return setup.reachedTargets.length > 0 || setup.status.startsWith("TP");
  }
}

export function getSetupReachedTargets(
  setup: SetupOutcome,
): readonly ("TP1" | "TP2" | "TP3" | "TP4")[] {
  const reached = new Set(setup.reachedTargets);
  const statusMatch = setup.status.match(/^TP([1-4])_HIT$/);
  const highest = statusMatch ? Number(statusMatch[1]) : 0;
  for (let target = 1; target <= highest; target += 1) {
    reached.add(("TP" + target) as "TP1" | "TP2" | "TP3" | "TP4");
  }
  const orderedTargets = ["TP1", "TP2", "TP3", "TP4"] as const;
  return orderedTargets.filter((target) => reached.has(target));
}

export function getSetupHistoryOutcomeLabel(setup: SetupOutcome): string {
  const highestTarget = getSetupReachedTargets(setup).reduce((highest, target) => {
    const number = Number(target.slice(2));
    return Number.isFinite(number) ? Math.max(highest, number) : highest;
  }, 0);

  if (setup.status === "VOID") return "VOID";
  if (setup.status === "SL_HIT") {
    return highestTarget > 0 ? "TP" + highestTarget + " + SL" : "SL HIT";
  }
  if (highestTarget > 0) return "TP" + highestTarget + " HIT";
  if (isSetupActive(setup)) {
    return setup.triggeredAtMs === null ? "WAITING ENTRY" : "ACTIVE";
  }
  if (setup.status === "TP4_HIT") return "TP4 HIT";
  if (setup.status === "TP3_HIT") return "TP3 HIT";
  return setup.status.replaceAll("_", " ");
}
