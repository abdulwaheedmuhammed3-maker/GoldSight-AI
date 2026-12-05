type StoredMarketSnapshot = {
  key: string;
  symbol: string;
  timeframe: string;
  savedAt: number;
  snapshot: unknown;
};

const DATABASE_NAME = "tradesight-v1-market-cache";
const DATABASE_VERSION = 1;
const STORE_NAME = "marketSnapshots";

let databasePromise: Promise<IDBDatabase> | null = null;

function openDatabase(): Promise<IDBDatabase> {
  if (typeof indexedDB === "undefined") {
    return Promise.reject(new Error("IndexedDB is unavailable."));
  }
  if (databasePromise) return databasePromise;

  databasePromise = new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE_NAME, DATABASE_VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      if (!database.objectStoreNames.contains(STORE_NAME)) {
        database.createObjectStore(STORE_NAME, { keyPath: "key" });
      }
    };
    request.onsuccess = () => {
      const database = request.result;
      database.onversionchange = () => {
        database.close();
        databasePromise = null;
      };
      resolve(database);
    };
    request.onerror = () => {
      databasePromise = null;
      reject(request.error ?? new Error("Could not open the market-data cache."));
    };
    request.onblocked = () => {
      databasePromise = null;
      reject(new Error("Market-data cache upgrade is blocked by another app tab."));
    };
  });
  return databasePromise;
}

/** Restore one instrument's persisted quote/candle/analysis snapshots. */
export async function loadMarketSnapshots<T>(
  symbol: string,
): Promise<Partial<Record<string, T>>> {
  try {
    const database = await openDatabase();
    return await new Promise((resolve, reject) => {
      const transaction = database.transaction(STORE_NAME, "readonly");
      const request = transaction.objectStore(STORE_NAME).getAll();
      request.onsuccess = () => {
        const records = (request.result as StoredMarketSnapshot[])
          .filter((record) => record.symbol === symbol && record.snapshot && typeof record.snapshot === "object");
        const snapshots: Partial<Record<string, T>> = {};
        for (const record of records) snapshots[record.timeframe] = record.snapshot as T;
        resolve(snapshots);
      };
      request.onerror = () => reject(request.error ?? new Error("Could not restore saved market snapshots."));
      transaction.onabort = () => reject(transaction.error ?? new Error("Market snapshot restore was aborted."));
    });
  } catch {
    // The existing localStorage snapshot path remains available as a fallback.
    return {};
  }
}

/** Persist completed market snapshots without localStorage's small storage quota. */
export async function saveMarketSnapshots<T extends {
  symbol?: string;
  timeframe?: string;
  candles?: readonly unknown[];
  price?: number | null;
}>(
  symbol: string,
  snapshots: Partial<Record<string, T>>,
): Promise<void> {
  try {
    const database = await openDatabase();
    await new Promise<void>((resolve, reject) => {
      const transaction = database.transaction(STORE_NAME, "readwrite");
      const store = transaction.objectStore(STORE_NAME);
      for (const [timeframe, snapshot] of Object.entries(snapshots)) {
        if (!snapshot || snapshot.symbol !== symbol) continue;
        const hasPrice = typeof snapshot.price === "number" && Number.isFinite(snapshot.price) && snapshot.price > 0;
        const hasCandles = Array.isArray(snapshot.candles) && snapshot.candles.length > 0;
        if (!hasPrice && !hasCandles) continue;
        const record: StoredMarketSnapshot = {
          key: symbol + ":" + timeframe,
          symbol,
          timeframe,
          savedAt: Date.now(),
          snapshot,
        };
        store.put(record);
      }
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error ?? new Error("Could not save market snapshots."));
      transaction.onabort = () => reject(transaction.error ?? new Error("Market snapshot save was aborted."));
    });
  } catch {
    // The localStorage cache is still written by the main V1 market refresh path.
  }
}
