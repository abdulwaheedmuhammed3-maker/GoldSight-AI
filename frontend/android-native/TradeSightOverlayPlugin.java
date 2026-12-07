package com.tradesight.app;

import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import com.getcapacitor.*;
import com.getcapacitor.annotation.*;

@CapacitorPlugin(name = "TradeSightOverlay")
public class TradeSightOverlayPlugin extends Plugin {
  private void putTradingAccountPayload(PluginCall call, Intent intent) {
    intent.putExtra("balance", call.getString("balance", "—"));
    intent.putExtra("equity", call.getString("equity", "—"));
    intent.putExtra("activePnl", call.getString("activePnl", "—"));
    intent.putExtra("activePnlValue", call.getString("activePnlValue", ""));
    intent.putExtra("openTrades", call.getString("openTrades", "[]"));
  }

  private void startOrUpdate(Intent intent) {
    if (Build.VERSION.SDK_INT >= 26) getContext().startForegroundService(intent);
    else getContext().startService(intent);
  }

  @PluginMethod public void checkPermission(PluginCall call) {
    JSObject out = new JSObject();
    out.put("granted", Build.VERSION.SDK_INT < 23 || Settings.canDrawOverlays(getContext()));
    call.resolve(out);
  }

  @PluginMethod public void requestPermission(PluginCall call) {
    if (Build.VERSION.SDK_INT >= 23 && !Settings.canDrawOverlays(getContext())) {
      Intent intent = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
        Uri.parse("package:" + getContext().getPackageName()));
      getActivity().startActivity(intent);
    }
    call.resolve();
  }

  @PluginMethod public void start(PluginCall call) {
    if (Build.VERSION.SDK_INT >= 23 && !Settings.canDrawOverlays(getContext())) {
      call.reject("Allow Display over other apps first.");
      return;
    }
    Intent intent = new Intent(getContext(), TradeSightOverlayService.class);
    intent.setAction(TradeSightOverlayService.ACTION_START);
    putTradingAccountPayload(call, intent);
    startOrUpdate(intent);
    call.resolve();
  }

  @PluginMethod public void update(PluginCall call) {
    Intent intent = new Intent(getContext(), TradeSightOverlayService.class);
    intent.setAction(TradeSightOverlayService.ACTION_UPDATE);
    putTradingAccountPayload(call, intent);
    startOrUpdate(intent);
    call.resolve();
  }

  @PluginMethod public void stop(PluginCall call) {
    Intent intent = new Intent(getContext(), TradeSightOverlayService.class);
    intent.setAction(TradeSightOverlayService.ACTION_STOP);
    getContext().startService(intent);
    call.resolve();
  }
}
