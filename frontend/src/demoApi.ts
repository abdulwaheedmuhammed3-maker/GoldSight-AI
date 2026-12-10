import { authenticatedFetch } from './authClient'

/**
 * Deprecated compatibility shim. V1 authentication rollout must preserve
 * local cached setup history and demo-account snapshots.
 */
export function initializeV1CleanHistoryClientCaches(): void {
  // Intentionally empty: the server and client must not clean-start user data.
}

/** Authenticated V1 API wrapper; the active workspace header is bound to the signed-in user. */
export async function demoApiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  return authenticatedFetch(input, init)
}
