# TradeSight MT5 VPS Execution Architecture

## Status

Architecture baseline only. This document does not enable live trading or change the existing MT5 bridge. The current `TradeSightBridge.mq5` and `backend/app/mt5_bridge.py` are read-only and demo-only.

## Target deployment

- OVHcloud Windows VPS running Windows Server and MetaTrader 5.
- Exness MT5 account logged into the terminal on the VPS.
- TradeSight backend remains the signal authority and stores execution state durably in PostgreSQL.
- A dedicated MQL5 Expert Advisor (EA) runs inside MT5 and is the only component allowed to submit, modify, or close broker orders.
- Phone and personal computer are remote-control/monitoring clients only; neither needs to stay online.

## Execution flow

1. Signal engine produces a confirmed setup with a stable signal ID, symbol, side, entry policy, stop loss, TP levels, expiry, and source quote timestamp.
2. Backend validates signal eligibility, market/session state, quote freshness, account binding, automation toggle, risk limits, and duplicate status.
3. Backend persists an execution intent in PostgreSQL with an idempotency key before making it available to the EA.
4. EA polls an authenticated outbound HTTPS endpoint using MQL5 `WebRequest` (the API hostname must be added to MT5's allowed URL list).
5. EA validates account login/server binding, symbol availability, market state, trading permissions, volume step/min/max, margin, SL/TP distances, and current quote.
6. EA submits the order using MQL5 trade functions and reports the broker result/ticket to the backend.
7. Backend reconciles the result with MT5 position/deal snapshots and records lifecycle events: accepted, rejected, opened, partial TP, closed, SL, or manual close.

## Safety gates

- First implementation and all acceptance tests are DEMO-account only. The API and EA must reject REAL accounts until a separately reviewed live-trading release is explicitly enabled.
- Automation defaults OFF. Enabling it must be an explicit user action in TradeSight.
- No execution if quote is stale, feed is unavailable, market is closed, signal is expired/invalidated, terminal/account is disconnected, or account identity differs from the paired account.
- Enforce per-trade risk and maximum concurrent positions on the backend and again in the EA. Initial default risk cap: 1% of equity per trade; max concurrent positions: 3. These are configuration defaults, not a profitability guarantee.
- Never increase risk to recover losses; no martingale or grid behaviour.
- Unique signal ID plus broker/account/symbol key prevents duplicate orders across polling retries and VPS restarts.
- Every order must include a broker-side protective stop loss at placement; reject the trade if a valid stop cannot be attached.
- Emergency disable/revoke control must stop new entries. Position-closing remains a separate explicit command.
- Credentials: never send broker master/investor passwords to the backend. MT5 credentials stay inside the terminal on the VPS. Use a dedicated revocable device token for bridge authentication; store only its hash server-side.
- Do not expose MT5, RDP, or backend ports directly to the public internet. Restrict RDP by source IP/VPN and use HTTPS for bridge traffic.
- Maintain audit logs and reconcile open positions after reconnect/restart before accepting new entries.

## VPS sizing and cost check

OVHcloud currently lists VPS-2 at 4 vCores, 8 GB RAM, 75 GB NVMe and a starting compute price of USD 8.50/month before tax. Windows Server licensing is an additional configuration cost (the configurator currently shows USD 20.30/month for Windows Server 2025 Standard in its example), so the total is not USD 8.50. Confirm region, Windows licensing, taxes, renewal and backup pricing at checkout. Select the data centre only after checking the exact Exness MT5 server's latency from candidate regions.

## Delivery phases

1. Inspect and extend the existing read-only bridge without disturbing market-data/signal features.
2. Add durable execution-intent queue, authenticated polling/acknowledgement/result endpoints, account binding, and audit events.
3. Implement a separate demo-only execution EA with idempotent order handling and strict risk/quote/market checks.
4. Add backend and EA tests, including duplicate polling, stale quote, disconnected terminal, market closed, insufficient margin, invalid volume, missing SL, partial TP, manual close, restart/reconnect and revoked token.
5. Deploy to a demo MT5 account on the VPS; observe and reconcile before any live-mode design review.
6. Live trading remains disabled until the user explicitly approves the live release, account binding, risk limits and kill-switch behaviour.

## Required setup information

Before VPS provisioning, confirm that the user has an Exness MT5 DEMO account available. Do not request or store account passwords in GitHub issues, source files, or chat. The user enters credentials directly into the secure MT5 terminal session on the VPS.
