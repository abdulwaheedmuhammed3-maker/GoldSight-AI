import { Capacitor, registerPlugin } from "@capacitor/core";
import { verifyNativeBackupWrite } from "../domain/backup/backup-file-verification";

export interface BackupFileSaveResult {
  saved: boolean;
  cancelled: boolean;
  fileName?: string;
  bytesWritten?: number;
  providerSizeBytes?: number;
  providerSizeAvailable?: boolean;
  verified?: boolean;
}

interface BackupFilePlugin {
  save(options: { fileName: string; contents: string }): Promise<BackupFileSaveResult>;
}

const NativeBackupFile = registerPlugin<BackupFilePlugin>("BackupFile");

/** True when the app can show Android's native Create Document dialog. */
export function canSaveBackupToDevice(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.getPlatform() === "android";
}

/**
 * Write an encrypted backup using Android's Storage Access Framework.
 * The native plugin reads the selected file back and verifies its bytes before
 * this function returns successfully. Android document-provider size metadata
 * is returned separately so the UI can detect a zero-byte Downloads entry.
 */
export async function saveBackupToDevice(
  fileName: string,
  contents: string,
): Promise<BackupFileSaveResult> {
  if (!canSaveBackupToDevice()) {
    throw new Error("Native backup saving is available in the Android APK only.");
  }
  const result = await NativeBackupFile.save({ fileName, contents });
  const expectedBytes = new TextEncoder().encode(contents).length;
  verifyNativeBackupWrite(result, expectedBytes);
  return result;
}
