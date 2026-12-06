import test from "node:test";
import assert from "node:assert/strict";
import {
  calculateDemoPositionMark,
  calculateDemoStoredPositionMark,
  sameDemoPriceSource,
  summarizeDemoPnl,
  resolveDemoCloseLabel,
  demoPnlTone,
} from "../src/demoPnl.js";

const NOW = Date.parse("2026-12-05T20:49:03.000Z");

const btcTrade = {
  symbol: "BTCUSD",
  side: "SELL",
  entry: 43621.55,
  stop_loss: 43713.31,
  risk_amount: 1000,
  lot_size: 0.03,
  contract_size: 1,
  quote_to_account_rate: 1500,
  setup_provider: "Binance public spot API (Vision fallback)",
};

test("reference quote from the setup's original provider calculates an indicative paper P/L", () => {
  const mark = calculateDemoPositionMark(btcTrade, {
    status: "LIVE",
    provider: "Binance public spot API",
    price: 43391.02,
    bid: 43390.90,
    ask: 43391.10,
    updated_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(mark.reference, true);
  assert.equal(mark.price, 43391.10);
  assert.ok(Math.abs(mark.pnl - ((43621.55 - 43391.10) * 0.03 * 1500)) < 0.001);
});

test("a quote from a different provider cannot mark the position", () => {
  const mark = calculateDemoPositionMark(btcTrade, {
    status: "LIVE",
    provider: "OANDA v20 API",
    price: 43391.02,
    updated_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(mark.pnl, null);
  assert.equal(mark.reason, "WAITING FOR ORIGINAL PRICE SOURCE");
});

test("stale and offline quotes cannot contribute to floating P/L", () => {
  const stale = calculateDemoPositionMark(btcTrade, {
    status: "LIVE",
    provider: "Binance public spot API",
    price: 43391.02,
    updated_at: "2026-12-05T20:47:00.000Z",
  }, NOW);
  const offline = calculateDemoPositionMark(btcTrade, {
    status: "OFFLINE",
    provider: "Binance public spot API",
    price: 43391.02,
    updated_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(stale.pnl, null);
  assert.equal(offline.pnl, null);
});

test("risk-based fallback scales floating P/L to remaining volume after TP1", () => {
  const mark = calculateDemoPositionMark({
    symbol: "EURUSD",
    side: "SELL",
    entry: 1.1000,
    stop_loss: 1.1100,
    risk_amount: 1000,
    tp1_done: true,
    tp1_close_pct: 50,
    setup_provider: "OANDA v20 API",
  }, {
    status: "LIVE",
    provider: "OANDA v20 API",
    price: 1.0950,
    updated_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(mark.reference, true);
  assert.ok(Math.abs(mark.pnl - 250) < 0.000001);
});

test("zero-volume TP1 and TP2 keep full risk exposure; TP3 leaves exactly half", () => {
  const trade = {
    symbol: "EURUSD",
    side: "SELL",
    entry: 1.1000,
    stop_loss: 1.1100,
    risk_amount: 1000,
    tp1_done: true,
    tp2_done: true,
    tp3_done: false,
    tp1_close_pct: 0,
    tp2_close_pct: 0,
    tp3_close_pct: 50,
    setup_provider: "OANDA v20 API",
  };
  const quote = {
    status: "LIVE",
    provider: "OANDA v20 API",
    price: 1.0950,
    bid: 1.0949,
    ask: 1.0951,
    updated_at: "2026-12-05T20:49:00.000Z",
  };

  const beforeTp3 = calculateDemoPositionMark(trade, quote, NOW);
  const afterTp3 = calculateDemoPositionMark({ ...trade, tp3_done: true }, quote, NOW);

  assert.ok(Math.abs(beforeTp3.pnl - 490) < 0.000001);
  assert.ok(Math.abs(afterTp3.pnl - 245) < 0.000001);
});

test("partial account summary shows priced P/L without treating unpriced trades as zero", () => {
  const summary = summarizeDemoPnl(306987.69, 300000, [
    { pnl: 500, reference: true },
    { pnl: null, reference: false },
  ], 2);

  assert.equal(summary.available, true);
  assert.equal(summary.partial, true);
  assert.equal(summary.complete, false);
  assert.equal(summary.pricedCount, 1);
  assert.equal(summary.totalOpen, 2);
  assert.equal(summary.floatingPnl, 500);
  assert.equal(summary.equity, 307487.69);
  assert.equal(summary.totalPnl, 7487.69);
});

test("no open positions means zero floating P/L and complete account values", () => {
  const summary = summarizeDemoPnl(306987.69, 300000, [], 0);

  assert.equal(summary.complete, true);
  assert.equal(summary.floatingPnl, 0);
  assert.equal(summary.equity, 306987.69);
  assert.equal(summary.totalPnl, 6987.69);
});

test("all unavailable quotes remain unavailable rather than inventing a value", () => {
  const summary = summarizeDemoPnl(306987.69, 300000, [
    { pnl: null },
    { pnl: null },
  ], 2);

  assert.equal(summary.available, false);
  assert.equal(summary.floatingPnl, null);
  assert.equal(summary.equity, null);
  assert.equal(summary.totalPnl, null);
});

test("provider family matching tolerates descriptive suffixes but not cross-provider data", () => {
  assert.equal(sameDemoPriceSource("Exness Trader API", "Exness tick stream"), true);
  assert.equal(sameDemoPriceSource("Binance public spot API (Vision fallback)", "Binance public spot API"), true);
  assert.equal(sameDemoPriceSource("Binance public spot API", "OANDA v20 API"), false);
  assert.equal(sameDemoPriceSource(null, "Exness Trader API"), false);
});


test("breakeven stop with non-negative net realised P/L is recorded as PROFIT", () => {
  assert.equal(resolveDemoCloseLabel("SL", 4253.24), "PROFIT");
  assert.equal(resolveDemoCloseLabel("SL", 0), "PROFIT");
  assert.equal(resolveDemoCloseLabel("SL", -1470.15), "SL HIT");
});

test("target and manual exit labels remain unchanged", () => {
  assert.equal(resolveDemoCloseLabel("TP4", 10174.60), "TP4 HIT");
  assert.equal(resolveDemoCloseLabel("MANUAL", 50), "MANUAL EXIT");
});

test("realised profit is green, realised loss is red, and unknown P/L is neutral", () => {
  assert.equal(demoPnlTone(4253.24), "profit");
  assert.equal(demoPnlTone(0), "profit");
  assert.equal(demoPnlTone(-1470.15), "loss");
  assert.equal(demoPnlTone(null), "neutral");
});


test("fresh persisted demo-engine mark prices the same-provider open position", () => {
  const mark = calculateDemoStoredPositionMark({
    ...btcTrade,
    last_mark_price: 43391.02,
    last_mark_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(mark.reference, true);
  assert.equal(mark.price, 43391.02);
  assert.ok(Math.abs(mark.pnl - ((43621.55 - 43391.02) * 0.03 * 1500)) < 0.001);
});

test("stale persisted demo mark remains available but is explicitly not live", () => {
  const stale = calculateDemoStoredPositionMark({
    ...btcTrade,
    opened_at: "2026-12-05T18:00:00.000Z",
    last_mark_price: 43391.02,
    last_mark_at: "2026-12-05T20:47:00.000Z",
  }, NOW);
  const noTimestampOrOpenTime = calculateDemoStoredPositionMark({
    ...btcTrade,
    last_mark_price: 43391.02,
    last_mark_at: null,
  }, NOW);

  assert.ok(Number.isFinite(stale.pnl));
  assert.equal(stale.fresh, false);
  assert.match(stale.reason, /LAST VALID MARK/);
  assert.equal(noTimestampOrOpenTime.pnl, null);
});

test("legacy entry mark without mark timestamp shows zero while waiting for first live quote", () => {
  const mark = calculateDemoStoredPositionMark({
    ...btcTrade,
    last_mark_price: 43621.55,
    last_mark_at: null,
    opened_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(mark.pnl, 0);
  assert.equal(mark.fresh, false);
  assert.match(mark.reason, /ENTRY MARK/);
});

test("contract-sized position remains priceable when its stop has moved to entry", () => {
  const mark = calculateDemoPositionMark({
    ...btcTrade,
    stop_loss: 43621.55,
  }, {
    status: "LIVE",
    provider: "Binance public spot API",
    price: 43391.02,
    updated_at: "2026-12-05T20:49:00.000Z",
  }, NOW);

  assert.equal(mark.reference, true);
  assert.ok(Math.abs(mark.pnl - ((43621.55 - 43391.02) * 0.03 * 1500)) < 0.001);
});
