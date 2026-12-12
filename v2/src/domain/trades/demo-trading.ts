import type { CanonicalQuote, InstrumentQuoteState } from "../market-data/types";
import { isSnapshotQuote } from "../market-data/types";
import type { TradingSignal } from "../signals/signal-engine";
import { loadNativeDemoAccountSnapshot, saveNativeDemoAccountSnapshot } from "../../native/device-data";

export const DEMO_MAX_RISK_PERCENT = 5;
export const DEMO_MAX_OPEN_POSITIONS = 3;
export const DEMO_DEFAULT_RISK_PERCENT = 1;
/** Fractions of the original demo position closed at each target for new trades. */
export const DEMO_DEFAULT_SCALE_OUT_PLAN = [0, 0, 0.50, 0.50] as const;
const LEGACY_FOUR_TARGET_SCALE_OUT_PLAN = [0.50, 0.25, 0.125, 0.125] as const;
const DEMO_ACCOUNT_ID = "primary";
const DEMO_DATABASE = "tradesight-v2-demo-account";

export type DemoPositionStatus = "OPEN" | "CLOSED";
export type DemoCloseReason = "TP4" | "TP3" | "SL" | "MANUAL";

export interface DemoAccount {
  readonly id: typeof DEMO_ACCOUNT_ID;
  readonly currency: "NGN";
  readonly startingBalance: number;
  /** Cash balance includes realized partial profits and losses. */
  readonly balance: number;
  readonly riskPercent: number;
  readonly autoTrading: boolean;
  readonly createdAtMs: number;
  readonly updatedAtMs: number;
}

export interface DemoPosition {
  readonly id: string;
  readonly signal: TradingSignal;
  readonly status: DemoPositionStatus;
  readonly entryPrice: number;
  readonly stopLoss: number;
  readonly takeProfits: TradingSignal["takeProfits"];
  /** Per-target fractions of the original position. Missing on pre-plan legacy positions. */
  readonly scaleOutPlan?: readonly [number, number, number, number];
  readonly riskPercent: number;
  readonly riskAmount: number;
  readonly realizedPnl: number;
  readonly remainingFraction: number;
  readonly reachedTargets: readonly ("TP1" | "TP2" | "TP3" | "TP4")[];
  readonly openedAtMs: number;
  readonly closedAtMs: number | null;
  readonly exitPrice: number | null;
  readonly closeReason: DemoCloseReason | null;
  readonly lastMarkPrice: number;
  readonly unrealizedPnl: number;
}

export interface DemoAccountSnapshot {
  readonly account: DemoAccount | null;
  readonly positions: readonly DemoPosition[];
}

export type DemoAccountHydrationState = "NOT_STARTED" | "LOADING" | "READY" | "ERROR";

export interface DemoAccountRepository {
  load(): Promise<DemoAccountSnapshot>;
  saveAccount(account: DemoAccount): Promise<void>;
  savePosition(position: DemoPosition): Promise<void>;
  /** Atomically persists a complete account-and-positions snapshot. */
  saveSnapshot(snapshot: DemoAccountSnapshot): Promise<void>;
  exportAll(): Promise<DemoAccountSnapshot>;
  importAll(snapshot: DemoAccountSnapshot): Promise<void>;
}

const EMPTY_SNAPSHOT: DemoAccountSnapshot = Object.freeze({ account: null, positions: [] });

export class IndexedDbDemoAccountRepository implements DemoAccountRepository {
  private databasePromise: Promise<IDBDatabase> | null = null;

