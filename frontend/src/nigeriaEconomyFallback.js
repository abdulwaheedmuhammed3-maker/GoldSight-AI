const CBN_EXCHANGE_RATES_URL = 'https://www.cbn.gov.ng/rates/ExchRateByCurrency.html'
const CBN_MPC_165_URL = 'https://www.cbn.gov.ng/Out/2026/CCD/MPC%20Communique%20No%20165%20of%20November%202026.pdf'
const NBS_GDP_Q3_2026_URL = 'https://microdata.nigerianstat.gov.ng/index.php/catalog/147/related-materials'
const NBS_GDP_RELEASE_URL = 'https://www.finance.gov.ng/post?slug=Nigeria%E2%80%99s+Economy+Grows'

export const VERIFIED_NIGERIA_ECONOMY_FALLBACK = Object.freeze({
  country: 'Nigeria',
  currency: 'Nigerian naira',
  currency_code: 'NGN',
  provider: 'Central Bank of Nigeria and National Bureau of Statistics',
  indicators: {
    exchange_rate: {
      label: 'CBN NFEM official volume-weighted average',
      unit: 'NGN per US$',
      frequency: 'Historical verified daily observation',
      source: 'Central Bank of Nigeria NFEM',
      source_url: CBN_EXCHANGE_RATES_URL,
      series: [{
        year: 2026, period: '2026-12', label: 'Dec 2026', value: 1384.56,
        observation_date: '2026-12-03', published_at: '2026-12-03',
        source: 'CBN NFEM verified observation', source_url: CBN_EXCHANGE_RATES_URL,
      }],
    },
    gdp_growth: {
      label: 'NBS quarterly real GDP growth',
      unit: '% year-on-year',
      frequency: 'Quarterly',
      source: 'National Bureau of Statistics GDP reports',
      source_url: NBS_GDP_Q3_2026_URL,
      series: [
        { year: 2025, quarter: 'Q4', period: '2025-Q4', label: 'Q4 2025', value: 4.07, published_at: '2026-02-27', source: 'NBS Q4 2025 GDP report', source_url: 'https://finance.gov.ng/ministry/nigeria-records-over-4-gdp-growth-in-q4-2025-signaling-broad-based-economic-growth-and-momentum/' },
        { year: 2026, quarter: 'Q1', period: '2026-Q1', label: 'Q1 2026', value: 3.89, published_at: '2026-11-30', source: 'NBS Q3 2026 GDP report (quarterly history)', source_url: NBS_GDP_RELEASE_URL },
        { year: 2026, quarter: 'Q2', period: '2026-Q2', label: 'Q2 2026', value: 4.43, published_at: '2026-11-30', source: 'NBS Q3 2026 GDP report (quarterly history)', source_url: NBS_GDP_RELEASE_URL },
        { year: 2026, quarter: 'Q3', period: '2026-Q3', label: 'Q3 2026', value: 4.99, published_at: '2026-11-30', source: 'NBS Q3 2026 GDP report', source_url: NBS_GDP_Q3_2026_URL, corroborating_source_url: NBS_GDP_RELEASE_URL },
      ],
    },
    inflation: {
      label: 'Headline CPI inflation',
      unit: '% year-on-year',
      frequency: 'Monthly',
      source: 'CBN Monetary Policy Communique No.165',
      source_url: CBN_MPC_165_URL,
      series: [{ year: 2026, period: '2026-10', label: 'Oct 2026', value: 14.06, observation_date: '2026-10-31', published_at: '2026-11-24', source: 'CBN Monetary Policy Communique No.165', source_url: CBN_MPC_165_URL }],
    },
    food_inflation: {
      label: 'Food CPI inflation',
      unit: '% year-on-year',
      frequency: 'Monthly',
      source: 'CBN Monetary Policy Communique No.165',
      source_url: CBN_MPC_165_URL,
      series: [{ year: 2026, period: '2026-10', label: 'Oct 2026', value: 19.13, observation_date: '2026-10-31', published_at: '2026-11-24', source: 'CBN Monetary Policy Communique No.165', source_url: CBN_MPC_165_URL }],
    },
    core_inflation: {
      label: 'Core CPI inflation (excluding farm produce and energy)',
      unit: '% year-on-year',
      frequency: 'Monthly',
      source: 'CBN Monetary Policy Communique No.165',
      source_url: CBN_MPC_165_URL,
      series: [{ year: 2026, period: '2026-10', label: 'Oct 2026', value: 10.78, observation_date: '2026-10-31', published_at: '2026-11-24', source: 'CBN Monetary Policy Communique No.165', source_url: CBN_MPC_165_URL }],
    },
  },
})

