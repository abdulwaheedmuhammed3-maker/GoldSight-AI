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
    assert "TradeSightBackgroundMonitorWorker.enable(getContext())" in plugin
    assert "TradeSightBackgroundMonitorWorker.disable(getContext())" in plugin
    assert "androidx.work:work-runtime:2.11.2" in overlay_script
    assert "FOREGROUND_SERVICE_DATA_SYNC" not in overlay_script
    assert "android.permission.WAKE_LOCK" not in overlay_script
    assert "TradeSightBackgroundMonitorService.java" not in overlay_script
    assert "startForeground(" not in worker


def test_v1_android_session_uses_device_local_profile_and_biometric_gate() -> None:
    plugin = (
        REPOSITORY_ROOT / "frontend/android-native/SecureCredentialsPlugin.java"
    ).read_text(encoding="utf-8")
    helper = (
        REPOSITORY_ROOT / "frontend/src/market-data/secure-credentials.ts"
    ).read_text(encoding="utf-8")
    auth_client = (REPOSITORY_ROOT / "frontend/src/authClient.ts").read_text(encoding="utf-8")
    local_auth = (REPOSITORY_ROOT / "frontend/src/localAuth.ts").read_text(encoding="utf-8")
    device_store = (REPOSITORY_ROOT / "frontend/src/deviceDataStore.ts").read_text(encoding="utf-8")
    demo_api = (REPOSITORY_ROOT / "frontend/src/demoApi.ts").read_text(encoding="utf-8")
    auth_gate = (REPOSITORY_ROOT / "frontend/src/AuthGate.tsx").read_text(encoding="utf-8")

    assert "PBKDF2" in local_auth
    assert "pinVerifier" in local_auth
    assert "pinSalt" in local_auth
    assert "210_000" in local_auth
    assert "tradesight-v1-device-data" in device_store
    assert all(store in device_store for store in ('"profiles"', '"workspaces"', '"accounts"', '"setups"', '"trades"', '"settings"'))
    assert "restoreLocalAccount" in auth_client
    assert "createLocalAccount" in auth_client
    assert "/api/v1/auth/me" not in auth_client
    assert "X-Demo-Write-Token" not in auth_client
    assert "localDemoFetch" in demo_api
    assert "authenticatedFetch" not in demo_api
    assert "PIN" in auth_gate
    assert "authenticateBiometricUnlock" in auth_gate
    assert "android.hardware.biometrics.BiometricManager" in plugin
    assert "BiometricManager.Authenticators.BIOMETRIC_STRONG" in plugin
    assert "android.hardware.fingerprint.FingerprintManager" not in plugin
    assert "authenticateBiometricUnlock" in helper
    android_prepare = (REPOSITORY_ROOT / "frontend/scripts/prepare-android.py").read_text(encoding="utf-8")
    assert 'for permission in ("android.permission.USE_BIOMETRIC",):' in android_prepare
    assert 'manifest_text = re.sub(r' in android_prepare
    assert 'android.permission.USE_FINGERPRINT' in android_prepare  # Explicitly stripped from generated manifests.


def test_v1_private_push_routes_require_the_shared_demo_access_key() -> None:
    source = (REPOSITORY_ROOT / "backend/app/main.py").read_text(encoding="utf-8")
    frontend = (REPOSITORY_ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    protected_routes = (
        '@app.post("/api/v1/push/subscribe")',
        '@app.post("/api/v1/push/test")',
        '@app.delete("/api/v1/push/subscribe")',
        '@app.post("/api/v1/push/fcm/register")',
        '@app.post("/api/v1/push/fcm/test")',
        '@app.get("/api/v1/notifications")',
    )
    for decorator in protected_routes:
        route_start = source.index(decorator)
        route_end = source.find("\n\n@app.", route_start + len(decorator))
        route_block = source[route_start:route_end if route_end >= 0 else len(source)]
        assert "_require_workspace_demo_scope(" in route_block

    for path in (
        "/api/v1/push/subscribe",
        "/api/v1/push/test",
        "/api/v1/push/fcm/register",
        "/api/v1/push/fcm/test",
    ):
        assert f"demoApiFetch(`\u0024{{API}}{path}`" in frontend


def test_v1_android17_targets_capacitor9_and_validates_the_real_worker_architecture() -> None:
    import json

    package = json.loads(
        (REPOSITORY_ROOT / "frontend/package.json").read_text(encoding="utf-8")
    )
    assert package["engines"]["node"] == ">=24.0.0"
    assert package["dependencies"]["@capacitor/android"] == "9.1.1"
    assert package["devDependencies"]["@capacitor/cli"] == "9.1.1"

    workflows = (
        REPOSITORY_ROOT / ".github/workflows/android-build.yml",
        REPOSITORY_ROOT / ".github/workflows/android-release.yml",
        REPOSITORY_ROOT / ".github/workflows/android17-validation.yml",
    )
    for workflow in workflows:
        content = workflow.read_text(encoding="utf-8")
        assert "test \"$TARGET_SDK\" -eq 37" in content
        assert "certificate SHA-256 digest:/" in content
        assert "TradeSightBackgroundMonitorService TradeSightOverlayService" not in content
        assert "TradeSightOverlayService" in content


def test_v1_private_push_registration_is_disabled_in_device_local_mode() -> None:
    app = (REPOSITORY_ROOT / "frontend/src/App.tsx").read_text(encoding="utf-8")
    helper = (REPOSITORY_ROOT / "frontend/src/demoApi.ts").read_text(encoding="utf-8")
    local_service = (REPOSITORY_ROOT / "frontend/src/localDemoService.ts").read_text(encoding="utf-8")

    for route in (
        "/api/v1/push/subscribe",
        "/api/v1/push/test",
        "/api/v1/push/fcm/register",
        "/api/v1/push/fcm/test",
    ):
        assert f"demoApiFetch(`\u0024{{API}}{route}`" in app

    auth_client = (REPOSITORY_ROOT / "frontend/src/authClient.ts").read_text(encoding="utf-8")
    assert "localDemoFetch" in helper
    assert "authenticatedFetch" not in helper
    assert 'path.includes("/api/v1/push/")' in local_service
    assert "Remote push registration is disabled in device-local mode" in local_service
    assert "X-Demo-Write-Token" not in auth_client
