package com.tradesight.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.IBinder;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.LinearLayout;
import android.widget.ImageView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

public class TradeSightOverlayService extends Service {
  public static final String ACTION_START = "com.tradesight.app.OVERLAY_START";
  public static final String ACTION_UPDATE = "com.tradesight.app.OVERLAY_UPDATE";
  public static final String ACTION_STOP = "com.tradesight.app.OVERLAY_STOP";

  private static final int NOTIFICATION_ID = 7312;
  private static final String CHANNEL_ID = "tradesight-account-hud";
  private static final String PREFS_NAME = "tradesight_account_hud";
  private static final int MINT = Color.rgb(113, 232, 190);
  private static final int MUTED = Color.rgb(157, 190, 177);
  private static final int WHITE = Color.rgb(238, 249, 243);
  private static final int LOSS = Color.rgb(255, 125, 145);

  private WindowManager wm;
  private View panel;
  private View bubble;
  private TextView balanceValueView;
  private TextView equityValueView;
  private TextView pnlValueView;
  private TextView tradeCountView;
  private LinearLayout tradesContainer;
  private WindowManager.LayoutParams params;

  private String balance = "—";
  private String equity = "—";
  private String activePnl = "—";
  private String activePnlValue = "";
  private String openTradesJson = "[]";
  private boolean panelEnabled;
  private boolean bubbleMode;

  private int dp(float value) {
    return (int) (value * getResources().getDisplayMetrics().density + 0.5f);
  }

  private GradientDrawable rounded(int color, int strokeColor, int radius) {
    GradientDrawable shape = new GradientDrawable();
    shape.setColor(color);
    shape.setCornerRadius(dp(radius));
    if (strokeColor != Color.TRANSPARENT) shape.setStroke(dp(1), strokeColor);
    return shape;
  }

  private TextView text(String value, int size, int color, boolean bold) {
    TextView view = new TextView(this);
    view.setText(value);
    view.setTextSize(size);
    view.setTextColor(color);
    if (bold) view.setTypeface(Typeface.DEFAULT, Typeface.BOLD);
    view.setIncludeFontPadding(false);
    return view;
  }

  private SharedPreferences preferences() {
    return getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
  }

  private void restoreSavedState() {
    SharedPreferences saved = preferences();
    balance = saved.getString("balance", "—");
    equity = saved.getString("equity", "—");
    activePnl = saved.getString("activePnl", "—");
    activePnlValue = saved.getString("activePnlValue", "");
    openTradesJson = saved.getString("openTrades", "[]");
    panelEnabled = saved.getBoolean("enabled", false);
    bubbleMode = saved.getBoolean("bubble_mode", false);
  }

  private void saveState() {
    preferences().edit()
      .putString("balance", balance)
      .putString("equity", equity)
      .putString("activePnl", activePnl)
      .putString("activePnlValue", activePnlValue)
      .putString("openTrades", openTradesJson)
      .putBoolean("enabled", panelEnabled)
      .putBoolean("bubble_mode", bubbleMode)
      .apply();
  }

  private void readPayload(Intent intent) {
    if (intent.hasExtra("balance")) balance = intent.getStringExtra("balance");
    if (intent.hasExtra("equity")) equity = intent.getStringExtra("equity");
    if (intent.hasExtra("activePnl")) activePnl = intent.getStringExtra("activePnl");
    if (intent.hasExtra("activePnlValue")) activePnlValue = intent.getStringExtra("activePnlValue");
    if (intent.hasExtra("openTrades")) openTradesJson = intent.getStringExtra("openTrades");
    if (balance == null || balance.trim().isEmpty()) balance = "—";
    if (equity == null || equity.trim().isEmpty()) equity = "—";
    if (activePnl == null || activePnl.trim().isEmpty()) activePnl = "—";
    if (openTradesJson == null || openTradesJson.trim().isEmpty()) openTradesJson = "[]";
    saveState();
  }

  private JSONArray openTrades() {
    try {
      return new JSONArray(openTradesJson);
    } catch (Exception ignored) {
      return new JSONArray();
    }
  }

  private int tradeCount() {
    return openTrades().length();
  }

