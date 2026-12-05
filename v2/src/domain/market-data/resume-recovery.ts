export const LONG_BACKGROUND_SUSPENSION_MS = 15_000;

/**
 * True when the foreground heartbeat or explicit hidden timestamp shows that
 * Android/browser execution was suspended long enough to make sockets suspect.
 */
export function shouldForceResumeRecovery(
  lastForegroundHeartbeatAtMs: number,
  nowMs: number,
  thresholdMs = LONG_BACKGROUND_SUSPENSION_MS,
): boolean {
  if (
    !Number.isFinite(lastForegroundHeartbeatAtMs) ||
    !Number.isFinite(nowMs) ||
    lastForegroundHeartbeatAtMs <= 0 ||
    nowMs < lastForegroundHeartbeatAtMs
  ) return false;
  return nowMs - lastForegroundHeartbeatAtMs >= Math.max(0, thresholdMs);
}
