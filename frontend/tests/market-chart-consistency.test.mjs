import test from 'node:test';
import assert from 'node:assert/strict';
import {
  inspectChartCandles,
  marketProviderFamily,
  sameMarketProviderFamily,
} from '../src/marketChartConsistency.js';

test('provider identity ignores endpoint and product suffixes', () => {
  assert.equal(
    sameMarketProviderFamily(
      'BiQuote REST · XAUUSD market reference',
      'BiQuote REST OHLC + quote',
    ),
    true,
  );
  assert.equal(
    sameMarketProviderFamily('Exness Trader API', 'Exness Trader API OHLC'),
    true,
  );
  assert.equal(
    sameMarketProviderFamily('OANDA v20 API quote', 'OANDA v20 API candles'),
    true,
  );
});

test('different or unknown provider identities never share a live price marker', () => {
  assert.equal(sameMarketProviderFamily('BiQuote REST', 'Exness Trader API'), false);
  assert.equal(sameMarketProviderFamily('unknown feed', 'unknown feed'), false);
  assert.equal(sameMarketProviderFamily(null, 'BiQuote REST'), false);
  assert.equal(marketProviderFamily('SiftingIO commodities feed'), 'siftingio');
});

test('freshness is calculated from the newest candle timestamp, not quote time', () => {
  const now = Date.UTC(2026, 11, 11, 12, 50, 0);
  const recent = [{ time: now / 1000 - 12 * 60 * 60 }];
  const stale = [{ time: now / 1000 - 90 * 24 * 60 * 60 }];

  assert.equal(inspectChartCandles(recent, '1d', now).stale, false);
  assert.equal(inspectChartCandles(stale, '1d', now).stale, true);
  assert.equal(
    inspectChartCandles(stale, '1d', now).lastCandleAt,
    new Date(stale[0].time * 1000).toISOString(),
  );
});

test('BusinessDay and date-string candle timestamps are parsed safely', () => {
  const now = Date.UTC(2026, 11, 11, 12, 50, 0);
  const today = { year: 2026, month: 12, day: 11 };
  const fromBusinessDay = inspectChartCandles([{ time: today }], '1d', now);
  const fromDateString = inspectChartCandles([{ time: '2026-12-11' }], '1d', now);

  assert.equal(fromBusinessDay.lastCandleAt, '2026-12-11T00:00:00.000Z');
  assert.equal(fromBusinessDay.stale, false);
  assert.equal(fromDateString.lastCandleAt, '2026-12-11T00:00:00.000Z');
  assert.equal(fromDateString.stale, false);
});

test('missing candles and unsupported intervals are treated as stale/unavailable', () => {
  assert.deepEqual(inspectChartCandles([], '1h'), {
    lastCandleAt: null,
    ageSeconds: null,
    stale: true,
  });
  assert.equal(inspectChartCandles([{ time: 1_800_000_000 }], '2d').stale, true);
});