  private String notificationText() {
    StringBuilder body = new StringBuilder();
    body.append("Balance ").append(balance)
      .append(" · Equity ").append(equity)
      .append("\nActive P/L ").append(activePnl)
      .append("\nOpen trades (").append(tradeCount()).append(")");

    JSONArray trades = openTrades();
    for (int i = 0; i < trades.length() && i < 3; i++) {
      JSONObject trade = trades.optJSONObject(i);
      if (trade == null) continue;
      body.append("\n")
        .append(trade.optString("symbol", "Unknown"))
        .append(" · ")
        .append(trade.optString("side", "—"))
        .append(" · ")
        .append(trade.optString("volume", "—"))
        .append(" · ")
        .append(trade.optString("pnlText", "—"));
    }
    return body.toString();
  }

  private void createNotificationChannel() {
    if (Build.VERSION.SDK_INT < 26) return;
    NotificationChannel channel = new NotificationChannel(
      CHANNEL_ID,
      "TradeSight Trading Account",
      NotificationManager.IMPORTANCE_LOW
    );
    channel.setDescription("Persistent balance, equity, active P/L and open trades.");
    channel.setShowBadge(false);
    channel.enableVibration(false);
    channel.setSound(null, null);
    getSystemService(NotificationManager.class).createNotificationChannel(channel);
  }

  private Notification buildNotification() {
    Intent launchIntent = getPackageManager().getLaunchIntentForPackage(getPackageName());
    PendingIntent contentIntent = null;
    if (launchIntent != null) {
      launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
      contentIntent = PendingIntent.getActivity(
        this,
        7313,
        launchIntent,
        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
      );
    }

    Notification.Builder builder = Build.VERSION.SDK_INT >= 26
      ? new Notification.Builder(this, CHANNEL_ID)
      : new Notification.Builder(this);

    builder
      .setSmallIcon(android.R.drawable.ic_menu_info_details)
      .setContentTitle("Trading Account")
      .setContentText("Balance " + balance + " · Equity " + equity + " · Active P/L " + activePnl + " · Open trades " + tradeCount())
      .setStyle(new Notification.BigTextStyle().bigText(notificationText()))
      .setContentIntent(contentIntent)
      .setOnlyAlertOnce(true)
      .setOngoing(true)
      .setAutoCancel(false)
      .setVisibility(Notification.VISIBILITY_PRIVATE);

    Notification notification = builder.build();
    notification.flags |= Notification.FLAG_ONGOING_EVENT | Notification.FLAG_NO_CLEAR;
    return notification;
  }

  private void refreshNotification() {
    NotificationManager manager = getSystemService(NotificationManager.class);
    if (manager != null) manager.notify(NOTIFICATION_ID, buildNotification());
  }

  @Override public void onCreate() {
    super.onCreate();
    wm = (WindowManager) getSystemService(WINDOW_SERVICE);
    restoreSavedState();
    createNotificationChannel();
    startForeground(NOTIFICATION_ID, buildNotification());
  }

  @Override public int onStartCommand(Intent intent, int flags, int startId) {
    if (intent == null) {
      if (panelEnabled) {
        if (bubbleMode) showBubble();
        else showPanel();
        refreshNotification();
      } else {
        stopSelf(startId);
        return START_NOT_STICKY;
      }
      return START_STICKY;
    }

    if (ACTION_STOP.equals(intent.getAction())) {
      panelEnabled = false;
      saveState();
      stopSelf(startId);
      return START_NOT_STICKY;
    }

    readPayload(intent);
    if (ACTION_START.equals(intent.getAction())) {
      panelEnabled = true;
      saveState();
      if (bubbleMode) showBubble();
      else showPanel();
    } else if (ACTION_UPDATE.equals(intent.getAction())) {
      // Updates also restore the chosen expanded/bubble presentation after a service restart.
      panelEnabled = true;
      saveState();
      if (bubbleMode) showBubble();
      else showPanel();
    }

    refreshNotification();
    return START_STICKY;
  }

