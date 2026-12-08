import type { CanonicalQuote } from "../market-data/types";
import { isSnapshotQuote } from "../market-data/types";
import { isMarketSessionOpen } from "../market-data/market-session";
import type { TradingSignal } from "./signal-engine";

export type OutcomeMilestone = "SENT" | "TRIGGERED" | "TP1" | "TP2" | "TP3" | "TP4" | "SL";
export type EntryOrderType = "BUY_LIMIT" | "BUY_STOP" | "SELL_LIMIT" | "SELL_STOP" | "MARKET";
export type SetupOutcomeStatus = "ACTIVE" | "TP1_HIT" | "TP2_HIT" | "TP3_HIT" | "TP4_HIT" | "SL_HIT" | "VOID";

export interface SetupOutcome {
  readonly signal: TradingSignal;
  readonly status: SetupOutcomeStatus;
  readonly reachedTargets: readonly ("TP1" | "TP2" | "TP3" | "TP4")[];
  readonly lastEvaluatedSourceTimeMs: number;
  readonly createdAt: number;
  readonly closedAt: number | null;
  /** Why an entry that never triggered was invalidated before it could be taken. */
  readonly voidReason?: string | null;
  readonly entryOrderType?: EntryOrderType | null;
  /** Null while price is still waiting at the saved entry. */
  readonly triggeredAtMs?: number | null;
}

export interface OutcomeEvent {
  readonly id: string;
  readonly setupId: string;
  readonly instrumentId: string;
  readonly side: "BUY" | "SELL";
  readonly milestone: OutcomeMilestone;
  readonly targetPrice: number;
  readonly observedPrice: number;
  readonly provider: string;
  readonly priceBasis: CanonicalQuote["priceBasis"];
  /** Exit-side price used to determine whether the target/stop was touched. */
  readonly observedPriceBasis: "bid" | "ask";
  readonly digits: number;
  readonly sourceTimeMs: number;
  readonly receivedTimeMs: number;
}

export interface OutcomePersistence {
  loadSetups(): Promise<readonly SetupOutcome[]>;
  saveSetup(setup: SetupOutcome): Promise<void>;
  loadEvents(): Promise<readonly OutcomeEvent[]>;
  appendEvent(event: OutcomeEvent): Promise<void>;
}

export interface OutcomeNotification {
  notify(event: OutcomeEvent): Promise<void> | void;
}

export interface OutcomeMonitorOptions {
  readonly persistence?: OutcomePersistence;
  readonly notification?: OutcomeNotification;
  readonly now?: () => number;
  readonly maxQuoteAgeMs: (instrumentId: string, provider: string) => number;
}

export interface OutcomeMonitorSnapshot {
  readonly setups: readonly SetupOutcome[];
  readonly events: readonly OutcomeEvent[];
}

function validSignal(signal: TradingSignal): boolean {
  if (!signal.id || !signal.instrumentId || !signal.source) return false;
  if (!Number.isFinite(signal.quoteTimeMs) || !Number.isFinite(signal.entry) ||
      !Number.isFinite(signal.stopLoss)) return false;

  const { tp1, tp2, tp3, tp4 } = signal.takeProfits;
  const hasTp4 = Number.isFinite(tp4) && tp4 > 0;
  if (![tp1, tp2, tp3].every((price) => Number.isFinite(price) && price > 0)) return false;

  if (signal.side === "BUY") {
    return signal.stopLoss < signal.entry &&
      signal.entry < tp1 && tp1 < tp2 && tp2 < tp3 &&
      (!hasTp4 || tp3 < tp4);
  }
  return signal.stopLoss > signal.entry &&
    signal.entry > tp1 && tp1 > tp2 && tp2 > tp3 &&
    (!hasTp4 || tp3 > tp4);
}

function targetFor(signal: TradingSignal, milestone: OutcomeMilestone): number {
  if (milestone === "SL") return signal.stopLoss;
  if (milestone === "SENT" || milestone === "TRIGGERED") return signal.entry;
  return signal.takeProfits[milestone.toLowerCase() as "tp1" | "tp2" | "tp3" | "tp4"];
}

function executableEntryPrice(signal: TradingSignal, quote: CanonicalQuote): number | null {
  const value = signal.side === "BUY" ? quote.ask : quote.bid;
  return Number.isFinite(value) && value !== null && value > 0 ? value : null;
}