  private openDatabase(): Promise<IDBDatabase> {
    if (typeof indexedDB === "undefined") {
      return Promise.reject(new Error("Demo-account storage is unavailable in this browser."));
    }
    if (this.databasePromise) return this.databasePromise;
    const opening = new Promise<IDBDatabase>((resolve, reject) => {
      const request = indexedDB.open(DEMO_DATABASE, 1);
      request.onupgradeneeded = () => {
        const database = request.result;
        if (!database.objectStoreNames.contains("account")) {
          database.createObjectStore("account", { keyPath: "id" });
        }
        if (!database.objectStoreNames.contains("positions")) {
          const store = database.createObjectStore("positions", { keyPath: "id" });
          store.createIndex("status", "status", { unique: false });
          store.createIndex("instrumentId", "signal.instrumentId", { unique: false });
        }
      };
      request.onsuccess = () => {
        const database = request.result;
        database.onversionchange = () => {
          database.close();
          this.databasePromise = null;
        };
        resolve(database);
      };
      request.onerror = () => reject(request.error ?? new Error("Could not open demo-account storage."));
      request.onblocked = () => reject(new Error("Close other TradeSight tabs to open demo-account storage."));
    });
    this.databasePromise = opening;
    void opening.catch(() => {
      if (this.databasePromise === opening) this.databasePromise = null;
    });
    return opening;
  }

  private async loadIndexedDbSnapshot(): Promise<DemoAccountSnapshot> {
    const database = await this.openDatabase();
    return new Promise((resolve, reject) => {
      const transaction = database.transaction(["account", "positions"], "readonly");
      const accountRequest = transaction.objectStore("account").get(DEMO_ACCOUNT_ID);
      const positionsRequest = transaction.objectStore("positions").getAll();
      transaction.oncomplete = () => resolve({
        account: (accountRequest.result as DemoAccount | undefined) ?? null,
        positions: (positionsRequest.result as DemoPosition[] | undefined) ?? [],
      });
      transaction.onerror = () => reject(transaction.error ?? new Error("Could not load demo account."));
      transaction.onabort = () => reject(transaction.error ?? new Error("Demo-account read was interrupted."));
    });
  }

  private async mirrorIntoIndexedDb(snapshot: DemoAccountSnapshot): Promise<void> {
    const database = await this.openDatabase();
    return new Promise((resolve, reject) => {
      const transaction = database.transaction(["account", "positions"], "readwrite");
      if (snapshot.account) transaction.objectStore("account").put({ ...snapshot.account });
      const positions = transaction.objectStore("positions");
      for (const position of snapshot.positions) positions.put({ ...position });
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error ?? new Error("Could not mirror the native demo account into IndexedDB."));
      transaction.onabort = () => reject(transaction.error ?? new Error("Native demo-account mirror was interrupted."));
    });
  }

  async load(): Promise<DemoAccountSnapshot> {
    // On Android the app-private native file is the recovery source of truth.
    // It remains available even if Chromium/WebView has evicted its IndexedDB.
    const nativeSnapshot = await loadNativeDemoAccountSnapshot();
    if (nativeSnapshot) {
      try {
        await this.mirrorIntoIndexedDb(nativeSnapshot);
      } catch (error) {
        console.warn("TradeSight restored the demo account from native storage, but could not refresh its IndexedDB mirror.", error);
      }
      return nativeSnapshot;
    }

    const stored = await this.loadIndexedDbSnapshot();
    if (stored.account || stored.positions.length > 0) {
      // Seed the native copy when upgrading an installation that already has
      // an account in IndexedDB, without replacing the WebView records.
      try {
        await saveNativeDemoAccountSnapshot(stored);
      } catch (error) {
        console.warn("TradeSight could not create its first native demo-account recovery copy.", error);
      }
    }
    return stored;
  }

  /**
   * Save the complete snapshot to Android's app-private AtomicFile first.
   * IndexedDB is then refreshed as a secondary mirror. The write order means
   * a WebView profile loss cannot erase the latest successful account update.
   */
  async saveSnapshot(snapshot: DemoAccountSnapshot): Promise<void> {
    await saveNativeDemoAccountSnapshot(snapshot);
    await this.mirrorIntoIndexedDb(snapshot);
  }

  async saveAccount(account: DemoAccount): Promise<void> {
    const current = await this.load();
    await this.saveSnapshot({ account, positions: current.positions });
  }

  async savePosition(position: DemoPosition): Promise<void> {
    const current = await this.load();
    const positions = new Map(current.positions.map((item) => [item.id, item]));
    positions.set(position.id, position);
    await this.saveSnapshot({ account: current.account, positions: [...positions.values()] });
  }

  exportAll(): Promise<DemoAccountSnapshot> {
    return this.load();
  }

  /** Restore by primary key, merging positions without deleting existing rows. */
  async importAll(snapshot: DemoAccountSnapshot): Promise<void> {
    const current = await this.load();
    const positions = new Map(current.positions.map((position) => [position.id, position]));
    for (const position of snapshot.positions) positions.set(position.id, position);
    await this.saveSnapshot({
      account: snapshot.account ?? current.account,
      positions: [...positions.values()],
    });
  }
}

