from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def test_v1_apk_workflows_share_a_repository_wide_version_code() -> None:
    expected_formula = "100477 + GITHUB_RUN_ID % 2000000000"
    for workflow in (
        REPOSITORY_ROOT / ".github/workflows/android-build.yml",
        REPOSITORY_ROOT / ".github/workflows/android-release.yml",
    ):
        content = workflow.read_text(encoding="utf-8")
        assert expected_formula in content
        assert "100000 + GITHUB_RUN_NUMBER" not in content


def test_v1_background_monitor_uses_workmanager_not_a_long_running_data_sync_service() -> None:
    worker = (
        REPOSITORY_ROOT
        / "frontend/android-native/TradeSightBackgroundMonitorWorker.java"
    ).read_text(encoding="utf-8")
    plugin = (
        REPOSITORY_ROOT
        / "frontend/android-native/TradeSightBackgroundMonitorPlugin.java"
    ).read_text(encoding="utf-8")
    overlay_script = (
        REPOSITORY_ROOT / "frontend/scripts/configure-android-overlay.py"
    ).read_text(encoding="utf-8")

    assert "PeriodicWorkRequest" in worker
    assert "private static final long PERIOD_MINUTES = 15L" in worker
    assert "PERIOD_MINUTES, TimeUnit.MINUTES" in worker
    assert "NetworkType.CONNECTED" in worker
    assert "TradeSightBackgroundMonitorWorker.enable(getContext(), apiBaseUrl)" in plugin
    assert "TradeSightBackgroundMonitorWorker.disable(getContext())" in plugin
    assert "TradeSightBackgroundMonitorWorker.enable(getContext(), apiBaseUrl)" in plugin
    assert "putString(KEY_API_URL, recorderStatusUrl)" in worker
    assert "new URL(apiUrl)" in worker
    assert "androidx.work:work-runtime:2.11.2" in overlay_script
    assert "FOREGROUND_SERVICE_DATA_SYNC" not in overlay_script
    assert "android.permission.WAKE_LOCK" not in overlay_script
    assert "TradeSightBackgroundMonitorService.java" not in overlay_script
    assert "startForeground(" not in worker



def test_v1_android_demo_access_key_uses_keystore_backed_encryption() -> None:
    plugin = (
        REPOSITORY_ROOT
        / "frontend/android-native/SecureCredentialsPlugin.java"
    ).read_text(encoding="utf-8")
    helper = (
        REPOSITORY_ROOT
        / "frontend/src/demoApi.ts"
    ).read_text(encoding="utf-8")
    overlay_script = (
        REPOSITORY_ROOT / "frontend/scripts/configure-android-overlay.py"
    ).read_text(encoding="utf-8")

    assert "KeyGenParameterSpec" in plugin
    assert "AES/GCM/NoPadding" in plugin
    assert "DEMO_KEY_ALIAS" in plugin
    assert "getDemoWriteToken" in plugin
    assert "setDemoWriteToken" in plugin
    assert "clearDemoWriteToken" in plugin
    assert '"SecureCredentialsPlugin.java"' in overlay_script
    assert '"SecureCredentialsPlugin"' in overlay_script
    assert "readDemoWriteToken" in helper
    assert "saveDemoWriteToken" in helper
    assert "window.sessionStorage.setItem(SESSION_TOKEN_KEY, token)" in helper
    assert "window.localStorage.setItem(LEGACY_TOKEN_KEY" not in helper


def test_v1_private_push_routes_require_the_shared_demo_access_key() -> None:
    source = (
        REPOSITORY_ROOT / "backend/app/main.py"
    ).read_text(encoding="utf-8")
    frontend = (
        REPOSITORY_ROOT / "frontend/src/App.tsx"
    ).read_text(encoding="utf-8")
    protected_routes = (
        '@app.post("/api/v1/push/subscribe")',
        '@app.post("/api/v1/push/test")',
        '@app.delete("/api/v1/push/subscribe")',
        '@app.post("/api/v1/push/fcm/register")',
        '@app.post("/api/v1/push/fcm/test")',
    )
    for decorator in protected_routes:
        route_start = source.index(decorator)
        route_end = source.find(chr(10) + chr(10) + "@app.", route_start + len(decorator))
        route_block = source[route_start:route_end if route_end >= 0 else len(source)]
        assert "_require_demo_write_token(x_demo_write_token)" in route_block
    for path in (
        "/api/v1/push/subscribe",
        "/api/v1/push/test",
        "/api/v1/push/fcm/register",
        "/api/v1/push/fcm/test",
    ):
        assert f"demoApiFetch(`${{API}}{path}`" in frontend
    assert "fetch(`${API}/api/v1/push/public-key`" in frontend


def test_v1_account_summary_and_native_overlay_do_not_display_balance() -> None:
    app = (REPOSITORY_ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    overlay = (
        REPOSITORY_ROOT
        / "frontend/android-native/TradeSightOverlayService.java"
    ).read_text(encoding="utf-8")
    plugin = (
        REPOSITORY_ROOT
        / "frontend/android-native/TradeSightOverlayPlugin.java"
    ).read_text(encoding="utf-8")

    assert 'compact-summary-account-label">ACCOUNT EQUITY' in app
    assert "AVAILABLE BALANCE" not in app
    assert "overlayBalanceText" not in app
    assert "balanceValueView" not in overlay
    assert "BALANCE" not in overlay
    assert "intent.putExtra(\"balance\"" not in plugin


def test_v1_frontend_screens_use_a_single_shared_api_origin() -> None:
    expected = "import { API_BASE_URL as API } from './api'"
    files = (
        "App.tsx",
        "StockPortfolio.tsx",
        "CurrencyConverter.tsx",
        "CostSensitivityPanel.tsx",
        "SetupPerformance.tsx",
        "RollingWalkForward.tsx",
        "WalkForwardValidation.tsx",
        "BacktestAnalytics.tsx",
        "MarketRegimeAnalysis.tsx",
        "GoldCycleIndex.tsx",
        "MultiAssetCycleIndex.tsx",
    )
    for filename in files:
        source = (REPOSITORY_ROOT / "frontend/src" / filename).read_text(encoding="utf-8")
        assert expected in source
        assert "const API = 'https://goldsight-ai-api.onrender.com'" not in source