function classifyEntryOrder(signal: TradingSignal, quote: CanonicalQuote): EntryOrderType | null {
  const executable = executableEntryPrice(signal, quote);
  if (executable === null) return null;
  const tolerance = Math.max(Math.abs(signal.entry) * 1e-8, 1e-8);
  if (Math.abs(executable - signal.entry) <= tolerance) return "MARKET";
  if (signal.side === "BUY") return signal.entry < executable ? "BUY_LIMIT" : "BUY_STOP";
  return signal.entry > executable ? "SELL_LIMIT" : "SELL_STOP";
}

function entryIsTriggered(orderType: EntryOrderType, entry: number, executable: number): boolean {
  switch (orderType) {
    case "BUY_LIMIT": return executable <= entry;
    case "BUY_STOP": return executable >= entry;
    case "SELL_LIMIT": return executable >= entry;
    case "SELL_STOP": return executable <= entry;
    case "MARKET": return true;
  }
}

/** A pending setup is void when its invalidation or first target is reached before entry. */
function pendingEntryVoidReason(
  signal: TradingSignal,
  orderType: EntryOrderType,
  executable: number,
): string | null {
  switch (orderType) {
    case "BUY_LIMIT":
      return executable >= signal.takeProfits.tp1
        ? "TP1 was reached before the BUY entry activated."
        : null;
    case "BUY_STOP":
      return executable <= signal.stopLoss
        ? "Stop Loss was reached before the BUY entry activated."
        : null;
    case "SELL_LIMIT":
      return executable <= signal.takeProfits.tp1
        ? "TP1 was reached before the SELL entry activated."
        : null;
    case "SELL_STOP":
      return executable >= signal.stopLoss
        ? "Stop Loss was reached before the SELL entry activated."
        : null;
    case "MARKET":
      return null;
  }
}

function isTerminalSetup(setup: SetupOutcome): boolean {
  if (setup.status === "VOID" || setup.status === "SL_HIT" || setup.status === "TP4_HIT") return true;
  // Older three-target setups ended at TP3; current four-target setups continue to TP4.
  return setup.status === "TP3_HIT" && !Number.isFinite(setup.signal.takeProfits.tp4);
}

function makeSetupSentEvent(
  signal: TradingSignal,
  quote: CanonicalQuote,
  receivedAtMs: number,
): OutcomeEvent | null {
  const price = executableEntryPrice(signal, quote);
  if (price === null) return null;
  return Object.freeze({
    id: signal.id + ":SENT",
    setupId: signal.id,
    instrumentId: signal.instrumentId,
    side: signal.side,
    milestone: "SENT",
    targetPrice: signal.entry,
    observedPrice: price,
    provider: quote.provider,
    priceBasis: quote.priceBasis,
    observedPriceBasis: signal.side === "BUY" ? "ask" : "bid",
    digits: quote.digits,
    sourceTimeMs: quote.sourceTimeMs,
    receivedTimeMs: receivedAtMs,
  });
}

function makeTriggerEvent(
  signal: TradingSignal,
  quote: CanonicalQuote,
  receivedAtMs: number,
): OutcomeEvent | null {
  const price = executableEntryPrice(signal, quote);
  if (price === null) return null;
  return Object.freeze({
    id: signal.id + ":TRIGGERED",
    setupId: signal.id,
    instrumentId: signal.instrumentId,
    side: signal.side,
    milestone: "TRIGGERED",
    targetPrice: signal.entry,
    observedPrice: price,
    provider: quote.provider,
    priceBasis: quote.priceBasis,
    observedPriceBasis: signal.side === "BUY" ? "ask" : "bid",
    digits: quote.digits,
    sourceTimeMs: quote.sourceTimeMs,
    receivedTimeMs: receivedAtMs,
  });
}

/**
 * One outcome state machine per stored signal.
 * It consumes accepted canonical quotes, persists each milestone once, and
 * never evaluates a signal from another provider or a stale/future tick.
 */
export class OutcomeMonitor {
  private readonly setups = new Map<string, SetupOutcome>();
  private readonly events = new Map<string, OutcomeEvent>();
  private readonly listeners = new Set<(snapshot: OutcomeMonitorSnapshot) => void>();
  private readonly now: () => number;
  private readonly maxQuoteAgeMs: OutcomeMonitorOptions["maxQuoteAgeMs"];
  private readonly persistence?: OutcomePersistence;
  private readonly notification?: OutcomeNotification;

  constructor(options: OutcomeMonitorOptions) {
    this.now = options.now ?? Date.now;
    this.maxQuoteAgeMs = options.maxQuoteAgeMs;
    this.persistence = options.persistence;
    this.notification = options.notification;
  }

