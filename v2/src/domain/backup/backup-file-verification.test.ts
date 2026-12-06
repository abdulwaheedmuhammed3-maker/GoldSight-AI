import { describe, expect, it } from "vitest";
import { verifyNativeBackupWrite } from "./backup-file-verification";

describe("native backup write verification", () => {
  it("accepts an exact non-empty read-back receipt", () => {
    expect(verifyNativeBackupWrite({
      saved: true,
      verified: true,
      fileName: "tradesight-backup.json",
      bytesWritten: 512,
    }, 512)).toBe(512);
  });

  it("rejects a zero-byte file", () => {
    expect(() => verifyNativeBackupWrite({
      saved: true,
      verified: true,
      bytesWritten: 0,
    }, 512)).toThrow(/verification failed/i);
  });

  it("rejects a truncated file", () => {
    expect(() => verifyNativeBackupWrite({
      saved: true,
      verified: true,
      bytesWritten: 100,
    }, 512)).toThrow(/512 bytes were expected/i);
  });

  it("rejects an empty generated backup", () => {
    expect(() => verifyNativeBackupWrite({
      saved: true,
      verified: true,
      bytesWritten: 0,
    }, 0)).toThrow(/generated an empty backup/i);
  });

  it("rejects success claims without read-back verification", () => {
    expect(() => verifyNativeBackupWrite({
      saved: true,
      bytesWritten: 512,
    }, 512)).toThrow(/did not verify/i);
  });

  it("rejects cancelled saves instead of showing success", () => {
    expect(() => verifyNativeBackupWrite({
      saved: false,
      cancelled: true,
    }, 512)).toThrow(/cancelled/i);
  });
});
