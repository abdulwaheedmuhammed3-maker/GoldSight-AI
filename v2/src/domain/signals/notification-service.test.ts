import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@capacitor/core", () => ({
  Capacitor: { isNativePlatform: () => true },
}));

vi.mock("@capacitor/local-notifications", () => ({
  LocalNotifications: {
    checkPermissions: vi.fn(async () => ({ display: "granted" })),
    createChannel: vi.fn(async () => undefined),
    schedule: vi.fn(async () => undefined),
  },
}));

import { LocalNotifications } from "@capacitor/local-notifications";
import {
  DeviceOutcomeNotification,
  getNotificationPreferences,
  saveNotificationPreferences,
  sendTestNotification,
} from "./notification-service";
import type { OutcomeEvent } from "./outcome-monitor";

const preferenceStorage = new Map<string, string>();
vi.stubGlobal("localStorage", {
  getItem: (key: string) => preferenceStorage.get(key) ?? null,
  setItem: (key: string, value: string) => { preferenceStorage.set(key, value); },
});

const notification = new DeviceOutcomeNotification();

function event(milestone: OutcomeEvent["milestone"], instrumentId = "XAUUSD"): OutcomeEvent {
  return {
    id: instrumentId + ":BUY:5m:provider:123:" + milestone,
    setupId: instrumentId + ":BUY:5m:provider:123",
    instrumentId,
    side: "BUY",
    milestone,
    targetPrice: instrumentId === "BTCUSD" ? 67432.12 : milestone === "TRIGGERED" ? 2360 : milestone === "SL" ? 2300 : milestone === "TP1" ? 2350 : milestone === "TP2" ? 2400 : milestone === "TP3" ? 2450 : 2500,
    observedPrice: instrumentId === "BTCUSD" ? 67432.12 : 2360,
    provider: "SiftingIO Market Data",
    priceBasis: "last",
    observedPriceBasis: "bid",
    digits: instrumentId === "BTCUSD" ? 8 : 2,
    sourceTimeMs: 1_800_000_000_000,
    receivedTimeMs: 1_800_000_000_000,
  };
}

describe("DeviceOutcomeNotification", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    preferenceStorage.clear();
    saveNotificationPreferences({ setups: true });
  });

  it.each(["SENT", "TRIGGERED", "TP1", "TP2", "TP3", "TP4", "SL"] as const)(
    "sends a device notification for %s",
    async (milestone) => {
      await notification.notify(event(milestone));

      expect(LocalNotifications.checkPermissions).toHaveBeenCalledOnce();
      expect(LocalNotifications.schedule).toHaveBeenCalledOnce();
      expect(vi.mocked(LocalNotifications.schedule).mock.calls[0][0].notifications[0].body).not.toContain("observed");
      const body = vi.mocked(LocalNotifications.schedule).mock.calls[0][0].notifications[0].body;
      expect(body).toContain(
        milestone === "SENT" ? "saved to Setup History" :
        milestone === "TRIGGERED" ? "entry reached" : "price",
      );
      expect(body).not.toContain("detected");
      expect(body).not.toContain("observed");
      expect(LocalNotifications.schedule).toHaveBeenCalledWith(
        expect.objectContaining({
          notifications: [
            expect.objectContaining({
              title: milestone === "SENT"
                ? "XAUUSD · BUY SETUP SENT"
                : milestone === "TRIGGERED"
                  ? "XAUUSD · BUY SETUP TRIGGERED"
                  : milestone === "SL"
                  ? "XAUUSD · Stop Loss hit"
                  : "XAUUSD · " + milestone + " reached",
              extra: expect.objectContaining({ milestone }),
            }),
          ],
        }),
      );
    },
  );

  it("formats BTCUSD notification prices to V1's two decimal places", async () => {
    await notification.notify(event("TP1", "BTCUSD"));
    const body = vi.mocked(LocalNotifications.schedule).mock.calls[0][0].notifications[0].body;
    expect(body).toContain("67,432.12");
    expect(body).not.toContain("67,432.12000000");
  });

  it("defaults every trading notification approval to OFF", () => {
    preferenceStorage.clear();
    expect(getNotificationPreferences()).toEqual({ setups: false });
  });

  it("keeps outcome events silent until setup alerts are approved", async () => {
    saveNotificationPreferences({ setups: false });
    await notification.notify(event("TRIGGERED"));
    expect(LocalNotifications.checkPermissions).not.toHaveBeenCalled();
    expect(LocalNotifications.schedule).not.toHaveBeenCalled();
  });

  it("sends a test notification independently of category approval", async () => {
    saveNotificationPreferences({ setups: false });
    await sendTestNotification();
    expect(LocalNotifications.schedule).toHaveBeenCalledOnce();
    expect(vi.mocked(LocalNotifications.schedule).mock.calls[0][0].notifications[0]).toMatchObject({
      title: "TradeSight test notification",
      body: "Success — this device can display TradeSight trading alerts.",
    });
  });
});