  getSnapshot(): OutcomeMonitorSnapshot {
    return {
      setups: [...this.setups.values()].sort((a, b) => b.createdAt - a.createdAt),
      events: [...this.events.values()].sort((a, b) => b.sourceTimeMs - a.sourceTimeMs),
    };
  }

  subscribe(listener: (snapshot: OutcomeMonitorSnapshot) => void): () => void {
    this.listeners.add(listener);
    listener(this.getSnapshot());
    return () => this.listeners.delete(listener);
  }

  private publish(): void {
    const snapshot = this.getSnapshot();
    for (const listener of this.listeners) listener(snapshot);
  }

  async hydrate(): Promise<void> {
    if (!this.persistence) return;
    const [setups, events] = await Promise.all([
      this.persistence.loadSetups(),
      this.persistence.loadEvents(),
    ]);
    const eventsBySetup = new Map<string, OutcomeEvent[]>();
    for (const event of events) {
      this.events.set(event.id, event);
      const related = eventsBySetup.get(event.setupId) ?? [];
      related.push(event);
      eventsBySetup.set(event.setupId, related);
    }

    for (const setup of setups) {
      if (!validSignal(setup.signal)) continue;
      const related = (eventsBySetup.get(setup.signal.id) ?? [])
        .sort((a, b) => a.sourceTimeMs - b.sourceTimeMs);
      const reached = new Set(setup.reachedTargets);
      for (const event of related) {
        if (event.milestone === "TP1" || event.milestone === "TP2" || event.milestone === "TP3" || event.milestone === "TP4") {
          reached.add(event.milestone);
        }
      }
      const stopEvent = related.find((event) => event.milestone === "SL");
      const legacyThreeTarget = !Number.isFinite(setup.signal.takeProfits.tp4);
      const finalTargetEvent = related.find((event) =>
        event.milestone === (legacyThreeTarget ? "TP3" : "TP4")
      );
      const terminalEvent = [stopEvent, finalTargetEvent]
        .filter((event): event is OutcomeEvent => event !== undefined)
        .sort((a, b) => a.sourceTimeMs - b.sourceTimeMs)[0];
      const highestTarget = reached.size
        ? Math.max(...[...reached].map((target) => Number(target.slice(2))))
        : 0;
      const status: SetupOutcomeStatus = setup.status === "VOID"
        ? "VOID"
        : terminalEvent?.milestone === "SL"
          ? "SL_HIT"
          : terminalEvent?.milestone === "TP3"
            ? "TP3_HIT"
            : terminalEvent?.milestone === "TP4"
              ? "TP4_HIT"
              : setup.status === "SL_HIT" || setup.status === "TP4_HIT"
                ? setup.status
                : highestTarget > 0
                  ? ("TP" + highestTarget + "_HIT") as SetupOutcomeStatus
                  : setup.status;
      const lastEventTime = related.reduce(
        (latest, event) => Math.max(latest, event.sourceTimeMs),
        setup.lastEvaluatedSourceTimeMs,
      );
      this.setups.set(setup.signal.id, Object.freeze({
        ...setup,
        status,
        reachedTargets: [...reached],
        lastEvaluatedSourceTimeMs: lastEventTime,
        closedAt: terminalEvent?.sourceTimeMs ?? setup.closedAt,
        voidReason: setup.voidReason ?? null,
        // Older persisted setups were already considered active; don't
        // generate a retroactive trigger alert immediately after upgrade.
        triggeredAtMs: Object.prototype.hasOwnProperty.call(setup, "triggeredAtMs")
          ? setup.triggeredAtMs ?? null
          : setup.createdAt,
      }));
    }
    this.publish();
  }

  private async persistAndNotify(setup: SetupOutcome, event: OutcomeEvent, setupAlreadySaved = false): Promise<void> {
    if (this.persistence) {
      try {
        if (!setupAlreadySaved) await this.persistence.saveSetup(setup);
        await this.persistence.appendEvent(event);
      } catch (error) {
        console.error("TradeSight could not persist an outcome milestone", error);
        return;
      }
    }

    if (this.notification) {
      try {
        await this.notification.notify(event);
      } catch (error) {
        console.error("TradeSight notification delivery failed", error);
      }
    }
  }

