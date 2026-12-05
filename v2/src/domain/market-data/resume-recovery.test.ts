import { describe, expect, it } from "vitest";
import { LONG_BACKGROUND_SUSPENSION_MS, shouldForceResumeRecovery } from "./resume-recovery";

describe("foreground resume recovery", () => {
  const resumedAt = 1_800_000_000_000;

  it("does not force reconnects after a brief app switch", () => {
    expect(shouldForceResumeRecovery(resumedAt - 5_000, resumedAt)).toBe(false);
  });

  it("forces a feed restart after a long background suspension", () => {
    expect(shouldForceResumeRecovery(resumedAt - 60_000, resumedAt)).toBe(true);
  });

  it("uses the documented suspension threshold", () => {
    expect(shouldForceResumeRecovery(
      resumedAt - LONG_BACKGROUND_SUSPENSION_MS,
      resumedAt,
    )).toBe(true);
  });

  it("rejects invalid or future heartbeat timestamps", () => {
    expect(shouldForceResumeRecovery(0, resumedAt)).toBe(false);
    expect(shouldForceResumeRecovery(Number.NaN, resumedAt)).toBe(false);
    expect(shouldForceResumeRecovery(resumedAt + 1, resumedAt)).toBe(false);
  });
});
