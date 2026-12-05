import type { FeedStatus } from "./feed-adapter";
import type { InstrumentQuoteState } from "./types";
import { isSnapshotQuote } from "./types";

export interface FeedRecoveryPolicy {
  readonly maxLiveQuoteAgeMs: number;
  readonly noQuoteGraceMs: number;
  readonly snapshotGraceMs: number;
}

/**
 * Decides whether a feed needs a reconnect without treating a recent REST
 * reference snapshot as a live trading quote. CONNECTING sockets are allowed
 * to finish their own adapter-level timeout/retry cycle.
 */
export function shouldRecoverFeed(
  status: FeedStatus,
  quoteState: InstrumentQuoteState,
  nowMs: number,
  policy: FeedRecoveryPolicy,
): boolean {
  if (status === "CONNECTING") return false;

  const quote = quoteState.quote;
  const ageMs = quoteState.quoteAgeMs;

  if (quote && isSnapshotQuote(quote)) {
    return ageMs === null || ageMs > Math.max(0, policy.snapshotGraceMs);
  }

  if (status === "DISCONNECTED" || status === "ERROR") return true;

  if (!quote) {
    const connectedAt = quoteState.connectionStartedAtMs;
    return connectedAt === null || nowMs - connectedAt >= Math.max(0, policy.noQuoteGraceMs);
  }

  return status !== "CONNECTED" ||
    quoteState.freshness !== "LIVE" ||
    ageMs === null ||
    ageMs > Math.max(0, policy.maxLiveQuoteAgeMs);
}