  register(signal: TradingSignal): boolean {
    if (!validSignal(signal) || this.setups.has(signal.id)) return false;
    const now = this.now();
    const setup: SetupOutcome = Object.freeze({
      signal,
      status: "ACTIVE",
      reachedTargets: [],
      lastEvaluatedSourceTimeMs: signal.quoteTimeMs,
      createdAt: now,
      closedAt: null,
      voidReason: null,
      triggeredAtMs: now,
    });
    this.setups.set(signal.id, setup);
    this.publish();
    if (this.persistence) {
      void this.persistence.saveSetup(setup).catch((error: unknown) => {
        console.error("TradeSight could not persist a new signal outcome", error);
      });
    }
    return true;
  }

  /** Save a validated setup and notify once; its separate TRIGGERED alert waits for entry. */
  async registerPersisted(signal: TradingSignal, initialQuote: CanonicalQuote): Promise<boolean> {
    if (!validSignal(signal) || this.setups.has(signal.id)) return false;
    if (
      initialQuote.instrumentId !== signal.instrumentId ||
      initialQuote.provider !== signal.source ||
      initialQuote.priceBasis !== signal.priceBasis ||
      isSnapshotQuote(initialQuote)
    ) return false;

    const orderType = classifyEntryOrder(signal, initialQuote);
    const immediate = orderType === "MARKET";
    const initialExecutable = executableEntryPrice(signal, initialQuote);
    const initialVoidReason = orderType && !immediate && initialExecutable !== null
      ? pendingEntryVoidReason(signal, orderType, initialExecutable)
      : null;
    const setup: SetupOutcome = Object.freeze({
      signal,
      status: initialVoidReason ? "VOID" : "ACTIVE",
      reachedTargets: [],
      lastEvaluatedSourceTimeMs: initialQuote.sourceTimeMs,
      createdAt: this.now(),
      closedAt: initialVoidReason ? initialQuote.sourceTimeMs : null,
      voidReason: initialVoidReason,
      entryOrderType: orderType,
      triggeredAtMs: immediate || initialVoidReason ? initialQuote.sourceTimeMs : null,
    });
    this.setups.set(signal.id, setup);
    if (this.persistence) {
      try {
        await this.persistence.saveSetup(setup);
      } catch (error) {
        this.setups.delete(signal.id);
        throw error;
      }
    }

    if (!initialVoidReason) {
      const sentEvent = makeSetupSentEvent(signal, initialQuote, this.now());
      if (sentEvent) {
        this.events.set(sentEvent.id, sentEvent);
        await this.persistAndNotify(setup, sentEvent, true);
      }
    }

    if (immediate) {
      const event = makeTriggerEvent(signal, initialQuote, this.now());
      if (event) {
        this.events.set(event.id, event);
        await this.persistAndNotify(setup, event, true);
      }
    }
    this.publish();
    return true;
  }

