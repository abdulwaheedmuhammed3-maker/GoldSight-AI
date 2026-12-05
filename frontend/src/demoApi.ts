const SESSION_TOKEN_KEY = 'tradesight-demo-write-token-v1';

let memoryToken: string | null = null;
let tokenPromptAttempted = false;
let tokenRejected = false;

function readSessionToken(): string | null {
  try {
    return window.sessionStorage.getItem(SESSION_TOKEN_KEY);
  } catch {
    return null;
  }
}

function clearSessionToken(): void {
  memoryToken = null;
  try {
    window.sessionStorage.removeItem(SESSION_TOKEN_KEY);
  } catch {
    // Private browsing can disable session storage; the in-memory token still works.
  }
}

function getDemoWriteToken(): string {
  if (memoryToken) return memoryToken;
  const saved = readSessionToken();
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
    window.sessionStorage.setItem(SESSION_TOKEN_KEY, token);
  } catch {
    // Keep the key in memory for this open app session only.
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
    clearSessionToken();
    tokenRejected = true;
  }
  return response;
}
