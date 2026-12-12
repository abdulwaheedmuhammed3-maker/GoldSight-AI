# TradeSight 2.0

A clean, local-first rebuild of TradeSight. This directory is an isolated V2 foundation; the existing application at the repository root is not modified by the V2 work.

## Product goals

- One trustworthy, timestamped price per instrument across market watch, instrument header, chart current-price marker and signal calculations.
- Keep the last valid price visible while refreshing or when a provider fails. Never clear a valid display just because a refresh started.
- Generate signals independently on Android. Real broker orders are not submitted by TradeSight; users place trades manually after setup notifications.
- Work offline with cached quotes, candles, signals, settings and journal records. Clearly distinguish cached data from live data.
- Use the Eduvia visual language as inspiration: white-first surfaces, expressive indigo/violet, blue, mint, lime and coral accents, soft rounded cards, Manrope/DM Sans typography, and a separately defined dark palette.
- Build genuinely responsive desktop and mobile layouts.

## Proposed stack

- UI: React, TypeScript and Vite.
- Android packaging: Capacitor.
- Local persistence: IndexedDB in the browser, PWA and Capacitor Android WebView. No hosted database is required.
- On-device market-data and signal domain: TypeScript modules, independent of React components.
- No desktop terminal companion or broker-account connection is required.
- Charts: TradingView Lightweight Charts, fed by the same canonical market-data store used by the rest of the UI.
- Tests: Vitest for frontend/domain modules; Pytest for the backend API and data-provider modules.

No cloud host is required for the core application. Real-time external prices still require internet and an accessible market-data provider. Core Android quotes and signal calculations use configured provider APIs and do not depend on a desktop trading terminal.

## Non-negotiable market-data rules

Read **docs/live-price-consistency.md** before implementing any market screen, chart or signal consumer.

1. A single canonical quote snapshot is published per instrument.
2. Market watch, instrument detail, chart current-price line and signal evaluation read that same snapshot.
3. The current chart candle is updated from the same canonical tick stream and uses the same price basis.
4. A refresh never clears the current quote.
5. Only a validated newer quote can replace the previous valid quote.
6. A retained quote is visibly STALE or OFFLINE; it must never be labelled LIVE.
7. Do not invent, interpolate or fabricate market prices to fill gaps.
8. Never silently combine candles and ticks from incompatible providers or price bases.

## Build sequence

1. Domain contracts, local persistence and market-data state machine.
2. Provider adapters and canonical quote store.
3. Candle aggregation and chart synchronization.
4. Signal engine and historical replay.
5. Responsive UI and design system.
6. Android packaging, notifications and offline verification.
7. Manual real-trade notification workflow.
8. End-to-end and data-integrity audits.

## Run the V2 web app locally

From the repository root:

    cd v2
    npm install
    npm run dev

For verification:

    npm run typecheck
    npm test
    npm run build

For Android packaging, install Android Studio and the Android SDK, then:

    npm run cap:add:android
    npm run build
    npm run cap:sync:android

The web shell is designed to be installable as a PWA. The v2 debug APK is built by the TradeSight 2.0 CI workflow. A separate signed release workflow builds upgrade-compatible APKs using the repository's permanent Android signing secrets. After `npx cap add android`, run `npm run cap:android:prepare` before `npx cap sync android` to install the native TradeSight foreground monitoring service. See **docs/android-release.md** for release setup and signing requirements.

## Free website hosting

The public website is deployed as static assets to Cloudflare Workers. Read **docs/cloudflare-deployment.md** for the one-time API-token setup. The production pipeline uses the Cloudflare CLI and does not use Render, Railway, GitHub Pages or a hosted application server. Static asset delivery is the only Cloudflare capability used by this frontend; server-side Functions and databases are not enabled.

## Provider coverage