export const demoAccountRepository = new IndexedDbDemoAccountRepository();

function validPositiveAmount(value: number): boolean {
  return Number.isFinite(value) && value > 0 && value <= 1_000_000_000_000_000;
}

export function calculateDemoRiskAmount(balance: number, riskPercent: number): number {
  if (!validPositiveAmount(balance)) throw new Error("Demo balance must be a positive finite amount.");
  if (!Number.isFinite(riskPercent) || riskPercent <= 0 || riskPercent > DEMO_MAX_RISK_PERCENT) {
    throw new Error("Risk per trade must be above 0% and no more than 5%.");
  }
  return balance * riskPercent / 100;
}

export function calculateDemoUnrealizedPnl(position: DemoPosition, executablePrice: number): number {
  if (!Number.isFinite(executablePrice) || executablePrice <= 0 || position.remainingFraction <= 0) return 0;
  const riskDistance = Math.abs(position.entryPrice - position.stopLoss);
  if (!Number.isFinite(riskDistance) || riskDistance <= 0) return 0;
  const direction = position.signal.side === "BUY" ? 1 : -1;
  const openR = ((executablePrice - position.entryPrice) * direction) / riskDistance;
  return position.riskAmount * position.remainingFraction * openR;
}

function isFreshExecutableQuote(
  signal: TradingSignal,
  state: InstrumentQuoteState,
  quote: CanonicalQuote,
  nowMs: number,
): boolean {
  const maximumAgeMs = signal.instrumentId === "BTCUSD" ? 5_000 : 30_000;
  const quoteAgeMs = nowMs - quote.sourceTimeMs;
  return state.freshness === "LIVE" &&
    state.connected &&
    quote.transport === "WEBSOCKET" &&
    !isSnapshotQuote(quote) &&
    quote.instrumentId === signal.instrumentId &&
    quote.provider === signal.source &&
    quote.priceBasis === signal.priceBasis &&
    quote.sourceTimeMs >= signal.quoteTimeMs &&
    quote.sourceTimeMs <= nowMs + 5_000 &&
    quoteAgeMs >= -5_000 &&
    quoteAgeMs <= maximumAgeMs;
}

function isFreshManualEntryQuote(
  signal: TradingSignal,
  state: InstrumentQuoteState,
  nowMs: number,
): state is InstrumentQuoteState & { quote: CanonicalQuote } {
  const quote = state.quote;
  if (
    state.freshness !== "LIVE" ||
    !state.connected ||
    !quote ||
    quote.transport !== "WEBSOCKET" ||
    isSnapshotQuote(quote) ||
    quote.instrumentId !== signal.instrumentId ||
    quote.provider !== signal.source ||
    quote.priceBasis !== signal.priceBasis ||
    quote.sourceTimeMs < signal.quoteTimeMs ||
    quote.sourceTimeMs > nowMs + 5_000
  ) return false;

  const maximumAgeMs = signal.instrumentId === "BTCUSD" ? 5_000 : 30_000;
  return nowMs - quote.sourceTimeMs <= maximumAgeMs;
}

