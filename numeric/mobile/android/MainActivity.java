package cn.gqlab.pulse;

import android.annotation.SuppressLint;
import android.annotation.TargetApi;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.Insets;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Message;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceError;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Button;
import android.widget.LinearLayout;
import android.view.Gravity;
import android.window.OnBackInvokedDispatcher;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Locale;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import javax.net.ssl.HttpsURLConnection;

/** The bundled page can request status and open native controls. Only native UI can submit. */
@SuppressWarnings("deprecation")
public final class MainActivity extends Activity {
    private static final String START_PAGE = "https://appassets.androidplatform.net/assets/index.html";
    private static final int BACKGROUND = 0xffffffff;
    private static final int FOREGROUND = 0xff111111;
    private static final String CSP =
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
            + "style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:; "
            + "connect-src 'none'; base-uri 'none'; frame-src 'none'; worker-src 'none'; "
            + "object-src 'none'; form-action 'none'\">";
    private static final String STORE = "pulse.private.v1";
    private static final String KEY = "cn.gqlab.pulse.pairing.v1";
    private static final String CODE = "pairing";
    private static final String DEVICE = "cn.gqlab.pulse.device.v1";
    private static final long HISTORY_TIMEOUT_MS = 24000L;
    private static final long POLL_INTERVAL_MS = 2000L;
    private static final Object LOCK = new Object();
    private static long pairingVersion;

    // No disk, binder or crypto operations while holding LOCK. FIFO spans activity recreation.
    private static final ExecutorService storage = Executors.newSingleThreadExecutor();
    private final ExecutorService io = Executors.newFixedThreadPool(2);
    private final Handler main = new Handler(Looper.getMainLooper());
    private FrameLayout root;
    private TextView opening;
    private volatile boolean paired;
    private boolean ready;
    private volatile boolean failed;
    private Runnable requestTimeout;
    private final Runnable pageTimeout = () -> {
        if (!ready) failPage("页面未能加载，请重试或更新 Android 系统 WebView。");
    };
    private SharedPreferences prefs;
    private WebView page;
    private Updater updater;
    private Control control;
    private long controlEpoch, bnbSequence, bnbPending;
    private boolean pairing;
    private boolean foreground;
    private long generation;
    // Session only. Each fetch captures both values under LOCK before it leaves the bridge.
    private String mode = "paper";
    private String modeNonce = "0";
    private Future<?> task;
    private boolean fetchingHistory;
    private HttpsURLConnection inFlight;

    @Override protected void onCreate(Bundle state) {
        // Always create a fresh page. Never restore market or trade data from page state.
        super.onCreate(null);
        Window window = getWindow();
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        root = new FrameLayout(this);
        root.setBackgroundColor(BACKGROUND);
        opening = new TextView(this);
        opening.setText("正在打开量化视窗…");
        opening.setTextColor(FOREGROUND);
        opening.setGravity(Gravity.CENTER);
        root.addView(opening, new FrameLayout.LayoutParams(-1, -1));
        // PhoneWindow may have no DecorView until setContentView. Install the root first.
        setContentView(root);
        updater = new Updater(this, this::pairedToken);
        control = new Control(this, this::pairedToken,
                () -> storage.submit(this::deviceProof).get(6, TimeUnit.SECONDS));
        if (Build.VERSION.SDK_INT >= 30) {
            Api30.insets(window, root);
        } else {
            window.setStatusBarColor(BACKGROUND);
            window.setNavigationBarColor(BACKGROUND);
            window.getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        }
        if (Build.VERSION.SDK_INT >= 33) Api33.configure(this);
        root.requestApplyInsets();
        io.execute(this::preparePage);
    }

