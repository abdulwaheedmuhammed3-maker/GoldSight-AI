export interface NativeBackupWriteReceipt {
  readonly saved: boolean;
  readonly cancelled?: boolean;
  readonly fileName?: string;
  readonly bytesWritten?: number;
  readonly verified?: boolean;
}

/** Accept only a non-empty Android file that was read back and byte-verified. */
export function verifyNativeBackupWrite(
  receipt: NativeBackupWriteReceipt,
  expectedBytes: number,
): number {
  if (!receipt.saved) {
    throw new Error(receipt.cancelled
      ? "Backup save was cancelled. No verified backup was created."
      : "Android did not confirm that the backup was saved.");
  }
  if (!Number.isSafeInteger(expectedBytes) || expectedBytes <= 0) {
    throw new Error("TradeSight generated an empty backup. No file was saved.");
  }
  if (receipt.verified !== true) {
    throw new Error("Android did not verify the saved backup by reading it back. Do not use this file for recovery.");
  }
  if (!Number.isSafeInteger(receipt.bytesWritten) || receipt.bytesWritten !== expectedBytes) {
    throw new Error(
      "Backup verification failed: Android reported " +
      String(receipt.bytesWritten ?? 0) + " bytes, but " +
      expectedBytes + " bytes were expected. Do not use this file for recovery.",
    );
  }
  return expectedBytes;
}
