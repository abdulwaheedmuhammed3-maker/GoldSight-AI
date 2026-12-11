export type LocalProfile = { id: "device-owner"; name: string; pinSalt: string; pinVerifier: string; createdAt: number; updatedAt: number };
export type LocalWorkspace = { id: string; name: string; broker: string; accountType: "Demo" | "Live"; symbols: string[]; createdAt: number };
export type LocalDemoAccount = { workspaceId: string; balance: number; startingBalance: number; riskPerTradePct: number; maxOpenTrades: number; autoTrade: boolean; createdAt: number; updatedAt: number; [key: string]: unknown };
export type LocalSetupRecord = { id: string | number; workspaceId: string; signalKey: string; createdAt: number; updatedAt: number; [key: string]: unknown };
export type LocalTradeRecord = { id: string | number; workspaceId: string; openedAt: number; updatedAt: number; [key: string]: unknown };

type SettingRecord = { key: string; value: unknown; updatedAt: number };
type MetaRecord = { key: string; value: unknown };
const DB_NAME = "tradesight-v1-device-data";
const DB_VERSION = 1;
const STORE_NAMES = ["profiles", "workspaces", "accounts", "setups", "trades", "settings", "meta"] as const;
type StoreName = typeof STORE_NAMES[number];

function req<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error ?? new Error("Local data request failed."));
  });
}
function done(transaction: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    transaction.oncomplete = () => resolve();
    transaction.onerror = () => reject(transaction.error ?? new Error("Local data transaction failed."));
    transaction.onabort = () => reject(transaction.error ?? new Error("Local data transaction was aborted."));
  });
}