    // Keep classes introduced after the minimum SDK out of the launcher's signatures.
    @TargetApi(30)
    private static final class Api30 {
        static void insets(Window window, FrameLayout root) {
            window.setDecorFitsSystemWindows(false);
            window.setStatusBarColor(Color.TRANSPARENT);
            window.setNavigationBarColor(Color.TRANSPARENT);
            window.setNavigationBarContrastEnforced(false);
            root.setOnApplyWindowInsetsListener((v, wi) -> {
                // This is the attached view's controller. Do not query PhoneWindow at startup.
                WindowInsetsController bars = v.getWindowInsetsController();
                int light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                if (bars != null && (bars.getSystemBarsAppearance() & light) != light) {
                    bars.setSystemBarsAppearance(light, light);
                }
                Insets safe = wi.getInsets(WindowInsets.Type.systemBars()
                        | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                v.setPadding(safe.left, safe.top, safe.right, safe.bottom);
                return WindowInsets.CONSUMED;
            });
        }
    }

    @TargetApi(33)
    private static final class Api33 {
        static void configure(MainActivity activity) {
            activity.getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    OnBackInvokedDispatcher.PRIORITY_DEFAULT, activity::onBackPressed);
        }
    }

    private void preparePage() {
        try {
            String html;
            try (InputStream f = getAssets().open("index.html")) {
                html = readText(f, 4 * 1024 * 1024);
            }
            int start = html.toLowerCase(Locale.ROOT).indexOf("<head");
            int end = start < 0 ? -1 : html.indexOf('>', start);
            if (end < 0) throw new IOException("Missing head");
            String document = html.substring(0, end + 1) + CSP + html.substring(end + 1);
            // Check only for an encrypted preference. Unseal it in the background at fetch time.
            paired = storage.submit(() -> {
                prefs = getSharedPreferences(STORE, MODE_PRIVATE);
                if (prefs.contains("snapshot")) prefs.edit().remove("snapshot").commit();
                return prefs.contains(CODE);
            }).get(5, TimeUnit.SECONDS);
            main.post(() -> {
                if (isFinishing() || isDestroyed()) return;
                if (paired) updater.check(false);
                showPage(document);
            });
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        } catch (Exception ex) {
            main.post(() -> failPage("无法读取本机配置，请确认设备已解锁后重试。"));
        }
    }

    private void showPage(String document) {
        if (failed || isFinishing() || isDestroyed()) return;
        try {
            page = new WebView(this);
            configurePage(page, document.getBytes(StandardCharsets.UTF_8));
            root.addView(page, 0, new FrameLayout.LayoutParams(-1, -1));
            page.loadUrl(START_PAGE);
        } catch (RuntimeException | LinkageError ex) {
            failPage("无法启动页面，请启用或更新 Android 系统 WebView 后重试。");
        }
    }

    private void failPage(String message) {
        if (failed || isFinishing() || isDestroyed()) return;
        failed = true;
        ready = false;
        main.removeCallbacks(pageTimeout);
        synchronized (LOCK) { cancelLocked(); controlEpoch++; }
        control.reset();
        disposePage();
        root.removeAllViews();
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setGravity(Gravity.CENTER);
        int pad = Math.round(24 * getResources().getDisplayMetrics().density);
        panel.setPadding(pad, pad, pad, pad);
        TextView error = new TextView(this);
        error.setText(message);
        error.setGravity(Gravity.CENTER);
        error.setTextColor(0xffb42336);
        error.setPadding(0, 0, 0, pad);
        panel.addView(error);
        Button retry = new Button(this);
        retry.setText("重新打开");
        retry.setTextColor(FOREGROUND);
        retry.setOnClickListener(v -> { retry.setEnabled(false); recreate(); });
        panel.addView(retry);
        root.addView(panel, new FrameLayout.LayoutParams(-1, -1));
    }

