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

function signalBody(signal: TradingSignal): string {
  const digits = signalDigits(signal.instrumentId);
  const fmt = (value: number) => new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
  return signal.side + " · " + signal.timeframe.toUpperCase() +
    " · Entry " + fmt(signal.entry) +
    " · SL " + fmt(signal.stopLoss) +
    " · TP1 " + fmt(signal.takeProfits.tp1);
}

/** Notify once when the scanner registers a newly validated setup. */
export async function notifySignalSetup(signal: TradingSignal): Promise<void> {
  const title = signal.instrumentId + " · " + signal.side + " setup validated";
  const body = signalBody(signal);

  if (Capacitor.isNativePlatform()) {
    const permission = await LocalNotifications.checkPermissions();
    if (permission.display !== "granted") return;
    await LocalNotifications.createChannel({
      id: CHANNEL_ID,
      name: "TradeSight signal alerts",
      description: "New validated setups plus TP1, TP2, TP3 and Stop Loss events.",
      importance: 4,
      vibration: true,
    });
    await LocalNotifications.schedule({
      notifications: [{
        id: notificationId("setup:" + signal.id),
        title,
        body,
        schedule: { at: new Date(Date.now() + 100) },
        channelId: CHANNEL_ID,
        autoCancel: true,
        foreground: true,
        isExactNotification: false,
        extra: { signalId: signal.id, instrumentId: signal.instrumentId, timeframe: signal.timeframe },
      }],
    });
    return;
  }

  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    new Notification(title, { body, tag: "setup:" + signal.id });
  }
}

export class DeviceOutcomeNotification implements OutcomeNotification {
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
