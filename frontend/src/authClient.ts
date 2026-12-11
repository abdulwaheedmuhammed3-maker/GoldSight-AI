import { Capacitor } from '@capacitor/core'
import { readDemoWriteToken, saveDemoWriteToken, clearDemoWriteToken, disableBiometricUnlock } from './market-data/secure-credentials'

export const API_BASE_URL = 'https://goldsight-ai-api.onrender.com'
const SESSION_KEY = 'tradesight-user-session-v1'
const ACTIVE_WORKSPACE_PREFIX = 'tradesight-active-workspace-user-v1:'
const WORKSPACE_EVENT = 'tradesight-workspace-changed'
const KNOWN_USER_KEY = 'tradesight-known-user-v1'

// Read once at module load: this distinguishes a returning install from the
// first-ever registration. It contains no account ID, PIN, token, or PII.
let returningUserAtLaunch = (() => {
  try { return typeof window !== 'undefined' && window.localStorage.getItem(KNOWN_USER_KEY) === '1' }
  catch { return false }
})()

export function isReturningUserLaunch(): boolean {
  return returningUserAtLaunch
}

export function markReturningUserLaunch(): void {
  returningUserAtLaunch = true
  try { window.localStorage.setItem(KNOWN_USER_KEY, '1') } catch {}
}

export function hasKnownTradeSightUser(): boolean {
  try { return typeof window !== 'undefined' && window.localStorage.getItem(KNOWN_USER_KEY) === '1' }
  catch { return false }
}

export type TradeSightUser = { id: string; name: string }
export type TradeSightWorkspace = {
  id: string
  name: string
  broker: string
  accountType: 'Demo' | 'Live'
  symbols: string[]
  createdAt: string
}
export type AuthResponse = {
  token: string
  user: TradeSightUser
  workspaces: TradeSightWorkspace[]
  active_workspace_id?: string
  account?: any
}

let memoryToken: string | null = null
let activeUser: TradeSightUser | null = null
let activeWorkspaceId: string | null = null

function isAndroidSecureStore(): boolean {
  return Capacitor.isNativePlatform() && Capacitor.getPlatform() === 'android'
}

export async function readSessionToken(): Promise<string | null> {
  if (memoryToken) return memoryToken
  if (isAndroidSecureStore()) {
    const token = await readDemoWriteToken()
    memoryToken = token
    return token
  }
  try {
    memoryToken = window.sessionStorage.getItem(SESSION_KEY)
  } catch {
    memoryToken = null
  }
  return memoryToken
}

export async function saveAuthSession(response: AuthResponse, preferredWorkspaceId?: string): Promise<void> {
  const token = String(response.token || '')
  if (token.length < 32) throw new Error('The server returned an invalid sign-in session.')
  const user = response.user
  if (!user?.id || !user?.name) throw new Error('The server returned an incomplete user profile.')
  const available = response.workspaces || []
  const savedId = getSavedWorkspaceId(user.id)
  const selected = preferredWorkspaceId
    || (available.some(item => item.id === savedId) ? savedId : '')
    || response.active_workspace_id
    || available[0]?.id
  if (!selected || !available.some(item => item.id === selected)) {
    throw new Error('Your account has no available workspace. Contact TradeSight support.')
  }
  if (isAndroidSecureStore()) {
    await saveDemoWriteToken(token)
  } else {
    try { window.sessionStorage.setItem(SESSION_KEY, token) }
    catch { throw new Error('This browser could not securely hold your sign-in session.') }
  }
  memoryToken = token
  activeUser = user
  activeWorkspaceId = selected
  try { window.localStorage.setItem(KNOWN_USER_KEY, '1') } catch {}
  try { window.localStorage.setItem(ACTIVE_WORKSPACE_PREFIX + user.id, selected) } catch {}
  window.dispatchEvent(new Event(WORKSPACE_EVENT))
}

function getSavedWorkspaceId(userId: string): string {
  try { return window.localStorage.getItem(ACTIVE_WORKSPACE_PREFIX + userId) || '' }
  catch { return '' }
}

export function setActiveUser(user: TradeSightUser, workspaceId: string): void {
  activeUser = user
  activeWorkspaceId = workspaceId
  try { window.localStorage.setItem(ACTIVE_WORKSPACE_PREFIX + user.id, workspaceId) } catch {}
  window.dispatchEvent(new Event(WORKSPACE_EVENT))
}

