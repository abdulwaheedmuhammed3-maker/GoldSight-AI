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

  // The first frame on a SiftingIO subscription is explicitly a cached
  // WebSocket snapshot. Do not tear down the whole shared five-symbol socket
  // just because that one symbol has not produced its next tick yet. An actual
  // socket failure still changes status to DISCONNECTED/ERROR and is recovered.
  if (status === "CONNECTED" && quote?.transport === "WEBSOCKET_SNAPSHOT") return false;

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


export interface SharedFeedRecoveryCandidate {
  readonly status: FeedStatus;
  readonly quoteState: InstrumentQuoteState;
  readonly policy: FeedRecoveryPolicy;
}

/**
 * A SiftingIO adapter owns one socket for every selected symbol. Never recycle
 * that shared socket because only one instrument has an expired REST/initial
 * snapshot while the other selected symbols are still delivering live ticks.
 * Reconnect the group only when every active symbol needs recovery.
 */
export function shouldRecoverSharedFeed(
  candidates: readonly SharedFeedRecoveryCandidate[],
  nowMs: number,
  allowDisconnectedRetry = true,
): boolean {
  if (candidates.length === 0) return false;
  if (!allowDisconnectedRetry && candidates.some(({ status }) =>
    status === "DISCONNECTED" || status === "ERROR"
  )) return false;
  return candidates.every(({ status, quoteState, policy }) =>
    shouldRecoverFeed(status, quoteState, nowMs, policy)
  );
}