function isValidSignalGeometry(signal: TradingSignal): boolean {
  const entry = signal.entry;
  const stop = signal.stopLoss;
  const { tp1, tp2, tp3, tp4 } = signal.takeProfits;
  const prices = [entry, stop, tp1, tp2, tp3, tp4];
  if (!prices.every((value) => Number.isFinite(value) && value > 0)) return false;
  return signal.side === "BUY"
    ? stop < entry && entry < tp1 && tp1 < tp2 && tp2 < tp3 && tp3 < tp4
    : stop > entry && entry > tp1 && tp1 > tp2 && tp2 > tp3 && tp3 > tp4;
}

/** Local paper-trading engine. It never calls a broker or places real orders. */
export class DemoTradingEngine {
  private snapshot: DemoAccountSnapshot = EMPTY_SNAPSHOT;
  private readonly listeners = new Set<(snapshot: DemoAccountSnapshot) => void>();
  private readonly hydrationListeners = new Set<() => void>();
  private hydrationState: DemoAccountHydrationState = "NOT_STARTED";
  private hydrationError: string | null = null;
  private hydrationPromise: Promise<void> | null = null;
  private operationQueue: Promise<void> = Promise.resolve();

  constructor(
    private readonly repository: DemoAccountRepository = demoAccountRepository,
    private readonly now: () => number = Date.now,
  ) {}

  getSnapshot = (): DemoAccountSnapshot => this.snapshot;
  getHydrationState = (): DemoAccountHydrationState => this.hydrationState;
  getHydrationError = (): string | null => this.hydrationError;

  subscribeHydration = (listener: () => void): (() => void) => {
    this.hydrationListeners.add(listener);
    return () => this.hydrationListeners.delete(listener);
  };

  private setHydrationState(state: DemoAccountHydrationState, error: string | null = null): void {
    this.hydrationState = state;
    this.hydrationError = error;
    for (const listener of this.hydrationListeners) listener();
  }

  subscribe = (listener: (snapshot: DemoAccountSnapshot) => void): (() => void) => {
    this.listeners.add(listener);
    listener(this.snapshot);
    return () => this.listeners.delete(listener);
  };

  private publish(): void {
    this.snapshot = Object.freeze({
      account: this.snapshot.account ? Object.freeze({ ...this.snapshot.account }) : null,
      positions: Object.freeze(this.snapshot.positions.map((position) => Object.freeze({ ...position }))),
    });
    for (const listener of this.listeners) listener(this.snapshot);
  }

  private enqueue(operation: () => Promise<void>): Promise<void> {
    const next = this.operationQueue.then(operation, operation);
    this.operationQueue = next.catch(() => undefined);
    return next;
  }

  async hydrate(): Promise<void> {
    if (this.hydrationPromise) return this.hydrationPromise;

    this.setHydrationState("LOADING");
    const hydration = (async () => {
      try {
        const stored = await this.repository.load();
        if (!stored || !Array.isArray(stored.positions)) {
          throw new Error("The saved demo-account record could not be read. Your data has not been changed.");
        }

        if (stored.account && (
          stored.account.id !== DEMO_ACCOUNT_ID ||
          stored.account.currency !== "NGN" ||
          !validPositiveAmount(stored.account.balance) ||
          !validPositiveAmount(stored.account.startingBalance) ||
          !Number.isFinite(stored.account.riskPercent) ||
          stored.account.riskPercent <= 0 ||
          stored.account.riskPercent > DEMO_MAX_RISK_PERCENT ||
          typeof stored.account.autoTrading !== "boolean"
        )) {
          throw new Error("The saved demo-account settings could not be validated. Your data has been left untouched.");
        }

        if (!stored.account && stored.positions.length > 0) {
          throw new Error("Saved demo positions were found without their account. TradeSight stopped recovery to protect the records.");
        }

        const validPosition = (position: DemoPosition) =>
          position &&
          typeof position.id === "string" &&
          position.signal &&
          typeof position.signal.instrumentId === "string" &&
          Number.isFinite(position.riskAmount) && position.riskAmount > 0 &&
          Number.isFinite(position.entryPrice) && position.entryPrice > 0 &&
          Number.isFinite(position.realizedPnl) &&
          Number.isFinite(position.remainingFraction) &&
          position.remainingFraction >= 0 &&
          position.remainingFraction <= 1 &&
          (position.status === "OPEN" || position.status === "CLOSED");

        if (!stored.positions.every(validPosition)) {
          throw new Error("Some saved demo positions could not be validated. TradeSight stopped recovery instead of hiding or replacing them.");
        }

        const account = stored.account ? Object.freeze({ ...stored.account }) : null;
        const positions = stored.positions.map((position) => Object.freeze({ ...position }));
        this.snapshot = Object.freeze({ account, positions: Object.freeze(positions) });
        this.publish();
        this.setHydrationState("READY");
      } catch (cause) {
        const message = cause instanceof Error
          ? cause.message
          : "TradeSight could not restore the saved demo account.";
        this.setHydrationState("ERROR", message);
        throw cause;
      }
    })();

    this.hydrationPromise = hydration;
    try {
      await hydration;
    } finally {
      if (this.hydrationPromise === hydration) this.hydrationPromise = null;
    }
  }

