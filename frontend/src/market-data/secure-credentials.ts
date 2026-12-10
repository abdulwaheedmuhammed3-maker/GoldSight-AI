import { Capacitor, registerPlugin } from "@capacitor/core";

interface SecureCredentialsPlugin {
  clearSiftingIoKey(options?: Record<string, never>): Promise<{ cleared: boolean }>;
  getDemoWriteToken(options?: Record<string, never>): Promise<{ token: string }>;
  setDemoWriteToken(options: { token: string }): Promise<{ saved: boolean }>;
  clearDemoWriteToken(options?: Record<string, never>): Promise<{ cleared: boolean }>;
  isBiometricUnlockEnabled(options?: Record<string, never>): Promise<{ enabled: boolean; available: boolean }>;
  setBiometricUnlockEnabled(options: { enabled: boolean }): Promise<{ enabled: boolean }>;
  authenticateBiometric(options?: Record<string, never>): Promise<{ authenticated: boolean }>;
}

const SecureCredentials = registerPlugin<SecureCredentialsPlugin>("SecureCredentials");

function isAndroidSecureStore(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.getPlatform() === "android";
}

/** Read the shared demo key from Android Keystore-backed encrypted storage. */
export async function readDemoWriteToken(): Promise<string | null> {
  if (!isAndroidSecureStore()) return null;
  const result = await SecureCredentials.getDemoWriteToken({});
  return typeof result.token === "string" && result.token.length > 0 ? result.token : null;
}

/** Store the shared demo key encrypted with a non-exportable Android Keystore key. */
export async function saveDemoWriteToken(token: string): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const result = await SecureCredentials.setDemoWriteToken({ token });
  if (!result.saved) throw new Error("Android did not confirm secure storage of the TradeSight access key.");
}

/** Remove the encrypted demo key and its Android Keystore key. */
export async function clearDemoWriteToken(): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const result = await SecureCredentials.clearDemoWriteToken({});
  if (!result.cleared) throw new Error("Android did not confirm removal of the TradeSight access key.");
}


/** Report whether Android fingerprint unlock is enrolled and enabled for TradeSight. */
export async function biometricUnlockStatus(): Promise<{ enabled: boolean; available: boolean }> {
  if (!isAndroidSecureStore()) return { enabled: false, available: false };
  return SecureCredentials.isBiometricUnlockEnabled({});
}

/** Require a successful Android biometric prompt before enabling fingerprint unlock. */
export async function enableBiometricUnlock(): Promise<void> {
  if (!isAndroidSecureStore()) throw new Error('Fingerprint unlock is available in the Android app only.');
  const result = await SecureCredentials.authenticateBiometric({});
  if (!result.authenticated) throw new Error('Fingerprint verification was not completed.');
  const saved = await SecureCredentials.setBiometricUnlockEnabled({ enabled: true });
  if (!saved.enabled) throw new Error('Android could not enable fingerprint unlock.');
}

/** Disable the biometric gate; name and PIN sign-in remain available. */
export async function disableBiometricUnlock(): Promise<void> {
  if (!isAndroidSecureStore()) return;
  await SecureCredentials.setBiometricUnlockEnabled({ enabled: false });
}

/** Prompt for a fingerprint when the device has biometric unlock enabled. */
export async function authenticateBiometricUnlock(): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const status = await biometricUnlockStatus();
  if (!status.enabled) return;
  if (!status.available) throw new Error('No enrolled fingerprint is available on this device.');
  const result = await SecureCredentials.authenticateBiometric({});
  if (!result.authenticated) throw new Error('Fingerprint verification was not completed.');
}

/** One-time migration cleanup for keys saved by older V1 builds. */
export async function clearSiftingIoCredential(): Promise<void> {
  if (!isAndroidSecureStore()) return;
  const result = await SecureCredentials.clearSiftingIoKey({});
  if (!result.cleared) throw new Error("Android did not confirm removal of the retired SiftingIO key.");
}
