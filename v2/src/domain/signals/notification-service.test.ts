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
import { DeviceOutcomeNotification, notifyActiveSetups, notifySignalSetups } from "./notification-service";
import type { TradingSignal } from "./signal-engine";
import type { OutcomeEvent } from "./outcome-monitor";

const notification = new DeviceOutcomeNotification();

function event(milestone: OutcomeEvent["milestone"]): OutcomeEvent {
  return {
    id: "XAUUSD:BUY:5m:provider:123:" + milestone,
    setupId: "XAUUSD:BUY:5m:provider:123",
    instrumentId: "XAUUSD",
    side: "BUY",
    milestone,
    targetPrice: milestone === "SL" ? 2300 : milestone === "TP1" ? 2350 : milestone === "TP2" ? 2400 : milestone === "TP3" ? 2450 : 2500,
    observedPrice: 2360,
    provider: "SiftingIO Market Data",
    priceBasis: "last",
    observedPriceBasis: "bid",
    digits: 2,
    sourceTimeMs: 1_800_000_000_000,
    receivedTimeMs: 1_800_000_000_000,
  };
}

describe("notifyActiveSetups", () => {
  beforeEach(() => vi.clearAllMocks());

  it("sends one grouped ACTIVE alert with all timeframe setup levels", async () => {
    const makeSignal = (timeframe: "4h" | "1h" | "15m"): TradingSignal => ({
      id: "BTCUSD:BUY:" + timeframe + ":Binance Spot:123",
      instrumentId: "BTCUSD",
      side: "BUY",
      timeframe,
      generatedAt: 1_800_000_000_000,
      source: "Binance Spot",
      priceBasis: "last",
      quoteTimeMs: 1_800_000_000_000,
      entry: 58035.62,
      entryZone: { low: 58000, high: 58035.62 },
      stopLoss: 57682.37,
      takeProfits: { tp1: 58388.87, tp2: 58742.12, tp3: 59095.37, tp4: 59448.62 },
      riskReward: { tp1: 1, tp2: 2, tp3: 3, tp4: 4 },
      invalidationPrice: 57682.37,
      confidence: 74,
      structure: "BOS",
      trends: { "4h": "BULLISH", "1h": "BULLISH", "15m": "BULLISH", "5m": "BULLISH" },
      reasoning: [],
    } as unknown as TradingSignal);

    await notifyActiveSetups([makeSignal("15m"), makeSignal("1h"), makeSignal("4h")]);

    expect(LocalNotifications.schedule).toHaveBeenCalledOnce();
    const scheduled = vi.mocked(LocalNotifications.schedule).mock.calls[0][0].notifications[0];
    expect(scheduled.title).toContain("BTCUSD · BUY setup ACTIVE");
    expect(scheduled.title).toContain("4H / 1H / 15M");
    expect(scheduled.body).toContain("3 timeframe setups");
    expect(scheduled.body).toContain("Live price monitoring started");
    expect(scheduled.largeBody).toContain("Entry 58,035.62");
    expect(scheduled.largeBody).toContain("TP4 59,448.62");
    expect(scheduled.extra).toEqual(expect.objectContaining({
      stage: "ACTIVE",
      instrumentId: "BTCUSD",
      side: "BUY",
      timeframes: ["4H", "1H", "15M"],
    }));
  });
});

describe("notifySignalSetups", () => {
  beforeEach(() => vi.clearAllMocks());

  it("creates one expanded Android alert containing every timeframe and all trade levels", async () => {
    const makeSignal = (timeframe: "4h" | "1h" | "15m"): TradingSignal => ({
      id: "BTCUSD:SELL:" + timeframe + ":Binance Spot:123",
      instrumentId: "BTCUSD",
      side: "SELL",
      timeframe,
      generatedAt: 1_800_000_000_000,
      source: "Binance Spot",
      priceBasis: "last",
      quoteTimeMs: 1_800_000_000_000,
      entry: 58035.62,
      entryZone: { low: 58000, high: 58035.62 },
      stopLoss: 58388.87,
      takeProfits: { tp1: 57682.37, tp2: 57329.12, tp3: 56975.87, tp4: 56622.62 },
      riskReward: { tp1: 1, tp2: 2, tp3: 3, tp4: 4 },
      invalidationPrice: 58388.87,
      confidence: 74,
      structure: "BOS",
      trends: { "4h": "BEARISH", "1h": "BEARISH", "15m": "BEARISH", "5m": "BEARISH" },
      reasoning: [],
    } as unknown as TradingSignal);

    await notifySignalSetups([makeSignal("15m"), makeSignal("1h"), makeSignal("4h")]);

    expect(LocalNotifications.schedule).toHaveBeenCalledOnce();
    const notification = vi.mocked(LocalNotifications.schedule).mock.calls[0][0].notifications[0];
    expect(notification.title).toContain("BTCUSD · SELL setup detected");
    expect(notification.title).toContain("4H / 1H / 15M");
    expect(notification.body).toContain("3 timeframe setups");
    expect(notification.largeBody).toContain("Entry 58,035.62");
    expect(notification.largeBody).toContain("SL 58,388.87");
    expect(notification.largeBody).toContain("TP1 57,682.37");
    expect(notification.largeBody).toContain("TP2 57,329.12");
    expect(notification.largeBody).toContain("TP3 56,975.87");
    expect(notification.largeBody).toContain("TP4 56,622.62");
    expect(notification.largeBody).toContain("Invalidation 58,388.87");
    expect(notification.largeBody).toContain("Confidence 74%");
    expect(notification.extra).toEqual(expect.objectContaining({
      instrumentId: "BTCUSD",
      side: "SELL",
      timeframes: ["4H", "1H", "15M"],
    }));
  });
});

describe("DeviceOutcomeNotification", () => {
  beforeEach(() => vi.clearAllMocks());

  it.each(["TP1", "TP2", "TP3", "TP4", "SL"] as const)(
    "sends a device notification for %s",
    async (milestone) => {
      await notification.notify(event(milestone));

      expect(LocalNotifications.checkPermissions).toHaveBeenCalledOnce();
      expect(LocalNotifications.schedule).toHaveBeenCalledOnce();
      expect(LocalNotifications.schedule).toHaveBeenCalledWith(
        expect.objectContaining({
          notifications: [
            expect.objectContaining({
              title: milestone === "SL"
                ? "XAUUSD · Stop Loss hit"
                : "XAUUSD · " + milestone + " reached",
              extra: expect.objectContaining({ milestone }),
            }),
          ],
        }),
      );
    },
  );
});