    private void disposePage() {
        WebView old = page;
        page = null;
        if (old == null) return;
        if (old.getParent() instanceof ViewGroup) ((ViewGroup) old.getParent()).removeView(old);
        try { old.destroy(); } catch (RuntimeException | LinkageError ignored) {}
    }

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    private void configurePage(WebView view, final byte[] document) {
        WebView.setWebContentsDebuggingEnabled(false);
        view.setBackgroundColor(BACKGROUND);
        view.setSaveEnabled(false);
        view.setSaveFromParentEnabled(false);
        view.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
        if (Build.VERSION.SDK_INT >= 29) {
            view.setImportantForContentCapture(View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS);
        }
        WebSettings s = view.getSettings();
        s.setJavaScriptEnabled(true);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(true);
        // A synthetic HTTPS main frame is fulfilled locally by the interceptor below.
        // Never use a data: top level navigation, and never fall through to the network.
        s.setBlockNetworkImage(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setAllowFileAccessFromFileURLs(false);
        s.setAllowUniversalAccessFromFileURLs(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        s.setDomStorageEnabled(false);
        s.setDatabaseEnabled(false);
        s.setSaveFormData(false);
        s.setSavePassword(false);
        s.setGeolocationEnabled(false);
        CookieManager.getInstance().setAcceptCookie(false);
        CookieManager.getInstance().setAcceptThirdPartyCookies(view, false);
        view.setDownloadListener((url, ua, disposition, type, length) -> {});
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail detail) {
                if (page == v) failPage("页面进程已停止，请重新打开。");
                return true;
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest req,
                                                   WebResourceError error) {
                if (req.isForMainFrame()) {
                    main.post(() -> { if (page == v) failPage("本机页面加载失败，请重试。"); });
                }
            }
            @Override public void onReceivedHttpError(WebView v, WebResourceRequest req,
                                                       WebResourceResponse response) {
                if (req.isForMainFrame()) {
                    main.post(() -> { if (page == v) failPage("本机页面读取失败，请重新打开。"); });
                }
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest req) {
                return !allowed(req);
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, String url) {
                return !START_PAGE.equals(url);
            }
            private boolean allowed(WebResourceRequest req) {
                return req.isForMainFrame() && "GET".equals(req.getMethod())
                        && req.getUrl() != null && START_PAGE.equals(req.getUrl().toString());
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
                if (allowed(req)) {
                    return new WebResourceResponse("text/html", "UTF-8", 200, "OK",
                            java.util.Collections.singletonMap("Cache-Control", "no-store"),
                            new ByteArrayInputStream(document));
                }
                return new WebResourceResponse("text/plain", "UTF-8", 403, "Forbidden",
                        null, new ByteArrayInputStream(new byte[0]));
            }
        });
        view.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onCreateWindow(WebView v, boolean dialog, boolean gesture, Message msg) {
                return false;
            }
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> callback,
                                                        FileChooserParams params) {
                callback.onReceiveValue(null);
                return true;
            }
            @Override public boolean onJsAlert(WebView v, String url, String msg, JsResult r) {
                r.cancel(); return true;
            }
            @Override public boolean onJsConfirm(WebView v, String url, String msg, JsResult r) {
                r.cancel(); return true;
            }
            @Override public boolean onJsPrompt(WebView v, String url, String msg, String def, JsPromptResult r) {
                r.cancel(); return true;
            }
        });
        view.addJavascriptInterface(new Bridge(), "Native");
    }

    static String readText(InputStream stream, int cap) throws IOException {
        byte[] buf = new byte[8192];
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (int n; (n = stream.read(buf)) != -1; ) {
            if (out.size() + n > cap) throw new IOException("Too large");
            out.write(buf, 0, n);
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }

    // All keystore access is confined to the storage worker.
    private SecretKey key(String alias, boolean create) throws GeneralSecurityException, IOException {
        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
        ks.load(null);
        SecretKey current = (SecretKey) ks.getKey(alias, null);
        if (current != null) return current;
        if (!create) throw new GeneralSecurityException("Missing key");
        KeyGenerator gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        gen.init(new KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT
                | KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setRandomizedEncryptionRequired(true)
                .build());
        return gen.generateKey();
    }

    private static String sealCode(SecretKey key, String purpose, byte[] value) throws GeneralSecurityException {
        Cipher enc = Cipher.getInstance("AES/GCM/NoPadding");
        enc.init(Cipher.ENCRYPT_MODE, key);
        enc.updateAAD(purpose.getBytes(StandardCharsets.UTF_8));
        byte[] body = enc.doFinal(value);
        return Base64.encodeToString(enc.getIV(), Base64.NO_WRAP) + "."
                + Base64.encodeToString(body, Base64.NO_WRAP);
    }

    private byte[] unseal(String alias, String purpose, String val)
            throws IOException, GeneralSecurityException {
        int split = val.indexOf('.');
        if (split <= 0) throw new GeneralSecurityException();
        Cipher dec = Cipher.getInstance("AES/GCM/NoPadding");
        byte[] iv = Base64.decode(val.substring(0, split), Base64.NO_WRAP);
        dec.init(Cipher.DECRYPT_MODE, key(alias, false), new GCMParameterSpec(128, iv));
        dec.updateAAD(purpose.getBytes(StandardCharsets.UTF_8));
        return dec.doFinal(Base64.decode(val.substring(split + 1), Base64.NO_WRAP));
    }

    // This installation's random proof survives forgetting a pairing. It is separate
    // from both the reader token and the user's exchange credentials.
    private byte[] deviceProof() throws IOException, GeneralSecurityException {
        SharedPreferences local = getSharedPreferences(DEVICE, MODE_PRIVATE);
        if (local.contains("proof")) return unseal(DEVICE, "proof", local.getString("proof", ""));
        byte[] value = new byte[32];
        try {
            new SecureRandom().nextBytes(value);
            String sealed = sealCode(key(DEVICE, true), "proof", value);
            if (!local.edit().putString("proof", sealed).commit()) throw new IOException();
            return value.clone();
        } finally {
            Arrays.fill(value, (byte) 0);
        }
    }

    private String pairedToken() throws Exception {
        if (!paired) return "";
        return storage.submit(this::openCode).get(6, TimeUnit.SECONDS);
    }

    private String openCode() {
        try {
            return new String(unseal(KEY, CODE, prefs.getString(CODE, "")), StandardCharsets.UTF_8);
        } catch (GeneralSecurityException | IOException | RuntimeException ex) {
            return "";
        }
    }

    public final class Bridge {
        @JavascriptInterface public boolean paired() {
            return paired;
        }
        @JavascriptInterface public void checkUpdate() {
            main.post(() -> { if (!isDestroyed() && !isFinishing()) updater.check(true); });
        }
        @JavascriptInterface public boolean loadControl() { return requestControl(false); }
        @JavascriptInterface public boolean openControl() { return requestControl(true); }
        @JavascriptInterface public boolean bnbStatus() {
            return requestBnb("status", "", "");
        }
        @JavascriptInterface public boolean bnbRequest(String action, String budget, String rounds) {
            if (!Control.validBnb(action, budget, rounds)) return false;
            return requestBnb(action, budget, rounds);
        }
        @JavascriptInterface public boolean openPlan(String json) {
            if (json == null || json.isEmpty() || json.length() > 512) return false;
            synchronized (LOCK) {
                final long epoch = controlEpoch;
                final String env = mode, nonce = modeNonce;
                if (!controlCurrent(epoch) || !"live".equals(env)) return false;
                return main.post(() -> {
                    synchronized (LOCK) {
                        if (!controlCurrent(epoch) || !env.equals(mode) || !nonce.equals(modeNonce)
                                || isFinishing() || isDestroyed()) return;
                    }
                    control.openPlan(epoch, env, nonce, json);
                });
            }
        }
        @JavascriptInterface public void ready() {
            main.post(() -> {
                if (page == null || ready || failed || isDestroyed() || isFinishing()) return;
                ready = true;
                main.removeCallbacks(pageTimeout);
                root.removeView(opening);
                if (!foreground) evaluate("window.onVisibility(false)");
            });
        }
        @JavascriptInterface public boolean selectMode(String env, String nonce) {
            if (!("paper".equals(env) || "live".equals(env))
                    || nonce == null || !nonce.matches("[0-9]{1,12}")) return false;
            synchronized (LOCK) {
                if (failed || io.isShutdown() || (!paired && !"paper".equals(env))) return false;
                cancelLocked();
                invalidateControlLocked();
                mode = env;
                modeNonce = nonce;
                return true;
            }
        }
        @JavascriptInterface public boolean sync(String input) {
            return startFetch(input == null ? "" : input.trim(), null, "");
        }
        @JavascriptInterface public boolean history(String run, String before) {
            return startFetch("", run == null ? "" : run, before);
        }
        @JavascriptInterface public void cancelHistory() {
            synchronized (LOCK) {
                if (fetchingHistory) cancelLocked();
            }
        }
        @JavascriptInterface public void forget() {
            synchronized (LOCK) {
                if (failed || io.isShutdown()) return;
                pairingVersion++;
                cancelLocked();
                invalidateControlLocked();
                mode = "paper";
                modeNonce = "0";
                paired = false;
                main.post(() -> updater.reset());
                storage.execute(() -> {
                    prefs.edit().clear().commit();
                    try {
                        KeyStore ks = KeyStore.getInstance("AndroidKeyStore");
                        ks.load(null);
                        ks.deleteEntry(KEY);
                    } catch (GeneralSecurityException | IOException | RuntimeException ignored) {
                        // Preferences have already been cleared.
                    }
                });
            }
        }
        @JavascriptInterface public void finishApp() {
            runOnUiThread(MainActivity.this::finish);
        }
    }

    private boolean requestBnb(String action, String budget, String rounds) {
        synchronized (LOCK) {
            final long epoch = controlEpoch;
            if (bnbPending != 0 || !controlCurrent(epoch)) return false;
            final String env = mode, nonce = modeNonce;
            final long seq = ++bnbSequence;
            bnbPending = seq;
            if (main.post(() -> {
                synchronized (LOCK) {
                    if (bnbPending != seq || !controlCurrent(epoch) || !env.equals(mode)
                            || !nonce.equals(modeNonce) || isFinishing() || isDestroyed()) return;
                }
                control.bnb(epoch, env, nonce, seq, action, budget, rounds);
            })) return true;
            bnbPending = 0;
            return false;
        }
    }

    void bnbResult(long epoch, long seq, String env, String status, String payload) {
        synchronized (LOCK) {
            if (bnbPending != seq || epoch != controlEpoch || !mode.equals(env)) return;
            bnbPending = 0;
            if (!controlCurrent(epoch)) return;
        }
        evaluate("typeof window.onBnbStatus==='function'&&window.onBnbStatus('" + status
                + "'," + JSONObject.quote(payload) + ",'" + env + "')");
    }

    private void invalidateControlLocked() {
        bnbPending = 0;
        controlEpoch++;
        main.post(control::reset);
    }

    boolean controlCurrent(long epoch) {
        synchronized (LOCK) {
            return epoch == controlEpoch && foreground && paired && !pairing && !failed && !io.isShutdown();
        }
    }

    private boolean requestControl(boolean open) {
        synchronized (LOCK) {
            final long epoch = controlEpoch;
            if (!controlCurrent(epoch)) return false;
            final String env = mode, nonce = modeNonce;
            return main.post(() -> {
                if (controlCurrent(epoch) && !isFinishing() && !isDestroyed()) {
                    control.request(epoch, env, nonce, open);
                }
            });
        }
    }

    private boolean current(long ticket, long version) {
        synchronized (LOCK) {
            return foreground && !failed && generation == ticket && version == pairingVersion;
        }
    }

    private static boolean validRun(String env, String run) {
        return run.matches(env + "/[a-z][a-z0-9_]{0,63}/[A-Za-z0-9_.-]{1,100}");
    }

    private static String resultScript(boolean history, String status, String text,
                                       String env, String nonce) {
        String callback = history ? "window.onHistory" : "window.onSync";
        return "typeof " + callback + "==='function'&&" + callback + "('"
                + status + "'," + JSONObject.quote(text).replace("\u2028", "\\u2028")
                .replace("\u2029", "\\u2029") + ",'" + env + "','" + nonce + "')";
    }

    private boolean startFetch(String input, String run, String before) {
        synchronized (LOCK) {
            if (!foreground || failed || task != null || io.isShutdown()) return false;
            final String env = mode, nonce = modeNonce;
            if ("live".equals(env) && (!paired || !input.isEmpty())) return false;
            if (run != null && (!paired || !validRun(env, run)
                    || before == null || !before.matches("[0-9]{0,12}"))) return false;
            final long ticket = ++generation;
            final long version = pairingVersion;
            pairing = !input.isEmpty();
            if (pairing) invalidateControlLocked();
            fetchingHistory = run != null;
            requestTimeout = () -> {
                synchronized (LOCK) {
                    if (ticket != generation || task == null) return;
                    cancelLocked();
                }
                evaluate(resultScript(run != null, run == null ? "network" : "pending", "", env, nonce));
            };
            main.postDelayed(requestTimeout, fetchingHistory ? HISTORY_TIMEOUT_MS + 2000L : 18000L);
            task = io.submit(() -> fetch(ticket, version, input, run, before, env, nonce));
            return true;
        }
    }

    private void fetch(long ticket, long version, String input, String run, String before,
                       String env, String nonce) {
        final boolean history = run != null;
        final boolean live = "live".equals(env);
        HttpsURLConnection conn = null;
        String status = "error", text = "";
        try {
            if (!current(ticket, version)) return;
            final String token = input.isEmpty()
                    ? storage.submit(this::openCode).get(6, TimeUnit.SECONDS) : input;
            if (!token.matches("[!-~]{1,512}")) {
                status = input.isEmpty() ? "storage" : "unauthorized";
                return;
            }
            URL endpoint = new URL(BuildConfig.ENDPOINT);
            if (!"https".equals(endpoint.getProtocol()) || endpoint.getUserInfo() != null
                    || endpoint.getQuery() != null || endpoint.getRef() != null) return;
            endpoint = new URL(BuildConfig.ENDPOINT + "?env=" + env
                    + (history ? "&history=" + Uri.encode(run) + "&before=" + before : ""));
            final long deadline = SystemClock.elapsedRealtime() + HISTORY_TIMEOUT_MS;
            while (true) {
                long budget = history ? deadline - SystemClock.elapsedRealtime() : HISTORY_TIMEOUT_MS;
                if (budget <= 0L) { status = "pending"; return; }
                conn = (HttpsURLConnection) endpoint.openConnection();
                conn.setConnectTimeout((int) Math.min(10000L, budget));
                conn.setReadTimeout((int) Math.min(20000L, budget));
                conn.setInstanceFollowRedirects(false);
                conn.setUseCaches(false);
                conn.setRequestMethod("GET");
                conn.setRequestProperty("Accept", "application/json");
                conn.setRequestProperty("Cache-Control", "no-store");
                conn.setRequestProperty("Authorization", "Bearer " + token);
                synchronized (LOCK) {
                    if (!current(ticket, version)) return;
                    inFlight = conn;
                }
                int rc = conn.getResponseCode();
                if (rc == 200) break;
                if (rc == 401 || rc == 403) { status = live ? "error" : "unauthorized"; return; }
                if (rc != 202) return;
                if (!history) { status = "pending"; return; }
                synchronized (LOCK) {
                    if (!current(ticket, version)) return;
                    inFlight = null;
                }
                conn.disconnect();
                conn = null;
                if (deadline - SystemClock.elapsedRealtime() <= POLL_INTERVAL_MS) {
                    status = "pending";
                    return;
                }
                Thread.sleep(POLL_INTERVAL_MS);
            }
            String body;
            try (InputStream stream = conn.getInputStream()) {
                body = readText(stream, 256 * 1024);
            }
            JSONObject doc = new JSONObject(body);
            if (!env.equals(doc.opt("mode"))) return;
            if (live && Boolean.FALSE.equals(doc.opt("connected"))) {
                Object reason = doc.opt("reason");
                if (!"not_configured".equals(reason) && !"not_authorized".equals(reason)) return;
                status = "ok";
                text = body;
                return;
            }
            if (live && !Boolean.TRUE.equals(doc.opt("connected"))) return;
            if (history) {
                if (!run.equals(doc.opt("run")) || doc.optJSONArray("trades") == null
                        || !(doc.opt("more") instanceof Boolean)) return;
                status = "ok";
                text = body;
                return;
            }
            if (doc.optLong("asOf", 0L) <= 0L || doc.optJSONObject("market") == null) return;
            JSONArray strategies = doc.optJSONArray("strategies");
            if (strategies == null) return;
            for (int i = 0; i < strategies.length(); i++) {
                JSONObject strategy = strategies.optJSONObject(i);
                if (strategy == null) return;
                if (!strategy.isNull("run")) {
                    Object id = strategy.opt("run");
                    if (!(id instanceof String) || !validRun(env, (String) id)) return;
                }
            }
            if (!current(ticket, version)) return;
            if (!input.isEmpty()) {
                boolean saved = storage.submit(() -> {
                    if (!current(ticket, version)) return false;
                    String sealed = sealCode(key(KEY, true), CODE, token.getBytes(StandardCharsets.UTF_8));
                    if (!current(ticket, version)) return false;
                    return prefs.edit().putString(CODE, sealed).commit();
                }).get(6, TimeUnit.SECONDS);
                if (!saved) { status = "storage"; return; }
            }
            synchronized (LOCK) {
                if (!current(ticket, version)) return;
                paired = true;
                status = "ok";
                text = body;
            }
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
        } catch (IOException ex) {
            status = "network";
        } catch (Exception ex) {
            status = "error";
        } finally {
            if (conn != null) disconnect(conn);
            final String script = resultScript(history, status, text, env, nonce);
            runOnUiThread(() -> {
                synchronized (LOCK) {
                    if (ticket != generation) return;
                    if (requestTimeout != null) main.removeCallbacks(requestTimeout);
                    requestTimeout = null;
                    task = null;
                    pairing = false;
                    fetchingHistory = false;
                    inFlight = null;
                    if (!current(ticket, version)) return;
                }
                evaluate(script);
                if (!history && !input.isEmpty() && paired) updater.check(false);
            });
        }
    }

    static void disconnect(HttpsURLConnection conn) {
        try { conn.disconnect(); } catch (RuntimeException ignored) {}
    }

    private void cancelLocked() {
        generation++;
        pairing = false;
        if (requestTimeout != null) main.removeCallbacks(requestTimeout);
        requestTimeout = null;
        if (task != null) task.cancel(true);
        task = null;
        fetchingHistory = false;
        if (inFlight != null) {
            HttpsURLConnection old = inFlight;
            inFlight = null;
            new Thread(() -> disconnect(old), "pulse-disconnect").start();
        }
    }

    void evaluate(String script) {
        if (page == null || failed || isFinishing() || isDestroyed()) return;
        try {
            page.evaluateJavascript(script, null);
        } catch (RuntimeException | LinkageError ex) {
            failPage("页面通信中断，请重新打开。");
        }
    }

    @Override protected void onResume() {
        super.onResume();
        synchronized (LOCK) { foreground = true; }
        control.resume();
        updater.resume();
        if (paired) updater.check(false);
        if (!failed && !ready) main.postDelayed(pageTimeout, 15000L);
        if (page != null) {
            try {
                page.onResume();
                if (ready) evaluate("window.onVisibility(true)");
            } catch (RuntimeException | LinkageError ex) {
                failPage("页面恢复失败，请重新打开。");
            }
        }
    }

    @Override protected void onPause() {
        updater.pause();
        main.removeCallbacks(pageTimeout);
        synchronized (LOCK) {
            foreground = false;
            if (!control.awaitingUnlock()) { controlEpoch++; bnbPending = 0; }
            cancelLocked();
        }
        control.pause();
        if (ready) evaluate("window.onVisibility(false)");
        if (page != null) {
            try { page.onPause(); } catch (RuntimeException | LinkageError ex) {
                failPage("页面已停止，请重新打开。");
            }
        }
        super.onPause();
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == Control.UNLOCK) control.unlockResult(resultCode == RESULT_OK);
    }

    @Override public void onBackPressed() {
        if (!ready || page == null) { finish(); return; }
        evaluate("if(typeof window.appBack==='function'){window.appBack()}"
                + "else{window.Native.finishApp()}");
    }

    @Override protected void onDestroy() {
        if (updater != null) updater.destroy();
        synchronized (LOCK) {
            foreground = false;
            cancelLocked();
            io.shutdownNow();
        }
        if (control != null) control.destroy();
        main.removeCallbacksAndMessages(null);
        disposePage();
        super.onDestroy();
    }
}
