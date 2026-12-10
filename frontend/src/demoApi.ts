import { authenticatedFetch } from './authClient'

const V1_CLEAN_HISTORY_CACHE_MARKER = 'tradesight-v1-separated-ledgers-clean-start-2026-12-10';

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

/** Authenticated V1 API wrapper; the active workspace header is bound to the signed-in user. */
export async function demoApiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  return authenticatedFetch(input, init)
}
