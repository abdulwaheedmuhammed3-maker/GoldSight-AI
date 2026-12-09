# Android V2 background market engine

## Runtime ownership

V2 now has two web runtimes that use the same TypeScript market-data, signal-scanner and outcome-monitor modules:

- The visible TradeSight Activity WebView renders the app and owns provider connections while the app is in the foreground.
- When the user starts Android background monitoring and then minimizes TradeSight, the Activity releases its market-feed connections and the foreground service starts a dedicated, packaged background WebView. That worker starts the same V2 runtime, including the BTC Binance adapter, selected shared SiftingIO adapter, completed-candle bootstrap, 4H/1H/15M/5M signal validation with 1W context, and TP1–TP4/SL outcome tracking.
- When TradeSight returns to the foreground, it stops the background WebView first and then reclaims the market-feed connections. This handoff avoids opening a second SiftingIO socket while the app is active.
- The worker reads the existing encrypted SiftingIO key through a private JavaScript bridge backed by the same Android Keystore key. It does not copy the plaintext key into localStorage or a second preferences record.
- The worker sends setup and outcome notifications through Android's native NotificationManager. The notification IDs remain deterministic so repeated scanner ticks do not create duplicate alerts for the same milestone.

The background WebView serves only packaged TradeSight assets from the app's local `https://localhost` origin. Remote navigation is blocked. It reuses the app's origin so the existing local settings and IndexedDB candle/quote/outcome stores remain available to both runtimes.

## Android service and limits

The user must start the foreground monitoring service from the visible app. The background worker is launched only after the Activity becomes hidden. The service holds a time-limited partial wake lock and raises renderer importance while the worker is active.

On Android 15 / API 35 and later, `dataSync` foreground services have a shared six-hour total allowance per 24-hour period. The service handles Android's timeout callback and stops cleanly before its wake lock expires. Bringing TradeSight back to the foreground resets the Android allowance. This is not a 24/7 guarantee: force-stop, process reclamation, exhausted foreground-service quota, network loss, manufacturer battery restrictions and provider outages can interrupt monitoring.

The background WebView is isolated from the visible Activity WebView, but its JavaScript/network runtime still depends on Android WebView and the device remaining available. While RUNNING, it sends a native heartbeat every 10 seconds. The service restarts the worker with bounded backoff if the renderer exits, the local page fails to load, or the heartbeat is missing for 45 seconds (90 seconds during initial startup). The worker's feed adapters continue their own WebSocket retry/backoff while the worker is alive. The app reports the worker lifecycle separately from the foreground-service lifecycle; a running notification alone is not treated as proof that the V2 scanner is running.

## APK preparation

After generating the Android platform:

    npm run cap:add:android
    npm run build
    npm run cap:sync:android

The sync script copies the native monitor, secure-credential and plugin classes, adds manifest permissions/service declaration, and registers Capacitor plugins. Vite builds both `index.html` and `background-monitor.html`; the latter is loaded only by the Android foreground service.

## Device acceptance tests

1. Install the latest V2 APK, grant notification permission, and enable **Start background monitoring** in Signal Centre.
2. Keep TradeSight visible briefly and confirm the normal live feed works.
3. Open another app. The Activity must release its market sockets and the background worker must report RUNNING.
4. Leave the screen locked and verify the worker continues receiving BTC and selected SiftingIO ticks.
5. Verify a new V2 setup notification and one each for TP1, TP2, TP3, TP4 and SL. Confirm the outcomes use the same bid/ask-side rules as the foreground V2 engine.
6. Return to TradeSight. The worker must stop before the Activity reconnects; there must be no duplicate provider connection or duplicate milestone notification.
7. Repeat after temporarily disabling/re-enabling internet and after Android reclaims the service renderer.
8. Test the Android 15+ foreground-service timeout path.

Do not describe background alerts as guaranteed until these tests pass on the target Android device. A future server-side monitor can provide longer-running monitoring independent of the phone, but it must run the same V2 strategy rules rather than substitute the legacy backend scanner.