/** Device-private data. Android Clear storage removes this IndexedDB database automatically. */
export class V1DeviceDataStore {
  private opening: Promise<IDBDatabase> | null = null;
  private open(): Promise<IDBDatabase> {
    if (typeof indexedDB === "undefined") return Promise.reject(new Error("TradeSight local storage is unavailable."));
    if (this.opening) return this.opening;
    const pending = new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open(DB_NAME, DB_VERSION);
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains("profiles")) db.createObjectStore("profiles", { keyPath: "id" });
        if (!db.objectStoreNames.contains("workspaces")) db.createObjectStore("workspaces", { keyPath: "id" });
        if (!db.objectStoreNames.contains("accounts")) db.createObjectStore("accounts", { keyPath: "workspaceId" });
        if (!db.objectStoreNames.contains("setups")) {
          const store = db.createObjectStore("setups", { keyPath: "id" });
          store.createIndex("workspaceId", "workspaceId", { unique: false });
          store.createIndex("signalKey", "signalKey", { unique: false });
        }
        if (!db.objectStoreNames.contains("trades")) {
          const store = db.createObjectStore("trades", { keyPath: "id" });
          store.createIndex("workspaceId", "workspaceId", { unique: false });
        }
        if (!db.objectStoreNames.contains("settings")) db.createObjectStore("settings", { keyPath: "key" });
        if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta", { keyPath: "key" });
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => { db.close(); if (this.opening === pending) this.opening = null; };
        resolve(db);
      };
      request.onerror = () => reject(request.error ?? new Error("Could not open TradeSight device storage."));
      request.onblocked = () => reject(new Error("Close other TradeSight windows to update local storage."));
    });
    this.opening = pending;
    void pending.catch(() => { if (this.opening === pending) this.opening = null; });
    return pending;
  }
  private async get<T>(store: StoreName, key: IDBValidKey): Promise<T | null> {
    const db = await this.open(), tx = db.transaction(store, "readonly");
    const value = await req(tx.objectStore(store).get(key));
    await done(tx);
    return (value as T | undefined) ?? null;
  }
  private async all<T>(store: StoreName): Promise<T[]> {
    const db = await this.open(), tx = db.transaction(store, "readonly");
    const values = await req(tx.objectStore(store).getAll());
    await done(tx);
    return values as T[];
  }
  private async put<T>(store: StoreName, value: T): Promise<void> {
    const db = await this.open(), tx = db.transaction(store, "readwrite");
    tx.objectStore(store).put(value);
    await done(tx);
  }
  async getProfile(): Promise<LocalProfile | null> { return this.get("profiles", "device-owner"); }
  async saveProfile(profile: LocalProfile): Promise<void> { return this.put("profiles", profile); }
  async listWorkspaces(): Promise<LocalWorkspace[]> {
    return (await this.all<LocalWorkspace>("workspaces")).sort((a,b) => a.createdAt - b.createdAt);
  }
  async getWorkspace(id: string): Promise<LocalWorkspace | null> { return this.get("workspaces", id); }
  async saveWorkspace(workspace: LocalWorkspace): Promise<void> { return this.put("workspaces", workspace); }
  async deleteWorkspace(id: string): Promise<void> {
    const db = await this.open(), tx = db.transaction(["workspaces","accounts","setups","trades"], "readwrite");
    tx.objectStore("workspaces").delete(id);
    tx.objectStore("accounts").delete(id);
    for (const storeName of ["setups","trades"] as const) {
      const store = tx.objectStore(storeName), cursor = store.index("workspaceId").openCursor(IDBKeyRange.only(id));
      cursor.onsuccess = () => { const item = cursor.result; if (item) { item.delete(); item.continue(); } };
    }
    await done(tx);
  }
  async getAccount(workspaceId: string): Promise<LocalDemoAccount | null> { return this.get("accounts", workspaceId); }
  async saveAccount(account: LocalDemoAccount): Promise<void> { return this.put("accounts", account); }
  async listSetups(workspaceId: string): Promise<LocalSetupRecord[]> {
    const db = await this.open(), tx = db.transaction("setups", "readonly");
    const records = await req(tx.objectStore("setups").index("workspaceId").getAll(IDBKeyRange.only(workspaceId))) as LocalSetupRecord[];
    await done(tx);
    return records.sort((a,b) => b.createdAt - a.createdAt);
  }
  async saveSetup(setup: LocalSetupRecord): Promise<void> { return this.put("setups", setup); }
  async deleteSetup(id: string | number): Promise<void> {
    const db = await this.open(), tx = db.transaction("setups", "readwrite");
    tx.objectStore("setups").delete(id);
    await done(tx);
  }
  async listTrades(workspaceId: string): Promise<LocalTradeRecord[]> {
    const db = await this.open(), tx = db.transaction("trades", "readonly");
    const records = await req(tx.objectStore("trades").index("workspaceId").getAll(IDBKeyRange.only(workspaceId))) as LocalTradeRecord[];
    await done(tx);
    return records.sort((a,b) => b.openedAt - a.openedAt);
  }
  async saveTrade(trade: LocalTradeRecord): Promise<void> { return this.put("trades", trade); }
  async deleteTrade(id: string | number): Promise<void> {
    const db = await this.open(), tx = db.transaction("trades", "readwrite");
    tx.objectStore("trades").delete(id);
    await done(tx);
  }
  async getSetting<T>(key: string): Promise<T | null> {
    const record = await this.get<SettingRecord>("settings", key);
    return record ? record.value as T : null;
  }
  async saveSetting<T>(key: string, value: T): Promise<void> {
    return this.put("settings", { key, value, updatedAt: Date.now() } satisfies SettingRecord);
  }
  async getMeta<T>(key: string): Promise<T | null> {
    const record = await this.get<MetaRecord>("meta", key);
    return record ? record.value as T : null;
  }
  async saveMeta<T>(key: string, value: T): Promise<void> { return this.put("meta", { key, value } satisfies MetaRecord); }
  async clearAll(): Promise<void> {
    const db = await this.open(), tx = db.transaction([...STORE_NAMES], "readwrite");
    for (const name of STORE_NAMES) tx.objectStore(name).clear();
    await done(tx);
  }
}
export const v1DeviceData = new V1DeviceDataStore();

export async function createLocalWorkspace(name: string, startingBalance: number, symbols = ["XAUUSD","BTCUSD"]): Promise<LocalWorkspace> {
  const clean = name.trim().replace(/\\s+/g, " ");
  if (clean.length < 2 || clean.length > 48) throw new Error("Workspace name must contain 2–48 characters.");
  if (!Number.isFinite(startingBalance) || startingBalance <= 0 || startingBalance > 1_000_000_000_000) throw new Error("Starting balance must be greater than ₦0 and no more than ₦1 trillion.");
  const supported = new Set(["XAUUSD","BTCUSD","EURUSD","GBPUSD","USDJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","USDNGN","EURGBP"]);
  if (!symbols.length || symbols.some(symbol => !supported.has(symbol))) throw new Error("Choose at least one supported market.");
  const now = Date.now(), workspace: LocalWorkspace = { id: crypto.randomUUID(), name: clean, broker: "Not connected", accountType: "Demo", symbols: [...symbols], createdAt: now };
  await v1DeviceData.saveWorkspace(workspace);
  await v1DeviceData.saveAccount({ workspaceId: workspace.id, balance: startingBalance, startingBalance, riskPerTradePct: 1, maxOpenTrades: 3, autoTrade: false, createdAt: now, updatedAt: now });
  return workspace;
}