  async createAccount(startingBalance: number): Promise<void> {
    // Never allow a fresh account to replace an existing account just because
    // the first React render happened before IndexedDB restoration completed.
    if (this.hydrationState !== "READY") await this.hydrate();

    await this.enqueue(async () => {
      if (this.snapshot.account) throw new Error("A demo account already exists.");
      if (this.snapshot.positions.length > 0) {
        throw new Error("Saved demo positions exist without an account. Restore the account backup before creating a new one.");
      }
      if (!validPositiveAmount(startingBalance)) {
        throw new Error("Enter a positive starting balance.");
      }
      const now = this.now();
      const account: DemoAccount = Object.freeze({
        id: DEMO_ACCOUNT_ID,
        currency: "NGN",
        startingBalance,
        balance: startingBalance,
        riskPercent: DEMO_DEFAULT_RISK_PERCENT,
        autoTrading: false,
        createdAtMs: now,
        updatedAtMs: now,
      });
      const nextSnapshot = { account, positions: this.snapshot.positions };
      await this.repository.saveSnapshot(nextSnapshot);
      this.snapshot = Object.freeze(nextSnapshot);
      this.publish();
    });
  }

  async addFunds(amount: number): Promise<void> {
    if (!validPositiveAmount(amount)) throw new Error("Enter a positive amount to add.");
    await this.enqueue(async () => {
      const current = this.snapshot.account;
      if (!current) throw new Error("Create a demo account first.");
      const updated = Object.freeze({ ...current, balance: current.balance + amount, updatedAtMs: this.now() });
      await this.repository.saveSnapshot({ account: updated, positions: this.snapshot.positions });
      this.snapshot = Object.freeze({ ...this.snapshot, account: updated });
      this.publish();
    });
  }

  async setRiskPercent(riskPercent: number): Promise<void> {
    if (!Number.isFinite(riskPercent) || riskPercent < 0.25 || riskPercent > DEMO_MAX_RISK_PERCENT) {
      throw new Error("Risk must be between 0.25% and the 5% maximum.");
    }
    await this.enqueue(async () => {
      const current = this.snapshot.account;
      if (!current) throw new Error("Create a demo account first.");
      const updated = Object.freeze({ ...current, riskPercent, updatedAtMs: this.now() });
      await this.repository.saveSnapshot({ account: updated, positions: this.snapshot.positions });
      this.snapshot = Object.freeze({ ...this.snapshot, account: updated });
      this.publish();
    });
  }

  async setAutoTrading(enabled: boolean): Promise<void> {
    await this.enqueue(async () => {
      const current = this.snapshot.account;
      if (!current) throw new Error("Create a demo account first.");
      const updated = Object.freeze({ ...current, autoTrading: enabled, updatedAtMs: this.now() });
      await this.repository.saveSnapshot({ account: updated, positions: this.snapshot.positions });
      this.snapshot = Object.freeze({ ...this.snapshot, account: updated });
      this.publish();
    });
  }

