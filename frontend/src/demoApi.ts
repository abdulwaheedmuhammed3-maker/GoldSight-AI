import { Capacitor } from '@capacitor/core'
import { Dialog } from '@capacitor/dialog'
import { readDemoWriteToken, saveDemoWriteToken, clearDemoWriteToken } from './market-data/secure-credentials'

const V1_CLEAN_HISTORY_CACHE_MARKER = 'tradesight-v1-device-demo-accounts-2026-12-10';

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

const DEVICE_ID_KEY = 'tradesight-v1-demo-device-id'

/**
 * Stable per-installation identity. It scopes the V1 paper account on the
 * backend; it is not a login credential and never contains personal details.
 */
function getDemoDeviceId(): string {
  try {
    const existing = window.localStorage.getItem(DEVICE_ID_KEY)
    if (existing && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(existing)) {
      return existing.toLowerCase()
    }
    const cryptoApi = window.crypto
    if (!cryptoApi?.getRandomValues) throw new Error('Secure device ID generation is unavailable.')
    const bytes = new Uint8Array(16)
    cryptoApi.getRandomValues(bytes)
    bytes[6] = (bytes[6] & 0x0f) | 0x40
    bytes[8] = (bytes[8] & 0x3f) | 0x80
    const hex = [...bytes].map(value => value.toString(16).padStart(2, '0')).join('')
    const id = `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`
    window.localStorage.setItem(DEVICE_ID_KEY, id)
    return id
  } catch (error) {
    throw new Error(error instanceof Error ? error.message : 'TradeSight could not save this device identity.')
  }
}

const SESSION_TOKEN_KEY = 'tradesight-demo-write-token-session-v1'
const LEGACY_TOKEN_KEY = 'tradesight-demo-write-token-v1'

let memoryToken: string | null = null
let tokenRequestInFlight: Promise<string> | null = null
let tokenRejected = false

async function readStoredToken(): Promise<string | null> {
  if (Capacitor.isNativePlatform() && Capacitor.getPlatform() === 'android') {
    // Android uses the native Keystore-backed encrypted store.
    const secure = await readDemoWriteToken()
    if (secure) return secure

    // One-time migration from older V1 builds that stored the token in WebView localStorage.
    let legacy: string | null = null
    try {
      legacy = window.localStorage.getItem(LEGACY_TOKEN_KEY)
    } catch {}
    if (legacy) {
      await saveDemoWriteToken(legacy)
      try { window.localStorage.removeItem(LEGACY_TOKEN_KEY) } catch {}
      return legacy
    }
    try { window.localStorage.removeItem(LEGACY_TOKEN_KEY) } catch {}
    return null
  }

  try {
    const session = window.sessionStorage.getItem(SESSION_TOKEN_KEY)
    if (session) return session

    // Migrate the old browser-only token into session storage, then remove the persistent copy.
    const legacy = window.localStorage.getItem(LEGACY_TOKEN_KEY)
    if (legacy) {
      window.sessionStorage.setItem(SESSION_TOKEN_KEY, legacy)
      window.localStorage.removeItem(LEGACY_TOKEN_KEY)
      return legacy
    }
  } catch {}
  return null
}

async function storeToken(token: string): Promise<void> {
  if (Capacitor.isNativePlatform() && Capacitor.getPlatform() === 'android') {
    await saveDemoWriteToken(token)
    return
  }
  try {
    window.sessionStorage.setItem(SESSION_TOKEN_KEY, token)
  } catch {
    // Keep the key in memory for this app session if browser storage is unavailable.
  }
}

async function clearStoredToken(): Promise<void> {
  memoryToken = null
  try { window.sessionStorage.removeItem(SESSION_TOKEN_KEY) } catch {}
  try { window.localStorage.removeItem(LEGACY_TOKEN_KEY) } catch {}
  if (Capacitor.isNativePlatform() && Capacitor.getPlatform() === 'android') {
    try { await clearDemoWriteToken() } catch {}
  }
}

async function promptForDemoWriteToken(): Promise<string> {
  const message = Capacitor.isNativePlatform()
    ? 'Enter the shared demo access key configured on the TradeSight backend (DEMO_WRITE_TOKEN). Android stores it in secure device storage.'
    : 'Enter the shared demo access key configured on the TradeSight backend (DEMO_WRITE_TOKEN). It remains in this browser session only.'
  if (Capacitor.isNativePlatform()) {
    try {
      const result = await Dialog.prompt({
        title: 'TradeSight demo access',
        message,
        inputPlaceholder: 'Shared demo access key',
        okButtonTitle: 'Continue',
        cancelButtonTitle: 'Cancel',
      })
      return result.cancelled ? '' : result.value.trim()
    } catch {
      throw new Error('TradeSight could not open the Android access-key prompt. Update the app and try again.')
    }
  }

  return window.prompt(message)?.trim() || ''
}

async function getDemoWriteToken(): Promise<string> {
  if (memoryToken) return memoryToken
  const saved = await readStoredToken()
  if (saved) {
    memoryToken = saved
    return saved
  }
  if (tokenRejected) {
    throw new Error('Demo access was rejected. Reload TradeSight and enter the correct configured access key.')
  }

  // Concurrent first-load requests share a single access-key prompt.
  if (!tokenRequestInFlight) {
    tokenRequestInFlight = (async () => {
      const token = await promptForDemoWriteToken()
      if (!token) {
        throw new Error('The shared demo access key is required to access the trading account and its controls.')
      }
      await storeToken(token)
      memoryToken = token
      return token
    })()
  }

  try {
    return await tokenRequestInFlight
  } finally {
    tokenRequestInFlight = null
  }
}

/** Adds the write key and this installation's account scope to V1 requests. */
export async function demoApiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const token = await getDemoWriteToken()
  const headers = new Headers(init.headers)
  headers.set('X-Demo-Write-Token', token)
  headers.set('X-TradeSight-Device-ID', getDemoDeviceId())
  const response = await fetch(input, { ...init, headers })
  if (response.status === 403) {
    await clearStoredToken()
    tokenRejected = true
  }
  return response
}
