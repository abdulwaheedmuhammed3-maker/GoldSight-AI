import { disableBiometricUnlock } from "./market-data/secure-credentials";
import { createLocalAccount, loginLocalAccount, restoreLocalAccount, signOutLocalAccount } from "./localAuth";
import { v1DeviceData } from "./deviceDataStore";

export const API_BASE_URL = "https://goldsight-ai-api.onrender.com";
const WORKSPACE_EVENT = "tradesight-workspace-changed";
let activeUser: TradeSightUser | null = null;
let activeWorkspaceId: string | null = null;
let returningUserAtLaunch = false;

export type TradeSightUser = { id: string; name: string };
export type TradeSightWorkspace = {
  id: string; name: string; broker: string; accountType: "Demo" | "Live";
  symbols: string[]; createdAt: string;
};
export type AuthResponse = {
  token?: string; user: TradeSightUser; workspaces: TradeSightWorkspace[];
  active_workspace_id?: string; account?: any;
};

export function isReturningUserLaunch(): boolean { return returningUserAtLaunch; }
export function markReturningUserLaunch(): void {
  returningUserAtLaunch = true;
  try { window.localStorage.setItem("tradesight-known-user-v1", "1"); } catch {}
}
// Legacy server-login markers are deliberately ignored in local-first V1.
export function hasKnownTradeSightUser(): boolean { return false; }

export async function hasLocalTradeSightProfile(): Promise<boolean> {
  return Boolean(await v1DeviceData.getProfile());
}

export async function saveAuthSession(response: AuthResponse, preferredWorkspaceId?: string): Promise<void> {
  const user = response.user;
  if (!user?.id || !user?.name) throw new Error("The local TradeSight profile is incomplete.");
  const available = response.workspaces || [];
  const selected = preferredWorkspaceId || response.active_workspace_id || available[0]?.id;
  if (!selected || !available.some(item => item.id === selected)) throw new Error("No local workspace is available.");
  activeUser = user;
  activeWorkspaceId = selected;
  await v1DeviceData.saveMeta("active-workspace-id", selected);
  await v1DeviceData.saveMeta("signed-in", true);
  markReturningUserLaunch();
  window.dispatchEvent(new Event(WORKSPACE_EVENT));
}

export async function getSavedWorkspaceId(_userId?: string): Promise<string> {
  return (await v1DeviceData.getMeta<string>("active-workspace-id")) || "";
}
export function setActiveUser(user: TradeSightUser, workspaceId: string): void {
  activeUser = user;
  activeWorkspaceId = workspaceId;
  void v1DeviceData.saveMeta("active-workspace-id", workspaceId);
  window.dispatchEvent(new Event(WORKSPACE_EVENT));
}
export function getActiveUser(): TradeSightUser | null { return activeUser; }
export function getActiveWorkspaceId(): string | null { return activeWorkspaceId; }
export function setActiveWorkspaceId(workspaceId: string): void {
  if (!workspaceId) throw new Error("Select a valid local workspace.");
  activeWorkspaceId = workspaceId;
  void v1DeviceData.saveMeta("active-workspace-id", workspaceId);
  window.dispatchEvent(new Event(WORKSPACE_EVENT));
}
export function workspaceChangedEventName(): string { return WORKSPACE_EVENT; }

export async function clearAuthSession(): Promise<void> {
  activeUser = null;
  activeWorkspaceId = null;
  await signOutLocalAccount();
  try { await disableBiometricUnlock(); } catch {}
  window.dispatchEvent(new Event(WORKSPACE_EVENT));
}
export async function authenticatedFetch(_input: RequestInfo | URL, _init: RequestInit = {}): Promise<Response> {
  throw new Error("Personal account and workspace data are stored only on this device. Cloud account sync is disabled in V1 local mode.");
}
export async function authJson(path: string, body?: unknown): Promise<any> {
  const payload = (body && typeof body === "object" ? body : {}) as Record<string, unknown>;
  if (path.endsWith("/auth/register")) {
    return createLocalAccount(String(payload.name || ""), String(payload.pin || ""), Number(payload.starting_balance));
  }
  if (path.endsWith("/auth/login")) {
    return loginLocalAccount(String(payload.name || ""), String(payload.pin || ""));
  }
  throw new Error("This account action is not available in device-local mode.");
}
export async function restoreAuthSession(): Promise<{ user: TradeSightUser; workspaces: TradeSightWorkspace[] } | null> {
  const session = await restoreLocalAccount();
  if (!session) return null;
  activeUser = session.user;
  activeWorkspaceId = session.active_workspace_id;
  markReturningUserLaunch();
  return { user: session.user, workspaces: session.workspaces };
}
export async function logoutTradeSight(): Promise<void> { await clearAuthSession(); }