  async onValidatedSignal(signal: TradingSignal, state: InstrumentQuoteState): Promise<void> {
    await this.enqueue(async () => {
      const account = this.snapshot.account;
      const quote = state.quote;
      const now = this.now();
      if (!account || !account.autoTrading || !quote || !isFreshExecutableQuote(signal, state, quote, now)) return;
      if (!isValidSignalGeometry(signal)) return;
      if (this.snapshot.positions.some((position) => position.id === signal.id)) return;

      const openPositions = this.snapshot.positions.filter((position) => position.status === "OPEN");
      if (openPositions.length >= DEMO_MAX_OPEN_POSITIONS) return;
      // Avoid stacking 4H/1H/15M/5M entries on the same symbol.
      if (openPositions.some((position) => position.signal.instrumentId === signal.instrumentId)) return;

      const executableEntry = signal.side === "BUY" ? quote.ask : quote.bid;
      if (
        executableEntry === null ||
        !Number.isFinite(executableEntry) ||
        executableEntry <= 0 ||
        executableEntry < signal.entryZone.low ||
        executableEntry > signal.entryZone.high
      ) return;

      // Auto Trade enters only after OutcomeMonitor confirms this setup's
      // executable entry trigger, and still requires valid stop/TP geometry
      // at the actual bid/ask fill price.
      const validAtEntry = signal.side === "BUY"
        ? signal.stopLoss < executableEntry && executableEntry < signal.takeProfits.tp1
        : signal.stopLoss > executableEntry && executableEntry > signal.takeProfits.tp1;
      if (!validAtEntry) return;

      let riskAmount: number;
      try {
        riskAmount = calculateDemoRiskAmount(account.balance, account.riskPercent);
      } catch {
        return;
      }
      const position: DemoPosition = Object.freeze({
        id: signal.id,
        signal,
        status: "OPEN",
        entryPrice: executableEntry,
        stopLoss: signal.stopLoss,
        takeProfits: signal.takeProfits,
        scaleOutPlan: DEMO_DEFAULT_SCALE_OUT_PLAN,
        riskPercent: account.riskPercent,
        riskAmount,
        realizedPnl: 0,
        remainingFraction: 1,
        reachedTargets: [],
        openedAtMs: this.now(),
        closedAtMs: null,
        exitPrice: null,
        closeReason: null,
        lastMarkPrice: executableEntry,
        unrealizedPnl: 0,
      });
      const nextSnapshot = { account, positions: [position, ...this.snapshot.positions] };
      await this.repository.saveSnapshot(nextSnapshot);
      this.snapshot = Object.freeze({ account, positions: Object.freeze(nextSnapshot.positions) });
      this.publish();
    });
  }

