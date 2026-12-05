const PERSISTENT_TOKEN_KEY = 'tradesight-demo-write-token-v1';
const LEGACY_SESSION_TOKEN_KEY = PERSISTENT_TOKEN_KEY;

let memoryToken: string | null = null;
let tokenPromptAttempted = false;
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

function getDemoWriteToken(): string {
  if (memoryToken) return memoryToken;
  const saved = readPersistentToken();
  if (saved) {
    memoryToken = saved;
    return saved;
  }
  if (tokenRejected) {
    throw new Error('Demo access was rejected. Reload TradeSight and enter the correct configured access key.');
  }
  if (tokenPromptAttempted) {
    throw new Error('The shared demo access key is required. Reload TradeSight to try again.');
  }

  tokenPromptAttempted = true;
  const entered = window.prompt('Enter the TradeSight shared demo access key configured on the backend (DEMO_WRITE_TOKEN):');
  const token = entered?.trim() || '';
  if (!token) {
    throw new Error('The shared demo access key is required to access the demo account and setup history.');
  }

  memoryToken = token;
  try {
    window.localStorage.setItem(PERSISTENT_TOKEN_KEY, token);
  } catch {
    // If storage is disabled, keep the key in memory for this app session only.
  }
  return token;
}

/** Adds the private shared-account header without storing the key in app caches. */
export async function demoApiFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const token = getDemoWriteToken();
  const headers = new Headers(init.headers);
  headers.set('X-Demo-Write-Token', token);
  const response = await fetch(input, { ...init, headers });
  if (response.status === 403) {
    clearStoredToken();
    tokenRejected = true;
  }
  return response;
}
