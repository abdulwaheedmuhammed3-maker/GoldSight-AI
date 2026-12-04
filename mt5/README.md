# TradeSight MT5 Bridge — read-only

This is the first authenticated companion connection for MetaTrader 5. It sends a small, allow-listed terminal snapshot to the TradeSight API when remote telemetry is explicitly enabled.

## What it can report

- Account type (DEMO only), broker/company, broker server, account login identifier, account currency and leverage
- MT5 terminal name/build and connection state
- Open-position details (symbol, BUY/SELL, lot size, entry/current price, SL/TP, floating profit, swap and open time; capped at 50 records)
- Up to 50 recent closing deals from the configured history window; partial exits can appear separately and are not aggregated into complete trades (symbol, side, volume, close price, profit, swap, commission and close time)
- Balance, equity and free margin only if `EnableAccountSnapshot=true`

The EA sends only read-only position and closing-deal summaries. It does **not** read or transmit broker passwords, investor passwords, pending orders, or full broker order/deal identifiers beyond the record ticket references needed to distinguish displayed records. It does not open, modify or close trades. No remote trade-command endpoint exists.

## Backend configuration (administrator)

The API requires a persistent PostgreSQL `DATABASE_URL`. Configure a new Render environment variable named `MT5_BRIDGE_ADMIN_KEY` with a long random secret (at least 32 characters). Keep it private; never put it in the frontend or the EA.

After the backend deploys, pair a terminal once from a trusted administrator machine. Example PowerShell:

```powershell
$admin = Read-Host "Paste MT5_BRIDGE_ADMIN_KEY"
$body = @{ device_name = "My MT5 Windows terminal" } | ConvertTo-Json
$result = Invoke-RestMethod -Method Post -Uri "https://goldsight-ai-api.onrender.com/api/v1/mt5-bridge/pair" -Headers @{ "X-Bridge-Admin-Key" = $admin } -ContentType "application/json" -Body $body
$result
```

Copy `device_token` immediately. The backend stores only its SHA-256 hash, so the original token cannot be retrieved later. Do not share it or paste it into chats. If lost, revoke the device and pair again.

To list devices, use `GET /api/v1/mt5-bridge/devices` with the same `X-Bridge-Admin-Key` header. To revoke a device, send `DELETE /api/v1/mt5-bridge/devices/{device_id}` with that header.

## Install on Windows

1. Open MetaTrader 5 and press **F4** to open MetaEditor.
2. Use **File → Open Data Folder**, then open `MQL5/Experts`.
3. Copy `TradeSightBridge.mq5` into that folder.
4. Open the file in MetaEditor and press **F7** to compile.
5. Return to MT5, refresh **Navigator → Expert Advisors**, and attach **TradeSightBridge** to a chart.
6. In EA inputs, set `EnableRemoteTelemetry=true`, paste the one-time `DeviceToken`, and set `EnableAccountSnapshot=true` to include demo balance/equity/free-margin. The EA blocks telemetry unless the active MT5 account is a DEMO account, and the API independently rejects snapshots not marked `DEMO`. Position and recent closing-deal summaries are part of read-only telemetry; set `MaxPositionRecords` and `MaxClosedTradeRecords` no higher than 50, and choose `ClosedHistoryDays` (default 30) to control the history window.
7. In MT5, open **Tools → Options → Expert Advisors** and add the API host `https://goldsight-ai-api.onrender.com` to the allowed WebRequest URL list.
8. Confirm the EA chart comment reports telemetry enabled. The Experts log should report that telemetry was accepted after a successful heartbeat.

The updated bridge logs the HTTP result, terminal error, a short response-body excerpt and its retry delay. After transient 429, 503 or WebRequest failures it backs off exponentially (30 seconds up to 5 minutes) instead of retrying every timer tick; a successful heartbeat resets the delay.

If WebRequest fails, check the Experts log, network connectivity, API health, and the allowed URL list. Do not disable HTTPS certificate validation. Never share screenshots containing the DeviceToken; rotate the token if it may have been exposed.

## API

- `POST /api/v1/mt5-bridge/pair` — administrator-only token issuance
- `POST /api/v1/mt5-bridge/heartbeat` — bearer-token authenticated read-only snapshot
- `GET /api/v1/mt5-bridge/devices` — administrator-only device list (never returns tokens)
- `DELETE /api/v1/mt5-bridge/devices/{device_id}` — administrator-only token revocation

Pairing and telemetry require persistent PostgreSQL. If `DATABASE_URL` is missing, pairing/heartbeat returns a service-unavailable response rather than silently storing data in ephemeral files.

## Privacy and safety

Account login and broker/server metadata, open positions and trade results are sensitive. Keep the device token and device list private. The EA transmits account login, broker/server metadata, open-position count, capped position summaries and capped recent closing-deal summaries when remote telemetry is enabled. Financial account totals are only transmitted with the separate opt-in switch. Revoke a device if the terminal is retired or the token may have been exposed.

This bridge is strictly read-only and demo-only. The EA checks the terminal's account trade mode before sending telemetry, and the API requires `account_type=DEMO`. Trade execution is intentionally not implemented. No Exness API key is required: the EA reads the already logged-in MT5 terminal. The TradeSight device token is generated by TradeSight during administrator pairing; it is not issued by Exness.