  async takeTrade(signal: TradingSignal, state: InstrumentQuoteState): Promise<void> {
    await this.enqueue(async () => {
      const account = this.snapshot.account;
      if (!account) throw new Error("Create a demo account first.");
      if (!isValidSignalGeometry(signal)) throw new Error("This setup has invalid entry, stop-loss or target levels.");
      const now = this.now();
      if (!isFreshManualEntryQuote(signal, state, now)) {
        throw new Error("A fresh matching live quote is required to enter this setup.");
      }
      const quote = state.quote;
      const executableEntry = signal.side === "BUY" ? quote.ask : quote.bid;
      if (
        executableEntry === null ||
        !Number.isFinite(executableEntry) ||
        executableEntry <= 0 ||
        executableEntry < signal.entryZone.low ||
        executableEntry > signal.entryZone.high
      ) {
        throw new Error("The current executable price has moved outside this setup's entry zone.");
      }
      const validAtEntry = signal.side === "BUY"
        ? signal.stopLoss < executableEntry && executableEntry < signal.takeProfits.tp1
        : signal.stopLoss > executableEntry && executableEntry > signal.takeProfits.tp1;
      if (!validAtEntry) throw new Error("The current price no longer supports this setup's risk levels.");
      if (this.snapshot.positions.some((position) => position.id === signal.id)) {
        throw new Error("This setup has already been taken or closed.");
      }
      const openPositions = this.snapshot.positions.filter((position) => position.status === "OPEN");
      if (openPositions.length >= DEMO_MAX_OPEN_POSITIONS) throw new Error("The demo account already has three open positions.");
      if (openPositions.some((position) => position.signal.instrumentId === signal.instrumentId)) {
        throw new Error("A demo position is already open for this instrument.");
      }
      const riskAmount = calculateDemoRiskAmount(account.balance, account.riskPercent);
      const position: DemoPosition = Object.freeze({
        id: signal.id,
        signal,
        status: "OPEN",
        entryPrice: executableEntry,
        stopLoss: signal.stopLoss,
        takeProfits: signal.takeProfits,
        scaleOutPlan: DEMO_DEFAULT_SCALE_OUT_PLAN,
        riskPercent: account.riskPercent,
        riskAmount,
        realizedPnl: 0,
        remainingFraction: 1,
        reachedTargets: [],
        openedAtMs: this.now(),
        closedAtMs: null,
        exitPrice: null,
        closeReason: null,
        lastMarkPrice: executableEntry,
        unrealizedPnl: 0,
      });
      const nextSnapshot = { account, positions: [position, ...this.snapshot.positions] };
      await this.repository.saveSnapshot(nextSnapshot);
      this.snapshot = Object.freeze({ account, positions: Object.freeze(nextSnapshot.positions) });
      this.publish();
    });
  }

  async closeTrade(positionId: string): Promise<void> {
    await this.enqueue(async () => {
      const account = this.snapshot.account;
      if (!account) throw new Error("Create a demo account first.");
      const position = this.snapshot.positions.find((item) => item.id === positionId);
      if (!position || position.status !== "OPEN") throw new Error("This demo position is no longer open.");
      const exitPrice = position.lastMarkPrice;
      const remainingPnl = calculateDemoUnrealizedPnl(position, exitPrice);
      const realizedPnl = position.realizedPnl + remainingPnl;
      const closed: DemoPosition = Object.freeze({
        ...position,
        status: "CLOSED",
        realizedPnl,
        remainingFraction: 0,
        closedAtMs: this.now(),
        exitPrice,
        closeReason: "MANUAL",
        lastMarkPrice: exitPrice,
        unrealizedPnl: 0,
      });
      const updatedAccount = Object.freeze({
        ...account,
        balance: account.balance + remainingPnl,
        updatedAtMs: this.now(),
      });
      const nextSnapshot = {
        account: updatedAccount,
        positions: this.snapshot.positions.map((item) => item.id === positionId ? closed : item),
      };
      await this.repository.saveSnapshot(nextSnapshot);
      this.snapshot = Object.freeze({
        account: updatedAccount,
        positions: Object.freeze(nextSnapshot.positions),
      });
      this.publish();
    });
  }

