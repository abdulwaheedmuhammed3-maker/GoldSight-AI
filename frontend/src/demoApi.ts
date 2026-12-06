import { Capacitor } from '@capacitor/core'
import { Dialog } from '@capacitor/dialog'

const V1_CLEAN_HISTORY_CACHE_MARKER = 'tradesight-v1-clean-demo-history-2026-12-06';

/**
 * Drop only V1's cached setup list and cached demo-account snapshot on the
 * first launch after the clean-start release. Market/chart caches, credentials,
 * instrument preferences, notification preferences and provider settings stay.
 */
export function initializeV1CleanHistoryClientCaches(): void {
  try {
    if (window.localStorage.getItem('tradesight-v1-clean-demo-history-cache-version') === V1_CLEAN_HISTORY_CACHE_MARKER) {
      return;
    }
    window.localStorage.removeItem('goldsight-setup-history-cache');
    window.localStorage.removeItem('goldsight-demo-account-snapshot-v1');
    window.localStorage.setItem('tradesight-v1-clean-demo-history-cache-version', V1_CLEAN_HISTORY_CACHE_MARKER);
  } catch {
    // The server-side migration remains authoritative when device storage is unavailable.
  }
}

const PERSISTENT_TOKEN_KEY = 'tradesight-demo-write-token-v1';
const LEGACY_SESSION_TOKEN_KEY = PERSISTENT_TOKEN_KEY;

let memoryToken: string | null = null;
let tokenRequestInFlight: Promise<string> | null = null;
let tokenRejected = false;

function readPersistentToken(): string | null {
  try {
    const saved = window.localStorage.getItem(PERSISTENT_TOKEN_KEY);
    if (saved) return saved;

    // Migrate a token saved by an older session-only build.
    const legacy = window.sessionStorage.getItem(LEGACY_SESSION_TOKEN_KEY);
    if (legacy) {
      window.localStorage.setItem(PERSISTENT_TOKEN_KEY, legacy);
      window.sessionStorage.removeItem(LEGACY_SESSION_TOKEN_KEY);
      return legacy;
    }
    return null;
  } catch {
    return null;
  }
}

function clearStoredToken(): void {
  memoryToken = null;
  try { window.localStorage.removeItem(PERSISTENT_TOKEN_KEY); } catch {}
  try { window.sessionStorage.removeItem(LEGACY_SESSION_TOKEN_KEY); } catch {}
}

async function promptForDemoWriteToken(): Promise<string> {
  const message = 'Enter the shared demo access key configured on the TradeSight backend (DEMO_WRITE_TOKEN). It is stored only on this device.';
  if (Capacitor.isNativePlatform()) {
    try {
      const result = await Dialog.prompt({
        title: 'TradeSight demo access',
        message,
        inputPlaceholder: 'Shared demo access key',
        okButtonTitle: 'Continue',
        cancelButtonTitle: 'Cancel',
      });
      return result.cancelled ? '' : result.value.trim();
    } catch {
      throw new Error('TradeSight could not open the Android access-key prompt. Update the app and try again.');
    }
  }

  return window.prompt(message)?.trim() || '';
}

async function getDemoWriteToken(): Promise<string> {
  if (memoryToken) return memoryToken;
  const saved = readPersistentToken();
  if (saved) {
    memoryToken = saved;
    return saved;
  }
  if (tokenRejected) {
    throw new Error('Demo access was rejected. Reload TradeSight and enter the correct configured access key.');
  }

  // Multiple first-load API requests share one prompt instead of racing each
  // other and causing later requests to fail while the first prompt is open.
  if (!tokenRequestInFlight) {
    tokenRequestInFlight = (async () => {
      const token = await promptForDemoWriteToken();
      if (!token) {
        throw new Error('The shared demo access key is required to access the trading account and its controls.');
      }

      memoryToken = token;
      try {
        window.localStorage.setItem(PERSISTENT_TOKEN_KEY, token);
      } catch {
        // If storage is disabled, keep the key in memory for this app session only.
      }
      return token;
    })();
  }

  try {
    return await tokenRequestInFlight;
  } finally {
    tokenRequestInFlight = null;
  }
}

/** Adds the private shared-account header without storing the key in app caches. */
export async function demoApiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const token = await getDemoWriteToken();
  const headers = new Headers(init.headers);
  headers.set('X-Demo-Write-Token', token);
  const response = await fetch(input, { ...init, headers });
  if (response.status === 403) {
    clearStoredToken();
    tokenRejected = true;
  }
  return response;
}
