package com.eink.monitor;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import android.content.pm.ActivityInfo;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.Typeface;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowManager;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {

    private static final String TAG = "EinkMonitor";
    private static final String PREFS = "eink_monitor_prefs";
    private static final String KEY_SERVER = "server_url";
    private static final String KEY_MODE = "eink_mode";
    private static final String KEY_CONTRAST = "eink_contrast";
    private static final String KEY_AUTO_FULL = "auto_full_every";
    private static final String KEY_TOUCH_MODE = "touch_mode";
    private static final String KEY_HIDE_SYS_BAR = "hide_system_bar";
    private static final String KEY_PALM_REJECT = "palm_reject_stylus_only";
    private static final String KEY_TAP_ZONES = "tap_zones_enabled";
    private static final String DEFAULT_SERVER = "http://192.168.1.100:18770";
    private static final int DISCOVERY_PORT = 18771;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService cmdExecutor = Executors.newSingleThreadExecutor();
    private final InputStreamClient inputClient = new InputStreamClient();

    private volatile String serverUrl = DEFAULT_SERVER;
    private volatile String displayMode = "paging"; // paging | smart | a2 | comic
    private volatile int contrastLevel = 1;         // 0=std, 1=bold, 2=extra-dark
    private volatile int autoFullEvery = 8;         // hardware GC16 full refresh every N page updates
    private volatile String touchMode = "read";     // read (tap+longpress+swipe90%+stylus-drag) | drag | lock
    private volatile boolean hideSystemBar = true;
    private volatile boolean palmRejectStylusOnly = false;
    private volatile boolean tapZonesEnabled = false;

    // Synced remote host config cache
    private volatile double hostPageRatio = 0.90;
    private volatile String hostPageMethod = "wheel";
    private volatile boolean hostOverlapGuide = true;
    private volatile boolean hostWheelToPage = true;
    private volatile String hostCursorMode = "settle"; // settle | off | live
    private volatile boolean hostRestoreCursor = true;

    private volatile boolean running = false;
    private volatile boolean discoveryRunning = false;
    private volatile boolean forceFullNext = true;
    private volatile boolean forceHardwareFullNext = false;
    private volatile int currentSeq = 0;
    private volatile boolean connectedOnce = false;

    private int serverWidth = 824;
    private int serverHeight = 1200;
    private int currentOrientation = ActivityInfo.SCREEN_ORIENTATION_PORTRAIT;
    private int majorFrameCounter = 0;

    private MonitorView monitorView;
    private TextView menuPill;
    private View wipeOverlay;
    private TopSirHardware hw;
    private WifiManager.WifiLock wifiLock;

    private Thread pollThread;
    private Thread discoveryThread;
    private volatile HttpURLConnection activePollConn;
    private volatile DatagramSocket discoverySocket;

    private static class DiscoveredHost {
        String name;
        String os;
        String ip;
        int port;
        int width;
        int height;
        String display;
        long lastSeen;

        String url() {
            return "http://" + ip + ":" + port;
        }
    }

    private final Map<String, DiscoveredHost> discoveredHosts = new LinkedHashMap<String, DiscoveredHost>();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        System.setProperty("http.keepAlive", "true");
        System.setProperty("http.maxConnections", "8");

        requestWindowFeature(Window.FEATURE_NO_TITLE);
        getWindow().setFlags(
                WindowManager.LayoutParams.FLAG_FULLSCREEN,
                WindowManager.LayoutParams.FLAG_FULLSCREEN);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        hw = new TopSirHardware();
        Log.i(TAG, "TopSirHardware: " + hw.getHardwareSummary());

        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        serverUrl = sp.getString(KEY_SERVER, DEFAULT_SERVER);
        displayMode = sp.getString(KEY_MODE, "paging");
        contrastLevel = sp.getInt(KEY_CONTRAST, 1);
        autoFullEvery = sp.getInt(KEY_AUTO_FULL, 8);
        touchMode = sp.getString(KEY_TOUCH_MODE, "read");
        hideSystemBar = sp.getBoolean(KEY_HIDE_SYS_BAR, true);
        palmRejectStylusOnly = sp.getBoolean(KEY_PALM_REJECT, false);
        tapZonesEnabled = sp.getBoolean(KEY_TAP_ZONES, false);

        setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);

        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.WHITE);

        monitorView = new MonitorView(this);
        root.addView(monitorView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // Discreet bottom-right corner menu button
        menuPill = new TextView(this);
        menuPill.setText("≡");
        menuPill.setTextColor(Color.BLACK);
        menuPill.setTextSize(18);
        menuPill.setTypeface(Typeface.DEFAULT_BOLD);
        menuPill.setGravity(Gravity.CENTER);
        menuPill.setBackgroundColor(Color.WHITE);
        menuPill.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showMainMenu(); }
        });
        FrameLayout.LayoutParams pillLp = new FrameLayout.LayoutParams(dp(38), dp(38));
        pillLp.gravity = Gravity.BOTTOM | Gravity.RIGHT;
        pillLp.setMargins(0, 0, dp(6), dp(6));
        root.addView(menuPill, pillLp);

        wipeOverlay = new View(this);
        wipeOverlay.setBackgroundColor(Color.BLACK);
        wipeOverlay.setVisibility(View.GONE);
        root.addView(wipeOverlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        setContentView(root);
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density + 0.5f);
    }

    private void savePrefs() {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                .putString(KEY_SERVER, serverUrl)
                .putString(KEY_MODE, displayMode)
                .putInt(KEY_CONTRAST, contrastLevel)
                .putInt(KEY_AUTO_FULL, autoFullEvery)
                .putString(KEY_TOUCH_MODE, touchMode)
                .putBoolean(KEY_HIDE_SYS_BAR, hideSystemBar)
                .putBoolean(KEY_PALM_REJECT, palmRejectStylusOnly)
                .putBoolean(KEY_TAP_ZONES, tapZonesEnabled)
                .commit();
    }

    @Override
    protected void onResume() {
        super.onResume();
        TopSirHardware.setSystemStatusBarHidden(this, hideSystemBar);
        ensureWifiActive();
        if (hw != null) {
            hw.setHardwareA2Locked(monitorView, false);
        }
        inputClient.start();
        startPolling();
        startDiscovery();
        syncHostConfigAsync();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (monitorView != null) {
            monitorView.cancelPendingCallbacks();
        }
        stopPolling();
        stopDiscovery();
        inputClient.stop();
        if (hw != null) {
            hw.setHardwareA2Locked(monitorView, false);
        }
        TopSirHardware.setSystemStatusBarHidden(this, false);
        releaseWifiLock();
    }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        if (monitorView != null) {
            monitorView.cancelPendingCallbacks();
        }
        stopPolling();
        stopDiscovery();
        inputClient.stop();
        if (hw != null) {
            hw.setHardwareA2Locked(monitorView, false);
        }
        TopSirHardware.setSystemStatusBarHidden(this, false);
        releaseWifiLock();
        cmdExecutor.shutdownNow();
    }

    private void ensureWifiActive() {
        try {
            WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wm != null) {
                if (!wm.isWifiEnabled()) wm.setWifiEnabled(true);
                if (wifiLock == null) {
                    wifiLock = wm.createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "EinkMonitor");
                    wifiLock.setReferenceCounted(false);
                }
                if (!wifiLock.isHeld()) wifiLock.acquire();
            }
        } catch (Exception ignored) {}
    }

    private void releaseWifiLock() {
        try {
            if (wifiLock != null && wifiLock.isHeld()) wifiLock.release();
        } catch (Exception ignored) {}
    }

    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (TopSirHardware.isPagePrevKey(keyCode)) {
            sendPageTurn("prev");
            return true;
        }
        if (TopSirHardware.isPageNextKey(keyCode)) {
            sendPageTurn("next");
            return true;
        }
        if (keyCode == TopSirHardware.KEYCODE_HANVON_SCRIBBLER) {
            return true;
        }
        if (keyCode == TopSirHardware.KEYCODE_HANVON_ERASER) {
            if (event == null || event.getRepeatCount() == 0) {
                triggerHardwareFullRefresh(false);
            }
            return true;
        }
        if (keyCode == KeyEvent.KEYCODE_MENU || keyCode == KeyEvent.KEYCODE_BACK) {
            showMainMenu();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    public boolean onKeyUp(int keyCode, KeyEvent event) {
        if (TopSirHardware.isPagePrevKey(keyCode)
                || TopSirHardware.isPageNextKey(keyCode)
                || keyCode == TopSirHardware.KEYCODE_HANVON_SCRIBBLER
                || keyCode == TopSirHardware.KEYCODE_HANVON_ERASER) {
            return true;
        }
        return super.onKeyUp(keyCode, event);
    }

    // -----------------------------------------------------------------------
    // Zero-Config UDP LAN Discovery (Auto-detects Windows & M1 Mac)
    // -----------------------------------------------------------------------
    private void startDiscovery() {
        if (discoveryThread != null) return;
        discoveryRunning = true;
        discoveryThread = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    DatagramSocket sock = new DatagramSocket(null);
                    sock.setReuseAddress(true);
                    sock.setBroadcast(true);
                    sock.bind(new InetSocketAddress(DISCOVERY_PORT));
                    sock.setSoTimeout(3000);
                    discoverySocket = sock;
                    byte[] buf = new byte[2048];
                    while (discoveryRunning) {
                        try {
                            DatagramPacket pkt = new DatagramPacket(buf, buf.length);
                            sock.receive(pkt);
                            String s = new String(pkt.getData(), 0, pkt.getLength(), "UTF-8");
                            JSONObject jo = new JSONObject(s);
                            if (!"eink-monitor".equals(jo.optString("service"))) continue;
                            DiscoveredHost h = new DiscoveredHost();
                            h.name = jo.optString("name", "PC");
                            h.os = jo.optString("os", "");
                            h.ip = jo.optString("ip", pkt.getAddress().getHostAddress());
                            h.port = jo.optInt("port", 18770);
                            h.width = jo.optInt("width", 824);
                            h.height = jo.optInt("height", 1200);
                            h.display = jo.optString("display", "");
                            h.lastSeen = System.currentTimeMillis();

                            boolean shouldAutoConnect = false;
                            synchronized (discoveredHosts) {
                                discoveredHosts.put(h.url(), h);
                                if (!connectedOnce && !h.url().equals(serverUrl)) {
                                    shouldAutoConnect = true;
                                }
                            }
                            if (shouldAutoConnect) {
                                serverUrl = h.url();
                                savePrefs();
                                inputClient.reconnect();
                                requestFullRefresh();
                                syncHostConfigAsync();
                            }
                        } catch (Exception ignored) {}
                    }
                } catch (Exception e) {
                    Log.w(TAG, "UDP discovery error: " + e);
                } finally {
                    if (discoverySocket != null) {
                        try { discoverySocket.close(); } catch (Exception ignored) {}
                        discoverySocket = null;
                    }
                }
            }
        }, "EinkMonitorDiscovery");
        discoveryThread.start();
    }

    private void stopDiscovery() {
        discoveryRunning = false;
        DatagramSocket s = discoverySocket;
        if (s != null) { try { s.close(); } catch (Exception ignored) {} }
        if (discoveryThread != null) {
            discoveryThread.interrupt();
            discoveryThread = null;
        }
    }

    // -----------------------------------------------------------------------
    // HTTP Frame Poller (Android 4.0.4 Keep-Alive Clean Reuse)
    // -----------------------------------------------------------------------
    private void startPolling() {
        if (running) return;
        running = true;
        forceFullNext = true;
        currentSeq = 0;
        pollThread = new Thread(new Runnable() {
            @Override public void run() {
                while (running) {
                    HttpURLConnection conn = null;
                    boolean needDisconnect = false;
                    try {
                        boolean full = forceFullNext || currentSeq == 0;
                        String urlStr = serverUrl + "/frame?since=" + (full ? 0 : currentSeq)
                                + "&mode=" + displayMode
                                + "&contrast=" + contrastLevel
                                + (full ? "&full=1" : "");
                        conn = (HttpURLConnection) new URL(urlStr).openConnection();
                        activePollConn = conn;
                        conn.setConnectTimeout(4000);
                        conn.setReadTimeout(20000);
                        conn.setRequestMethod("GET");
                        conn.setUseCaches(false);
                        int code = conn.getResponseCode();
                        if (code == 204) {
                            drainAndClose(conn, false);
                            continue;
                        }
                        if (code == 200) {
                            connectedOnce = true;
                            String seqH = conn.getHeaderField("X-Seq");
                            String rectH = conn.getHeaderField("X-Rect");
                            String scrH = conn.getHeaderField("X-Screen");
                            final String waveH = conn.getHeaderField("X-Wave");

                            InputStream is = conn.getInputStream();
                            ByteArrayOutputStream bos = new ByteArrayOutputStream(32768);
                            byte[] buf = new byte[16384];
                            int n;
                            while ((n = is.read(buf)) != -1) bos.write(buf, 0, n);
                            is.close();
                            byte[] png = bos.toByteArray();

                            int sw = serverWidth, sh = serverHeight;
                            if (scrH != null) {
                                String[] sp = scrH.split(",");
                                if (sp.length == 2) {
                                    sw = Integer.parseInt(sp[0].trim());
                                    sh = Integer.parseInt(sp[1].trim());
                                }
                            }
                            int rx = 0, ry = 0, rw = sw, rh = sh;
                            if (rectH != null) {
                                String[] rp = rectH.split(",");
                                if (rp.length == 4) {
                                    rx = Integer.parseInt(rp[0].trim());
                                    ry = Integer.parseInt(rp[1].trim());
                                    rw = Integer.parseInt(rp[2].trim());
                                    rh = Integer.parseInt(rp[3].trim());
                                }
                            }
                            if (seqH != null) currentSeq = Integer.parseInt(seqH.trim());
                            forceFullNext = false;
                            serverWidth = sw;
                            serverHeight = sh;

                            final int desiredOrient = (sw > sh)
                                    ? ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE
                                    : ActivityInfo.SCREEN_ORIENTATION_PORTRAIT;
                            if (desiredOrient != currentOrientation) {
                                currentOrientation = desiredOrient;
                                mainHandler.post(new Runnable() {
                                    @Override public void run() { setRequestedOrientation(desiredOrient); }
                                });
                            }

                            BitmapFactory.Options opts = new BitmapFactory.Options();
                            opts.inPreferredConfig = Bitmap.Config.RGB_565;
                            Bitmap patch = BitmapFactory.decodeByteArray(png, 0, png.length, opts);
                            if (patch != null) {
                                final boolean isMajor = (long) rw * rh >= (long) sw * sh / 3;
                                monitorView.applyPatch(patch, sw, sh, rx, ry, rw, rh, waveH, isMajor);
                            }
                        } else {
                            drainAndClose(conn, code >= 400);
                            monitorView.setStatus("副屏主机返回 HTTP " + code + "\n" + serverUrl + "\n双指轻点或点右下角 ≡ 切换主机");
                            Thread.sleep(1500);
                        }
                    } catch (Exception e) {
                        needDisconnect = true;
                        if (running) {
                            connectedOnce = false;
                            monitorView.setStatus("正在搜索局域网 Windows / Mac 副屏主机...\n当前地址: " + serverUrl + "\n双指轻点或点右下角 ≡ 选择主机");
                            try { Thread.sleep(1500); } catch (InterruptedException ignored) {}
                        }
                    } finally {
                        activePollConn = null;
                        if (needDisconnect && conn != null) {
                            try { conn.disconnect(); } catch (Exception ignored) {}
                        }
                    }
                }
            }
        }, "EinkMonitorPoller");
        pollThread.start();
    }

    private static void drainAndClose(HttpURLConnection conn, boolean errorFirst) {
        if (conn == null) return;
        InputStream s = null;
        try {
            s = errorFirst ? conn.getErrorStream() : conn.getInputStream();
        } catch (Exception ignored) {}
        if (s == null) {
            try {
                s = errorFirst ? conn.getInputStream() : conn.getErrorStream();
            } catch (Exception ignored) {}
        }
        if (s != null) {
            try {
                byte[] tmp = new byte[1024];
                while (s.read(tmp) != -1) {
                    // Drain response body so Android 4.0.4 Keep-Alive pool can reuse socket
                }
            } catch (Exception ignored) {
            } finally {
                try { s.close(); } catch (Exception ignored) {}
            }
        }
    }

    private void stopPolling() {
        running = false;
        HttpURLConnection c = activePollConn;
        if (c != null) { try { c.disconnect(); } catch (Exception ignored) {} }
        if (pollThread != null) {
            pollThread.interrupt();
            pollThread = null;
        }
    }

    private void requestFullRefresh() {
        forceFullNext = true;
        currentSeq = 0;
        cmdExecutor.execute(new Runnable() {
            @Override public void run() {
                try {
                    HttpURLConnection c = activePollConn;
                    if (c != null) c.disconnect();
                } catch (Exception ignored) {}
            }
        });
    }

    private void triggerHardwareFullRefresh(boolean reload) {
        majorFrameCounter = 0;
        if (hw != null && hw.isEpdAvailable()) {
            hw.setHardwareA2Locked(monitorView, false);
            if (reload) {
                forceHardwareFullNext = true;
                requestFullRefresh();
            } else {
                hw.performFullGc16Refresh(monitorView);
            }
        } else {
            wipeOverlay.setBackgroundColor(Color.BLACK);
            wipeOverlay.setVisibility(View.VISIBLE);
            mainHandler.postDelayed(new Runnable() {
                @Override public void run() {
                    wipeOverlay.setBackgroundColor(Color.WHITE);
                    mainHandler.postDelayed(new Runnable() {
                        @Override public void run() {
                            wipeOverlay.setVisibility(View.GONE);
                            requestFullRefresh();
                        }
                    }, 150);
                }
            }, 150);
        }
    }

    private void sendPageTurn(String dir) {
        postJson("/page", "{\"dir\":\"" + dir + "\"}");
    }

    private void sendTouchCritical(String body, boolean clearPendingMove) {
        inputClient.enqueueCritical(body, clearPendingMove);
    }

    private void sendTouchMove(String body) {
        inputClient.enqueueMove(body);
    }

    private boolean postTouchFallback(String body) {
        HttpURLConnection conn = null;
        boolean needDisconnect = false;
        try {
            byte[] data = body.getBytes("UTF-8");
            conn = (HttpURLConnection) new URL(serverUrl + "/touch").openConnection();
            conn.setConnectTimeout(3000);
            conn.setReadTimeout(4000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            conn.setFixedLengthStreamingMode(data.length);
            OutputStream os = conn.getOutputStream();
            os.write(data);
            os.flush();
            os.close();
            int code = conn.getResponseCode();
            drainAndClose(conn, code >= 400);
            return (code >= 200 && code < 300);
        } catch (Exception e) {
            needDisconnect = true;
            return false;
        } finally {
            if (needDisconnect && conn != null) {
                try { conn.disconnect(); } catch (Exception ignored) {}
            }
        }
    }

    private void postJson(final String path, final String body) {
        cmdExecutor.execute(new Runnable() {
            @Override public void run() {
                HttpURLConnection conn = null;
                boolean needDisconnect = false;
                try {
                    byte[] data = body.getBytes("UTF-8");
                    conn = (HttpURLConnection) new URL(serverUrl + path).openConnection();
                    conn.setConnectTimeout(3000);
                    conn.setReadTimeout(4000);
                    conn.setRequestMethod("POST");
                    conn.setDoOutput(true);
                    conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    conn.setFixedLengthStreamingMode(data.length);
                    OutputStream os = conn.getOutputStream();
                    os.write(data);
                    os.flush();
                    os.close();
                    int code = conn.getResponseCode();
                    drainAndClose(conn, code >= 400);
                } catch (Exception ignored) {
                    needDisconnect = true;
                } finally {
                    if (needDisconnect && conn != null) {
                        try { conn.disconnect(); } catch (Exception ignored) {}
                    }
                }
            }
        });
    }

    // -----------------------------------------------------------------------
    // Persistent TCP_NODELAY NDJSON Input Stream + Move Conflation + /touch Fallback
    // -----------------------------------------------------------------------
    private class InputStreamClient {
        private static final int MAX_CRITICAL_QUEUE = 64;

        private final Object lock = new Object();
        private final ArrayDeque<String> criticalQueue = new ArrayDeque<String>();
        private String pendingMoveJson = null;

        private volatile boolean active = false;
        private Thread workerThread;
        private volatile Socket socket;
        private volatile OutputStream out;
        private volatile String connectedUrl;
        private volatile long lastConnectAttemptMs = 0L;
        private volatile long streamUnsupportedUntilMs = 0L;

        public void start() {
            synchronized (lock) {
                if (active) return;
                active = true;
                workerThread = new Thread(new Runnable() {
                    @Override
                    public void run() {
                        runLoop();
                    }
                }, "EinkMonitorInputStream");
                workerThread.start();
            }
        }

        public void stop() {
            Thread t;
            synchronized (lock) {
                active = false;
                t = workerThread;
                workerThread = null;
                lock.notifyAll();
            }
            closeStream();
            if (t != null) {
                t.interrupt();
            }
        }

        public void reconnect() {
            streamUnsupportedUntilMs = 0L;
            lastConnectAttemptMs = 0L;
            closeStream();
            synchronized (lock) {
                lock.notifyAll();
            }
        }

        public void enqueueCritical(String json, boolean clearPendingMove) {
            boolean isActive;
            synchronized (lock) {
                if (clearPendingMove) {
                    pendingMoveJson = null;
                }
                while (criticalQueue.size() >= MAX_CRITICAL_QUEUE) {
                    criticalQueue.pollFirst();
                }
                criticalQueue.addLast(json);
                isActive = active;
                lock.notifyAll();
            }
            if (!isActive) {
                final String fallbackBody = json;
                cmdExecutor.execute(new Runnable() {
                    @Override
                    public void run() {
                        postTouchFallback(fallbackBody);
                    }
                });
            }
        }

        public void enqueueMove(String json) {
            synchronized (lock) {
                pendingMoveJson = json;
                lock.notifyAll();
            }
        }

        private void runLoop() {
            while (active) {
                String ev = null;
                boolean isMove = false;
                synchronized (lock) {
                    while (active && criticalQueue.isEmpty() && pendingMoveJson == null) {
                        long now = System.currentTimeMillis();
                        if (out == null && now >= streamUnsupportedUntilMs && now - lastConnectAttemptMs >= 1500L) {
                            break;
                        }
                        try {
                            if (out == null && now >= streamUnsupportedUntilMs) {
                                lock.wait(500L);
                            } else {
                                lock.wait();
                            }
                        } catch (InterruptedException ignored) {}
                    }
                    if (!active) break;
                    if (!criticalQueue.isEmpty()) {
                        ev = criticalQueue.pollFirst();
                        isMove = false;
                    } else if (pendingMoveJson != null) {
                        ev = pendingMoveJson;
                        pendingMoveJson = null;
                        isMove = true;
                    }
                }

                String targetUrl = serverUrl;
                if (connectedUrl != null && !connectedUrl.equals(targetUrl)) {
                    closeStream();
                    streamUnsupportedUntilMs = 0L;
                }

                if (out == null && System.currentTimeMillis() >= streamUnsupportedUntilMs) {
                    long now = System.currentTimeMillis();
                    if (!isMove || now - lastConnectAttemptMs >= 400L) {
                        connectStream(targetUrl);
                    }
                }

                if (ev == null) {
                    continue;
                }

                boolean sent = false;
                OutputStream curOut = out;
                if (curOut != null) {
                    try {
                        byte[] data = (ev + "\n").getBytes("UTF-8");
                        curOut.write(data);
                        curOut.flush();
                        sent = true;
                    } catch (IOException e) {
                        closeStream();
                    }
                }

                if (!sent) {
                    if (!isMove || System.currentTimeMillis() < streamUnsupportedUntilMs) {
                        postTouchFallback(ev);
                    }
                }
            }
            closeStream();
        }

        private boolean connectStream(String targetUrl) {
            lastConnectAttemptMs = System.currentTimeMillis();
            Socket s = null;
            try {
                URL u = new URL(targetUrl);
                if (!"http".equalsIgnoreCase(u.getProtocol())) {
                    streamUnsupportedUntilMs = System.currentTimeMillis() + 30000L;
                    return false;
                }
                String host = u.getHost();
                if (host == null || host.length() == 0) {
                    return false;
                }
                int port = u.getPort();
                if (port <= 0) {
                    port = 80;
                }

                s = new Socket();
                s.connect(new InetSocketAddress(host, port), 3000);
                s.setTcpNoDelay(true);

                OutputStream os = s.getOutputStream();
                String hdr = "POST /input_stream HTTP/1.1\r\n"
                        + "Host: " + host + ":" + port + "\r\n"
                        + "Content-Type: application/x-ndjson\r\n"
                        + "Connection: close\r\n\r\n";
                os.write(hdr.getBytes("US-ASCII"));
                os.flush();

                final InputStream is = s.getInputStream();
                try {
                    Thread.sleep(15);
                } catch (InterruptedException ignored) {}

                if (is.available() > 0) {
                    byte[] peek = new byte[256];
                    int r = is.read(peek);
                    if (r < 0 || isHttpErrorResponse(peek, r)) {
                        streamUnsupportedUntilMs = System.currentTimeMillis() + 30000L;
                        try { s.close(); } catch (Exception ignored) {}
                        return false;
                    }
                }

                socket = s;
                out = os;
                connectedUrl = targetUrl;

                final Socket watchedSock = s;
                Thread reader = new Thread(new Runnable() {
                    @Override
                    public void run() {
                        byte[] buf = new byte[256];
                        try {
                            while (active && watchedSock == socket) {
                                int r = is.read(buf);
                                if (r < 0) {
                                    break;
                                }
                                if (isHttpErrorResponse(buf, r)) {
                                    streamUnsupportedUntilMs = System.currentTimeMillis() + 30000L;
                                    break;
                                }
                            }
                        } catch (IOException ignored) {
                        } finally {
                            if (watchedSock == socket) {
                                closeStream();
                            } else {
                                try { watchedSock.close(); } catch (Exception ignored) {}
                            }
                        }
                    }
                }, "EinkMonitorInputStreamReader");
                reader.setDaemon(true);
                reader.start();
                return true;
            } catch (Exception e) {
                if (s != null) {
                    try { s.close(); } catch (Exception ignored) {}
                }
                return false;
            }
        }

        private boolean isHttpErrorResponse(byte[] buf, int len) {
            if (len < 12) return false;
            try {
                String head = new String(buf, 0, Math.min(len, 32), "US-ASCII");
                if (head.startsWith("HTTP/")) {
                    int sp = head.indexOf(' ');
                    if (sp > 0 && sp + 4 <= head.length()) {
                        int status = Integer.parseInt(head.substring(sp + 1, sp + 4));
                        return status >= 400;
                    }
                }
            } catch (Exception ignored) {}
            return false;
        }

        private void closeStream() {
            out = null;
            connectedUrl = null;
            Socket s = socket;
            socket = null;
            if (s != null) {
                try { s.close(); } catch (Exception ignored) {}
            }
        }
    }

    private static String jsonQuote(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '\"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\b': sb.append("\\b"); break;
                case '\f': sb.append("\\f"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        sb.append("\"");
        return sb.toString();
    }

    private void syncHostConfigAsync() {
        cmdExecutor.execute(new Runnable() {
            @Override public void run() {
                HttpURLConnection conn = null;
                boolean needDisconnect = false;
                try {
                    conn = (HttpURLConnection) new URL(serverUrl + "/health").openConnection();
                    conn.setConnectTimeout(3000);
                    conn.setReadTimeout(3000);
                    int code = conn.getResponseCode();
                    if (code == 200) {
                        InputStream is = conn.getInputStream();
                        ByteArrayOutputStream bos = new ByteArrayOutputStream();
                        byte[] b = new byte[4096];
                        int n;
                        while ((n = is.read(b)) != -1) bos.write(b, 0, n);
                        is.close();
                        JSONObject jo = new JSONObject(new String(bos.toByteArray(), "UTF-8"));
                        JSONObject cfg = jo.optJSONObject("config");
                        if (cfg != null) {
                            hostPageRatio = cfg.optDouble("page_ratio", 0.90);
                            hostPageMethod = cfg.optString("page_method", "wheel");
                            hostOverlapGuide = cfg.optBoolean("overlap_guide", true);
                            hostWheelToPage = cfg.optBoolean("wheel_to_page", true);
                            hostCursorMode = cfg.optString("cursor_mode", "settle");
                            hostRestoreCursor = cfg.optBoolean("restore_cursor", true);
                        }
                    } else {
                        drainAndClose(conn, code >= 400);
                    }
                } catch (Exception ignored) {
                    needDisconnect = true;
                } finally {
                    if (needDisconnect && conn != null) {
                        try { conn.disconnect(); } catch (Exception ignored) {}
                    }
                }
            }
        });
    }

    // -----------------------------------------------------------------------
    // Menus: Touch Mode, Zero-Trail Cursor Mode, Text Paste, Host Picker, 90% Paging
    // -----------------------------------------------------------------------
    private void showMainMenu() {
        syncHostConfigAsync();
        String tLabel = "read".equals(touchMode) ? "阅读触控(点按+划屏90%+电磁笔拖拽)"
                : ("drag".equals(touchMode) ? "拖拽/批注模式" : "纯展示锁定(防误触)");
        String curLabel = "settle".equals(hostCursorMode) ? "移动隐身·停稳瞬显"
                : ("off".equals(hostCursorMode) ? "完全隐藏光标" : "实时显示光标");
        String mLabel = "paging".equals(displayMode) ? "整页阅读(锁帧高清)"
                : ("smart".equals(displayMode) ? "智能快刷"
                : ("a2".equals(displayMode) ? "极速 A2" : "图文/漫画"));
        String cLabel = contrastLevel == 0 ? "标准" : (contrastLevel == 2 ? "极黑" : "加黑");
        String ratioPct = Math.round(hostPageRatio * 100) + "%";
        String hwSummary = (hw != null) ? hw.getHardwareSummary() : "未知";

        final String[] items = new String[] {
                "立即硬件全屏清残影 (GC16)",
                "文字输入（调用平板拼音/手写粘贴到电脑）...",
                "触控模式：当前【" + tLabel + "】",
                "鼠标轨迹策略：当前【" + curLabel + "】（点击切换）",
                "切换电脑主机（自动发现 Windows / Mac）...",
                "切换显示器 / 旋转虚拟屏横竖屏...",
                "刷新模式：当前【" + mLabel + "】 / 加黑【" + cLabel + "】...",
                "90% 整页翻页设置（当前步长 " + ratioPct + "）...",
                "常用快捷按键（后退 / 刷新 / ESC / 回车）...",
                "自动硬件全刷：当前【" + (autoFullEvery <= 0 ? "关闭" : ("每 " + autoFullEvery + " 页")) + "】",
                "隐藏系统黑底顶栏（1:1 全屏）：" + (hideSystemBar ? "【开启】" : "【关闭】"),
                "防手掌误触（仅响应汉王电磁笔）：" + (palmRejectStylusOnly ? "【开启】" : "【关闭】"),
                "轻点左右边缘翻页（左前/右后）：" + (tapZonesEnabled ? "【开启】" : "【关闭】"),
                "手动输入主机地址...",
                "硬件状态：" + hwSummary,
                "退出无线墨水副屏"
        };
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("无线墨水副屏控制中心\n" + serverUrl + " (" + serverWidth + "×" + serverHeight + ")");
        b.setItems(items, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                switch (which) {
                    case 0: triggerHardwareFullRefresh(true); break;
                    case 1: showTextInputDialog(); break;
                    case 2: showTouchModeDialog(); break;
                    case 3:
                        if ("settle".equals(hostCursorMode)) hostCursorMode = "off";
                        else if ("off".equals(hostCursorMode)) hostCursorMode = "live";
                        else hostCursorMode = "settle";
                        postJson("/config", "{\"cursor_mode\":\"" + hostCursorMode + "\"}");
                        String msg = "settle".equals(hostCursorMode) ? "鼠标：移动隐身·停稳瞬显（无轨迹残影）"
                                : ("off".equals(hostCursorMode) ? "鼠标：已完全隐藏" : "鼠标：实时跟随");
                        Toast.makeText(MainActivity.this, msg, Toast.LENGTH_SHORT).show();
                        break;
                    case 4: showHostPickerDialog(); break;
                    case 5: showDisplayPickerDialog(); break;
                    case 6: showDisplayStyleDialog(); break;
                    case 7: showPagingConfigDialog(); break;
                    case 8: showQuickKeysDialog(); break;
                    case 9:
                        if (autoFullEvery == 0) autoFullEvery = 5;
                        else if (autoFullEvery == 5) autoFullEvery = 8;
                        else if (autoFullEvery == 8) autoFullEvery = 15;
                        else autoFullEvery = 0;
                        savePrefs();
                        break;
                    case 10:
                        hideSystemBar = !hideSystemBar;
                        savePrefs();
                        TopSirHardware.setSystemStatusBarHidden(MainActivity.this, hideSystemBar);
                        Toast.makeText(MainActivity.this,
                                hideSystemBar ? "已隐藏系统黑底顶栏（1:1 全屏）" : "已显示系统顶栏",
                                Toast.LENGTH_SHORT).show();
                        break;
                    case 11:
                        palmRejectStylusOnly = !palmRejectStylusOnly;
                        savePrefs();
                        Toast.makeText(MainActivity.this,
                                palmRejectStylusOnly ? "防手掌误触已开启：仅响应汉王电磁笔" : "防手掌误触已关闭",
                                Toast.LENGTH_SHORT).show();
                        break;
                    case 12:
                        tapZonesEnabled = !tapZonesEnabled;
                        savePrefs();
                        Toast.makeText(MainActivity.this,
                                tapZonesEnabled ? "轻点左右边缘翻页已开启（左20%上一页 / 右20%下一页）" : "轻点左右边缘翻页已关闭",
                                Toast.LENGTH_SHORT).show();
                        break;
                    case 13: showManualServerDialog(); break;
                    case 14:
                        if (hw != null) {
                            Toast.makeText(MainActivity.this, hw.getHardwareSummary(), Toast.LENGTH_LONG).show();
                        }
                        break;
                    case 15: finish(); break;
                }
            }
        });
        b.show();
    }

    private void showTouchModeDialog() {
        final String[] items = new String[] {
                ("read".equals(touchMode) ? "● " : "○ ") + "阅读触控（轻点=单击，长按=右键，划屏=90%翻页，电磁笔自动拖拽）[推荐]",
                ("drag".equals(touchMode) ? "● " : "○ ") + "拖拽/批注模式（手指和笔均为连续拖拽，适合划词/画图/拖窗口）",
                ("lock".equals(touchMode) ? "● " : "○ ") + "纯展示锁定（禁用一切屏幕触控，仅机身实体键可 90% 翻页）",
                "平板点击后自动还原电脑光标回主屏：当前【" + (hostRestoreCursor ? "开启" : "关闭") + "】"
        };
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("触控与电磁笔模式");
        b.setItems(items, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                if (which == 0) touchMode = "read";
                else if (which == 1) touchMode = "drag";
                else if (which == 2) touchMode = "lock";
                else if (which == 3) {
                    hostRestoreCursor = !hostRestoreCursor;
                    postJson("/config", "{\"restore_cursor\":" + hostRestoreCursor + "}");
                    return;
                }
                savePrefs();
            }
        });
        b.show();
    }

    private void showTextInputDialog() {
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("发送文字到电脑副屏（支持中文/手写）");
        final EditText et = new EditText(this);
        et.setHint("先轻点副屏里的输入框，再在此输入并发送...");
        et.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        et.setMaxLines(4);
        b.setView(et);
        b.setPositiveButton("发送+回车", new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                sendTouchCritical("{\"action\":\"text\",\"text\":" + jsonQuote(et.getText().toString()) + ",\"enter\":true}", false);
            }
        });
        b.setNeutralButton("仅发送", new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                sendTouchCritical("{\"action\":\"text\",\"text\":" + jsonQuote(et.getText().toString()) + ",\"enter\":false}", false);
            }
        });
        b.setNegativeButton("退格", new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                sendTouchCritical("{\"action\":\"key\",\"name\":\"backspace\"}", false);
            }
        });
        b.show();
    }

    private void showQuickKeysDialog() {
        final String[] items = new String[] {
                "后退 (Alt+Left / Cmd+[)",
                "前进 (Alt+Right / Cmd+])",
                "刷新页面 (F5 / Cmd+R)",
                "回车 (Enter)",
                "退出/关闭弹窗 (ESC)",
                "退格删除 (BackSpace)"
        };
        final String[] names = new String[] { "back", "forward", "refresh", "enter", "esc", "backspace" };
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("发送快捷按键到副屏");
        b.setItems(items, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                sendTouchCritical("{\"action\":\"key\",\"name\":\"" + names[which] + "\"}", false);
            }
        });
        b.show();
    }

    private void showDisplayStyleDialog() {
        String cLabel = contrastLevel == 0 ? "标准" : (contrastLevel == 2 ? "极黑" : "加黑");
        final String[] items = new String[] {
                ("paging".equals(displayMode) ? "● " : "○ ") + "整页阅读模式（翻页静默锁帧 + 高清直出）[推荐]",
                ("smart".equals(displayMode) ? "● " : "○ ") + "智能快刷模式（拖拽/快动 A2 + 停稳高清）",
                ("a2".equals(displayMode) ? "● " : "○ ") + "极速 A2 模式（1-bit 抖动，最跟手）",
                ("comic".equals(displayMode) ? "● " : "○ ") + "图文/漫画模式（16 级平滑抖动灰阶）",
                "切换文字加黑强度：当前【" + cLabel + "】"
        };
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("墨水屏刷新与文字加黑");
        b.setItems(items, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                if (which == 0) displayMode = "paging";
                else if (which == 1) displayMode = "smart";
                else if (which == 2) displayMode = "a2";
                else if (which == 3) displayMode = "comic";
                else contrastLevel = (contrastLevel + 1) % 3;
                savePrefs();
                if (!"a2".equals(displayMode) && hw != null) {
                    hw.setHardwareA2Locked(monitorView, false);
                }
                requestFullRefresh();
            }
        });
        b.show();
    }

    private void showHostPickerDialog() {
        final List<DiscoveredHost> list = new ArrayList<DiscoveredHost>();
        long now = System.currentTimeMillis();
        synchronized (discoveredHosts) {
            Iterator<Map.Entry<String, DiscoveredHost>> it = discoveredHosts.entrySet().iterator();
            while (it.hasNext()) {
                DiscoveredHost h = it.next().getValue();
                if (now - h.lastSeen > 12000) it.remove();
                else list.add(h);
            }
        }
        if (list.isEmpty()) {
            Toast.makeText(this, "暂未扫描到其他主机，请确认电脑已启动无线墨水副屏服务", Toast.LENGTH_SHORT).show();
            showManualServerDialog();
            return;
        }
        String[] labels = new String[list.size() + 1];
        for (int i = 0; i < list.size(); i++) {
            DiscoveredHost h = list.get(i);
            String mark = h.url().equals(serverUrl) ? "● " : "○ ";
            labels[i] = mark + "[" + h.os + "] " + h.name + " (" + h.ip + " · " + h.width + "×" + h.height + ")";
        }
        labels[list.size()] = "手动输入 IP 地址...";
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("选择在线电脑主机（Win / Mac）");
        b.setItems(labels, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                if (which == list.size()) {
                    showManualServerDialog();
                    return;
                }
                DiscoveredHost chosen = list.get(which);
                serverUrl = chosen.url();
                connectedOnce = false;
                savePrefs();
                monitorView.setStatus("正在切换到 " + chosen.name + " (" + chosen.os + ")...");
                inputClient.reconnect();
                requestFullRefresh();
                syncHostConfigAsync();
            }
        });
        b.show();
    }

    private void showDisplayPickerDialog() {
        cmdExecutor.execute(new Runnable() {
            @Override public void run() {
                final List<String> labels = new ArrayList<String>();
                final List<String> ids = new ArrayList<String>();
                HttpURLConnection conn = null;
                boolean needDisconnect = false;
                try {
                    conn = (HttpURLConnection) new URL(serverUrl + "/displays").openConnection();
                    conn.setConnectTimeout(3000);
                    conn.setReadTimeout(3000);
                    int code = conn.getResponseCode();
                    if (code == 200) {
                        InputStream is = conn.getInputStream();
                        ByteArrayOutputStream bos = new ByteArrayOutputStream();
                        byte[] b = new byte[4096];
                        int n;
                        while ((n = is.read(b)) != -1) bos.write(b, 0, n);
                        is.close();
                        JSONObject jo = new JSONObject(new String(bos.toByteArray(), "UTF-8"));
                        String activeId = jo.optJSONObject("active") != null ? jo.optJSONObject("active").optString("id") : "";
                        JSONArray arr = jo.optJSONArray("displays");
                        if (arr != null) {
                            for (int i = 0; i < arr.length(); i++) {
                                JSONObject d = arr.getJSONObject(i);
                                String id = d.optString("id");
                                labels.add((id.equals(activeId) ? "● " : "○ ") + d.optString("name"));
                                ids.add(id);
                            }
                        }
                    } else {
                        drainAndClose(conn, code >= 400);
                    }
                } catch (Exception ignored) {
                    needDisconnect = true;
                } finally {
                    if (needDisconnect && conn != null) {
                        try { conn.disconnect(); } catch (Exception ignored) {}
                    }
                }
                labels.add("切换虚拟副屏为：竖屏 824×1200");
                ids.add("ROT_PORT");
                labels.add("切换虚拟副屏为：横屏 1200×824");
                ids.add("ROT_LAND");

                mainHandler.post(new Runnable() {
                    @Override public void run() {
                        AlertDialog.Builder b = new AlertDialog.Builder(MainActivity.this);
                        b.setTitle("选择显示器 / 旋转虚拟屏");
                        b.setItems(labels.toArray(new String[labels.size()]), new DialogInterface.OnClickListener() {
                            @Override public void onClick(DialogInterface dialog, int which) {
                                String id = ids.get(which);
                                if ("ROT_PORT".equals(id)) {
                                    postJson("/select_display", "{\"virtual_width\":824,\"virtual_height\":1200}");
                                } else if ("ROT_LAND".equals(id)) {
                                    postJson("/select_display", "{\"virtual_width\":1200,\"virtual_height\":824}");
                                } else {
                                    postJson("/select_display", "{\"id\":\"" + id + "\"}");
                                }
                                mainHandler.postDelayed(new Runnable() {
                                    @Override public void run() { requestFullRefresh(); }
                                }, 450);
                            }
                        });
                        b.show();
                    }
                });
            }
        });
    }

    private void showPagingConfigDialog() {
        int pct = (int) Math.round(hostPageRatio * 100);
        final String[] items = new String[] {
                "翻页比例：当前【" + pct + "%（留 " + (100 - pct) + "% 重叠）】（点击循环 80/85/90/95%）",
                "翻页方式：当前【" + ("wheel".equals(hostPageMethod) ? "精确 90% 滚轮(不抢焦点)" : "原生 PageDown/Up") + "】",
                "重叠接续参考线：当前【" + (hostOverlapGuide ? "开启" : "关闭") + "】",
                "鼠标在副屏滚轮自动转 90% 翻页：当前【" + (hostWheelToPage ? "开启" : "关闭") + "】",
                "重置 90% 自动步长校准"
        };
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("90% 整页翻页设置（同步至当前电脑）");
        b.setItems(items, new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                switch (which) {
                    case 0:
                        if (hostPageRatio < 0.82) hostPageRatio = 0.85;
                        else if (hostPageRatio < 0.88) hostPageRatio = 0.90;
                        else if (hostPageRatio < 0.93) hostPageRatio = 0.95;
                        else hostPageRatio = 0.80;
                        postJson("/config", "{\"page_ratio\":" + hostPageRatio + "}");
                        break;
                    case 1:
                        hostPageMethod = "wheel".equals(hostPageMethod) ? "key" : "wheel";
                        postJson("/config", "{\"page_method\":\"" + hostPageMethod + "\"}");
                        break;
                    case 2:
                        hostOverlapGuide = !hostOverlapGuide;
                        postJson("/config", "{\"overlap_guide\":" + hostOverlapGuide + "}");
                        break;
                    case 3:
                        hostWheelToPage = !hostWheelToPage;
                        postJson("/config", "{\"wheel_to_page\":" + hostWheelToPage + "}");
                        break;
                    case 4:
                        postJson("/config", "{\"reset_calibration\":true}");
                        Toast.makeText(MainActivity.this, "已重置翻页校准", Toast.LENGTH_SHORT).show();
                        break;
                }
            }
        });
        b.show();
    }

    private void showManualServerDialog() {
        AlertDialog.Builder b = new AlertDialog.Builder(this);
        b.setTitle("输入 Windows / Mac 副屏主机地址");
        final EditText et = new EditText(this);
        et.setText(serverUrl);
        et.setSingleLine(true);
        b.setView(et);
        b.setPositiveButton("连接", new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                String u = et.getText().toString().trim();
                while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
                if (!u.startsWith("http://") && !u.startsWith("https://")) u = "http://" + u;
                serverUrl = u;
                connectedOnce = false;
                savePrefs();
                monitorView.setStatus("正在连接到 " + serverUrl + " ...");
                inputClient.reconnect();
                requestFullRefresh();
                syncHostConfigAsync();
            }
        });
        b.setNegativeButton("取消", null);
        b.show();
    }

    // -----------------------------------------------------------------------
    // Native Canvas View + TopSir H9 1:1 Zero-Scaling + EPDC + Smart Touch & Hanvon Stylus
    // -----------------------------------------------------------------------
    private class MonitorView extends View {
        private final Object bmpLock = new Object();
        private Bitmap screenBitmap;
        private Canvas screenCanvas;
        private final Paint drawPaint = new Paint();
        private final Paint textPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Rect srcRect = new Rect();
        private final Rect dstRect = new Rect();
        private volatile String statusText = "正在搜索局域网 Windows / Mac 无线副屏...\n" + serverUrl;
        private volatile boolean pendingHardwareFullRefresh = false;

        private float downX, downY;
        private int downSX, downSY;
        private long downTime;
        private boolean moved;
        private boolean isStylus;
        private boolean dragStarted;
        private boolean longPressed;
        private boolean multiFinger;
        private long lastMoveSent;
        private int lastMoveX = -1;
        private int lastMoveY = -1;

        private final Runnable longPressTask = new Runnable() {
            @Override public void run() {
                if (!moved && !dragStarted && !multiFinger && "read".equals(touchMode)) {
                    longPressed = true;
                    sendTouchCritical("{\"action\":\"rclick\",\"x\":" + downSX + ",\"y\":" + downSY + "}", true);
                }
            }
        };

        public MonitorView(Context context) {
            super(context);
            drawPaint.setFilterBitmap(true);
            textPaint.setColor(Color.BLACK);
            textPaint.setTextSize(26);
            textPaint.setTextAlign(Paint.Align.CENTER);
        }

        public void cancelPendingCallbacks() {
            mainHandler.removeCallbacks(longPressTask);
        }

        public void setStatus(String msg) {
            statusText = msg;
            postInvalidate();
        }

        public void applyPatch(Bitmap patch, final int sw, final int sh,
                               final int rx, final int ry, final int rw, final int rh,
                               final String wave, final boolean isMajor) {
            synchronized (bmpLock) {
                if (screenBitmap == null || screenBitmap.getWidth() != sw || screenBitmap.getHeight() != sh) {
                    if (screenBitmap != null) screenBitmap.recycle();
                    screenBitmap = Bitmap.createBitmap(sw, sh, Bitmap.Config.RGB_565);
                    screenBitmap.eraseColor(Color.WHITE);
                    screenCanvas = new Canvas(screenBitmap);
                }
                screenCanvas.drawBitmap(patch, rx, ry, null);
                patch.recycle();
                statusText = null;
            }

            mainHandler.post(new Runnable() {
                @Override public void run() {
                    boolean wantA2 = "a2".equals(wave);
                    boolean wantGC = "gc16".equals(wave);

                    drawPaint.setFilterBitmap(!wantA2);

                    boolean autoFullTriggered = (!wantA2 && isMajor && autoFullEvery > 0 && ++majorFrameCounter >= autoFullEvery);
                    boolean doHwFull = false;
                    if (forceHardwareFullNext) {
                        forceHardwareFullNext = false;
                        majorFrameCounter = 0;
                        doHwFull = true;
                    } else if (wantGC || autoFullTriggered) {
                        majorFrameCounter = 0;
                        doHwFull = true;
                    }

                    if (hw != null) {
                        hw.prepareNextDrawWaveform(MonitorView.this, wave, rx, ry, rw, rh, false);
                    }

                    if (doHwFull) {
                        if (hw != null && hw.isEpdAvailable()) {
                            pendingHardwareFullRefresh = true;
                        }
                        invalidate();
                    } else {
                        int vw = getWidth();
                        int vh = getHeight();
                        if (vw > 0 && vh > 0 && sw > 0 && sh > 0) {
                            if (Math.abs(vw - sw) <= 2 && Math.abs(vh - sh) <= 2) {
                                invalidate(Math.max(0, rx - 2), Math.max(0, ry - 2),
                                        Math.min(vw, rx + rw + 2), Math.min(vh, ry + rh + 2));
                            } else {
                                int l = (int) ((long) rx * vw / sw) - 2;
                                int t = (int) ((long) ry * vh / sh) - 2;
                                int r = (int) ((long) (rx + rw) * vw / sw) + 2;
                                int b = (int) ((long) (ry + rh) * vh / sh) + 2;
                                invalidate(Math.max(0, l), Math.max(0, t), Math.min(vw, r), Math.min(vh, b));
                            }
                        } else {
                            invalidate();
                        }
                    }
                }
            });
        }

        @Override
        protected void onDraw(Canvas canvas) {
            canvas.drawColor(Color.WHITE);
            boolean drewBitmap = false;
            synchronized (bmpLock) {
                if (screenBitmap != null) {
                    int vw = getWidth();
                    int vh = getHeight();
                    int bw = screenBitmap.getWidth();
                    int bh = screenBitmap.getHeight();
                    if (Math.abs(vw - bw) <= 2 && Math.abs(vh - bh) <= 2) {
                        canvas.drawBitmap(screenBitmap, 0f, 0f, null);
                    } else {
                        srcRect.set(0, 0, bw, bh);
                        dstRect.set(0, 0, vw, vh);
                        canvas.drawBitmap(screenBitmap, srcRect, dstRect, drawPaint);
                    }
                    drewBitmap = true;
                }
            }
            if (drewBitmap) {
                if (pendingHardwareFullRefresh) {
                    pendingHardwareFullRefresh = false;
                    mainHandler.post(new Runnable() {
                        @Override public void run() {
                            if (hw != null && hw.isEpdAvailable()) {
                                hw.performFullGc16Refresh(MonitorView.this);
                            }
                        }
                    });
                }
                return;
            }
            String st = statusText;
            if (st != null) {
                String[] lines = st.split("\n");
                float y = getHeight() / 2.0f - (lines.length * 18);
                for (int i = 0; i < lines.length; i++) {
                    canvas.drawText(lines[i], getWidth() / 2.0f, y + i * 42, textPaint);
                }
            }
        }

        private int mapX(float vx) {
            int vw = getWidth();
            if (vw <= 0) return 0;
            if (Math.abs(vw - serverWidth) <= 2) {
                return Math.max(0, Math.min(serverWidth - 1, Math.round(vx)));
            }
            return Math.max(0, Math.min(serverWidth - 1, Math.round(vx * serverWidth / vw)));
        }

        private int mapY(float vy) {
            int vh = getHeight();
            if (vh <= 0) return 0;
            if (Math.abs(vh - serverHeight) <= 2) {
                return Math.max(0, Math.min(serverHeight - 1, Math.round(vy)));
            }
            return Math.max(0, Math.min(serverHeight - 1, Math.round(vy * serverHeight / vh)));
        }

        @Override
        public boolean onTouchEvent(MotionEvent ev) {
            if ("lock".equals(touchMode)) return true;

            boolean stylusEv = TopSirHardware.isHanvonStylus(ev);
            if (palmRejectStylusOnly && !stylusEv) return true;

            int act = ev.getActionMasked();
            float vx = ev.getX();
            float vy = ev.getY();
            int sx = mapX(vx);
            int sy = mapY(vy);

            if (act == MotionEvent.ACTION_POINTER_DOWN) {
                // Two-finger tap opens Control Center cleanly
                multiFinger = true;
                mainHandler.removeCallbacks(longPressTask);
                if (dragStarted) {
                    sendTouchCritical("{\"action\":\"drag_up\",\"x\":" + sx + ",\"y\":" + sy + "}", true);
                    dragStarted = false;
                }
                return true;
            }

            if (act == MotionEvent.ACTION_DOWN) {
                downX = vx;
                downY = vy;
                downSX = sx;
                downSY = sy;
                downTime = System.currentTimeMillis();
                moved = false;
                dragStarted = false;
                longPressed = false;
                multiFinger = false;
                lastMoveSent = 0;
                lastMoveX = -1;
                lastMoveY = -1;

                isStylus = stylusEv;

                if ("drag".equals(touchMode)) {
                    dragStarted = true;
                    lastMoveSent = System.currentTimeMillis();
                    lastMoveX = sx;
                    lastMoveY = sy;
                    sendTouchCritical("{\"action\":\"drag_down\",\"x\":" + sx + ",\"y\":" + sy + "}", true);
                } else {
                    mainHandler.removeCallbacks(longPressTask);
                    mainHandler.postDelayed(longPressTask, 520);
                }
                return true;
            }

            if (act == MotionEvent.ACTION_MOVE) {
                if (multiFinger) return true;
                float dx = vx - downX;
                float dy = vy - downY;
                if (!moved && (Math.abs(dx) > 18 || Math.abs(dy) > 18)) {
                    moved = true;
                    mainHandler.removeCallbacks(longPressTask);
                    // Hanvon EMR stylus auto-enters continuous drag for text highlight / PDF annotation!
                    if (isStylus && !dragStarted && "read".equals(touchMode)) {
                        dragStarted = true;
                        lastMoveSent = 0;
                        lastMoveX = -1;
                        lastMoveY = -1;
                        sendTouchCritical("{\"action\":\"drag_down\",\"x\":" + downSX + ",\"y\":" + downSY + "}", true);
                    }
                }
                if (dragStarted) {
                    long now = System.currentTimeMillis();
                    if (now - lastMoveSent >= 24 && (Math.abs(sx - lastMoveX) >= 2 || Math.abs(sy - lastMoveY) >= 2)) {
                        lastMoveSent = now;
                        lastMoveX = sx;
                        lastMoveY = sy;
                        sendTouchMove("{\"action\":\"drag_move\",\"x\":" + sx + ",\"y\":" + sy + "}");
                    }
                }
                return true;
            }

            if (act == MotionEvent.ACTION_UP || act == MotionEvent.ACTION_CANCEL) {
                mainHandler.removeCallbacks(longPressTask);
                if (multiFinger) {
                    if (act == MotionEvent.ACTION_UP && System.currentTimeMillis() - downTime < 450) {
                        showMainMenu();
                    }
                    multiFinger = false;
                    return true;
                }
                if (dragStarted) {
                    sendTouchCritical("{\"action\":\"drag_up\",\"x\":" + sx + ",\"y\":" + sy + "}", true);
                    dragStarted = false;
                    return true;
                }
                if (longPressed || act == MotionEvent.ACTION_CANCEL) {
                    return true;
                }

                float dx = vx - downX;
                float dy = vy - downY;
                if (!moved) {
                    int vw = getWidth();
                    if (tapZonesEnabled && vw > 0) {
                        if (vx <= vw * 0.20f) {
                            sendPageTurn("prev");
                            return true;
                        }
                        if (vx >= vw * 0.80f) {
                            sendPageTurn("next");
                            return true;
                        }
                    }
                    // Direct 1:1 left click (two quick taps naturally trigger OS double-click with zero lag!)
                    sendTouchCritical("{\"action\":\"tap\",\"x\":" + downSX + ",\"y\":" + downSY + "}", true);
                } else {
                    // Finger swipe -> discrete 90% whole-page turn (NO smooth scroll smearing!)
                    if (Math.abs(dy) >= 48 && Math.abs(dy) >= Math.abs(dx) * 1.15f) {
                        sendPageTurn(dy < 0 ? "next" : "prev");
                    } else if (Math.abs(dx) >= 72 && Math.abs(dx) >= Math.abs(dy) * 1.35f) {
                        sendPageTurn(dx < 0 ? "next" : "prev");
                    }
                }
                return true;
            }
            return true;
        }
    }
}
