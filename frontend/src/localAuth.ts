import { v1DeviceData, createLocalWorkspace, type LocalProfile, type LocalWorkspace } from "./deviceDataStore";

const ITERATIONS = 210_000;
const encoder = new TextEncoder();

function encode(bytes: Uint8Array): string {
  return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}
function decode(hex: string): Uint8Array {
  if (!/^(?:[a-f0-9]{2})+$/i.test(hex)) throw new Error("The saved PIN verifier is invalid.");
  return Uint8Array.from(hex.match(/.{2}/g) ?? [], value => Number.parseInt(value, 16));
}
async function derivePinVerifier(pin: string, saltHex: string): Promise<string> {
  if (!/^\d{4}$/.test(pin)) throw new Error("Enter your 4-digit PIN.");
  const key = await crypto.subtle.importKey("raw", encoder.encode(pin), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits(
    { name: "PBKDF2", salt: decode(saltHex), iterations: ITERATIONS, hash: "SHA-256" },
    key,
    256,
  );
  return encode(new Uint8Array(bits));
}
function equalConstantTime(left: string, right: string): boolean {
  const a = encoder.encode(left), b = encoder.encode(right);
  if (a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i += 1) difference |= a[i] ^ b[i];
  return difference === 0;
}
function publicUser(profile: LocalProfile) {
  return { id: profile.id, name: profile.name };
}
function publicWorkspace(workspace: LocalWorkspace) {
  return { ...workspace, createdAt: new Date(workspace.createdAt).toISOString() };
}

export async function createLocalAccount(name: string, pin: string, startingBalance: number) {
  const cleanName = name.trim().replace(/\s+/g, " ");
  if (cleanName.length < 2 || cleanName.length > 40) throw new Error("Name must contain 2–40 characters.");
  if (!/^\d{4}$/.test(pin)) throw new Error("Enter a 4-digit PIN.");
  if (!Number.isFinite(startingBalance) || startingBalance <= 0 || startingBalance > 1_000_000_000_000) {
    throw new Error("Enter a starting balance greater than ₦0 and no more than ₦1 trillion.");
  }
  if (await v1DeviceData.getProfile()) throw new Error("A TradeSight account already exists on this device. Sign in instead.");
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const saltHex = encode(salt);
  const verifier = await derivePinVerifier(pin, saltHex);
  const now = Date.now();
  const profile: LocalProfile = {
    id: "device-owner", name: cleanName, pinSalt: saltHex, pinVerifier: verifier,
    createdAt: now, updatedAt: now,
  };
  const workspace = await createLocalWorkspace("Personal Trading", startingBalance);
  try {
    await v1DeviceData.saveProfile(profile);
    await v1DeviceData.saveMeta("active-workspace-id", workspace.id);
    await v1DeviceData.saveMeta("signed-in", true);
  } catch (error) {
    try { await v1DeviceData.deleteWorkspace(workspace.id); } catch {}
    throw error;
  }
  return {
    token: "device-local-session",
    user: publicUser(profile),
    workspaces: [publicWorkspace(workspace)],
    active_workspace_id: workspace.id,
    account: await v1DeviceData.getAccount(workspace.id),
  };
}

export async function loginLocalAccount(name: string, pin: string) {
  const profile = await v1DeviceData.getProfile();
  if (!profile) throw new Error("No account is saved on this device. Create a new TradeSight account.");
  if (profile.name.trim().toLocaleLowerCase() !== name.trim().replace(/\s+/g, " ").toLocaleLowerCase()) {
    throw new Error("The name does not match the account saved on this device.");
  }
  const verifier = await derivePinVerifier(pin, profile.pinSalt);
  if (!equalConstantTime(verifier, profile.pinVerifier)) throw new Error("Incorrect PIN.");
  const workspaces = await v1DeviceData.listWorkspaces();
  if (!workspaces.length) throw new Error("No workspace exists on this device. Create a new account.");
  let activeId = await v1DeviceData.getMeta<string>("active-workspace-id");
  if (!activeId || !workspaces.some(item => item.id === activeId)) activeId = workspaces[0].id;
  await v1DeviceData.saveMeta("active-workspace-id", activeId);
  await v1DeviceData.saveMeta("signed-in", true);
  return {
    token: "device-local-session",
    user: publicUser(profile),
    workspaces: workspaces.map(publicWorkspace),
    active_workspace_id: activeId,
  };
}

export async function restoreLocalAccount() {
  const signedIn = await v1DeviceData.getMeta<boolean>("signed-in");
  const profile = await v1DeviceData.getProfile();
  if (!signedIn || !profile) return null;
  const workspaces = await v1DeviceData.listWorkspaces();
  if (!workspaces.length) return null;
  const savedId = await v1DeviceData.getMeta<string>("active-workspace-id");
  const activeId = savedId && workspaces.some(item => item.id === savedId) ? savedId : workspaces[0].id;
  return {
    user: publicUser(profile),
    workspaces: workspaces.map(publicWorkspace),
    active_workspace_id: activeId,
  };
}

export async function signOutLocalAccount(): Promise<void> {
  await v1DeviceData.saveMeta("signed-in", false);
}