export function getActiveUser(): TradeSightUser | null {
  return activeUser
}

export function getActiveWorkspaceId(): string | null {
  if (activeWorkspaceId) return activeWorkspaceId
  if (activeUser) {
    activeWorkspaceId = getSavedWorkspaceId(activeUser.id) || null
  }
  return activeWorkspaceId
}

export function setActiveWorkspaceId(workspaceId: string): void {
  if (!workspaceId) throw new Error('Select a valid workspace.')
  activeWorkspaceId = workspaceId
  if (activeUser) {
    try { window.localStorage.setItem(ACTIVE_WORKSPACE_PREFIX + activeUser.id, workspaceId) } catch {}
  }
  window.dispatchEvent(new Event(WORKSPACE_EVENT))
}

export function workspaceChangedEventName(): string {
  return WORKSPACE_EVENT
}

export async function clearAuthSession(): Promise<void> {
  memoryToken = null
  activeUser = null
  activeWorkspaceId = null
  if (isAndroidSecureStore()) {
    try { await disableBiometricUnlock() } catch {}
    try { await clearDemoWriteToken() } catch {}
  } else {
    try { window.sessionStorage.removeItem(SESSION_KEY) } catch {}
  }
  window.dispatchEvent(new Event(WORKSPACE_EVENT))
}

export async function authenticatedFetch(input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> {
  const token = await readSessionToken()
  if (!token) throw new Error('Sign in with your TradeSight name and PIN.')
  const headers = new Headers(init.headers)
  headers.set('X-Demo-Write-Token', token)
  const workspaceId = getActiveWorkspaceId()
  if (workspaceId) headers.set('X-TradeSight-Workspace', workspaceId)
  const response = await fetch(input, { ...init, headers })
  if (response.status === 401) {
    await clearAuthSession()
    window.dispatchEvent(new Event('tradesight-auth-expired'))
  }
  return response
}

export async function authJson(path: string, body?: unknown): Promise<any> {
  const response = await fetch(API_BASE_URL + path, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
  })
  const payload = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(payload.detail || 'TradeSight account request failed.')
  return payload
}

export async function restoreAuthSession(): Promise<{ user: TradeSightUser; workspaces: TradeSightWorkspace[] } | null> {
  const token = await readSessionToken()
  if (!token) return null
  const response = await fetch(API_BASE_URL + '/api/v1/auth/me', {
    headers: { 'X-Demo-Write-Token': token },
    cache: 'no-store',
  })
  if (response.status === 401) {
    await clearAuthSession()
    return null
  }
  if (!response.ok) {
    throw new Error('TradeSight could not verify your saved session. Check your connection and try again.')
  }
  const payload = await response.json()
  const user = payload.user as TradeSightUser
  const workspaces = (payload.workspaces || []) as TradeSightWorkspace[]
  const saved = user?.id ? getSavedWorkspaceId(user.id) : ''
  const migratedPrimary = payload.workspace_migrated === true
    && typeof payload.active_workspace_id === 'string'
    && workspaces.some(item => item.id === payload.active_workspace_id)
  const selected = migratedPrimary
    ? payload.active_workspace_id as string
    : workspaces.some(item => item.id === saved)
      ? saved
      : workspaces.some(item => item.id === payload.active_workspace_id)
        ? payload.active_workspace_id as string
        : workspaces[0]?.id
  if (!user?.id || !selected) {
    await clearAuthSession()
    return null
  }
  activeUser = user
  activeWorkspaceId = selected
  if (migratedPrimary) {
    // The old saved "legacy" workspace is now an imported ledger; only switch
    // automatically on the one-time migration. Later manual workspace choices persist.
    try { window.localStorage.setItem(ACTIVE_WORKSPACE_PREFIX + user.id, selected) } catch {}
  }
  // Successful token validation also migrates users upgrading from APKs
  // that predate the local known-user marker.
  markReturningUserLaunch()
  return { user, workspaces }
}

export async function logoutTradeSight(): Promise<void> {
  const token = await readSessionToken()
  if (token) {
    try {
      await fetch(API_BASE_URL + '/api/v1/auth/logout', {
        method: 'POST',
        headers: { 'X-Demo-Write-Token': token },
      })
    } catch {}
  }
  await clearAuthSession()
}
