import { Capacitor } from "@capacitor/core";
import { LocalNotifications } from "@capacitor/local-notifications";
import type { OutcomeEvent, OutcomeNotification } from "./outcome-monitor";
import type { TradingSignal } from "./signal-engine";

const CHANNEL_ID = "tradesight-trade-events";

function notificationId(eventId: string): number {
  let hash = 0x811c9dc5;
  for (let index = 0; index < eventId.length; index += 1) {
    hash ^= eventId.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0) % 2_000_000_000 + 1;
}

function eventTitle(event: OutcomeEvent): string {
  return event.milestone === "SL"
    ? event.instrumentId + " · Stop Loss hit"
    : event.instrumentId + " · " + event.milestone + " reached";
}

function eventBody(event: OutcomeEvent): string {
  const digits = event.digits;
  const fmt = (value: number) => new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
  return event.side + " · " + event.milestone +
    " · observed " + fmt(event.observedPrice) +
    " · target " + fmt(event.targetPrice);
}

function signalDigits(instrumentId: string): number {
  if (instrumentId === "BTCUSD" || instrumentId === "XAUUSD") return 2;
  if (instrumentId === "XAGUSD" || instrumentId === "NATGAS") return 3;
  if (["XPTUSD", "XPDUSD", "XALUSD", "XCUUSD", "XNIUSD", "XPBUSD", "XZNUSD", "WTIUSD", "UKOUSD"].includes(instrumentId)) return 2;
  return 5;
}

function formatSignalPrice(instrumentId: string, value: number): string {
  const digits = signalDigits(instrumentId);
  return new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

const TIMEFRAME_ORDER: Record<TradingSignal["timeframe"], number> = {
  "4h": 0,
  "1h": 1,
  "15m": 2,
  "5m": 3,
};

function signalSetupLine(signal: TradingSignal): string {
  const fmt = (value: number) => formatSignalPrice(signal.instrumentId, value);
  return [
    signal.timeframe.toUpperCase() + " · " + signal.structure,
    "Entry " + fmt(signal.entry) + " · SL " + fmt(signal.stopLoss),
    "TP1 " + fmt(signal.takeProfits.tp1) +
      " · TP2 " + fmt(signal.takeProfits.tp2) +
      " · TP3 " + fmt(signal.takeProfits.tp3) +
      " · TP4 " + fmt(signal.takeProfits.tp4),
    "R:R 1:1 / 1:2 / 1:3 / 1:4 · Confidence " + signal.confidence + "%",
    "Invalidation " + fmt(signal.invalidationPrice),
  ].join("\n");
}

/** Send one expanded alert for the newly registered timeframe setups in a scan. */
export async function notifySignalSetups(signals: readonly TradingSignal[]): Promise<void> {
  if (signals.length === 0) return;
  const first = signals[0];
  const grouped = signals
    .filter((signal) =>
      signal.instrumentId === first.instrumentId && signal.side === first.side,
    )
    .slice()
    .sort((a, b) => TIMEFRAME_ORDER[a.timeframe] - TIMEFRAME_ORDER[b.timeframe]);
  if (grouped.length === 0) return;

  const timeframes = grouped.map((signal) => signal.timeframe.toUpperCase());
  const title = first.instrumentId + " · " + first.side + " setup detected" +
    (timeframes.length > 1 ? " (" + timeframes.join(" / ") + ")" : "");
  const body = timeframes.length + " timeframe setup" + (timeframes.length === 1 ? "" : "s") +
    " · Expand for Entry, SL and TP1–TP4";
  const largeBody = grouped.map(signalSetupLine).join("\n\n");
  const groupId = "setup:" + first.instrumentId + ":" + first.side;

  if (Capacitor.isNativePlatform()) {
    const permission = await LocalNotifications.checkPermissions();
    if (permission.display !== "granted") return;
    await LocalNotifications.createChannel({
      id: CHANNEL_ID,
      name: "TradeSight signal alerts",
      description: "Grouped validated setups plus TP1, TP2, TP3, TP4 and Stop Loss events.",
      importance: 4,
      vibration: true,
    });
    await LocalNotifications.schedule({
      notifications: [{
        id: notificationId(groupId + ":" + grouped.map((signal) => signal.id).join("|")),
        title,
        body,
        largeBody,
        summaryText: timeframes.length + " validated timeframe setups",
        schedule: { at: new Date(Date.now() + 100) },
        channelId: CHANNEL_ID,
        autoCancel: true,
        foreground: true,
        isExactNotification: false,
        extra: {
          signalIds: grouped.map((signal) => signal.id),
          instrumentId: first.instrumentId,
          side: first.side,
          timeframes,
        },
      }],
    });
    return;
  }

  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    new Notification(title, { body: largeBody, tag: groupId });
  }
}



