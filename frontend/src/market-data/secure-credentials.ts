import { Capacitor, registerPlugin } from "@capacitor/core";

interface SecureCredentialsPlugin {
  clearSiftingIoKey(options?: Record<string, never>): Promise<{ cleared: boolean }>;
}

const SecureCredentials = registerPlugin<SecureCredentialsPlugin>("SecureCredentials");

/** One-time migration cleanup for keys saved by older V1 builds. */
export async function clearSiftingIoCredential(): Promise<void> {
  if (!Capacitor.isNativePlatform() || Capacitor.getPlatform() !== "android") return;
  const result = await SecureCredentials.clearSiftingIoKey({});
  if (!result.cleared) throw new Error("Android did not confirm removal of the retired SiftingIO key.");
}
