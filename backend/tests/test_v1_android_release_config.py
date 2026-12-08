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
