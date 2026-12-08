TradeSight Android overlay native sources. The CI workflow copies these into the generated Capacitor Android project and registers the plugins in MainActivity.

V1's optional server-health monitor uses AndroidX WorkManager. It performs an initial check when started and schedules subsequent checks at Android's minimum 15-minute periodic interval, subject to network availability and system battery scheduling. It reads `/api/v1/setups/recorder-status` and stores RUNNING, STALE, STOPPED, DEGRADED or OFFLINE status for the app settings screen.

The monitor does not run a second market scanner, hold a persistent CPU wake lock, or keep a long-running dataSync foreground service active. The backend remains responsible for market scanning and demo position management. WorkManager's periodic interval is approximate and can be deferred by Android; it is not a real-time alert channel.
