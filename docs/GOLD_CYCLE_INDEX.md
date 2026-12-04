# TradeSight Gold Cycle Index (GCI)

## Status

- Version: 0.1.0
- Instrument: XAUUSD only
- Input timeframe: completed weekly candles
- Purpose: medium-term cycle context and research
- Trade execution: disabled; GCI never creates or authorizes a trade

This is an original, transparent TradeSight calculation inspired by publicly described research into gold's approximate six-month cycle. It is not a reproduction of GoldPredict's proprietary GCI formula.

## Calculation

The score is bounded to 0–450 and combines:

| Component | Weight | Method |
|---|---:|---|
| Cycle-range position | 50% | Current weekly close's position inside the rolling estimated-cycle high/low range |
| Momentum | 30% | Six-week close-to-close return, normalized by weekly return volatility, then mapped through a logistic transform |
| Cycle phase | 20% | Smooth cosine oscillator anchored to the most recent confirmed weekly trough |

The cycle length is estimated from the median interval between confirmed weekly swing lows. A trough requires two completed bars to its left and two completed bars to its right. Valid trough-to-trough intervals are 17–39 elapsed calendar weeks; the default is 26 weeks when there is not enough evidence.

The primary trend regime uses the relationship between the 26-week and 52-week simple moving averages and the direction of the 26-week average versus its value 13 weeks earlier. The regime changes interpretation; it does not issue a directional trade signal.

If the estimated cycle is more than 120% overdue, the cycle-phase contribution is neutralized instead of wrapping to an artificial new bottom.

## Provisional score bands

The first iteration uses the following public reference ranges as provisional labels:

| Score | Label |
|---:|---|
| 0–50 | Maximum bottoming |
| 51–99 | Minimum bottoming |
| 100–349 | Neutral |
| 350–400 | Minimum topping |
| 401–450 | Maximum topping |

These boundaries originated in public descriptions of a different proprietary GCI. They have not been established as statistically appropriate for TradeSight's independent formula. The historical validation is intended to assess these thresholds, not assume they work.

## Historical validation

The API calculates a point-in-time score for each eligible weekly date using only candles available on that date. It then measures what happened over the next 13 available weekly bars.

- Bottoming observations (score <= 99) are evaluated as positive-return cycle-context observations.
- Topping observations (score >= 350) are evaluated as negative-return cycle-context observations.
- Neutral readings form the unconditional baseline.
- The final 30% of observations are reported separately as a chronological holdout.
- The report includes sample counts, directional forward-return hit rate, mean and median directional return, maximum favourable/adverse excursion, regime counts and weekly data gaps.

Weekly candles are aggregated from real SiftingIO 1H XAUUSD bars (UTC Monday-to-Monday). The research feed requests 1,600 calendar days and allows up to 16 cursor pages; source diagnostics expose hourly/weekly counts, calendar coverage, large gaps and whether the provider page cap was reached.

At least 52 completed weekly bars are required to calculate a score. At least 65 are required for a 13-week forward validation. A page-capped or materially gapped source must be reviewed before treating the statistics as reliable.

This is a descriptive forward-return study, not a trading backtest. It does not simulate entry triggers, spread, commissions, slippage, stops, targets, position sizing or trade sequencing. Holdout statistics are unreliable when the number of bottoming or topping examples is small. A high forward-return hit rate must not be described as a trade win rate or proof of predictive edge.

## Safety and integration rule

GCI remains isolated from the signal detector, setup scanner, alerts and demo execution. It must not alter a BUY/SELL signal until:

1. The 13-week chronological holdout has enough observations in both extreme groups.
2. Results are compared with the unconditional baseline and by bull/bear/transition regime.
3. The formula and thresholds are frozen before a fresh out-of-sample period.
4. A separate cost-aware trading backtest and forward-demo evaluation demonstrate incremental value over the existing signal engine.

Do not tune the weights or thresholds on the same holdout used to report performance.