/** Send one separate alert when newly detected setups enter ACTIVE monitoring. */
export async function notifyActiveSetups(signals: readonly TradingSignal[]): Promise<void> {
  if (signals.length === 0) return;
  const first = signals[0];
  const grouped = signals
    .filter((signal) =>
      signal.instrumentId === first.instrumentId && signal.side === first.side,
    )
    .slice()
    .sort((a, b) => TIMEFRAME_ORDER[a.timeframe] - TIMEFRAME_ORDER[b.timeframe]);
  if (grouped.length === 0) return;

  const timeframes = grouped.map((signal) => signal.timeframe.toUpperCase());
  const title = first.instrumentId + " · " + first.side + " setup ACTIVE" +
    (timeframes.length > 1 ? " (" + timeframes.join(" / ") + ")" : "");
  const body = timeframes.length + " timeframe setup" + (timeframes.length === 1 ? "" : "s") +
    " · Live price monitoring started";
  const largeBody = grouped.map(signalSetupLine).join("\\n\\n");
  const groupId = "active:" + first.instrumentId + ":" + first.side;

  if (Capacitor.isNativePlatform()) {
    const permission = await LocalNotifications.checkPermissions();
    if (permission.display !== "granted") return;
    await LocalNotifications.createChannel({
      id: CHANNEL_ID,
      name: "TradeSight signal alerts",
      description: "Setup detection, activation, TP1–TP4 and Stop Loss events.",
      importance: 4,
      vibration: true,
    });
    await LocalNotifications.schedule({
      notifications: [{
        id: notificationId(groupId + ":" + grouped.map((signal) => signal.id).join("|")),
        title,
        body,
        largeBody,
        summaryText: timeframes.length + " active timeframe setups",
        schedule: { at: new Date(Date.now() + 100) },
        channelId: CHANNEL_ID,
        autoCancel: true,
        foreground: true,
        isExactNotification: false,
        extra: {
          stage: "ACTIVE",
          signalIds: grouped.map((signal) => signal.id),
          instrumentId: first.instrumentId,
          side: first.side,
          timeframes,
        },
      }],
    });
    return;
  }

  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    new Notification(title, { body: largeBody, tag: groupId });
  }
}
\nexport class DeviceOutcomeNotification implements OutcomeNotification {
  async notify(event: OutcomeEvent): Promise<void> {
    const title = eventTitle(event);
    const body = eventBody(event);

    if (Capacitor.isNativePlatform()) {
      const permission = await LocalNotifications.checkPermissions();
      if (permission.display !== "granted") return;
      await LocalNotifications.createChannel({
        id: CHANNEL_ID,
        name: "TradeSight trade alerts",
        description: "New validated setups plus TP1, TP2, TP3 and Stop Loss events.",
        importance: 4,
        vibration: true,
      });

      await LocalNotifications.schedule({
        notifications: [{
          id: notificationId(event.id),
          title,
          body,
          schedule: { at: new Date(Date.now() + 100) },
          channelId: CHANNEL_ID,
          autoCancel: true,
          foreground: true,
          isExactNotification: false,
          extra: { eventId: event.id, setupId: event.setupId, milestone: event.milestone },
        }],
      });
      return;
    }

    if (typeof Notification !== "undefined" && Notification.permission === "granted") {
      new Notification(title, { body, tag: event.id });
    }
  }
}

export async function getOutcomeNotificationPermission(): Promise<"granted" | "denied" | "unsupported" | "unknown"> {
  if (Capacitor.isNativePlatform()) {
    const status = await LocalNotifications.checkPermissions();
    if (status.display === "granted") return "granted";
    if (status.display === "denied") return "denied";
    return "unknown";
  }
  if (typeof Notification === "undefined") return "unsupported";
  if (Notification.permission === "granted") return "granted";
  if (Notification.permission === "denied") return "denied";
  return "unknown";
}

export async function requestOutcomeNotificationPermission(): Promise<"granted" | "denied" | "unsupported"> {
  if (Capacitor.isNativePlatform()) {
    const existing = await LocalNotifications.checkPermissions();
    const permission = existing.display === "granted"
      ? existing
      : await LocalNotifications.requestPermissions();

    if (permission.display !== "granted") return "denied";

    await LocalNotifications.createChannel({
      id: CHANNEL_ID,
      name: "TradeSight trade alerts",
      description: "New validated setups plus TP1, TP2, TP3 and Stop Loss events.",
      importance: 4,
      vibration: true,
    });
    return "granted";
  }

  if (typeof Notification === "undefined") return "unsupported";
  if (Notification.permission === "granted") return "granted";
  if (Notification.permission === "denied") return "denied";
  return await Notification.requestPermission() === "granted" ? "granted" : "denied";
}
