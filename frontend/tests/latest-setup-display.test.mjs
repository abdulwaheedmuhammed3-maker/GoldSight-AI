import test from "node:test";
import assert from "node:assert/strict";
import { selectLatestSetupForUi } from "../src/latestSetupDisplay.js";

const emptySignal = {
  status: "NO SETUP",
  side: "NO SETUP",
  entry: null,
  stop_loss: null,
  take_profits: [],
  rr: null,
  confidence: null,
  reasons: [],
  invalidation: "No active setup.",
  signal_time: null,
  trend: "UNKNOWN",
};

function historySetup(overrides = {}) {
  return {
    id: 17,
    symbol: "XAUUSD",
    tf: "15m",
    side: "BUY",
    status: "ACTIVE",
    time: "2026-12-11T13:00:00.000Z",
    candleTime: "2026-12-11T12:45:00.000Z",
    entry: 4200,
    stop_loss: 4180,
    take_profits: [4220, 4240, 4260, 4280],
    rr: [1, 2, 3, 4],
    confidence: 88,
    reasons: ["Confirmed zone rejection."],
    trend: "BULLISH",
    ...overrides,
  };
}

test("keeps the most recent unresolved confirmed setup when live scan has no signal", () => {
  const selected = selectLatestSetupForUi({
    symbol: "XAUUSD",
    allTf: {},
    history: [historySetup()],
    emptySignal,
  });

  assert.equal(selected.signal.status, "BUY");
  assert.equal(selected.signal.retained_from_history, true);
  assert.equal(selected.signal.lifecycle_status, "ACTIVE");
  assert.deepEqual(selected.signal.take_profits, [4220, 4240, 4260, 4280]);
  assert.equal(selected.timeframe, "15m");
});

test("retains a setup after its first three targets while TP4 remains unresolved", () => {
  for (const status of ["DETECTED", "ACTIVE", "TP1_HIT", "TP2_HIT", "TP3_HIT"]) {
    const selected = selectLatestSetupForUi({
      symbol: "XAUUSD",
      history: [historySetup({ status })],
      emptySignal,
    });
    assert.equal(selected.signal.status, "BUY", status);
    assert.equal(selected.signal.lifecycle_status, status);
  }
});

test("does not resurrect a setup after TP4, stop loss or invalidation", () => {
  for (const status of ["TP4_HIT", "SL_HIT", "VOID", "EXPIRED"]) {
    const selected = selectLatestSetupForUi({
      symbol: "XAUUSD",
      history: [historySetup({ status })],
      emptySignal,
    });
    assert.equal(selected.signal.status, "NO SETUP", status);
    assert.equal(selected.timeframe, null);
  }
});

test("does not display another instrument's saved setup", () => {
  const selected = selectLatestSetupForUi({
    symbol: "BTCUSD",
    history: [historySetup()],
    emptySignal,
  });
  assert.equal(selected.signal.status, "NO SETUP");
});

test("retains a saved unresolved setup while the market is closed", () => {
  const selected = selectLatestSetupForUi({
    symbol: "XAUUSD",
    marketClosed: true,
    history: [historySetup()],
    emptySignal,
  });
  assert.equal(selected.signal.status, "BUY");
});

test("prefers the newer active history setup over an older live snapshot", () => {
  const liveSignal = {
    status: "SELL",
    side: "SELL",
    timeframe: "5m",
    signal_time: "2026-12-11T12:00:00.000Z",
    signal_fresh: true,
    entry: 4210,
    stop_loss: 4230,
    take_profits: [4190, 4170, 4150, 4130],
  };
  const selected = selectLatestSetupForUi({
    symbol: "XAUUSD",
    allTf: {
      "5m": { status: "LIVE", market_status: "OPEN", signal: liveSignal },
    },
    history: [historySetup()],
    emptySignal,
  });
  assert.equal(selected.signal.status, "BUY");
  assert.equal(selected.timeframe, "15m");
});

test("does not show a live scan signal again after the same setup reached TP4", () => {
  const signal = {
    status: "BUY",
    side: "BUY",
    timeframe: "15m",
    signal_time: "2026-12-11T12:45:00.000Z",
    signal_fresh: true,
    entry: 4200,
    stop_loss: 4180,
    take_profits: [4220, 4240, 4260, 4280],
  };
  const selected = selectLatestSetupForUi({
    symbol: "XAUUSD",
    allTf: {
      "15m": {
        status: "LIVE",
        market_status: "OPEN",
        signal,
      },
    },
    history: [historySetup({ status: "TP4_HIT" })],
    emptySignal,
  });
  assert.equal(selected.signal.status, "NO SETUP");
  assert.equal(selected.timeframe, null);
});

test("uses a fresh live setup when it is not already terminal in device history", () => {
  const signal = {
    status: "SELL",
    side: "SELL",
    timeframe: "5m",
    signal_time: "2026-12-11T13:15:00.000Z",
    signal_fresh: true,
    entry: 4210,
    stop_loss: 4230,
    take_profits: [4190, 4170, 4150, 4130],
  };
  const selected = selectLatestSetupForUi({
    symbol: "XAUUSD",
    allTf: {
      "5m": {
        status: "LIVE",
        market_status: "OPEN",
        signal,
      },
    },
    history: [],
    emptySignal,
  });
  assert.equal(selected.signal.status, "SELL");
  assert.equal(selected.signal.retained_from_history, undefined);
});
