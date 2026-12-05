# Android background monitoring

## What the current Android integration does

TradeSight has a user-started Android foreground service (MarketMonitorService), exposed through the Capacitor MarketMonitor plugin.

When the user presses **Start background monitoring** in Signal Centre:

1. TradeSight starts a foreground service with an ongoing notification and a visible Stop action.
2. The visible Activity WebView remains the feed owner while the app is in front.
3. When Android backgrounds the Activity, V2 closes the Activity-owned feed sockets before asking the service to load `background-monitor.html` in a second, service-owned WebView.
4. That page imports the same V2 `startMarketDataRuntime()` bundle. It runs the existing signal scanner, candle aggregation, setup persistence, demo listeners and TP/SL outcome monitor; it does not use a second or simplified strategy implementation.
5. The service-owned WebView uses the same `https://localhost` origin and IndexedDB database as the visible app, and retrieves the SiftingIO key through the existing Android Keystore encrypted store.
6. Detection and TP1–TP4/SL notifications are posted through a private JavaScript-to-Android bridge while the Activity is suspended.
7. When the app returns to the foreground, the service-owned WebView is destroyed first; the visible Activity runtime then reconnects its provider feeds.

Only one V2 WebView owns the provider connections at a time. This is important for SiftingIO accounts with a one-connection limit.

The background engine deliberately reuses the V2 TypeScript signal engine. It is a second WebView hosted by the Android Service, not a separate Java reimplementation of the SMC strategy. Android holds the service process at foreground priority and the service holds a partial wake lock while the user-requested session is active.

## Recovery and persistence

- Active setups, quote history, candles and outcome events use the existing V2 IndexedDB stores, so the Activity and service-owned WebView share the same saved state.
- The SiftingIO key remains encrypted with Android Keystore; it is provided to the service-owned WebView only in memory and is not copied into localStorage or IndexedDB.
- Replaced Activity feed connections are closed before the service engine opens its own feeds, preventing competing SiftingIO sessions.
- When the Activity returns, the service engine is stopped before the foreground runtime reconnects.
- The current feed recovery watchdog remains active within whichever V2 runtime owns the feeds.

This is more resilient than relying on the Activity WebView remaining active while another app is open. It is not a guarantee against force-stop, loss of network, Android/OEM process termination, WebView renderer failure, or all Doze/manufacturer power policies. The APK must be tested on the target phone with the screen locked and with another app in the foreground.

## Android limits and foreground-service policy

The monitoring service is declared as `specialUse`, with a service-level subtype explaining that it provides a user-started, continuous market-monitoring session with live quotes, setup detection and TP/SL alerts. This use case is visible to the user through the ongoing notification and can be stopped from that notification or from TradeSight.

Unlike the `dataSync` type, `specialUse` is not subject to Android 15's six-hour-per-24-hour `dataSync` quota. However, `specialUse` is restricted and Google Play reviews the declared subtype and app use case. Play approval is not assumed by a successful APK build. If the app is distributed through Google Play, the service declaration must be explained accurately in Play Console and accepted by review.

The service must be started from a visible user action. Do not start it silently at device boot. Android notification permission, foreground-service restrictions, Doze, network availability, WebView renderer behaviour and manufacturer battery management can still interrupt monitoring. Force-stopping TradeSight always stops its services.

## APK preparation

After adding the Android platform:

    npm run cap:add:android
    npm run build
    npm run cap:sync:android

The sync command runs scripts/prepare-android-native.cjs before Capacitor sync. It copies the native plugin/service into the generated Android app, adds manifest permissions and service declaration, and registers the plugin in MainActivity.

## Required real-device acceptance tests

1. Grant notification permission and start monitoring while TradeSight is visible.
2. Confirm the persistent monitoring notification appears.
3. Lock the phone and leave TradeSight in the background.
4. On a second device or test feed, move a test setup through TP2 and separately through SL.
5. Confirm the alert arrives with the right symbol, direction, milestone, observed price and source time.
6. Confirm no duplicate alert after reconnecting.
7. Confirm the service stops cleanly when the user presses Stop.
8. Test Android 15+ service timeout and verify the app reports that the session ended.

Until these tests pass on the target Android phone, describe background alert delivery as **in testing**, not guaranteed. A future fully independent background monitor will need a native quote client and native persisted setup/outcome store rather than relying on the WebView remaining active.
