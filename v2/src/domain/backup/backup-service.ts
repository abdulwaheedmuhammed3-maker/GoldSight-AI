import {
  marketDataPersistence,
  marketEngine,
  outcomeMonitor,
  quoteStore,
  demoTradingEngine,
} from "../market-data/runtime";
import { SIFTING_IO_INSTRUMENTS } from "../market-data/instrument-catalog";
import {
  FEED_SELECTION_STORAGE_KEY,
  announceFeedSelectionChanged,
  readSelectedSiftingIoSymbols,
} from "../market-data/feed-preferences";
import type { MarketDataBackupData } from "../market-data/indexeddb-quote-persistence";
import { tradeJournalRepository, type TradeJournalRecord } from "../trades/trade-journal";
import {
  demoAccountRepository,
  type DemoAccountSnapshot,
} from "../trades/demo-trading";

const BACKUP_FORMAT = "tradesight-encrypted-backup";
const BACKUP_VERSION = 1;
const PBKDF2_ITERATIONS = 310_000;

interface BackupPayload {
  readonly format: "tradesight-backup-data";
  readonly version: 1;
  readonly createdAt: string;
  readonly marketData: MarketDataBackupData;
  readonly journal: readonly TradeJournalRecord[];
  readonly feedSelection: readonly string[];
  /** Optional for backwards compatibility with backups created before demo-account support. */
  readonly demoAccount?: DemoAccountSnapshot;
}

interface EncryptedBackupEnvelope {
  readonly format: typeof BACKUP_FORMAT;
  readonly version: typeof BACKUP_VERSION;
  readonly cipher: "AES-GCM";
  readonly kdf: "PBKDF2-SHA256";
  readonly iterations: number;
  readonly salt: string;
  readonly iv: string;
  readonly ciphertext: string;
}

export interface BackupRestoreResult {
  readonly journalRecords: number;
  readonly quotes: number;
  readonly candleSets: number;
  readonly activeAndClosedSetups: number;
  readonly outcomeEvents: number;
  readonly selectedFeedSymbols: number;
  readonly demoAccountPresent: boolean;
  readonly demoPositions: number;
  readonly createdAt: string;
}

export interface BackupContentsSummary {
  readonly demoAccountPresent: boolean;
  readonly demoPositions: number;
  readonly openDemoPositions: number;
  readonly closedDemoPositions: number;
  readonly setups: number;
  readonly outcomeEvents: number;
  readonly quotes: number;
  readonly candleSets: number;
  readonly journalRecords: number;
  readonly selectedFeedSymbols: number;
}

function assertPassphrase(passphrase: string): void {
  if (passphrase.trim().length < 8) {
    throw new Error("Use a backup password with at least 8 characters.");
  }
}

function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunkSize = 0x8000;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize));
  }
  return btoa(binary);
}

function base64ToBytes(value: string): Uint8Array {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    bytes[index] = binary.charCodeAt(index);
  }
  return bytes;
}

/** Copy into an ArrayBuffer-backed view for strict Web Crypto TypeScript types. */
function toArrayBuffer(bytes: Uint8Array): ArrayBuffer {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  return copy.buffer;
}