const SERIES_KEYS = ['exchange_rate', 'gdp_growth', 'inflation', 'food_inflation', 'core_inflation']
const LATEST_KEYS = [
  ['gdp_growth', 'real_gdp_growth'],
  ['inflation', 'inflation'],
  ['food_inflation', 'food_inflation'],
  ['core_inflation', 'core_inflation'],
]

function isPoint(point) {
  return point && typeof point.value === 'number' && Number.isFinite(point.value)
}

function periodOf(point) {
  return String(point?.period || point?.observation_date || point?.date || point?.label || point?.year || '')
}

function mergeSeries(fallback = [], existing = []) {
  const byPeriod = new Map()
  for (const point of fallback) if (isPoint(point)) byPeriod.set(periodOf(point), point)
  for (const point of existing) if (isPoint(point)) byPeriod.set(periodOf(point), point)
  return [...byPeriod.entries()]
    .filter(([period]) => Boolean(period))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([, point]) => point)
}

function isRecentOfficialFx(value, nowMs, maxAgeDays) {
  if (!value || typeof value.ngn_per_usd !== 'number' || !Number.isFinite(value.ngn_per_usd) || value.ngn_per_usd <= 0) return false
  const stamp = Date.parse(value.date || '')
  if (!Number.isFinite(stamp)) return false
  const age = nowMs - stamp
  return age >= -24 * 60 * 60 * 1000 && age <= maxAgeDays * 24 * 60 * 60 * 1000
}

/**
 * Keep dated, verified CBN/NBS observations visible when the API is unavailable.
 * Historical NFEM values are explicitly kept as references; they are never
 * promoted to a current official FX quote after the freshness window expires.
 */
export function mergeVerifiedNigeriaEconomyFallback(snapshot, nowMs = Date.now(), maxFxAgeDays = 4) {
  const incoming = snapshot && typeof snapshot === 'object' ? snapshot : {}
  const incomingIndicators = incoming.indicators || {}
  const fallbackIndicators = VERIFIED_NIGERIA_ECONOMY_FALLBACK.indicators
  const indicators = {}

  for (const key of SERIES_KEYS) {
    const fallback = fallbackIndicators[key] || {}
    const existing = incomingIndicators[key] || {}
    indicators[key] = {
      ...fallback,
      ...existing,
      series: mergeSeries(fallback.series || [], existing.series || []),
    }
  }

  const latest = { ...(incoming.latest || {}) }
  for (const [seriesKey, latestKey] of LATEST_KEYS) {
    const points = indicators[seriesKey].series
    latest[latestKey] = points.length ? points[points.length - 1] : null
  }

  const officialCandidates = [incoming.official_fx, incoming.reference_fx]
  const officialFx = officialCandidates.find(value => isRecentOfficialFx(value, nowMs, maxFxAgeDays)) || null
  const nfemPoints = indicators.exchange_rate.series
  const datedHistoricalFx = [...nfemPoints]
    .filter(point => isPoint(point) && Number.isFinite(Date.parse(point.observation_date || '')))
    .sort((a, b) => Date.parse(a.observation_date) - Date.parse(b.observation_date))
  const lastHistoricalFx = datedHistoricalFx.length ? datedHistoricalFx[datedHistoricalFx.length - 1] : null
  const historicalReference = officialFx || (lastHistoricalFx ? {
    ngn_per_usd: lastHistoricalFx.value,
    date: lastHistoricalFx.observation_date,
    updated_at: lastHistoricalFx.observation_date,
    provider: 'Central Bank of Nigeria',
    source: lastHistoricalFx.source || 'CBN NFEM historical observation',
    source_url: lastHistoricalFx.source_url || CBN_EXCHANGE_RATES_URL,
    kind: 'last verified historical NFEM observation',
  } : null)

  latest.official_fx = officialFx
  return {
    ...VERIFIED_NIGERIA_ECONOMY_FALLBACK,
    ...incoming,
    status: officialFx ? (incoming.status || 'PARTIAL') : (incoming.status === 'OFFLINE' ? 'OFFLINE' : 'STALE'),
    official_fx: officialFx,
    reference_fx: historicalReference,
    indicators,
    latest,
    cache_fallback: !officialFx && Boolean(historicalReference),
    errors: incoming.errors || {},
    note: incoming.note || 'Verified NBS quarterly GDP and CBN October 2026 CPI observations are shown with their publication dates. The NFEM observation is historical and is not a current quote.',
  }
}
