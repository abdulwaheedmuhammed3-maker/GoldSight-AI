# TradeSight operating policy: free infrastructure and quiet UI

## Scope

Until the owner changes this decision, TradeSight infrastructure work must use only the services already connected:

- Cloudflare: existing TradeSight V2 Worker and static asset delivery.
- Render: existing TradeSight V1 static site and FastAPI API.
- Aiven: existing PostgreSQL database.
- GitHub Actions: builds, regression checks and operational monitoring.

Do not provision Oracle Cloud or add a new hosting provider as part of this work.

## Current deployment map

- V1 web frontend: Render static site `TradeSight-web`.
- V2 frontend: Cloudflare Worker `tradesight-v2`.
- FastAPI backend: Render web service `goldsight-ai-api`.
- Persistent database: existing Aiven PostgreSQL service.

Keep the existing deployments and database intact while reliability work is prepared. Do not delete, replace or migrate a service without a separately reviewed change.

## User-facing display rule: no visible technical warnings

TradeSight V1, V2, web and APK screens must not render technical or operational warning UI.

Do not add or retain user-visible:

- Warning or error banners, toasts, pop-ups or red/yellow diagnostic cards.
- Raw provider, API, WebSocket, database, scanner or deployment error messages.
- Internal stack traces, exception names, HTTP status codes or troubleshooting text.
- Stale/offline/connected/last-known diagnostic badges or technical freshness warnings.
- Recorder, polling, scanner, feed, database or deployment diagnostics.

The policy applies to all normal application surfaces, including Settings, Markets, Trade, Portfolio, Backtest, Stock Intelligence, backup/restore and broker-connection views. It does not prohibit normal trading outcomes or clear success feedback for a user action.

## How failures must be handled

Removing visible warnings must never remove the underlying reliability or safety checks.

- Record technical failures in backend logs and controlled operational diagnostics.
- Keep provider timestamps, source provenance, freshness checks and error causes internally.
- Never relabel stale or snapshot data as live.
- Never generate or expose a confirmed setup from stale, incomplete or invalid data.
- Never place or simulate an entry when required quote, candle, risk or execution validation fails.
- On a failed data request, retain only a previously validated value where the existing product rules allow it; otherwise use a neutral placeholder such as `—`.
- Unknown timeframe direction should render as `—`; known direction should render as bullish or bearish.
- A failed user action must not be represented as successful. Keep the interface quiet and leave its state unchanged until success is confirmed.

## Acceptance checks for every frontend change

Before merging a frontend change:

1. Inspect the rendered states for both V1 and V2, including web and Android APK builds where applicable.
2. Confirm no technical warning/error banner, toast, diagnostic badge or raw exception text is visible.
3. Confirm internal logging and data-quality gates still work.
4. Confirm no stale or cached value can produce a new signal or trade.
5. Confirm a failed request does not display false success or mutate the displayed trading state.
6. Run the relevant frontend typecheck, tests and production build.

A code change is not complete merely because its build passes; the relevant runtime states must also be reviewed.

## Free-hosting reliability constraints

Render Free is for development, demos and shadow testing, not a guaranteed always-on production trading engine. Its free web services can spin down after 15 minutes without inbound traffic, may restart, and share a monthly allowance of 750 free instance hours per workspace.

The existing scheduled health-check workflow may be used for operational verification, but it is not an uptime guarantee and must not be presented as one. Do not depend on periodic pings as the solution to continuous production execution.

Until a suitable always-on host is funded and validated:

- Keep live-money automatic execution disabled.
- Use the existing backend for controlled development, demo and shadow testing.
- Keep monitoring, health checks and recovery logic in the infrastructure layer.
- Clearly separate a successful API health response from a healthy scanner, fresh market data and a healthy database.

## First reliability workstream

1. Introduce separate liveness and readiness checks; readiness should report API, database, market-data collector and scanner state internally.
2. Measure recorder cycle duration, quote polling volume, provider latency, event-loop delay and Render health-check duration.
3. Reduce duplicate quote polling and stagger provider requests without silently lowering signal-quality gates.
4. Keep the API process responsive while scanner and news tasks run.
5. Verify V1/V2 continue to use the same canonical prices, setup records and backend source of truth.
6. Run shadow testing before enabling any live execution path.