async function deriveKey(passphrase: string, salt: Uint8Array): Promise<CryptoKey> {
  const material = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(passphrase),
    "PBKDF2",
    false,
    ["deriveKey"],
  );
  return crypto.subtle.deriveKey(
    { name: "PBKDF2", salt: toArrayBuffer(salt), iterations: PBKDF2_ITERATIONS, hash: "SHA-256" },
    material,
    { name: "AES-GCM", length: 256 },
    false,
    ["encrypt", "decrypt"],
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function objectArray(value: unknown, label: string): Record<string, unknown>[] {
  if (!Array.isArray(value) || !value.every(isRecord)) {
    throw new Error("The backup file has an invalid " + label + " section.");
  }
  return value;
}

function validatePayload(value: unknown): BackupPayload {
  if (!isRecord(value) || value.format !== "tradesight-backup-data" || value.version !== 1) {
    throw new Error("This is not a supported TradeSight backup file.");
  }
  if (typeof value.createdAt !== "string" || !Number.isFinite(Date.parse(value.createdAt))) {
    throw new Error("The backup timestamp is invalid.");
  }
  if (!isRecord(value.marketData)) throw new Error("The backup market-data section is missing.");
  const market = value.marketData;
  const quotes = objectArray(market.quotes, "quotes");
  const candles = objectArray(market.candles, "candles");
  const setups = objectArray(market.setups, "setups");
  const events = objectArray(market.events, "outcome events");
  const journal = objectArray(value.journal, "journal");
  if (!Array.isArray(value.feedSelection) ||
      !value.feedSelection.every((item) => typeof item === "string")) {
    throw new Error("The backup feed selection is invalid.");
  }

  for (const quote of quotes) {
    if (typeof quote.instrumentId !== "string" || typeof quote.provider !== "string") {
      throw new Error("The backup contains an invalid quote record.");
    }
  }
  for (const candle of candles) {
    if (typeof candle.key !== "string" || !Array.isArray(candle.candles)) {
      throw new Error("The backup contains an invalid candle-history record.");
    }
  }
  for (const setup of setups) {
    if (!isRecord(setup.signal) || typeof setup.signal.id !== "string") {
      throw new Error("The backup contains an invalid signal setup.");
    }
  }
  for (const event of events) {
    if (typeof event.id !== "string" || typeof event.setupId !== "string") {
      throw new Error("The backup contains an invalid outcome event.");
    }
  }
  for (const record of journal) {
    if (typeof record.id !== "string" || typeof record.instrumentId !== "string" ||
        !Number.isFinite(record.entryPrice) || !Number.isFinite(record.exitPrice)) {
      throw new Error("The backup contains an invalid trade journal record.");
    }
  }

  if (value.demoAccount !== undefined) {
    if (!isRecord(value.demoAccount)) throw new Error("The backup demo account is invalid.");
    const demo = value.demoAccount;
    const positions = objectArray(demo.positions, "demo positions");
    if (demo.account !== null && (!isRecord(demo.account) ||
        demo.account.id !== "primary" || demo.account.currency !== "NGN" ||
        !Number.isFinite(demo.account.balance) || Number(demo.account.balance) <= 0 ||
        !Number.isFinite(demo.account.startingBalance) || Number(demo.account.startingBalance) <= 0 ||
        !Number.isFinite(demo.account.riskPercent) || Number(demo.account.riskPercent) <= 0 ||
        Number(demo.account.riskPercent) > 5 || typeof demo.account.autoTrading !== "boolean")) {
      throw new Error("The backup demo-account settings are invalid.");
    }
    for (const position of positions) {
      const scaleOutPlan = position.scaleOutPlan;
      const validScaleOutPlan = scaleOutPlan === undefined || (
        Array.isArray(scaleOutPlan) &&
        scaleOutPlan.length === 4 &&
        scaleOutPlan.every((value) => Number.isFinite(value) && Number(value) > 0 && Number(value) <= 1) &&
        Math.abs(scaleOutPlan.reduce((sum: number, value: number) => sum + value, 0) - 1) < 1e-6
      );
      if (!validScaleOutPlan ||
          typeof position.id !== "string" || !isRecord(position.signal) ||
          typeof position.signal.id !== "string" ||
          typeof position.signal.instrumentId !== "string" ||
          !["BUY", "SELL"].includes(String(position.signal.side)) ||
          !["OPEN", "CLOSED"].includes(String(position.status)) ||
          !Number.isFinite(position.entryPrice) || Number(position.entryPrice) <= 0 ||
          !Number.isFinite(position.riskAmount) || Number(position.riskAmount) <= 0 ||
          !Number.isFinite(position.riskPercent) || Number(position.riskPercent) <= 0 ||
          Number(position.riskPercent) > 5) {
        throw new Error("The backup contains an invalid demo position.");
      }
    }
  }

  return value as unknown as BackupPayload;
}

export async function inspectBackupContents(): Promise<BackupContentsSummary> {
  if (!marketDataPersistence) {
    throw new Error("Local market-data storage is unavailable in this runtime.");
  }
  const [marketData, journal, demoAccount] = await Promise.all([
    marketDataPersistence.exportAll(),
    tradeJournalRepository.list(),
    demoAccountRepository.exportAll(),
  ]);
  return {
    demoAccountPresent: Boolean(demoAccount.account),
    demoPositions: demoAccount.positions.length,
    openDemoPositions: demoAccount.positions.filter((position) => position.status === "OPEN").length,
    closedDemoPositions: demoAccount.positions.filter((position) => position.status === "CLOSED").length,
    setups: marketData.setups.length,
    outcomeEvents: marketData.events.length,
    quotes: marketData.quotes.length,
    candleSets: marketData.candles.length,
    journalRecords: journal.length,
    selectedFeedSymbols: readSelectedSiftingIoSymbols().length,
  };
}

export async function createEncryptedBackup(passphrase: string): Promise<string> {
  assertPassphrase(passphrase);
  if (!marketDataPersistence) {
    throw new Error("Local market-data storage is unavailable in this runtime.");
  }
  const [marketData, journal, demoAccount] = await Promise.all([
    marketDataPersistence.exportAll(),
    tradeJournalRepository.list(),
    demoAccountRepository.exportAll(),
  ]);
  const payload: BackupPayload = {
    format: "tradesight-backup-data",
    version: 1,
    createdAt: new Date().toISOString(),
    marketData,
    journal,
    feedSelection: readSelectedSiftingIoSymbols(),
    demoAccount,
  };
  const salt = crypto.getRandomValues(new Uint8Array(16));
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const key = await deriveKey(passphrase, salt);
  const plaintext = new TextEncoder().encode(JSON.stringify(payload));
  if (plaintext.byteLength === 0) {
    throw new Error("TradeSight generated an empty backup payload. No file was saved.");
  }
  const encrypted = await crypto.subtle.encrypt({ name: "AES-GCM", iv: toArrayBuffer(iv) }, key, plaintext);
  if (encrypted.byteLength === 0) {
    throw new Error("TradeSight encryption returned an empty backup. No file was saved.");
  }
  const envelope: EncryptedBackupEnvelope = {
    format: BACKUP_FORMAT,
    version: BACKUP_VERSION,
    cipher: "AES-GCM",
    kdf: "PBKDF2-SHA256",
    iterations: PBKDF2_ITERATIONS,
    salt: bytesToBase64(salt),
    iv: bytesToBase64(iv),
    ciphertext: bytesToBase64(new Uint8Array(encrypted)),
  };
  const serialized = JSON.stringify(envelope);
  if (!serialized || new TextEncoder().encode(serialized).byteLength === 0) {
    throw new Error("TradeSight generated an empty encrypted backup file.");
  }
  return serialized;
}

export async function restoreEncryptedBackup(
  backupText: string,
  passphrase: string,
): Promise<BackupRestoreResult> {
  assertPassphrase(passphrase);
  let envelopeValue: unknown;
  try {
    envelopeValue = JSON.parse(backupText);
  } catch {
    throw new Error("The selected file is not valid JSON.");
  }
  if (!isRecord(envelopeValue) ||
      envelopeValue.format !== BACKUP_FORMAT ||
      envelopeValue.version !== BACKUP_VERSION ||
      envelopeValue.cipher !== "AES-GCM" ||
      envelopeValue.kdf !== "PBKDF2-SHA256" ||
      envelopeValue.iterations !== PBKDF2_ITERATIONS ||
      typeof envelopeValue.salt !== "string" ||
      typeof envelopeValue.iv !== "string" ||
      typeof envelopeValue.ciphertext !== "string") {
    throw new Error("This is not a supported encrypted TradeSight backup.");
  }

  let decrypted: ArrayBuffer;
  try {
    const key = await deriveKey(passphrase, base64ToBytes(envelopeValue.salt));
    decrypted = await crypto.subtle.decrypt(
      { name: "AES-GCM", iv: toArrayBuffer(base64ToBytes(envelopeValue.iv)) },
      key,
      toArrayBuffer(base64ToBytes(envelopeValue.ciphertext)),
    );
  } catch {
    throw new Error("Backup password is incorrect or the backup file is damaged.");
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(new TextDecoder().decode(decrypted));
  } catch {
    throw new Error("The decrypted backup contents could not be read.");
  }
  const payload = validatePayload(parsed);
  if (!marketDataPersistence) {
    throw new Error("Local market-data storage is unavailable in this runtime.");
  }

  await marketDataPersistence.importAll(payload.marketData);
  await tradeJournalRepository.importMany(payload.journal);
  if (payload.demoAccount) {
    await demoAccountRepository.importAll(payload.demoAccount);
    await demoTradingEngine.hydrate();
  }

  // Refresh in-memory stores immediately so restored setups and cached history
  // appear without requiring another reinstall or app restart.
  await quoteStore.hydrate();
  await marketEngine.hydrateCachedHistory([
    { instrumentId: "BTCUSD", providerId: "Binance Spot" },
    ...SIFTING_IO_INSTRUMENTS.map((instrumentId) => ({
      instrumentId,
      providerId: "SiftingIO Market Data",
    })),
  ]);
  await outcomeMonitor.hydrate();

  if (typeof window !== "undefined") {
    window.localStorage.setItem(FEED_SELECTION_STORAGE_KEY, JSON.stringify(payload.feedSelection));
    // Re-read through the normal validator/cap so restored preferences remain safe.
    readSelectedSiftingIoSymbols();
    announceFeedSelectionChanged();
  }

  return {
    journalRecords: payload.journal.length,
    quotes: payload.marketData.quotes.length,
    candleSets: payload.marketData.candles.length,
    activeAndClosedSetups: payload.marketData.setups.length,
    outcomeEvents: payload.marketData.events.length,
    selectedFeedSymbols: payload.feedSelection.length,
    demoAccountPresent: Boolean(payload.demoAccount?.account),
    demoPositions: payload.demoAccount?.positions.length ?? 0,
    createdAt: payload.createdAt,
  };
}
