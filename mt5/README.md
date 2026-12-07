# TradeSight MT5 Bridge — telemetry and optional order execution

This authenticated MetaTrader 5 Expert Advisor reports a small, allow-listed terminal snapshot and can poll the shared TradeSight V1/V2 order queue. It does not collect broker passwords. Telemetry and order execution are separate opt-ins.

## What it can report

- Account type (DEMO only), broker/company, broker server, account login identifier, account currency and leverage
- MT5 terminal name/build and connection state
- Open-position details (symbol, BUY/SELL, lot size, entry/current price, SL/TP, floating profit, swap and open time; capped at 50 records)
- Up to 50 recent closing deals from the configured history window; partial exits can appear separately and are not aggregated into complete trades (symbol, side, volume, close price, profit, swap, commission and close time)
- Balance, equity and free margin only if `EnableAccountSnapshot=true`

The EA never reads or transmits broker passwords or investor passwords. With order execution disabled, it sends read-only position and closing-deal summaries only. When execution is separately enabled, it polls authenticated OPEN/CLOSE commands, performs local broker-side validation, submits market orders or closes the specifically selected position, and reports the MT5 result. TradeSight's API cannot submit an order directly to a broker; the paired terminal must be running, connected and permitted to trade.

## Backend configuration (administrator)

The API requires a persistent PostgreSQL `DATABASE_URL`. Configure a new Render environment variable named `MT5_BRIDGE_ADMIN_KEY` with a long random secret (at least 32 characters). Keep it private; never put it in the frontend or the EA.

Order execution has two server-side gates (both OFF by default):
- `MT5_EXECUTION_ENABLED=true` enables the order queue for paired devices.
- `MT5_ALLOW_LIVE_TRADING=true` additionally permits REAL accounts. Leave this unset/false while testing on a broker DEMO account.

The MT5 EA has independent switches. `EnableOrderExecution=false` and `AllowLiveTrading=false` are the defaults. The terminal and server must both be configured before TradeSight can arm a device. The user must also turn on **Broker execution** in TradeSight Settings. **Broker Auto Trade** is a separate setting and defaults OFF.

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
6. In EA inputs, set `EnableRemoteTelemetry=true` and paste the one-time `DeviceToken`. Keep `EnableOrderExecution=false` for monitoring only. For DEMO order testing, explicitly set `EnableOrderExecution=true`; `AllowLiveTrading` must remain false. Execution mode automatically includes balance/equity/free-margin for risk checks. Set `MaxRiskPercent` (default 0.5%), `MaxOpenPositions` (hard-capped by the app at 3), `MaxSpreadPoints`, `MaxDeviationPoints`, and broker symbol aliases as required. Four-target signals use the broker SL and TP4, with a 50% partial close at TP3 where the broker permits it; three-target signals use TP3 as the final target.
7. In MT5, open **Tools → Options → Expert Advisors** and add the API host `https://goldsight-ai-api.onrender.com` to the allowed WebRequest URL list.
8. Confirm the EA chart comment reports telemetry enabled. The Experts log should report that telemetry was accepted after a successful heartbeat.

The updated bridge logs the HTTP result, terminal error, a short response-body excerpt and its retry delay. After transient 429, 503 or WebRequest failures it backs off exponentially (30 seconds up to 5 minutes) instead of retrying every timer tick; a successful heartbeat resets the delay.

If WebRequest fails, check the Experts log, network connectivity, API health, and the allowed URL list. Do not disable HTTPS certificate validation. Never share screenshots containing the DeviceToken; rotate the token if it may have been exposed.

## API

- `POST /api/v1/mt5-bridge/pair` — administrator-only token issuance
- `POST /api/v1/mt5-bridge/heartbeat` — bearer-token authenticated read-only snapshot
- `GET /api/v1/mt5-bridge/devices` — administrator-only device list (never returns tokens)
- `DELETE /api/v1/mt5-bridge/devices/{device_id}` — administrator-only token revocation
- `GET/PUT /api/v1/mt5-bridge/execution-settings` — device-specific arm, Auto Trade and risk settings
- `POST /api/v1/mt5-bridge/orders` — queue a validated V1 or V2 signal for MT5 execution
- `GET /api/v1/mt5-bridge/orders/next` — authenticated EA polling endpoint
- `POST /api/v1/mt5-bridge/orders/{command_id}/result` — report the broker fill/rejection
- `POST /api/v1/mt5-bridge/positions/{ticket}/close` — queue an explicit position exit
- `GET /api/v1/mt5-bridge/orders` — review recent execution commands

Pairing and telemetry require persistent PostgreSQL. If `DATABASE_URL` is missing, pairing/heartbeat returns a service-unavailable response rather than silently storing data in ephemeral files.

## Privacy and safety

Account login and broker/server metadata, open positions and trade results are sensitive. Keep the device token and device list private. The EA transmits account login, broker/server metadata, open-position count, capped position summaries and capped recent closing-deal summaries when remote telemetry is enabled. Financial account totals are only transmitted with the separate opt-in switch. Revoke a device if the terminal is retired or the token may have been exposed.

This bridge is strictly read-only and demo-only. The EA checks the terminal's account trade mode before sending telemetry, and the API requires `account_type=DEMO`. Trade execution is intentionally not implemented. No Exness API key is required: the EA reads the already logged-in MT5 terminal. The TradeSight device token is generated by TradeSight during administrator pairing; it is not issued by Exness.
