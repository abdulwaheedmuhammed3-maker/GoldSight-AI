#!/usr/bin/env python3
"""Wire TradeSight's optional floating overlay into the generated Capacitor Android project."""
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android"
NATIVE = ROOT / "android-native"
JAVA = ANDROID / "app/src/main/java/com/tradesight/app"
MANIFEST = ANDROID / "app/src/main/AndroidManifest.xml"

if not ANDROID.exists() or not MANIFEST.exists():
    raise SystemExit("Generated Android project or manifest is missing.")
JAVA.mkdir(parents=True, exist_ok=True)
for name in ("TradeSightOverlayPlugin.java", "TradeSightOverlayService.java", "SecureCredentialsPlugin.java", "TradeSightBackgroundMonitorPlugin.java", "TradeSightBackgroundMonitorService.java"):
    shutil.copy2(NATIVE / name, JAVA / name)

activity = JAVA / "MainActivity.java"
if not activity.exists():
    matches = list((ANDROID / "app/src/main/java").rglob("MainActivity.java"))
    if not matches:
        raise SystemExit("Could not find Capacitor MainActivity.java")
    activity = matches[0]
src = activity.read_text(encoding="utf-8")
import_line = "import com.getcapacitor.BridgeActivity;"
class_line = "public class MainActivity extends BridgeActivity {"
if import_line not in src or class_line not in src:
    raise SystemExit("MainActivity does not match the expected Capacitor BridgeActivity structure.")
for plugin_name in ("TradeSightOverlayPlugin", "SecureCredentialsPlugin", "TradeSightBackgroundMonitorPlugin"):
    package_import = "import com.tradesight.app." + plugin_name + ";"
    if package_import not in src:
        src = src.replace(import_line, import_line + "\n" + package_import, 1)
    registration_line = "        registerPlugin(" + plugin_name + ".class);"
    if registration_line not in src:
        marker = "        super.onCreate(savedInstanceState);"
        if marker in src:
            src = src.replace(marker, registration_line + "\n" + marker, 1)
        else:
            method = """
    @Override
    public void onCreate(android.os.Bundle savedInstanceState) {
""" + registration_line + """
        super.onCreate(savedInstanceState);
    }
"""
            src = src.replace(class_line, class_line + method, 1)
activity.write_text(src, encoding="utf-8")

ET.register_namespace("android", "http://schemas.android.com/apk/res/android")
ns = "{http://schemas.android.com/apk/res/android}"
tree = ET.parse(MANIFEST)
root = tree.getroot()
permissions = {
    "android.permission.SYSTEM_ALERT_WINDOW",
    "android.permission.FOREGROUND_SERVICE",
    "android.permission.FOREGROUND_SERVICE_SPECIAL_USE",
    "android.permission.FOREGROUND_SERVICE_DATA_SYNC",
    "android.permission.POST_NOTIFICATIONS",
    "android.permission.WAKE_LOCK",
}
existing = {p.get(ns+"name") for p in root.findall("uses-permission")}
for permission in permissions - existing:
    ET.SubElement(root, "uses-permission", {ns+"name": permission})
app = root.find("application")
if app is None:
    raise SystemExit("Manifest application element missing.")

monitor_services = [s for s in app.findall("service") if s.get(ns+"name") == ".TradeSightBackgroundMonitorService"]
if not monitor_services:
    ET.SubElement(app, "service", {
        ns+"name": ".TradeSightBackgroundMonitorService",
        ns+"enabled": "true",
        ns+"exported": "false",
        ns+"foregroundServiceType": "dataSync",
    })

services = [s for s in app.findall("service") if s.get(ns+"name") == ".TradeSightOverlayService"]
if not services:
    service = ET.SubElement(app, "service", {
        ns+"name": ".TradeSightOverlayService",
        ns+"exported": "false",
        ns+"foregroundServiceType": "specialUse",
    })
    prop = ET.SubElement(service, "property", {
        ns+"name": "android.app.PROPERTY_SPECIAL_USE_FGS_SUBTYPE",
        ns+"value": "User-enabled floating trading information panel displayed over other apps.",
    })
tree.write(MANIFEST, encoding="utf-8", xml_declaration=True)
print("TradeSight overlay plugin, service and Android permissions configured.")