  async onQuote(quote: CanonicalQuote, state: InstrumentQuoteState): Promise<void> {
    if (
      !state.connected ||
      state.freshness !== "LIVE" ||
      quote.transport !== "WEBSOCKET" ||
      isSnapshotQuote(quote)
    ) return;

    await this.enqueue(async () => {
      const account = this.snapshot.account;
      if (!account) return;
      const now = this.now();
      let balance = account.balance;
      let balanceChanged = false;
      let positionsChanged = false;
      const updatedPositions: DemoPosition[] = [];

      for (const position of this.snapshot.positions) {
        if (
          position.status !== "OPEN" ||
          position.signal.instrumentId !== quote.instrumentId ||
          position.signal.source !== quote.provider ||
          position.signal.priceBasis !== quote.priceBasis ||
          quote.sourceTimeMs <= position.signal.quoteTimeMs ||
          now - quote.sourceTimeMs > (quote.instrumentId === "BTCUSD" ? 5_000 : 30_000)
        ) {
          updatedPositions.push(position);
          continue;
        }

        // A BUY exits by selling at bid; a SELL exits by buying at ask.
        const executablePrice = position.signal.side === "BUY" ? quote.bid : quote.ask;
        if (executablePrice === null || !Number.isFinite(executablePrice) || executablePrice <= 0) {
          updatedPositions.push(position);
          continue;
        }

        let remainingFraction = position.remainingFraction;
        let realizedPnl = position.realizedPnl;
        let reachedTargets = [...position.reachedTargets];
        let status: DemoPositionStatus = "OPEN";
        let closeReason: DemoCloseReason | null = null;
        let exitPrice: number | null = null;
        let closedAtMs: number | null = null;
        const direction = position.signal.side === "BUY" ? 1 : -1;
        const stopHit = direction > 0
          ? executablePrice <= position.stopLoss
          : executablePrice >= position.stopLoss;

        if (stopHit) {
          const loss = -position.riskAmount * remainingFraction;
          realizedPnl += loss;
          balance += loss;
          remainingFraction = 0;
          status = "CLOSED";
          closeReason = "SL";
          exitPrice = position.stopLoss;
          closedAtMs = quote.sourceTimeMs;
          balanceChanged = true;
        } else {
          const legacyThreeTarget = !Number.isFinite(position.takeProfits.tp4);
          const targets = [
            { key: "TP1" as const, price: position.takeProfits.tp1, rewardR: 1 },
            { key: "TP2" as const, price: position.takeProfits.tp2, rewardR: 2 },
            { key: "TP3" as const, price: position.takeProfits.tp3, rewardR: 3 },
            ...(!legacyThreeTarget ? [{ key: "TP4" as const, price: position.takeProfits.tp4, rewardR: 4 }] : []),
          ];
          const scaleOutPlan = position.scaleOutPlan ?? LEGACY_FOUR_TARGET_SCALE_OUT_PLAN;
          for (const [targetIndex, target] of targets.entries()) {
            if (reachedTargets.includes(target.key)) continue;
            const hit = direction > 0
              ? executablePrice >= target.price
              : executablePrice <= target.price;
            if (!hit) break;
            const fraction = Math.min(
              legacyThreeTarget ? 1 / 3 : scaleOutPlan[targetIndex],
              remainingFraction,
            );
            const profit = position.riskAmount * fraction * target.rewardR;
            realizedPnl += profit;
            balance += profit;
            remainingFraction = Math.max(0, remainingFraction - fraction);
            reachedTargets.push(target.key);
            balanceChanged = true;
            if (
              target.key === (legacyThreeTarget ? "TP3" : "TP4") ||
              remainingFraction <= 1e-8
            ) {
              remainingFraction = 0;
              status = "CLOSED";
              closeReason = legacyThreeTarget ? "TP3" : "TP4";
              exitPrice = target.price;
              closedAtMs = quote.sourceTimeMs;
              break;
            }
          }
        }

        const interim: DemoPosition = {
          ...position,
          status,
          realizedPnl,
          remainingFraction,
          reachedTargets,
          closedAtMs,
          exitPrice,
          closeReason,
          lastMarkPrice: executablePrice,
          unrealizedPnl: status === "OPEN"
            ? calculateDemoUnrealizedPnl({ ...position, remainingFraction }, executablePrice)
            : 0,
        };
        updatedPositions.push(Object.freeze(interim));
        positionsChanged = true;
      }

      if (!positionsChanged) return;
      const updatedAccount = balanceChanged
        ? Object.freeze({ ...account, balance, updatedAtMs: now })
        : account;
      if (balanceChanged) {
        await this.repository.saveSnapshot({ account: updatedAccount, positions: updatedPositions });
      }
      this.snapshot = Object.freeze({
        account: updatedAccount,
        positions: Object.freeze(updatedPositions),
      });
      this.publish();
    });
  }
}
