import test from "node:test";
import assert from "node:assert/strict";
import { assessDemoExecutionReadiness } from "../src/demoExecutionState.js";

const base = {
  quoteFresh: true,
  providerMatches: true,
  hasExecutablePrices: true,
  entryTriggered: false,
  autoTradeEnabled: true,
  quoteType: "broker_quote",
};

test("fresh executable quote below entry is explicitly waiting for entry", () => {
  assert.deepEqual(assessDemoExecutionReadiness(base), {
    status: "WAITING_FOR_ENTRY",
    reason: "Auto Trade is armed. Waiting for the executable entry price to reach this setup's entry level.",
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

test("reference feed cannot open an automatic demo trade", () => {
  const result = assessDemoExecutionReadiness({ ...base, quoteType: "live_websocket_tick", entryTriggered: true });
  assert.equal(result.status, "WAITING_FOR_BROKER_QUOTE");
  assert.match(result.reason, /No demo position was opened/);
});

test("triggered setup requires manual approval when Auto Trade is disabled", () => {
  assert.equal(
    assessDemoExecutionReadiness({ ...base, entryTriggered: true, autoTradeEnabled: false }).status,
    "MANUAL_APPROVAL_REQUIRED",
  );
});

test("entry-triggered fresh broker quote becomes ready for existing V1 safety gates", () => {
  assert.equal(
    assessDemoExecutionReadiness({ ...base, entryTriggered: true }).status,
    "AUTO_EXECUTION_READY",
  );
});
