import test from 'node:test';
import assert from 'node:assert/strict';
import { marketDisplayState, marketHasActionableSetup } from '../src/marketDisplayState.js';

test('a confirmed scheduled closure takes precedence over a live provider quote', () => {
  assert.equal(marketDisplayState({ status: 'LIVE', market_status: 'MARKET_CLOSED' }), 'MARKET_CLOSED');
});

test('closed session remains explicit when candle data is stale or offline', () => {
  assert.equal(marketDisplayState({ status: 'STALE', market_status: 'MARKET_CLOSED' }), 'MARKET_CLOSED');
  assert.equal(marketDisplayState({ status: 'OFFLINE', market_status: 'MARKET_CLOSED' }), 'MARKET_CLOSED');
});

test('unknown feed status fails closed for display state', () => {
  assert.equal(marketDisplayState({ status: 'UNKNOWN' }), 'OFFLINE');
});

test('an actionable BUY is permitted only on a live, open market snapshot', () => {
  assert.equal(marketHasActionableSetup({
    status: 'LIVE',
    market_status: 'OPEN',
    signal: { status: 'BUY', signal_fresh: true },
  }), true);
});

test('scheduled closures and stale setups cannot be actionable', () => {
  assert.equal(marketHasActionableSetup({
    status: 'LIVE',
    market_status: 'MARKET_CLOSED',
    signal: { status: 'BUY', signal_fresh: true },
  }), false);
  assert.equal(marketHasActionableSetup({
    status: 'LIVE',
    market_status: 'OPEN',
    signal: { status: 'SELL', signal_fresh: false },
  }), false);
  assert.equal(marketHasActionableSetup({
    status: 'STALE',
    market_status: 'OPEN',
    signal: { status: 'BUY', signal_fresh: true },
  }), false);
});
