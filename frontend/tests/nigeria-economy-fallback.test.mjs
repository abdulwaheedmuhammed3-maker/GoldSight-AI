import test from "node:test";
import assert from "node:assert/strict";
import {
  VERIFIED_NIGERIA_ECONOMY_FALLBACK,
  mergeVerifiedNigeriaEconomyFallback,
} from "../src/nigeriaEconomyFallback.js";

const DECEMBER_8 = Date.parse("2026-12-08T12:00:00.000Z");

test("verified NBS GDP and CBN CPI remain visible without an API snapshot", () => {
  const snapshot = mergeVerifiedNigeriaEconomyFallback(null, DECEMBER_8);

  assert.equal(snapshot.indicators.gdp_growth.series.at(-1).period, "2026-Q3");
  assert.equal(snapshot.latest.real_gdp_growth.value, 4.99);
  assert.equal(snapshot.latest.inflation.value, 14.06);
  assert.equal(snapshot.latest.food_inflation.value, 19.13);
  assert.equal(snapshot.latest.core_inflation.value, 10.78);
  assert.equal(snapshot.latest.official_fx, null);
  assert.equal(snapshot.cache_fallback, true);
});

test("expired NFEM observation remains dated history and is not promoted to live FX", () => {
  const snapshot = mergeVerifiedNigeriaEconomyFallback(null, DECEMBER_8);

  assert.equal(snapshot.official_fx, null);
  assert.equal(snapshot.reference_fx.date, "2026-12-03");
  assert.equal(snapshot.reference_fx.ngn_per_usd, 1384.56);
  assert.equal(snapshot.reference_fx.kind, "last verified historical NFEM observation");
  assert.equal(snapshot.indicators.exchange_rate.series[0].observation_date, "2026-12-03");
});

test("a fresh official NFEM rate takes precedence over the historical fallback", () => {
  const snapshot = mergeVerifiedNigeriaEconomyFallback({
    status: "LIVE",
    official_fx: {
      ngn_per_usd: 1378.25,
      date: "2026-12-08",
      provider: "Central Bank of Nigeria",
    },
  }, DECEMBER_8);

  assert.equal(snapshot.official_fx.ngn_per_usd, 1378.25);
  assert.equal(snapshot.reference_fx.ngn_per_usd, 1378.25);
  assert.equal(snapshot.cache_fallback, false);
});

test("newer API observations replace the matching verified fallback period", () => {
  const snapshot = mergeVerifiedNigeriaEconomyFallback({
    indicators: {
      gdp_growth: {
        series: [{ year: 2026, quarter: "Q3", period: "2026-Q3", label: "Q3 2026", value: 5.01, published_at: "2026-12-08", source: "Newer official NBS release" }],
      },
    },
  }, DECEMBER_8);

  const latest = snapshot.indicators.gdp_growth.series.at(-1);
  assert.equal(latest.value, 5.01);
  assert.equal(latest.source, "Newer official NBS release");
  assert.equal(snapshot.indicators.gdp_growth.series.filter(point => point.period === "2026-Q3").length, 1);
});

test("fallback data keeps source dates and source URLs attached", () => {
  const gdp = VERIFIED_NIGERIA_ECONOMY_FALLBACK.indicators.gdp_growth.series.at(-1);
  const cpi = VERIFIED_NIGERIA_ECONOMY_FALLBACK.indicators.inflation.series[0];

  assert.equal(gdp.published_at, "2026-11-30");
  assert.ok(gdp.source_url.includes("nigerianstat.gov.ng"));
  assert.equal(cpi.published_at, "2026-11-24");
  assert.ok(cpi.source_url.includes("cbn.gov.ng"));
});
