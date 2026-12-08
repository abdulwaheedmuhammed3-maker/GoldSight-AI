import { Capacitor } from "@capacitor/core";
import { LocalNotifications } from "@capacitor/local-notifications";
import type { OutcomeEvent, OutcomeNotification } from "./outcome-monitor";
import { getInstrumentPriceDigits } from "../market-data/instrument-price-format";

const CHANNEL_ID = "tradesight-alerts-v2";
const PREFERENCE_STORAGE_KEY = "tradesight-v2-notification-preferences";

export interface NotificationPreferences {
  /** V1-equivalent approval for setup entry and all TP/SL outcome alerts. */
  readonly setups: boolean;
}

const DEFAULT_NOTIFICATION_PREFERENCES: NotificationPreferences = Object.freeze({
  setups: false,
});

function getPreferenceStorage(): Pick<Storage, "getItem" | "setItem"> | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

/** Per-installation approvals. Device permission is checked independently. */
export function getNotificationPreferences(): NotificationPreferences {
  const storage = getPreferenceStorage();
  if (!storage) return DEFAULT_NOTIFICATION_PREFERENCES;
  try {
    const saved: unknown = JSON.parse(storage.getItem(PREFERENCE_STORAGE_KEY) || "{}");
    if (!saved || typeof saved !== "object" || Array.isArray(saved)) {
      return DEFAULT_NOTIFICATION_PREFERENCES;
    }
    return Object.freeze({
      setups: (saved as Record<string, unknown>).setups === true,
    });
  } catch {
    return DEFAULT_NOTIFICATION_PREFERENCES;
  }
}

export function saveNotificationPreferences(
  preferences: NotificationPreferences,
): NotificationPreferences {
  const storage = getPreferenceStorage();
  if (!storage) throw new Error("Notification preferences cannot be saved in this runtime.");
  const normalized = Object.freeze({ setups: preferences.setups === true });
  try {
    storage.setItem(PREFERENCE_STORAGE_KEY, JSON.stringify(normalized));
  } catch {
    throw new Error("Could not save notification preferences on this device.");
  }
  return normalized;
}

function notificationId(eventId: string): number {
  let hash = 0x811c9dc5;
  for (let index = 0; index < eventId.length; index += 1) {
    hash ^= eventId.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return (hash >>> 0) % 2_000_000_000 + 1;
}

function eventTitle(event: OutcomeEvent): string {
  if (event.milestone === "SENT") {
    return event.instrumentId + " · " + event.side + " SETUP SENT";
  }
  if (event.milestone === "TRIGGERED") {
    return event.instrumentId + " · " + event.side + " SETUP TRIGGERED";
  }
  return event.milestone === "SL"
    ? event.instrumentId + " · Stop Loss hit"
    : event.instrumentId + " · " + event.milestone + " reached";
}

function eventBody(event: OutcomeEvent): string {
  const digits = getInstrumentPriceDigits(event.instrumentId);
  const fmt = (value: number) => new Intl.NumberFormat("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
  if (event.milestone === "SENT") {
    return event.side + " setup saved to Setup History · Entry " + fmt(event.targetPrice);
  }
  if (event.milestone === "TRIGGERED") {
    return event.side + " setup entry reached at " + fmt(event.targetPrice) +
      " · executable price " + fmt(event.observedPrice);
  }
  return event.side + " · " + event.milestone +
    " · price " + fmt(event.observedPrice) +
    " · target " + fmt(event.targetPrice);
}

async function ensureTradeAlertChannel(): Promise<void> {
  if (!Capacitor.isNativePlatform()) return;
  await LocalNotifications.createChannel({
    id: CHANNEL_ID,
    name: "TradeSight priority alerts",
    description: "Setup-sent and entry-triggered alerts plus TP1, TP2, TP3, TP4 and Stop Loss events.",
    importance: 5,
    visibility: 1,
    sound: "default",
    vibration: true,
    lights: true,
    lightColor: "#27d6a0",
  });
}

export class DeviceOutcomeNotification implements OutcomeNotification {
  async notify(event: OutcomeEvent): Promise<void> {
    // The saved category approval is deliberately separate from Android/browser
    // permission. The outcome event itself remains in history when approval is OFF.
    if (!getNotificationPreferences().setups) return;

    const title = eventTitle(event);
    const body = eventBody(event);

    if (Capacitor.isNativePlatform()) {
      const permission = await LocalNotifications.checkPermissions();
      if (permission.display !== "granted") return;
      await ensureTradeAlertChannel();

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

export async function sendTestNotification(): Promise<void> {
  const permission = await getOutcomeNotificationPermission();
  if (permission !== "granted") {
    throw new Error("Enable notification permission for this device before sending a test.");
  }

  const title = "TradeSight test notification";
  const body = "Success — this device can display TradeSight trading alerts.";

  if (Capacitor.isNativePlatform()) {
    await ensureTradeAlertChannel();
    await LocalNotifications.schedule({
      notifications: [{
        id: (Date.now() % 2_000_000_000) + 1,
        title,
        body,
        schedule: { at: new Date(Date.now() + 100) },
        channelId: CHANNEL_ID,
        autoCancel: true,
        foreground: true,
        isExactNotification: false,
        extra: { type: "TEST" },
      }],
    });
    return;
  }

  if (typeof Notification !== "undefined" && Notification.permission === "granted") {
    new Notification(title, { body, tag: "tradesight-test-" + Date.now() });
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

    await ensureTradeAlertChannel();
    return "granted";
  }

  if (typeof Notification === "undefined") return "unsupported";
  if (Notification.permission === "granted") return "granted";
  if (Notification.permission === "denied") return "denied";
  return await Notification.requestPermission() === "granted" ? "granted" : "denied";
}