See docs/provider-matrix.md for the current live-feed scope, provider limitations, price-basis distinctions and remaining instruments. SiftingIO supports Forex and commodities through one credential and a shared WebSocket connection. TradeSight's selector includes Gold, Silver, Platinum, Palladium, Aluminium, Copper, Nickel, Lead, Zinc, WTI Crude, Brent Crude and Natural Gas in addition to supported Forex pairs. Only checked instruments are connected. The free tier documents one WebSocket connection, five symbol subscriptions and 10,000 REST calls per month; the provider's auth acknowledgement is authoritative. Selected symbols beyond the live subscription limit may receive REST snapshots, labelled SNAPSHOT rather than LIVE; snapshots never trigger signal scans or TP/SL alerts. Unchecked catalogue instruments are not polled. The provider's authentication acknowledgement and current terms remain authoritative. Free-tier use is restricted to individual internal, non-commercial use; each user must connect a permitted personal key. Do not expose or redistribute a shared key.

## Android background monitoring

Read docs/android-background-monitoring.md for foreground-service limits, setup steps and required screen-off acceptance tests.

## Current status

The isolated V2 foundation contains the responsive React app, canonical quote store, BTC spot stream, selectable Gold/FX stream, synchronized chart candle engine, IndexedDB persistence for quotes/candles/outcomes, multi-timeframe signal engine and scanner, TP/SL outcome monitoring, notification controls, PWA shell, Cloudflare static deployment workflow, and Android foreground-monitoring integration. The deployment pipeline needs the maintainer's one-time Cloudflare API token secret. Provider coverage and background reliability still require device/provider acceptance tests; real-trade execution is intentionally outside the app; users place trades manually after notifications.


## Demo trade history and portfolio

Portfolio is driven entirely by positions stored by the V2 demo-trading engine. Every position entered from a validated signal—either through Auto Trade or **Take This Trade**—is persisted with its entry, original risk, targets, partial realized results, close price, close time and close reason. Open positions remain in the Demo Account section. Once a position closes at TP/SL or through **Exit Trade**, it appears automatically in Portfolio Trade history and contributes to completed-trade statistics.

Win rate, net realized NGN P&L, average R, profit factor, best/worst result and instrument breakdown are calculated from those completed demo positions. Floating P&L from still-open positions is excluded from completed-trade statistics. There is no manual trade-entry form or separate manually maintained trade history. Older local journal entries are not used for Portfolio statistics; the legacy journal payload remains readable in older encrypted backups for compatibility.


## User data backup and restore

TradeSight stores the demo account and positions, saved signal outcomes, outcome events, cached quotes/candles and feed selection locally on the device. Older installations may also contain legacy journal records. Android app uninstall removes app-private/WebView storage, so **install new APKs over the existing app; do not uninstall first unless you have exported a backup**.

Open **Settings → Backup and restore**, enter a password of at least eight characters, and create an encrypted backup file before reinstalling, changing phones or clearing app data. Restore that file from the same panel after installing. Backups use AES-256-GCM with PBKDF2-SHA256 key derivation. Import merges records by their IDs; it does not wipe existing local data. The SiftingIO API key is deliberately excluded and must be entered again on a new installation. Store the backup file somewhere separate from the phone and remember its password; TradeSight cannot recover a forgotten backup password.


## Portfolio demo account

Portfolio includes a local paper-trading account. The user chooses the starting NGN balance and may add funds later. Automatic demo entries are made only from newly registered v2 validated signals when the matching instrument has a fresh, connected WebSocket quote; stale quotes, REST snapshots and rejected candidates are ignored.

Risk per entry is configurable from 0.25% up to a hard 5% of the account cash balance at entry. No more than three demo positions can be open at once, and only one open position per instrument is permitted to prevent multiple timeframe signals stacking on the same symbol. New four-target positions close 0% at TP1 (1R), 0% at TP2 (2R), 50% at TP3 (3R) and the remaining 50% at TP4 (4R). Previously opened four-target positions without an explicit plan retain their legacy 50%/25%/12.5%/12.5% distribution; legacy three-target positions keep their original one-third exits. Turning automatic trading off prevents new entries but does not stop management of existing positions.