  private void addSeparator(LinearLayout parent, int topMargin, int bottomMargin) {
    View divider = new View(this);
    divider.setBackgroundColor(Color.rgb(45, 78, 66));
    LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
      LinearLayout.LayoutParams.MATCH_PARENT, dp(1)
    );
    lp.topMargin = dp(topMargin);
    lp.bottomMargin = dp(bottomMargin);
    parent.addView(divider, lp);
  }

  private TextView addMetricRow(LinearLayout parent, String label, String value, boolean pnlRow) {
    LinearLayout row = new LinearLayout(this);
    row.setGravity(Gravity.CENTER_VERTICAL);
    row.setOrientation(LinearLayout.HORIZONTAL);
    row.setPadding(0, dp(4), 0, dp(4));

    TextView name = text(label, 9, MUTED, true);
    name.setLetterSpacing(0.07f);
    row.addView(name, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));

    TextView amount = text(value, 13, WHITE, true);
    amount.setGravity(Gravity.RIGHT | Gravity.CENTER_VERTICAL);
    amount.setMaxLines(1);
    amount.setEllipsize(TextUtils.TruncateAt.END);
    if (pnlRow) {
      Double numeric = parseNumber(activePnlValue);
      amount.setTextColor(numeric == null ? MUTED : numeric >= 0 ? MINT : LOSS);
    }
    row.addView(amount, new LinearLayout.LayoutParams(dp(154), LinearLayout.LayoutParams.WRAP_CONTENT));
    parent.addView(row, new LinearLayout.LayoutParams(
      LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
    ));

    if ("BALANCE".equals(label)) balanceValueView = amount;
    if ("EQUITY".equals(label)) equityValueView = amount;
    if ("ACTIVE P/L".equals(label)) pnlValueView = amount;
    return amount;
  }

  private Double parseNumber(String value) {
    try {
      if (value == null || value.trim().isEmpty()) return null;
      return Double.parseDouble(value.trim());
    } catch (Exception ignored) {
      return null;
    }
  }

  private void addTradeRow(JSONObject trade) {
    LinearLayout row = new LinearLayout(this);
    row.setGravity(Gravity.CENTER_VERTICAL);
    row.setOrientation(LinearLayout.HORIZONTAL);
    row.setPadding(0, dp(4), 0, dp(4));

    String symbol = trade.optString("symbol", "Unknown");
    String side = trade.optString("side", "—");
    String volume = trade.optString("volume", "—");
    TextView details = text(symbol + " · " + side + " · " + volume, 10, WHITE, true);
    details.setMaxLines(1);
    details.setEllipsize(TextUtils.TruncateAt.END);
    row.addView(details, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));

    TextView pnl = text(trade.optString("pnlText", "—"), 10, MUTED, true);
    Double pnlNumber = trade.has("pnlValue") && !trade.isNull("pnlValue")
      ? trade.optDouble("pnlValue") : null;
    if (pnlNumber != null) pnl.setTextColor(pnlNumber >= 0 ? MINT : LOSS);
    pnl.setGravity(Gravity.RIGHT | Gravity.CENTER_VERTICAL);
    pnl.setMaxLines(1);
    pnl.setEllipsize(TextUtils.TruncateAt.END);
    row.addView(pnl, new LinearLayout.LayoutParams(dp(104), LinearLayout.LayoutParams.WRAP_CONTENT));
    tradesContainer.addView(row, new LinearLayout.LayoutParams(
      LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
    ));
  }

  private void render() {
    if (panel == null) return;
    if (balanceValueView != null) balanceValueView.setText(balance);
    if (equityValueView != null) equityValueView.setText(equity);
    if (pnlValueView != null) {
      pnlValueView.setText(activePnl);
      Double numeric = parseNumber(activePnlValue);
      pnlValueView.setTextColor(numeric == null ? MUTED : numeric >= 0 ? MINT : LOSS);
    }

    JSONArray trades = openTrades();
    if (tradeCountView != null) tradeCountView.setText("OPEN TRADES · " + trades.length());
    if (tradesContainer != null) {
      tradesContainer.removeAllViews();
      if (trades.length() == 0) {
        TextView empty = text("No open trades", 10, MUTED, false);
        empty.setPadding(0, dp(3), 0, dp(2));
        tradesContainer.addView(empty);
      } else {
        for (int i = 0; i < trades.length() && i < 3; i++) {
          JSONObject trade = trades.optJSONObject(i);
          if (trade != null) addTradeRow(trade);
        }
      }
    }
    refreshNotification();
  }

  private void showPanel() {
    bubbleMode = false;
    saveState();
    if (bubble != null) {
      try { wm.removeView(bubble); } catch (Exception ignored) {}
      bubble = null;
    }
    if (panel != null) {
      render();
      return;
    }

    balanceValueView = null;
    equityValueView = null;
    pnlValueView = null;
    tradeCountView = null;
    tradesContainer = null;

    LinearLayout card = new LinearLayout(this);
    card.setOrientation(LinearLayout.VERTICAL);
    card.setPadding(dp(12), dp(10), dp(12), dp(11));
    card.setBackground(rounded(Color.rgb(11, 35, 29), Color.rgb(48, 91, 72), 16));
    card.setElevation(dp(10));

    LinearLayout header = new LinearLayout(this);
    header.setGravity(Gravity.CENTER_VERTICAL);
    header.setPadding(dp(1), dp(2), dp(1), dp(5));
    TextView brand = text("TRADING ACCOUNT", 11, MINT, true);
    brand.setLetterSpacing(0.1f);
    header.addView(brand, new LinearLayout.LayoutParams(
      0, dp(28), 1
    ));

    TextView minimize = text("−", 21, WHITE, false);
    minimize.setGravity(Gravity.CENTER);
    minimize.setBackground(rounded(Color.rgb(24, 59, 47), Color.rgb(55, 103, 81), 9));
    minimize.setContentDescription("Minimize floating panel to bubble");
    minimize.setClickable(true);
    minimize.setFocusable(true);
    header.addView(minimize, new LinearLayout.LayoutParams(dp(30), dp(28)));
    minimize.setOnClickListener(v -> {
      bubbleMode = true;
      saveState();
      showBubble();
    });
    card.addView(header);

    addSeparator(card, 4, 4);
    addMetricRow(card, "BALANCE", balance, false);
    addMetricRow(card, "EQUITY", equity, false);
    addMetricRow(card, "ACTIVE P/L", activePnl, true);
    addSeparator(card, 6, 5);

    tradeCountView = text("OPEN TRADES · 0", 9, MUTED, true);
    tradeCountView.setLetterSpacing(0.08f);
    card.addView(tradeCountView);
    tradesContainer = new LinearLayout(this);
    tradesContainer.setOrientation(LinearLayout.VERTICAL);
    LinearLayout.LayoutParams tradesParams = new LinearLayout.LayoutParams(
      LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
    );
    tradesParams.topMargin = dp(3);
    card.addView(tradesContainer, tradesParams);

    panel = card;
    render();

    int type = Build.VERSION.SDK_INT >= 26
      ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
      : WindowManager.LayoutParams.TYPE_PHONE;
    int availableWidth = getResources().getDisplayMetrics().widthPixels - dp(24);
    int panelWidth = Math.min(dp(270), Math.max(dp(200), availableWidth));
    if (params == null) {
      params = new WindowManager.LayoutParams(
        panelWidth, WindowManager.LayoutParams.WRAP_CONTENT, type,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT
      );
      params.gravity = Gravity.TOP | Gravity.END;
      params.x = dp(10);
      params.y = dp(138);
    } else {
      params.width = panelWidth;
      params.height = WindowManager.LayoutParams.WRAP_CONTENT;
    }

    // Drag only from the header, leaving the compact account rows easy to read.
    brand.setOnTouchListener(new View.OnTouchListener() {
      int startX, startY;
      float touchX, touchY;
      public boolean onTouch(View view, MotionEvent event) {
        if (event.getAction() == MotionEvent.ACTION_DOWN) {
          startX = params.x;
          startY = params.y;
          touchX = event.getRawX();
          touchY = event.getRawY();
          return true;
        }
        if (event.getAction() == MotionEvent.ACTION_MOVE) {
          params.x = startX + (int) (touchX - event.getRawX());
          params.y = startY + (int) (event.getRawY() - touchY);
          try { wm.updateViewLayout(panel, params); } catch (Exception ignored) {}
          return true;
        }
        return event.getAction() == MotionEvent.ACTION_UP
          || event.getAction() == MotionEvent.ACTION_CANCEL;
      }
    });

    try {
      wm.addView(panel, params);
    } catch (Exception e) {
      panel = null;
      panelEnabled = false;
      saveState();
      stopSelf();
    }
  }

  private void showBubble() {
    if (panel != null) {
      try { wm.removeView(panel); } catch (Exception ignored) {}
      panel = null;
    }
    balanceValueView = null;
    equityValueView = null;
    pnlValueView = null;
    tradeCountView = null;
    tradesContainer = null;

    if (bubble != null) {
      Double numeric = parseNumber(activePnlValue);
      int bubbleColor = numeric == null || numeric >= 0
        ? Color.rgb(17, 66, 50) : Color.rgb(82, 34, 45);
      bubble.setBackground(rounded(bubbleColor, Color.rgb(77, 154, 116), 28));
      return;
    }

    // Use the real TradeSight brand mark, not text initials. prepare-android.py
    // generates this transparent launcher foreground from tradesight-app-icon-512.png.
    ImageView chip = new ImageView(this);
    chip.setImageResource(R.mipmap.ic_launcher_foreground);
    chip.setScaleType(ImageView.ScaleType.FIT_CENTER);
    chip.setBackground(rounded(Color.rgb(17, 66, 50), Color.rgb(77, 154, 116), 28));
    chip.setElevation(dp(9));
    chip.setContentDescription("TradeSight trading account bubble. Tap to expand.");
    bubble = chip;

    int type = Build.VERSION.SDK_INT >= 26
      ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
      : WindowManager.LayoutParams.TYPE_PHONE;
    if (params == null) {
      params = new WindowManager.LayoutParams(
        dp(50), dp(50), type,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT
      );
      params.gravity = Gravity.TOP | Gravity.END;
      params.x = dp(10);
      params.y = dp(138);
    } else {
      params.width = dp(50);
      params.height = dp(50);
    }

    chip.setOnTouchListener(new View.OnTouchListener() {
      int startX, startY;
      float touchX, touchY;
      boolean dragged;

      public boolean onTouch(View view, MotionEvent event) {
        if (event.getAction() == MotionEvent.ACTION_DOWN) {
          startX = params.x;
          startY = params.y;
          touchX = event.getRawX();
          touchY = event.getRawY();
          dragged = false;
          return true;
        }
        if (event.getAction() == MotionEvent.ACTION_MOVE) {
          int dx = (int) (touchX - event.getRawX());
          int dy = (int) (event.getRawY() - touchY);
          if (Math.abs(dx) > dp(5) || Math.abs(dy) > dp(5)) dragged = true;
          if (dragged) {
            params.x = startX + dx;
            params.y = startY + dy;
            try { wm.updateViewLayout(bubble, params); } catch (Exception ignored) {}
          }
          return true;
        }
        if (event.getAction() == MotionEvent.ACTION_UP) {
          if (!dragged) showPanel();
          return true;
        }
        return event.getAction() == MotionEvent.ACTION_CANCEL;
      }
    });

    try {
      wm.addView(bubble, params);
    } catch (Exception e) {
      bubble = null;
      panelEnabled = false;
      saveState();
      stopSelf();
    }
  }

  @Override public void onDestroy() {
    if (bubble != null) {
      try { wm.removeView(bubble); } catch (Exception ignored) {}
      bubble = null;
    }
    if (panel != null) {
      try { wm.removeView(panel); } catch (Exception ignored) {}
      panel = null;
    }
    panelEnabled = false;
    saveState();
    stopForeground(true);
    NotificationManager manager = getSystemService(NotificationManager.class);
    if (manager != null) manager.cancel(NOTIFICATION_ID);
    super.onDestroy();
  }

  @Override public IBinder onBind(Intent intent) {
    return null;
  }
}
