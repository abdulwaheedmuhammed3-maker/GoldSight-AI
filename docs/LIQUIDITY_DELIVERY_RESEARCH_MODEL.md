# Liquidity Delivery research model

## Purpose

`LIQUIDITY_DELIVERY_RESEARCH_V1` is a parallel, research-only reconstruction of the workflow visible in the two user-provided trading screenshots. It is not represented as the exact proprietary GIS algorithm, and it does not replace the active Rule-based SMC baseline.

The screenshots support a top-down workflow that:
1. Maps higher-timeframe context.
2. Identifies primary and secondary Draw on Liquidity (DOL) objectives.
3. Identifies a Point of Interest (POI).
4. Waits for lower-timeframe confirmation before execution.
5. Defines entry, invalidation/stop-loss and multiple liquidity-based targets.
6. Reviews adherence to the plan separately from the trade outcome.

The US Tech 100 review explicitly lists: GIS plan followed, POI respected, confirmation received, execution taken, outcome stop-loss hit. The exact expansion of GIS, the original POI definition and the precise confirmation algorithm are not visible in the screenshots.

## What the TradeSight reconstruction does

- Uses completed, validated candles only.
- Requires fresh candle frames for 1W, 4H, 1H, 15M and 5M, with at least 40 completed candles per frame.
- Establishes structural direction from confirmed swing highs/lows. Weekly, 4H and 1H must agree, and at least three of five frames must align.
- Maps primary and secondary DOL from recent confirmed 4H swing highs (buy-side liquidity for BUY) or lows (sell-side liquidity for SELL). Nearby confirmed pivots are clustered to represent equal highs/lows.
- Uses an active, confirmed TradeSight supply/demand zone on 1H, falling back to 4H, as a **POI proxy**. It must be at least 40/100 strength and within 0.75 ATR.
- Requires recent completed 5M contact with that POI, a directional rejection candle, and a same-direction liquidity sweep/reclaim or BOS/CHoCH.
- Uses current executable bid/ask for the research entry; stop is beyond the far POI boundary with a 15M ATR buffer and at least a two-spread distance.
- Maps up to four target prices to the edges of the primary and secondary DOL pools and calculates their R multiples.

## Explicitly inferred rules / limitations

The screenshots do not specify:
- The original algorithm used to classify weekly/4H/1H direction.
- Whether the original POI is an order block, fair value gap, breaker, mitigation block, supply/demand zone, or another proprietary construct.
- The exact lower-timeframe trigger (the screenshot only says confirmation was received).
- How primary and secondary DOL are chosen when many pools exist.
- The original stop buffer, minimum R threshold, or target scaling.

Therefore this implementation uses deterministic TradeSight approximations documented above. It should not be called an exact GIS clone, and the POI proxy must be revisited when more source examples or rules become available.

## Supported TradeSight instrument universe

The model is instrument-agnostic and is exposed through the existing market-batch route for the full currently supported TradeSight list:

- XAUUSD
- BTCUSD
- EURUSD
- GBPUSD
- USDJPY
- AUDUSD
- USDCAD
- USDCHF
- NZDUSD
- USDNGN
- EURGBP

BTCUSD and XAUUSD are not privileged or exclusive. They were mentioned first only as initial examples from the screenshots and existing TradeSight focus. All eleven instruments are in scope for comparative validation.

The same analytical rules are applied to each instrument, but the model must not force a candidate when one market lacks a fresh quote, fresh completed 1W/4H/1H/15M/5M candles, a qualified POI or executable spread. Such cases return a waiting/no-candidate state. Validation results must be reported separately per instrument and timeframe because market structure, session behaviour, precision, spread and data quality differ.

## Research-only safeguards

The model returns a separate `liquidity_delivery` object:
- `research_only=true`
- `execution_enabled=false`
- `persisted_to_setup_history=false`
- `sends_notifications=false`
- `demo_eligible=false`

It is not copied into the active `signal` payload. It is excluded from setup recording, push notifications and demo execution. A `RESEARCH_CANDIDATE` is not a production trade signal.

## Validation before any activation

1. Add deterministic tests for candle freshness, pivot no-lookahead, equal-high/low pool clustering, POI eligibility, POI revisit, rejection/sweep/BOS confirmation and correct directional target ordering.
2. Compare against the existing SMC baseline across all eleven supported instruments (XAUUSD, BTCUSD, EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, NZDUSD, USDNGN and EURGBP), using identical completed-candle datasets and instrument-specific realistic costs.
3. Report sample size, expectancy in R, profit factor, maximum drawdown, consecutive losses, setup frequency and rejection reasons by instrument/timeframe.
4. Split chronological history into development, validation and untouched test periods. Do not tune against the test period.
5. Forward-paper test both models side by side. Keep the model research-only until the results and false-positive cases have been reviewed.

Passing unit tests verifies software behavior, not profitability.


## GIS/GCI prospective comparison

TradeSight now keeps a separate `tradesight_gis_gci_shadow` research table. It records only XAUUSD `RESEARCH_CANDIDATE` outputs from the completed 5M workflow, the contemporaneous GCI score/band/regime, and the price basis used by the GIS candidate. It does not write to normal Setup History and cannot create a notification, signal or demo order.

The shadow evaluator advances candidates using subsequent completed 5M candles. It records TP1–TP4 progression and stop outcomes. A candle touching a new target and the stop in the same OHLC bar is marked ambiguous; the uncertain target is not counted. A long intraday data gap is censored as `DATA_GAP`; open and censored observations are excluded from resolved comparisons.

The report compares:
- the matched GIS baseline (same candidates with a valid GCI reading),
- candidates whose GCI weekly regime agrees with the GIS side,
- candidates whose provisional GCI extreme band agrees with the GIS side,
- and the same cohorts restricted to GIS candidates priced from a live quote.

TP1-before-stop percentages are path statistics, not trade win rates or net returns. Partial-position sizing, spread, fees, slippage and broker execution are not simulated. The provisional GCI bands remain exploratory. No cohort is used to filter or alter TradeSight's live signals.

This is prospective because historic GIS candidates were never persisted. The comparison starts when the shadow recorder is deployed and enough new candidates reach a resolved outcome.
