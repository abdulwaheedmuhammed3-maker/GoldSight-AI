import test from "node:test";
import assert from "node:assert/strict";
import {
  assessDemoExecutionReadiness,
  isSupportedPaperDemoQuoteType,
} from "../src/demoExecutionState.js";

const base = {
  quoteFresh: true,
  providerMatches: true,
  hasExecutablePrices: true,
  entryTriggered: false,
  autoTradeEnabled: true,
  quoteType: "broker_quote",
};

test("fresh supported two-sided quote below entry waits for entry", () => {
  assert.deepEqual(assessDemoExecutionReadiness(base), {
    status: "WAITING_FOR_ENTRY",
    reason: "Auto Trade is armed. Waiting for the fresh bid/ask price to reach this setup's entry level. Any resulting fill is simulated in this device-local demo account.",
  });
});

test("stale and offline quotes are not treated as evaluated", () => {
  assert.equal(assessDemoExecutionReadiness({ ...base, quoteFresh: false }).status, "WAITING_FOR_LIVE_QUOTE");
});

test("a provider mismatch is identified instead of silently skipped", () => {
  assert.equal(assessDemoExecutionReadiness({ ...base, providerMatches: false }).status, "WAITING_FOR_MATCHING_PROVIDER");
});

test("quotes without valid bid and ask are not used for execution", () => {
  assert.equal(assessDemoExecutionReadiness({ ...base, hasExecutablePrices: false }).status, "WAITING_FOR_EXECUTABLE_QUOTE");
});

test("known live market-reference quote types are accepted for paper trading", () => {
  for (const quoteType of [
    "broker_quote",
    "reference_quote",
    "aggregated_reference_quote",
    "market_reference",
    "fx_reference",
    "live_websocket_tick",
  ]) {
    assert.equal(isSupportedPaperDemoQuoteType(quoteType), true, quoteType);
    const result = assessDemoExecutionReadiness({ ...base, quoteType, entryTriggered: true });
    assert.equal(result.status, "AUTO_EXECUTION_READY", quoteType);
    assert.match(result.reason, /no broker order will be sent/i);
  }
});

test("indicative-only, history-only and unknown quotes are blocked", () => {
  for (const quoteType of ["INDICATIVE_REFERENCE", "history_only", "candle_close", "", "unknown"]) {
    assert.equal(isSupportedPaperDemoQuoteType(quoteType), false, quoteType);
    const result = assessDemoExecutionReadiness({ ...base, quoteType, entryTriggered: true });
    assert.equal(result.status, "WAITING_FOR_SUPPORTED_MARKET_QUOTE", quoteType);
  }
});

test("supported market quote allows waiting for entry without a broker account", () => {
  const result = assessDemoExecutionReadiness({
    ...base,
    quoteType: "live_websocket_tick",
    entryTriggered: false,
    autoTradeEnabled: true,
  });
  assert.equal(result.status, "WAITING_FOR_ENTRY");
  assert.match(result.reason, /simulated in this device-local demo account/i);
});

test("triggered setup requires manual approval when Auto Trade is disabled", () => {
  assert.equal(
    assessDemoExecutionReadiness({ ...base, entryTriggered: true, autoTradeEnabled: false }).status,
    "MANUAL_APPROVAL_REQUIRED",
  );
});

test("entry-triggered fresh broker quote reaches existing V1 safety gates", () => {
  assert.equal(
    assessDemoExecutionReadiness({ ...base, entryTriggered: true }).status,
    "AUTO_EXECUTION_READY",
  );
});