This is simulation only. No broker orders are sent. The simulator uses R-multiple cash accounting in NGN rather than broker contract sizes; spread, commission, swap, slippage and currency-conversion differences are not modeled. Automatic demo management requires the app to be running and receiving fresh live WebSocket ticks. Signal notifications are silent while scanned or saved as pending; the app notifies once when the executable entry price triggers, then at TP1–TP4 and Stop Loss. Demo account balances and positions are included in newly created encrypted backups. Export a new backup after demo trading activity and store it separately from the phone before reinstalling or clearing app data.


## Setup history and displayed prices

The Signals screen provides a full, locally persisted **Setup history** view with **All**, **Active**, **Void**, **SL hit** and **TP hit** filters. It shows every stored setup rather than only a short recent list, including TP1–TP4 progress, SL outcomes, pending-entry setups invalidated before entry, timestamps, void reasons and an expandable chart. Setups attached to an open demo position stay in the Demo Account's Open Positions section and are not duplicated in Setup history.

A pending setup is marked **VOID** when its first target or stop/invalidation is reached before its executable entry triggers. TP1, TP2 and TP3 remain active progress states for four-target setups; TP4 or SL closes the setup. The outcome is persisted locally so it remains visible after the app restarts.

Displayed market, setup, chart, portfolio and notification prices use the same precision as V1: BTCUSD/XAUUSD/USDNGN use 2 decimal places, USDJPY uses 3, and other instruments use 5. Provider precision remains available internally for quote validation; it is not used to pad user-facing BTC prices with trailing zeros.

## Verified encrypted backups

On Android, backup export is not marked successful just because the Storage Access Framework returns a document URI. The native BackupFile plugin writes the encrypted JSON, reads the selected document back and compares every byte against the generated payload. The UI reports the backup as saved only when the file is non-empty and the read-back byte count and contents match. Empty, truncated, cancelled or unverified saves are errors.

Settings → Backup & Restore includes **Check saved data**, which reports how many demo positions, setup outcomes, quotes and other local records are currently available to export. If the demo-position count is zero, a backup made from that installation cannot recover previous demo positions; it only backs up records still present in that app's local database. Empty backup files are rejected before restore.

## Demo-account update safety and recovery

The V2 demo account and its positions are stored locally in the Android/WebView IndexedDB database `tradesight-v2-demo-account`, under the `com.tradesight.mobile` app identity. On Android, every complete account/position update is also written first to an atomic recovery file in the app-private files directory (`tradesight-device-data/tradesight-v2-demo-account.json`). The native copy is the recovery source of truth and can repopulate IndexedDB if the WebView profile is lost. The app also requests persistent browser storage where the runtime supports it. This remains device-local; no account or position data is sent to the backend. The app waits for storage to finish loading before it offers the option to create a new demo account. If either saved copy cannot be read or validated, the screen displays a recovery error and does not create or overwrite an account.

The app does not sync demo-account balances or positions to the backend. Before reinstalling the app, clearing Android app storage or moving between the website and Android app, create an encrypted backup from **Settings → Backup & Restore** and restore it on the destination installation. An ordinary in-place APK update using the same package identity and signing key should retain app-private data; uninstalling or clearing app storage removes local data unless an encrypted backup exists.

## Notification preferences

V2 keeps device notification permission separate from the user's alert-category approval, matching the V1 approval model. The trading-alert category defaults OFF. Approving it enables entry-triggered setup notifications and TP1, TP2, TP3, TP4 and Stop Loss outcome notifications; turning it off silences device alerts without removing setup or outcome events from Signal History. Preferences are saved locally for this app installation.

Settings provides separate actions to enable Android/browser notification permission and send a test notification. A test notification checks device delivery independently of the trading-alert approval. V2 currently provides trading setup/outcome alerts only; V1 news, technology/careers and stock-suggestion categories are not exposed in V2 because those V1 content/event sources are not part of the V2 app.

## V2 signal timeframe validation

The V2 signal engine uses completed 1W candles as mandatory directional context and 4H, 1H, 15M and 5M as execution frames. A valid setup requires at least 40 completed weekly bars, a latest completed weekly close no older than ten days, and 1W direction aligned with the 4H bias. At least three fresh directions among 1W/4H/1H/15M/5M must align; missing or stale readings do not count. SiftingIO weekly candles are aggregated from daily bars to retain enough weekly history.
