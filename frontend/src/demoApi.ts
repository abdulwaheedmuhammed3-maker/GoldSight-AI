import { Capacitor, registerPlugin } from '@capacitor/core';

const DEMO_API_BASE_URL = 'https://goldsight-ai-api.onrender.com';
const LEGACY_SESSION_TOKEN_KEY = 'tradesight-demo-write-token-v1';

type SecureCredentialsPlugin = {
  getDemoSessionToken(): Promise<{ token?: string }>;
  saveDemoSessionToken(options: { token: string }): Promise<{ saved: boolean }>;
  clearDemoSessionToken(): Promise<{ cleared: boolean }>;
};

const SecureCredentials = registerPlugin<SecureCredentialsPlugin>('SecureCredentials');

let nativeSessionToken: string | null = null;
let sessionInitialization: Promise<void> | null = null;
let tokenPromptAttempted = false;

function clearLegacyBrowserToken(): string | null {
  try {
    const existing = window.sessionStorage.getItem(LEGACY_SESSION_TOKEN_KEY);
    window.sessionStorage.removeItem(LEGACY_SESSION_TOKEN_KEY);
    return existing?.trim() || null;
  } catch {
    return null;
  }
}

async function readNativeSessionToken(): Promise<string | null> {
  try {
    const result = await SecureCredentials.getDemoSessionToken();
    const token = result?.token?.trim() || '';
    return token || null;
  } catch {
    return null;
  }
}

async function clearNativeSessionToken(): Promise<void> {
  nativeSessionToken = null;
  try {
    await SecureCredentials.clearDemoSessionToken();
  } catch {
    // A missing native credential must never prevent the app from opening.
  }
}

async function checkExistingSession(native: boolean, token: string | null): Promise<boolean> {
  const headers = new Headers();
  if (native && token) headers.set('X-Demo-Session-Token', token);
  const response = await fetch(`${DEMO_API_BASE_URL}/api/v1/demo/session`, {
    method: 'GET',
    headers,
    credentials: 'include',
    cache: 'no-store',
  });
  if (response.ok) return true;
  if (response.status === 401 || response.status === 403) return false;
  const body = await response.json().catch(() => null);
  throw new Error(body?.detail || `Demo session check failed (${response.status}).`);
}

async function establishDemoSession(): Promise<void> {
  const native = Capacitor.isNativePlatform();

  if (native) {
    const savedToken = await readNativeSessionToken();
    if (savedToken && await checkExistingSession(true, savedToken)) {
      nativeSessionToken = savedToken;
      return;
    }
    if (savedToken) await clearNativeSessionToken();
  } else if (await checkExistingSession(false, null)) {
    return;
  }

  // One-time migration: exchange any key retained by the old V1 build, then
  // immediately remove it. New builds never persist DEMO_WRITE_TOKEN in JS storage.
  const legacyToken = native ? null : clearLegacyBrowserToken();
  let writeToken = legacyToken || '';
  if (!writeToken) {
    if (tokenPromptAttempted) {
      throw new Error('Demo access needs to be linked once. Reload TradeSight to retry.');
    }
    tokenPromptAttempted = true;
    const entered = window.prompt(
      'Link this TradeSight device to the shared demo account. Enter the shared demo access key once:',
    );
    writeToken = entered?.trim() || '';
  }

  if (!writeToken) {
    throw new Error('The shared demo access key is required to link this device.');
  }

  const headers = new Headers({ 'X-Demo-Write-Token': writeToken });
  if (native) headers.set('X-TradeSight-Native-Client', 'true');
  const response = await fetch(`${DEMO_API_BASE_URL}/api/v1/demo/session`, {
    method: 'POST',
    headers,
    credentials: 'include',
    cache: 'no-store',
  });
  // Do not retain the master write key after the server has exchanged it.
  writeToken = '';
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(body?.detail || `Could not link the demo device (${response.status}).`);
  }

  if (native) {
    const issuedToken = typeof body?.session_token === 'string' ? body.session_token : '';
    if (!issuedToken) throw new Error('The server did not issue a secure Android demo session.');
    await SecureCredentials.saveDemoSessionToken({ token: issuedToken });
    nativeSessionToken = issuedToken;
  }
}

async function ensureDemoSession(): Promise<void> {
  if (!sessionInitialization) {
    sessionInitialization = establishDemoSession();
  }
  try {
    await sessionInitialization;
  } finally {
    sessionInitialization = null;
  }
}

/** Sends the scoped persistent device session; the shared backend master key is never cached. */
export async function demoApiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  await ensureDemoSession();

  const headers = new Headers(init.headers);
  if (Capacitor.isNativePlatform() && nativeSessionToken) {
    headers.set('X-Demo-Session-Token', nativeSessionToken);
  }
  const response = await fetch(input, {
    ...init,
    headers,
    credentials: 'include',
  });

  if (response.status === 401 || response.status === 403) {
    // Expired/revoked scoped sessions are removed. The next request may relink
    // once; ordinary successful launches never ask for the master key again.
    if (Capacitor.isNativePlatform()) {
      await clearNativeSessionToken();
    }
    sessionInitialization = null;
  }
  return response;
}