  ingestQuote(quote: CanonicalQuote, receivedAtMs = this.now()): readonly OutcomeEvent[] {
    if (isSnapshotQuote(quote) || !isMarketSessionOpen(quote.instrumentId, receivedAtMs)) return [];
    const age = receivedAtMs - quote.sourceTimeMs;
    if (
      !Number.isFinite(age) ||
      age < -5_000 ||
      age > this.maxQuoteAgeMs(quote.instrumentId, quote.provider) ||
      !Number.isFinite(quote.price) ||
      quote.price <= 0
    ) return [];

    const emitted: OutcomeEvent[] = [];
    let changed = false;
    for (const [setupId, current] of this.setups) {
      if (isTerminalSetup(current)) continue;
      const signal = current.signal;
      if (
        signal.instrumentId !== quote.instrumentId ||
        signal.source !== quote.provider ||
        signal.priceBasis !== quote.priceBasis ||
        quote.sourceTimeMs <= signal.quoteTimeMs ||
        quote.sourceTimeMs <= current.lastEvaluatedSourceTimeMs
      ) continue;

      const storedTriggerState = Object.prototype.hasOwnProperty.call(current, "triggeredAtMs")
        ? current.triggeredAtMs ?? null
        : current.createdAt;
      if (storedTriggerState === null) {
        const executable = executableEntryPrice(signal, quote);
        if (executable === null) continue;
        const orderType = current.entryOrderType ?? classifyEntryOrder(signal, quote);
        const pendingUpdate: SetupOutcome = Object.freeze({
          ...current,
          entryOrderType: orderType,
          lastEvaluatedSourceTimeMs: quote.sourceTimeMs,
        });
        if (!orderType || !entryIsTriggered(orderType, signal.entry, executable)) {
          const voidReason = orderType
            ? pendingEntryVoidReason(signal, orderType, executable)
            : null;
          if (voidReason) {
            const voided: SetupOutcome = Object.freeze({
              ...pendingUpdate,
              status: "VOID",
              closedAt: quote.sourceTimeMs,
              voidReason,
            });
            this.setups.set(setupId, voided);
            changed = true;
            if (this.persistence) {
              void this.persistence.saveSetup(voided).catch((error: unknown) => {
                console.error("TradeSight could not persist a void setup", error);
              });
            }
          } else {
            this.setups.set(setupId, pendingUpdate);
            if (this.persistence) {
              void this.persistence.saveSetup(pendingUpdate).catch((error: unknown) => {
                console.error("TradeSight could not persist pending entry progress", error);
              });
            }
          }
          continue;
        }

        const triggered: SetupOutcome = Object.freeze({
          ...pendingUpdate,
          triggeredAtMs: quote.sourceTimeMs,
        });
        this.setups.set(setupId, triggered);
        const triggerEvent = makeTriggerEvent(signal, quote, receivedAtMs);
        if (triggerEvent && !this.events.has(triggerEvent.id)) {
          this.events.set(triggerEvent.id, triggerEvent);
          emitted.push(triggerEvent);
          void this.persistAndNotify(triggered, triggerEvent);
        } else if (this.persistence) {
          void this.persistence.saveSetup(triggered).catch((error: unknown) => {
            console.error("TradeSight could not persist triggered entry state", error);
          });
        }
        continue;
      }

      // A BUY closes by selling at bid; a SELL closes by buying at ask.
      // Monitoring targets against last/mid would create broker-like false hits.
      const observedPrice = signal.side === "BUY" ? quote.bid : quote.ask;
      if (!Number.isFinite(observedPrice) || observedPrice === null || observedPrice <= 0) continue;
      const observedPriceBasis = signal.side === "BUY" ? "bid" : "ask";

      const nextReached = [...current.reachedTargets];
      let status: SetupOutcomeStatus = current.status;
      let closedAt: number | null = current.closedAt;
      const milestones: OutcomeMilestone[] = [];

      const stopHit = signal.side === "BUY"
        ? observedPrice <= signal.stopLoss
        : observedPrice >= signal.stopLoss;

      if (stopHit) {
        milestones.push("SL");
        status = "SL_HIT";
        closedAt = quote.sourceTimeMs;
      } else {
        const legacyThreeTarget = !Number.isFinite(signal.takeProfits.tp4);
        const milestonesToCheck = legacyThreeTarget
          ? ["TP1", "TP2", "TP3"] as const
          : ["TP1", "TP2", "TP3", "TP4"] as const;
        for (const milestone of milestonesToCheck) {
          if (nextReached.includes(milestone)) continue;
          const target = targetFor(signal, milestone);
          const targetHit = signal.side === "BUY"
            ? observedPrice >= target
            : observedPrice <= target;
          if (!targetHit) break;
          nextReached.push(milestone);
          milestones.push(milestone);
          if (milestone === "TP1") {
            status = "TP1_HIT";
          } else if (milestone === "TP2") {
            status = "TP2_HIT";
          } else if (milestone === "TP3") {
            status = "TP3_HIT";
            if (legacyThreeTarget) closedAt = quote.sourceTimeMs;
          } else if (milestone === "TP4") {
            status = "TP4_HIT";
            closedAt = quote.sourceTimeMs;
          }
        }
      }

      const updated: SetupOutcome = Object.freeze({
        ...current,
        status,
        reachedTargets: nextReached,
        lastEvaluatedSourceTimeMs: quote.sourceTimeMs,
        closedAt,
      });
      this.setups.set(setupId, updated);

      const eventIdsBefore = emitted.length;
      for (const milestone of milestones) {
        const id = setupId + ":" + milestone;
        if (this.events.has(id)) continue;
        const event: OutcomeEvent = Object.freeze({
          id,
          setupId,
          instrumentId: signal.instrumentId,
          side: signal.side,
          milestone,
          targetPrice: targetFor(signal, milestone),
          observedPrice,
          provider: quote.provider,
          priceBasis: quote.priceBasis,
          observedPriceBasis,
          digits: quote.digits,
          sourceTimeMs: quote.sourceTimeMs,
          receivedTimeMs: receivedAtMs,
        });
        this.events.set(id, event);
        emitted.push(event);
        void this.persistAndNotify(updated, event);
      }

      if (this.persistence && emitted.length === eventIdsBefore) {
        void this.persistence.saveSetup(updated).catch((error: unknown) => {
          console.error("TradeSight could not persist setup outcome", error);
        });
      }
    }

    if (emitted.length > 0 || changed) this.publish();
    return emitted;
  }
}
