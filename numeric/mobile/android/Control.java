package cn.gqlab.pulse;

import android.app.AlertDialog;
import android.app.KeyguardManager;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.InputType;
import android.util.Base64;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigDecimal;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyFactory;
import java.security.SecureRandom;
import java.security.interfaces.RSAPublicKey;
import java.security.spec.MGF1ParameterSpec;
import java.security.spec.X509EncodedKeySpec;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicReference;

import javax.crypto.Cipher;
import javax.crypto.spec.OAEPParameterSpec;
import javax.crypto.spec.PSource;
import javax.net.ssl.HttpsURLConnection;

/** Only native controls can confirm a command, enter funds or bind credentials. */
@SuppressWarnings("deprecation")
final class Control {
    static final int UNLOCK = 1505;
    private static final String IP = "192.0.2.1";
    // A WebView proposal must go through the same native review as a manual selection.
    private enum Strategy {
        ZHIPU("zhipu", "智谱专版", "只交易智谱合约 ZHIPUUSDT。港股交易日按北京时间执行。\n08:00–08:30 做多\n09:30–11:00 做空\n13:00–13:30 做空"),
        ROTATE("rotate236", "原版 236 合约轮选", "在 236 个合约中排名，按规则交易第一名，可能交易智谱以外的合约。");

        final String id, name, scope;
        Strategy(String id, String name, String scope) {
            this.id = id;
            this.name = name;
            this.scope = scope;
        }
    }

    // Keep validated sliders immutable from the initial review through to encryption.
    private static final class Params {
        static Params defaults(Strategy strategy) {
            return new Params(60, strategy == Strategy.ROTATE ? 25 : 30, 1, 0, 100);
        }
        final int days, stop, samples, score, usage;

        private Params(int days, int stop, int samples, int score, int usage) {
            this.days = days;
            this.stop = stop;
            this.samples = samples;
            this.score = score;
            this.usage = usage;
        }

        private static int integer(JSONObject obj, String name, int min, int max) throws IOException {
            Object value = obj.opt(name);
            if (!(value instanceof Integer || value instanceof Long)) throw new IOException();
            long n = ((Number) value).longValue();
            if (n < min || n > max) throw new IOException();
            return (int) n;
        }

        static Params parse(JSONObject obj) throws IOException {
            if (obj == null || obj.length() != 6) throw new IOException();
            if (!"both".equals(obj.opt("side"))) throw new IOException();
            return new Params(integer(obj, "days", 30, 90), integer(obj, "stop", 1, 100),
                    integer(obj, "samples", 1, 90), integer(obj, "score", 0, 50),
                    integer(obj, "usage", 1, 100));
        }

        // No untrusted JSON or extra attributes are copied to the signed command.
        String json() {
            return "{\"days\":" + days + ",\"stop\":" + stop + ",\"samples\":" + samples
                    + ",\"score\":" + score + ",\"usage\":" + usage + ",\"side\":\"both\"}";
        }

        private static String percent(int tenths) {
            return tenths / 10 + "." + tenths % 10 + "%";
        }

        String summary(Strategy strategy) {
            String direction = "多空双向";
            if (strategy == Strategy.ZHIPU)
                return "固定时段  ·  " + direction + "\n每半小时止损 " + percent(stop) + "  ·  资金使用比例 " + usage + "%";
            return "回看 " + days + " 天  ·  最少样本 " + samples + "\n入选分数 > " + percent(score)
                    + "  ·  " + direction + "\n止损 " + percent(stop) + "  ·  资金使用比例 " + usage + "%";
        }
    }

    // Only a validated HTTPS control status can provide a plugin identity. In
    // particular a WebView proposal cannot select an ABI, a route or a digest.
    private static final class Plugin {
        final Strategy route;
        final String mode, name, id, version, digest, state;
        final int cadence;
        final boolean running, authorized;

        Plugin(JSONObject data) throws IOException {
            if (data == null) throw new IOException();
            Params.integer(data, "strategyAbi", 2, 2);
            mode = State.field(data, "env", "live|paper");
            route = State.field(data, "strategyRoute", "zhipu|rotate236").equals("zhipu")
                    ? Strategy.ZHIPU : Strategy.ROTATE;
            if (mode.equals("paper") && route != Strategy.ROTATE) throw new IOException();
            name = State.field(data, "name", "[\u3400-\u9fffA-Za-z0-9 ·_+().（）-]{1,64}");
            if (!name.equals(name.trim())) throw new IOException();
            id = State.field(data, "strategyId", "[a-z][a-z0-9_-]{0,47}");
            version = State.field(data, "strategyVersion", "[A-Za-z0-9][A-Za-z0-9._-]{0,63}");
            digest = State.field(data, "pluginDigest", "[a-f0-9]{64}");
            cadence = Params.integer(data, "strategyCadenceSec", 1, 86400);
            state = State.field(data, "strategyState", "UNKNOWN|STARTING|READY|BUSY|FAULT|DETACHED|REVOKED|OBSERVING");
            running = State.flag(data, "running");
            authorized = State.flag(data, "entryAuthorized");
            if (authorized && (!running || !(state.equals("READY") || state.equals("BUSY")))) throw new IOException();
        }

        String label() { return name + " · " + route.id; }
        String details() {
            return label() + "\nID  " + id + "  ·  版本  " + version + "\n"
                    + (route == Strategy.ZHIPU ? "仅 ZHIPUUSDT" : "236 个合约范围内")
                    + "  ·  决策间隔 " + cadence + " 秒\nSHA-256\n" + digest;
        }
    }

    private static final class Risk {
        final int stop, usage;
        Risk(int stop, int usage) {
            this.stop = stop;
            this.usage = usage;
        }
        boolean valid() { return stop >= 1 && stop <= 100 && usage >= 1 && usage <= 100; }
        String json() { return "{\"stop\":" + stop + ",\"usage\":" + usage + "}"; }
    }

    private static final class Plan {
        final Strategy strategy;
        final Params params;
        final Plugin plugin;
        final Risk risk;

        Plan(Strategy strategy, Params params) {
            this.strategy = strategy;
            this.params = params;
            plugin = null;
            risk = null;
        }

        Plan(Plugin plugin, Risk risk) {
            strategy = plugin.route;
            params = null;
            this.plugin = plugin;
            this.risk = risk;
        }

        static Plan parse(String json) throws Exception {
            if (json == null || json.isEmpty() || json.length() > 512) throw new IOException();
            JSONObject doc = new JSONObject(json);
            if (doc.length() != 2) throw new IOException();
            for (Strategy strategy : Strategy.values()) {
                if (strategy.id.equals(doc.opt("strategy"))) {
                    Params params = Params.parse(doc.optJSONObject("params"));
                    if (strategy == Strategy.ZHIPU && (params.days != 60 || params.samples != 1 || params.score != 0))
                        throw new IOException();
                    return new Plan(strategy, params);
                }
            }
            throw new IOException();
        }
    }
    private static final String AMOUNT = "(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,8})?";
    private static final int INK = 0xff111111, MUTED = 0xff545454,
            SURFACE = 0xffffffff, RED = 0xffb42336;
    private static final long POLL_MS = 3000L, LIMIT_MS = 45000L;

    private final MainActivity host;
    private final Callable<String> token;
    private final Callable<byte[]> proof;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final AtomicReference<HttpsURLConnection> connection = new AtomicReference<>();
    private volatile long generation;
    private long epoch;
    private String env, nonce;
    private Panel panel;
    private boolean busy, readingStatus;
    private Credentials credentials;
    private Command unlocking;
    private boolean unlocked;
    private Command pending;
    private Bnb bnb;
    private final Runnable bnbTimeout = () -> {
        if (bnb == null) return;
        cancelWork();
        close();
        finishBnb("error", "");
    };
    private final Runnable poll = () -> exchange(null);
    private final Runnable timeout = this::timedOut;

    private void timedOut() {
        if (pending == null || !host.controlCurrent(epoch)) return;
        cancelWork();
        finishBnb("error", "");
        publish("pending", null);
        if (panel != null) notice("尚未确认操作结果。请求可能已生效，请先刷新状态，避免重复操作。");
    }

    Control(MainActivity host, Callable<String> token, Callable<byte[]> proof) {
        this.host = host;
        this.token = token;
        this.proof = proof;
    }

    private boolean live() { return "live".equals(env); }
    private String title() { return live() ? "实盘管理" : "模拟盘管理"; }
    private boolean active(long job, long session) {
        return job == generation && host.controlCurrent(session);
    }

    void request(long session, String mode, String id, boolean open) {
        if (host.isDestroyed() || host.isFinishing() || unlocking != null || bnb != null) return;
        if (epoch != session) reset();
        epoch = session;
        env = mode;
        nonce = id;
        if (panel != null) return; // A background refresh must never replace a form.
        if (open) progress(busy && pending != null ? "正在确认操作结果…" : "正在核对服务器状态…");
        if (!busy) {
            busy = readingStatus = true;
            exchange(null);
        }
    }

    void openPlan(long session, String mode, String id, String json) {
        if (!"live".equals(mode) || !host.controlCurrent(session) || host.isDestroyed()
                || host.isFinishing() || unlocking != null || bnb != null || panel != null || (busy && !readingStatus)) return;
        if (epoch != session) reset();
        epoch = session;
        env = mode;
        nonce = id;
        final Plan proposal;
        try {
            proposal = Plan.parse(json);
        } catch (Exception e) {
            notice("策略参数无效。请返回策略广场核对参数，本次未启动。");
            return;
        }
        request(session, mode, id, true);
        // Attach to this one status dialog only. Closing it drops the proposal.
        if (panel != null) panel.proposal = proposal;
    }

    // Only validated scalar fields are re-encoded for the page. Never forward the response body.
    private static final class State {
        final String lastId, result, available, cap;
        final Object bnbLive, bnbPaper;
        final long asOf;
        final boolean liveBound, liveRunning, paperRunning, busy, ready;

        // Absent routes use the legacy protocol. A null entry explicitly
        // blocks a route. A malformed catalog must not disable Stop.
        private final HashMap<String, Plugin> plugins = new HashMap<>();
        final boolean catalogValid;
        final java.util.Set<String> exitReview = new java.util.HashSet<>();

        State(String body) throws Exception {
            JSONObject d = new JSONObject(body);
            // Withhold the old allow-list target whenever egress cannot be confirmed.
            // A changed IP must not prevent the user stopping an existing strategy.
            ready = flag(d, "ready") && IP.equals(d.opt("ip"));
            lastId = field(d, "lastId", "(?:[0-9a-f]{32})?");
            String code = field(d, "result", "[a-z_]{1,32}");
            result = reason(code) == null ? "failed" : code;
            available = field(d, "available", "[0-9]{1,16}(?:\\.[0-9]{1,8})?");
            cap = field(d, "cap", AMOUNT);
            asOf = d.optLong("asOf", 0L);
            if (asOf <= 0 || asOf > 9999999999L) throw new IOException();
            liveBound = flag(d, "liveBound");
            liveRunning = flag(d, "liveRunning");
            paperRunning = flag(d, "paperRunning");
            busy = flag(d, "busy");
            bnbPaper = d.opt("bnbPaper");
            bnbLive = d.opt("bnbLive");
            catalogValid = parsePlugins(d);
        }

        private boolean parsePlugins(JSONObject status) {
            try {
                if (status.has("exitReviewRoutes")) {
                    JSONArray needsReview = status.optJSONArray("exitReviewRoutes");
                    if (needsReview == null || needsReview.length() > 3) return false;
                    for (int i = 0; i < needsReview.length(); i++) {
                        Object value = needsReview.opt(i);
                        if (!(value instanceof String) || !((String) value).matches("live/(zhipu|rotate236)|paper/rotate236")
                                || !exitReview.add((String) value)) return false;
                    }
                }
                if (status.has("blockedRoutes")) {
                    JSONArray blocked = status.optJSONArray("blockedRoutes");
                    if (blocked == null || blocked.length() > 3) return false;
                    for (int i = 0; i < blocked.length(); i++) {
                        Object value = blocked.opt(i);
                        if (!(value instanceof String) || !((String) value).matches("live/(zhipu|rotate236)|paper/rotate236")
                                || plugins.containsKey(value)) return false;
                        plugins.put((String) value, null);
                    }
                }
                if (status.has("plugins")) {
                    JSONArray installed = status.optJSONArray("plugins");
                    if (installed == null || installed.length() > 3) return false;
                    for (int i = 0; i < installed.length(); i++) {
                        Plugin plugin = new Plugin(installed.optJSONObject(i));
                        String key = plugin.mode + "/" + plugin.route.id;
                        if (plugins.containsKey(key) || (plugin.mode.equals("paper")
                                ? plugin.running != paperRunning : plugin.running && !liveRunning)) return false;
                        plugins.put(key, plugin);
                    }
                }
                return true;
            } catch (IOException invalid) {
                return false;
            }
        }

        boolean legacy(String mode, Strategy route) {
            return catalogValid && !plugins.containsKey(mode + "/" + route.id);
        }

        Plugin plugin(String mode, Strategy route) {
            return catalogValid ? plugins.get(mode + "/" + route.id) : null;
        }

        private static String field(JSONObject d, String k, String pattern) throws IOException {
            Object v = d.opt(k);
            if (!(v instanceof String) || !((String) v).matches(pattern)) throw new IOException();
            return (String) v;
        }

        private static boolean flag(JSONObject d, String k) throws IOException {
            Object v = d.opt(k);
            if (!(v instanceof Boolean)) throw new IOException();
            return (Boolean) v;
        }

        // Validate the exact native selection again before serializing it. A
        // legacy plan may never silently authorize an installed ABI 2 package.
        boolean approves(String mode, boolean start, Plan plan) {
            boolean real = mode.equals("live");
            if (real ? !liveBound || (!start && !liveRunning) : !start || paperRunning) return false;
            if (plan == null) return !real && legacy(mode, Strategy.ROTATE);
            if (plan.plugin == null)
                return real && legacy(mode, plan.strategy) && start == (plan.params != null);
            return plugin(mode, plan.strategy) == plan.plugin && start != plan.plugin.running
                    && (real && start ? plan.risk != null && plan.risk.valid() : plan.risk == null);
        }

        boolean fresh() {
            long age = System.currentTimeMillis() / 1000L - asOf;
            return age >= -20 && age <= 120;
        }

        String json() {
            return "{\"asOf\":" + asOf + ",\"liveBound\":" + liveBound
                    + ",\"liveRunning\":" + liveRunning + ",\"paperRunning\":" + paperRunning
                    + ",\"busy\":" + busy + ",\"ready\":" + ready + ",\"lastId\":\"" + lastId
                    + "\",\"result\":\"" + result + "\",\"available\":\"" + available
                    + "\",\"cap\":\"" + cap + "\"}";
        }
    }

    static boolean validBnb(String action, String cap, String rounds) {
        if (cap == null || rounds == null) return false;
        if ("stop".equals(action)) return cap.isEmpty() && rounds.isEmpty();
        return "start".equals(action) && cap.length() <= 11
                && cap.matches("(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,2})?")
                && new BigDecimal(cap).signum() > 0 && rounds.matches("[1-9]|[1-3][0-9]|4[0-8]");
    }

    private static final class Bnb {
        final String action, cap, rounds;
        final long seq, until;
        Bnb(long seq, String action, String cap, String rounds) {
            this.seq = seq; this.action = action; this.cap = cap; this.rounds = rounds;
            until = SystemClock.elapsedRealtime() + ("status".equals(action) ? 15000 : 90000);
        }
    }

    void bnb(long session, String mode, String id, long seq, String action, String cap, String rounds) {
        if (epoch != session) reset();
        if (unlocking != null || panel != null || bnb != null || (busy && !readingStatus)) {
            host.bnbResult(session, seq, mode, "error", "");
            return;
        }
        epoch = session; env = mode; nonce = id;
        bnb = new Bnb(seq, action, cap, rounds);
        main.postDelayed(bnbTimeout, bnb.until - SystemClock.elapsedRealtime());
        if (!busy) {
            busy = readingStatus = true;
            exchange(null);
        }
    }

    private void finishBnb(String status, String data) {
        if (bnb == null) return;
        main.removeCallbacks(bnbTimeout);
        Bnb req = bnb;
        bnb = null;
        host.bnbResult(epoch, req.seq, env, status, data);
    }

    private void receiveBnb(State s, boolean completed) {
        final Bnb req = bnb;
        try {
            if (s == null || !s.fresh() || SystemClock.elapsedRealtime() >= req.until) throw new IOException();
            Object raw = live() ? s.bnbLive : s.bnbPaper;
            if (!(raw instanceof String) || ((String) raw).length() > 450) throw new IOException();
            JSONObject data = new JSONObject((String)raw);
            if (!env.equals(data.opt("mode"))) throw new IOException();
            String phase = State.field(data, "state", "stopped|running|blocked|pending|paused");
            boolean active = State.flag(data, "active");
            boolean ready = State.flag(data, "ready") && !s.busy && s.ready && (!live() || s.liveBound);
            String amount = "(?:0|[1-9][0-9]{0,15})(?:[.][0-9]{1,8})?";
            String budget = State.field(data, "budget", amount);
            Object rounds = data.opt("rounds");
            if (!(rounds instanceof Integer || rounds instanceof Long)
                    || ((Number)rounds).longValue() < 0 || ((Number)rounds).longValue() > 48) throw new IOException();
            String safe = new JSONObject().put("mode", env).put("active", active).put("ready", ready)
                    .put("state", phase).put("budget", budget).put("rounds", rounds)
                    .put("remaining", State.field(data, "remaining", amount))
                    .put("quantity", State.field(data, "quantity", amount))
                    .put("reason", State.field(data, "reason", "[一-龥A-Za-z0-9，。、：！；（）% ·_/+()-]{0,100}"))
                    .toString();
            if (completed || "status".equals(req.action)) {
                finishBnb("ok", safe);
                return;
            }
            boolean start = "start".equals(req.action);
            if (s.busy || (start ? (!ready || active || !"stopped".equals(phase))
                    : !(active || (new BigDecimal(budget).signum() > 0
                    && phase.matches("pending|paused|blocked"))))) throw new IOException();
            confirmBnb(s, req, start);
        } catch (Exception invalid) {
            finishBnb("error", "");
        }
    }

    private void confirmBnb(State s, Bnb req, boolean start) {
        Panel p = new Panel((live() ? "实盘" : "模拟盘") + " · BNB 手续费对冲", live());
        p.bnbReview = true;
        if (start) {
            p.text("总预算 " + req.cap + " USDT · " + req.rounds + " 轮", INK);
            p.text(live() ? "将使用真实资金买入 BNB 并开空合约，可能发生资金费、滑点和强平损失。仅使用专用 BNB，账户内其他交易也会消耗这些 BNB。"
                    : "仅模拟对冲，不动用真实资金。", live() ? RED : MUTED);
        } else p.text("停止后保留已有仓位和挂单，停止自动补币与风险管理。请自行处理。", RED);
        String phrase = start ? "BNB专用并接受全账户扣费" : "停止BNB对冲";
        boolean protect = live();
        if (protect && start) p.text("请输入“" + phrase + "”确认。", RED);
        EditText typed = !protect ? null : start
                ? p.input(phrase, InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS)
                : fallback(p, phrase);
        TextView error = p.text("", RED);
        p.button(start ? "确认启动对冲" : "确认停止对冲", protect || !start ? RED : INK, () -> {
            if (bnb != req || !confirmed(typed, phrase, error)) return;
            KeyguardManager lock = host.getSystemService(KeyguardManager.class);
            prepare(s, "bnb_" + req.action, req.cap, null, null,
                    protect && (typed == null || lock == null || lock.isDeviceSecure()));
        });
        p.button("取消", MUTED, () -> { close(); finishBnb("cancelled", ""); });
        p.show();
    }

    private void publish(String status, State state) {
        if (!host.controlCurrent(epoch)) return;
        host.evaluate("typeof window.onControl==='function'&&window.onControl('" + status
                + "'," + JSONObject.quote(state == null ? "" : state.json())
                + ",'" + env + "','" + nonce + "')");
    }

    private static String reason(String code) {
        switch (code) {
            case "idle": return "";
            case "ok": return "服务器已确认操作。";
            case "invalid_key": return "API 密钥无效，请核对后重新输入。";
            case "ip_denied": case "ip_changed": return "服务器访问验证失败，请刷新状态并核对币安 API 的访问限制。";
            case "unsafe_key": return "请检查 API 访问限制，并关闭提现和划转权限。";
            case "no_futures": return "请检查合约账户和 API 的合约交易权限。";
            case "account_mode": return "实盘需双向持仓、单资产模式。交易合约须为逐仓并关闭自动追加保证金。请在币安核对，程序不会替你切换。";
            case "not_flat": return "相关合约存在仓位或挂单，本次操作已跳过。未撤单或平仓。";
            case "strategy_mismatch": case "not_running": return "所选策略未运行，本次操作未生效。";
            case "invalid_strategy": return "策略选择无效，请刷新后重新选择。";
            case "market_closed": return "当前交易时段或合约状态不允许启动。";
            case "no_balance": return "合约账户可用资金不足。";
            case "network": return "服务器暂时无法核实交易所状态，请稍后刷新。";
            case "clock": case "expired": return "请求已过期，请核对手机时间并刷新。";
            case "wrong_device": return "请使用首次绑定 API 的设备管理实盘。";
            case "already_bound": return "服务器已绑定 API，无法覆盖。";
            case "not_bound": return "请先绑定 API。";
            case "already_running": return "所选策略已在运行，未重复启动或覆盖参数。";
            case "invalid_cap": return "核对净投入本金和已结算盈亏，策略权益须大于零且不超过账户可用余额。";
            case "not_ready": return "服务器尚未就绪，请刷新后再试。";
            case "validation_failed": case "invalid_request": return "操作未通过服务器验证。";
            case "service_failed": case "failed": return "操作未成功，请刷新核对服务器和账户状态。";
            default: return null;
        }
    }

    private void exchange(Command send) {
        final long job = generation, session = epoch;
        worker.execute(() -> {
            if (!active(job, session)) return;
            HttpsURLConnection c = null;
            State state = null;
            String status = "error";
            try {
                String bearer = token.call();
                if (!bearer.matches("[!-~]{1,512}")) { status = "unauthorized"; return; }
                URL base = new URL(BuildConfig.ENDPOINT);
                if (!"https".equals(base.getProtocol()) || base.getUserInfo() != null
                        || base.getQuery() != null || base.getRef() != null) return;
                URL url = new URL(BuildConfig.ENDPOINT + (send == null ? "?control=status" : "?control=submit"));
                c = (HttpsURLConnection) url.openConnection();
                connection.set(c);
                c.setConnectTimeout(8000);
                c.setReadTimeout(10000);
                c.setUseCaches(false);
                c.setInstanceFollowRedirects(false);
                c.setRequestMethod(send == null ? "GET" : "PUT");
                c.setRequestProperty("Cache-Control", "no-store");
                c.setRequestProperty("Accept", "application/json");
                c.setRequestProperty("Authorization", "Bearer " + bearer);
                if (!active(job, session)) return;
                if (send != null) {
                    c.setDoOutput(true);
                    c.setRequestProperty("Content-Type", "application/json");
                    c.setFixedLengthStreamingMode(send.body.length);
                    try (OutputStream stream = c.getOutputStream()) {
                        if (!active(job, session) || !send.valid()) return;
                        stream.write(send.body);
                    }
                }
                int rc = c.getResponseCode();
                if (rc == 401 || rc == 403) status = "unauthorized";
                else if (rc == 409) status = "busy";
                else if (send != null && rc == 202) status = "pending";
                else if (send == null && rc == 200) {
                    try (InputStream stream = c.getInputStream()) {
                        state = new State(MainActivity.readText(stream, 8192));
                    }
                    status = "ok";
                }
            } catch (IOException e) {
                status = "network";
            } catch (Exception e) {
                status = "error";
            } finally {
                if (c != null) {
                    connection.compareAndSet(c, null);
                    MainActivity.disconnect(c);
                }
                final State doc = state;
                final String code = status;
                main.post(() -> {
                    if (active(job, session) && !host.isFinishing() && !host.isDestroyed()) {
                        received(code, doc);
                    }
                });
            }
        });
    }

    private void received(String status, State s) {
        readingStatus = false;
        String note = "";
        boolean completed = pending != null;
        if (pending != null) {
            if (s != null && pending.id.equals(s.lastId) && !"idle".equals(s.result)) {
                note = "ok".equals(s.result) ? pending.success() : reason(s.result);
            } else if ("pending".equals(status) || "network".equals(status) || s != null) {
                // A timeout after writing is ambiguous. Poll by ID, never resubmit a command.
                publish("pending", null);
                main.postDelayed(poll, POLL_MS);
                return;
            }
            pending = null;
            main.removeCallbacks(timeout);
        }
        busy = false;
        publish("busy".equals(status) ? "pending" : status, s);
        if (bnb != null) {
            if (completed) {
                boolean visible = panel != null;
                close();
                if (s == null || !"ok".equals(s.result)) finishBnb("error", "");
                else receiveBnb(s, true);
                if (visible) {
                    Panel result = new Panel(title() + " · BNB 对冲", live());
                    result.text(note.isEmpty() ? "尚未核实结果，请刷新对冲状态。" : note,
                            s != null && "ok".equals(s.result) ? INK : RED);
                    result.button("关闭", INK, this::close);
                    result.show();
                }
            } else if ("unauthorized".equals(status)) finishBnb("unauthorized", "");
            else receiveBnb(s, false);
            return;
        }
        if (panel == null) return;
        if (s != null && panel.proposal != null && live()) {
            if (!s.legacy(env, panel.proposal.strategy))
                overview(s, "旧卡片不能启动当前策略。请在管理面板核对服务器上的插件和风险设置。");
            else if (s.liveBound && valid(s, "start")) review(s, panel.proposal);
            else overview(s, !s.liveBound ? "请先绑定 API。绑定后请回到策略广场重新选择参数。"
                    : "本次未启动，已有策略和参数保持不变。");
        } else if (s != null) overview(s, note);
        else if ("unauthorized".equals(status)) notice("未取得管理权限，请检查本机配对。");
        else if ("busy".equals(status)) notice("服务器正在处理另一项操作，请稍后刷新。");
        else notice("未能核实服务器状态，请检查网络后刷新。");
    }

    private final class Panel {
        Plan proposal;
        boolean bnbReview;
        final LinearLayout content = new LinearLayout(host);
        final ArrayList<EditText> fields = new ArrayList<>();
        final AlertDialog dialog;
        final int pad = Math.round(8 * host.getResources().getDisplayMetrics().density);

        Panel(String title, boolean secure) {
            ScrollView scroll = new ScrollView(host);
            content.setOrientation(LinearLayout.VERTICAL);
            scroll.setBackgroundColor(SURFACE);
            content.setPadding(3 * pad, pad, 3 * pad, 2 * pad);
            scroll.addView(content);
            dialog = new AlertDialog.Builder(host).setTitle(title).setView(scroll).create();
            dialog.setCanceledOnTouchOutside(false);
            if (secure) dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
            dialog.getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
            dialog.setOnDismissListener(d -> {
                wipe();
                if (panel == this) {
                    panel = null;
                    if (bnbReview) finishBnb("cancelled", "");
                }
            });
        }

        TextView text(String s, int color) {
            TextView v = new TextView(host);
            v.setText(s);
            v.setTextColor(color);
            v.setTextSize(color == INK ? 17 : 15);
            v.setPadding(0, pad, 0, pad);
            content.addView(v);
            return v;
        }

        EditText input(String hint, int type) {
            EditText v = new EditText(host);
            v.setSaveEnabled(false);
            v.setSaveFromParentEnabled(false);
            v.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS);
            if (Build.VERSION.SDK_INT >= 29) {
                v.setImportantForContentCapture(View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS);
            }
            v.setFilterTouchesWhenObscured(true);
            v.setSingleLine(true);
            v.setTextColor(INK);
            v.setHintTextColor(MUTED);
            v.setHint(hint);
            v.setInputType(type);
            v.setImeOptions(EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
            fields.add(v);
            content.addView(v);
            return v;
        }

        void button(String text, int color, Runnable action) {
            Button button = new Button(host);
            button.setAllCaps(false);
            button.setText(text);
            button.setTextColor(color);
            button.setFilterTouchesWhenObscured(true);
            button.setOnClickListener(v -> {
                if (panel == this && dialog.isShowing() && host.controlCurrent(epoch)
                        && !host.isFinishing() && !host.isDestroyed()) action.run();
            });
            content.addView(button);
        }

        void show() {
            close();
            panel = this;
            dialog.show();
        }

        void wipe() {
            for (EditText v : fields) v.getText().clear();
            fields.clear();
        }
    }

    private void close() {
        if (panel == null) return;
        Panel old = panel;
        panel = null;
        old.wipe();
        old.dialog.dismiss();
    }

    private void progress(String message) {
        Panel p = new Panel(title(), false);
        p.text(message, MUTED);
        p.button("关闭", INK, this::close);
        p.show();
    }

    private void refresh() {
        close();
        request(epoch, env, nonce, true);
    }

    private void notice(String message) {
        finishBnb("error", "");
        Panel p = new Panel(title(), false);
        p.text(message, RED);
        p.button("刷新状态", INK, this::refresh);
        p.button("关闭", INK, this::close);
        p.show();
    }

    private void overview(State s, String note) {
        Panel p = new Panel(title(), false);
        boolean running = live() ? s.liveRunning : s.paperRunning;
        if (!note.isEmpty()) p.text(note, "ok".equals(s.result) ? INK : RED);
        p.text((live() ? "实盘策略" : "模拟盘策略")
                + (running ? " · 服务运行中" : " · 未启动"), INK);
        if (live()) {
            p.text("双向持仓 · 逐仓 · 关闭自动追加保证金。策略按各自成交记账，同向共仓有共同强平风险。运行时请勿手动操作策略合约。", MUTED);
            p.text(s.liveBound ? "币安合约 API 已绑定" : "币安合约 API 尚未绑定", MUTED);
            if (s.liveBound) {
                p.text("上次核验可用资金  " + s.available + " USDT", MUTED);
                if (running) p.text((s.legacy(env, Strategy.ZHIPU) && s.legacy(env, Strategy.ROTATE)
                        ? "智谱和轮选" : "") + "净投入本金合计（不含 BNB）  " + s.cap + " USDT", INK);
            }
        }
        if (!s.catalogValid) p.text("服务器插件信息不完整。请刷新核对，暂停启动及调整本金。", RED);
        else for (Strategy route : Strategy.values()) {
            if (!live() && route != Strategy.ROTATE) continue;
            if (s.exitReview.contains(env + "/" + route.id))
                p.text(route.id + " 连续平仓未成交，已暂停自动重试。请立即核对交易所持仓、挂单和保护单。", RED);
            Plugin installed = s.plugin(env, route);
            if (installed != null) {
                p.text(installed.details(), INK);
                p.text(!installed.running ? "服务未启动" : "服务运行中 · " + installed.state
                        + (installed.authorized && s.fresh() ? " · 已授权开仓" : " · 未确认开仓授权"),
                        installed.running && (!installed.authorized || !s.fresh()) ? RED : MUTED);
            } else if (!s.legacy(env, route)) {
                p.text(route.id + " 插件缺失或损坏，暂停启动及调整本金。", RED);
            }
        }
        if (s.busy) p.text("服务器正在处理请求，请稍后刷新。", MUTED);
        else {
            if (running && live()) {
                p.button("停止单个策略", RED, () -> chooseRunning(s, true));
                p.button("停止全部实盘策略", RED, () -> confirm(s, "stop_all", "", null));
            } else if (running) p.button("停止策略", RED, () -> confirm(s, "stop", "", null));
            if (!s.fresh()) p.text("状态已过期，请核对手机时间后刷新。", RED);
            else if (!s.ready) p.text("服务器暂未就绪，请稍后刷新。", RED);
            else if (live() && !s.liveBound && !running) {
                p.text("绑定只验证并保存密钥，不会启动策略。", MUTED);
                p.button("绑定 API", INK, () -> bind(s));
            } else if (live() && s.liveBound) {
                if (running && s.catalogValid) p.button("调整单个策略本金", INK, () -> chooseRunning(s, false));
                p.text("两套策略可同时运行。每套单独确认本金，服务器会拒绝重复启动。", INK);
                for (Strategy strategy : Strategy.values()) {
                    Plugin plugin = s.plugin(env, strategy);
                    if (plugin != null && !plugin.running)
                        p.button("启动插件 · " + plugin.label(), INK, () -> amount(s, "start", new Plan(plugin, null)));
                    else if (s.legacy(env, strategy))
                        p.button("启动" + strategy.name, INK, () -> review(s, new Plan(strategy, Params.defaults(strategy))));
                }
            } else if (!live() && !running) {
                Plugin plugin = s.plugin(env, Strategy.ROTATE);
                if (plugin != null) p.button("启动插件 · " + plugin.label(), INK,
                        () -> confirm(s, "start", "", new Plan(plugin, null)));
                else if (s.legacy(env, Strategy.ROTATE)) p.button("启动策略", INK, () -> confirm(s, "start", "", null));
            }
        }
        p.button("刷新状态", MUTED, this::refresh);
        p.button("关闭", INK, this::close);
        p.show();
    }

    private static boolean valid(State state, String op) {
        return !state.busy && ("stop".equals(op) || (state.ready && state.fresh()));
    }

    private void bind(State s) {
        if (!live() || s.liveBound || s.liveRunning || !valid(s, "bind")) { refresh(); return; }
        Panel p = new Panel("绑定币安合约 API", true);
        TextView label = p.text("币安 IP 白名单  " + IP, INK);
        p.button("复制 IP", INK, () -> {
            if (!live() || !valid(s, "bind")) { refresh(); return; }
            try {
                ClipboardManager manager = host.getSystemService(ClipboardManager.class);
                manager.setPrimaryClip(ClipData.newPlainText("服务器 IP", IP));
                label.setText("已复制  " + IP);
            } catch (RuntimeException e) {
                label.setText("请手动填写  " + IP);
            }
        });
        p.text("将上方地址加入币安 API 白名单。使用 HMAC 密钥，仅开放读取和合约交易，关闭提现和划转。", INK);
        p.text("API 密钥将加密发送，仅保存在服务器。绑定不会启动策略。"
                + "首次绑定后只有这台手机可管理实盘。清除应用数据或卸载会丢失设备凭据。", MUTED);
        int type = InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS;
        EditText key = p.input("API Key", type);
        EditText secret = p.input("API Secret", type);
        EditText typed = fallback(p, "确认绑定");
        TextView error = p.text("", RED);
        p.button("验证并绑定", INK, () -> {
            if (!validKey(key.getText()) || !validKey(secret.getText())) {
                error.setText("请核对两项密钥，每项应为 16 至 80 位英文字母和数字。");
                return;
            }
            if (!confirmed(typed, "确认绑定", error)) return;
            prepare(s, "bind", "", null, new Credentials(key.getText(), secret.getText()), typed == null);
        });
        p.button("取消", MUTED, this::close);
        p.show();
    }

    private static boolean validKey(CharSequence value) {
        if (value.length() < 16 || value.length() > 80) return false;
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (!(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9')) return false;
        }
        return true;
    }

    private void describeParams(Panel p, Plan plan) {
        p.text(plan.params.summary(plan.strategy), INK);
        p.text(plan.strategy == Strategy.ROTATE ? "第一名的分数或样本数不满足条件时跳过，不顺延。"
                : "多、空、空的顺序固定。同向连续持有，止损后可在下一有效半小时重新开仓。", MUTED);
        p.text("手续费和滑点设置仅用于回测试算。实盘以实际成交和扣费为准。", MUTED);
    }

    private void review(State s, Plan plan) {
        if (!live() || !s.liveBound || !valid(s, "start") || !s.legacy(env, plan.strategy)) { refresh(); return; }
        Panel p = new Panel("实盘 · 核对策略参数", false);
        p.text(plan.strategy.name, INK);
        p.text(plan.strategy.scope, MUTED);
        describeParams(p, plan);
        if (s.liveRunning) p.text("已有实盘策略运行。启动另一套将同时交易，重复启动同一套会被拒绝。", RED);
        p.button("确认参数，填写本金", INK, () -> amount(s, "start", plan));
        p.button("取消", MUTED, this::close);
        p.show();
    }

    private void chooseRunning(State s, boolean stop) {
        if (!live() || !s.liveRunning || (!stop && !s.liveBound)
                || !valid(s, stop ? "stop" : "budget")) { refresh(); return; }
        Panel p = new Panel(stop ? "实盘 · 停止单个策略" : "实盘 · 调整单个策略本金", false);
        p.text(stop ? "请选择要停止的策略。另一套策略保持原状。" : "请选择要调整本金的策略。另一套策略的本金保持不变。", INK);
        for (Strategy strategy : Strategy.values()) {
            Plugin plugin = s.plugin(env, strategy);
            boolean legacy = s.legacy(env, strategy);
            if (!stop && !legacy && (plugin == null || !plugin.running)) continue;
            Plan selected = plugin != null ? new Plan(plugin, null) : new Plan(strategy, null);
            String label = legacy ? strategy.name : plugin != null ? plugin.label() : "交易通道 · " + strategy.id;
            p.button(label, stop ? RED : INK, () -> {
                if (stop) confirm(s, "stop", "", selected);
                else amount(s, "budget", selected);
            });
        }
        p.button("取消", MUTED, this::close);
        p.show();
    }

    private void amount(State s, String op, Plan plan) {
        boolean start = "start".equals(op);
        if (!live() || !s.liveBound || plan == null || (!start && (!"budget".equals(op) || !s.liveRunning))
                || !valid(s, op)) { refresh(); return; }
        boolean plugin = plan.plugin != null;
        if (plugin ? plan.plugin != s.plugin(env, plan.strategy) || start == plan.plugin.running
                : !s.legacy(env, plan.strategy) || start != (plan.params != null)) { refresh(); return; }
        String title = start ? "投入本金" : "调整后净投入本金";
        Panel p = new Panel("实盘 · " + title, plugin);
        if (plugin) p.text(plan.plugin.details(), INK);
        else {
            p.text(plan.strategy.name, INK);
            p.text(plan.strategy.scope, MUTED);
        }
        // The status cap is an aggregate and cannot be used as an individual starting value.
        if (!start) p.text("填写这一套策略调整后的本金总额。不要填增减差额或两套策略合计。", RED);
        p.text("上次核验账户可用余额  " + s.available + " USDT", MUTED);
        p.text("策略权益为净投入本金加已结算净盈亏。"
                + (!start ? "资金使用比例保持不变。" : plugin ? "请填写止损和资金使用比例。"
                   : "资金使用比例为策略权益的 " + plan.params.usage + "%。")
                + "亏损不会自动从其他资金补齐。", MUTED);
        p.text(start ? "请确认已设为双向持仓，交易合约为逐仓且关闭自动追加保证金。"
                     : "只能在策略空仓、没有挂单且结算完成后调整。减少本金会释放策略额度，不会转出钱包资金。", MUTED);
        EditText v = p.input(title + "（USDT）", InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_FLAG_DECIMAL);
        if (plugin && start) p.text("止损填写千分数 1～100，例如填 25 表示 2.5%。资金使用比例填写整数百分比 1～100。", MUTED);
        EditText stop = plugin && start ? p.input("止损（‰）", InputType.TYPE_CLASS_NUMBER) : null;
        EditText usage = plugin && start ? p.input("资金使用比例（%）", InputType.TYPE_CLASS_NUMBER) : null;
        TextView error = p.text("", RED);
        p.button("下一步", INK, () -> {
            String entered = v.getText().toString();
            if (!entered.matches(AMOUNT) || new BigDecimal(entered).signum() <= 0) {
                error.setText("请输入大于 0 的金额，整数和小数部分各最多 8 位。");
                return;
            }
            String cap = new BigDecimal(entered).stripTrailingZeros().toPlainString();
            if (plugin && start) {
                String a = stop.getText().toString(), b = usage.getText().toString();
                if (!a.matches("[1-9][0-9]?|100") || !b.matches("[1-9][0-9]?|100")) {
                    error.setText("止损千分数和资金使用百分比均须为 1～100 的整数。");
                    return;
                }
                confirm(s, op, cap, new Plan(plan.plugin, new Risk(Integer.parseInt(a), Integer.parseInt(b))));
            } else confirm(s, op, cap, plan);
        });
        p.button("取消", MUTED, this::close);
        p.show();
    }

    private void confirm(State s, String op, String cap, Plan plan) {
        boolean all = "stop_all".equals(op), stop = all || "stop".equals(op), budget = "budget".equals(op);
        boolean protect = live() && !stop;
        // An omitted selection must never silently turn an individual stop into an emergency stop.
        if (!valid(s, stop ? "stop" : op) || (all && !live())
                || (stop ? (live() && !all) != (plan != null) : !s.approves(env, !budget, plan))) { refresh(); return; }
        Plugin plugin = plan == null ? null : plan.plugin;
        boolean legacy = plan != null && s.legacy(env, plan.strategy);
        String action = all ? "确认停止全部实盘策略" : stop && live() ? "仅停止该策略"
                : stop ? "立即停止" : budget ? "确认调整" : "确认启动";
        Panel p = new Panel((live() ? "实盘" : "模拟盘") + " · " + action, protect && plugin != null);
        if (plugin != null) {
            p.text(plugin.details(), INK);
            if (plan.risk != null)
                p.text("止损 " + Params.percent(plan.risk.stop) + "  ·  资金使用比例 " + plan.risk.usage + "%", INK);
            else if (budget) p.text("本次只调整本金，原止损和资金使用比例保持不变。", INK);
        } else if (legacy) {
            p.text(plan.strategy.name, INK);
            p.text(plan.strategy.scope, INK);
            if (protect && !budget) describeParams(p, plan);
        } else if (plan != null) p.text("交易通道 · " + plan.strategy.id, INK);
        else p.text(all ? "全部运行中的实盘策略" : "模拟盘策略", INK);
        if (!live() && !stop && plugin == null) p.text("启动时沿用服务器基准参数。广场中的回测调整不影响交易。", MUTED);
        if (stop) {
            if (all) p.text((s.legacy(env, Strategy.ZHIPU) && s.legacy(env, Strategy.ROTATE)
                    ? "智谱专版、原版 236 合约轮选" : "全部实盘插件及策略")
                    + "和 BNB 手续费对冲将全部停止。已有仓位保留。模拟盘保持原状。", RED);
            else if (live()) p.text("只停止这套策略。另一套策略继续按原状态运行。", INK);
            p.text("服务器约每 10 秒检查指令。已发出的请求仍可能完成。已有仓位和挂单保留，已停策略不再止损或平仓。", RED);
            p.text(live() && !all ? "请核对遗留仓位。若与运行中的策略共仓，请勿手动操作同一合约。"
                    : "请自行管理保留的仓位和挂单。", RED);
        } else if (live()) {
            p.text((budget ? "本策略调整后净投入本金  " : "本策略净投入本金  ") + cap + " USDT", INK);
            if (budget) p.text("这是所选策略的新本金总额。其他策略本金保持不变。", INK);
            else if (s.liveRunning) p.text("另一套策略可同时交易。同一策略不会重复启动。", INK);
            p.text("双向持仓，逐仓，关闭自动追加保证金。只调整策略额度，不划转资金，不更改交易所保证金模式或杠杆。", MUTED);
            p.text("各策略按各自的成交明细记账。币安会合并同账户、同合约、同方向的仓位，共享逐仓保证金和强平风险。"
                    + "运行期间请勿手动操作策略交易的合约。", RED);
            p.text(budget ? "服务器会再次核验策略、资金及空仓状态，调整成功后仅影响后续新开仓。"
                    : (plugin == null ? "从下一个半小时节点开始检查信号。" : "请核对插件版本和完整摘要。")
                    + "策略会自动下真实合约订单，可能造成资金损失。", RED);
        } else {
            p.text(plugin != null ? "仅向币安 Demo 发送模拟订单。使用模拟账户可用资金，止损 2.5%，不动用实盘资金。"
                    : "仅向币安 Demo 发送模拟订单。使用原模拟策略和模拟账户可用资金，不适用实盘资金设置。", MUTED);
        }
        String phrase = protect ? (budget ? "调整" : "启动") + (plugin == null
                ? plan.strategy.name : plugin.id + "-" + plugin.digest.substring(0, 8)) : "";
        EditText typed;
        if (protect && plugin != null) {
            p.text("请输入“" + phrase + "”并通过系统锁屏验证。", RED);
            typed = p.input(phrase, InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        } else typed = protect ? fallback(p, phrase) : null;
        TextView error = p.text("", RED);
        p.button(action, stop || live() ? RED : INK, () -> {
            if (!confirmed(typed, phrase, error)) return;
            if (protect && plugin != null) {
                KeyguardManager lock = host.getSystemService(KeyguardManager.class);
                if (lock == null || !lock.isDeviceSecure()) {
                    error.setText("请先设置系统锁屏密码，当前操作未发送。");
                    return;
                }
            }
            prepare(s, stop ? "stop" : op, cap, plan, null, protect && (plugin != null || typed == null));
        });
        p.button("取消", MUTED, this::close);
        p.show();
    }

    private EditText fallback(Panel p, String phrase) {
        KeyguardManager lock = host.getSystemService(KeyguardManager.class);
        if (lock == null || lock.isDeviceSecure()) return null;
        p.text("本机未设置锁屏密码。请输入“" + phrase + "”确认操作。", RED);
        return p.input(phrase, InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
    }

    private static boolean confirmed(EditText typed, String phrase, TextView error) {
        if (typed == null || phrase.contentEquals(typed.getText())) return true;
        error.setText("请输入“" + phrase + "”后再确认。");
        return false;
    }

    // ASCII was checked on the UI thread. Keep inputs mutable and avoid creating
    // Java Strings for either Binance field, including during JSON serialization.
    private static final class Credentials {
        private final byte[] key, secret;
        private boolean cleared;

        Credentials(CharSequence key, CharSequence secret) {
            this.key = bytes(key);
            this.secret = bytes(secret);
        }

        private static byte[] bytes(CharSequence text) {
            byte[] result = new byte[text.length()];
            for (int i = 0; i < result.length; i++) result[i] = (byte) text.charAt(i);
            return result;
        }

        synchronized void append(ByteBuffer into) throws IOException {
            if (cleared) throw new IOException();
            into.put(ascii(",\"key\":\"")).put(key).put(ascii("\",\"secret\":\"")).put(secret).put((byte) '"');
        }

        synchronized void clear() {
            cleared = true;
            Arrays.fill(key, (byte) 0);
            Arrays.fill(secret, (byte) 0);
        }
    }

    private static byte[] ascii(String value) {
        return value.getBytes(StandardCharsets.US_ASCII);
    }

    private static byte[] hex(byte[] raw) {
        byte[] out = new byte[raw.length * 2];
        String digits = "0123456789abcdef";
        for (int i = 0; i < raw.length; i++) {
            out[i * 2] = (byte) digits.charAt((raw[i] & 255) >>> 4);
            out[i * 2 + 1] = (byte) digits.charAt(raw[i] & 15);
        }
        return out;
    }

    // Only the encrypted envelope and non-sensitive confirmation metadata survive the lock screen.
    private static final class Command {
        final String id, op, label;
        final byte[] body;
        final long created = SystemClock.elapsedRealtime();
        final long asOf;

        Command(String id, String op, String label, String box, long asOf) {
            this.id = id;
            this.op = op;
            this.label = label;
            this.asOf = asOf;
            body = ascii("{\"id\":\"" + id + "\",\"box\":\"" + box + "\"}");
        }

        boolean valid() {
            long age = System.currentTimeMillis() / 1000L - asOf;
            return SystemClock.elapsedRealtime() - created < 60000L
                    && ("stop".equals(op) || (age >= -20 && age <= 120));
        }

        String success() {
            switch (op) {
                case "bnb_start": return "服务器已受理启动申请，请刷新对冲状态确认执行结果。";
                case "bnb_stop": return "服务器已停止 BNB 对冲，已有仓位和挂单保留。";
                case "start": return label == null ? "服务器已确认启动。" : "服务器已确认启动" + label + "。";
                case "stop": return (label == null ? "服务器已停止策略。" : "已停止" + label + "。")
                        + "已有仓位和挂单已保留。";
                case "budget": return label + "净投入本金已更新，仅对后续新开仓生效。";
                default: return "已验证并绑定 API，策略未启动。";
            }
        }
    }

    private Command encrypt(State s, String mode, String op, String cap, Plan plan, Credentials inputs, Bnb req)
            throws Exception {
        boolean real = "live".equals(mode), start = "start".equals(op), budget = "budget".equals(op);
        boolean bind = "bind".equals(op);
        boolean funds = real && (start || budget);
        boolean targetedStop = real && "stop".equals(op) && plan != null;
        // Fail closed. No legacy live command may omit scope or default to a symbol.
        if (!real && !"paper".equals(mode)) throw new GeneralSecurityException();
        if (bind != (inputs != null)) throw new GeneralSecurityException();
        if (req != null) {
            if (!op.equals("bnb_" + req.action) || !validBnb(req.action, cap, req.rounds)
                    || !req.cap.equals(cap) || plan != null || !s.fresh() || s.busy
                    || SystemClock.elapsedRealtime() >= req.until) throw new GeneralSecurityException();
        } else if (!(start || "stop".equals(op) || (real && (budget || bind)))) throw new GeneralSecurityException();
        else if (start || budget) {
            if (!valid(s, op) || !s.approves(mode, start, plan)
                    || (funds ? !cap.matches(AMOUNT) || new BigDecimal(cap).signum() <= 0 : !cap.isEmpty()))
                throw new GeneralSecurityException();
        } else if (!cap.isEmpty() || (plan != null && (!targetedStop || plan.params != null || plan.risk != null))) {
            throw new GeneralSecurityException();
        }
        byte[] random = new byte[16];
        new SecureRandom().nextBytes(random);
        String id = new String(hex(random), StandardCharsets.US_ASCII);
        byte[] raw = proof.call();
        byte[] device = hex(raw);
        Arrays.fill(raw, (byte) 0);
        // 512-byte RSA modulus minus 2*SHA-256 digest length and 2 bytes of OAEP overhead.
        ByteBuffer clear = ByteBuffer.allocate(446);
        try {
            if (device.length != 64) throw new GeneralSecurityException();
            clear.put(ascii("{\"id\":\"" + id + "\",\"ts\":" + System.currentTimeMillis() / 1000L
                    + ",\"op\":\"" + op + "\",\"env\":\"" + mode + "\",\"proof\":\""));
            clear.put(device).put(ascii("\",\"ip\":\"" + IP + "\""));
            if (inputs != null) inputs.append(clear);
            if (req != null) {
                clear.put(ascii(",\"strategy\":\"bnb_fee_hedge\""));
                if ("start".equals(req.action)) clear.put(ascii(",\"cap\":\"" + cap
                        + "\",\"rounds\":" + req.rounds + ",\"dedicated\":true"));
            }
            String label = null;
            if (plan != null) {
                if (s.legacy(mode, plan.strategy)) {
                    label = plan.strategy.name;
                    clear.put(ascii(",\"strategy\":\"" + plan.strategy.id + "\""));
                    if (funds && start) clear.put(ascii(",\"params\":" + plan.params.json()));
                    if (funds && start && plan.strategy == Strategy.ZHIPU)
                        clear.put(ascii(",\"schedule\":\"zhipu-fixed-20261222-v1\""));
                } else {
                    if (real) clear.put(ascii(",\"route\":\"" + plan.strategy.id + "\""));
                    label = "交易通道 · " + plan.strategy.id;
                    if (!targetedStop) {
                        Plugin plugin = plan.plugin;
                        label = plugin.label() + " · " + plugin.version + " · " + plugin.digest.substring(0, 8);
                        clear.put(ascii(",\"strategy\":\"" + plugin.id + "\",\"plugin\":\"" + plugin.digest + "\""));
                        if (funds && start) clear.put(ascii(",\"risk\":" + plan.risk.json()));
                    }
                }
            }
            if (funds) clear.put(ascii(",\"isolated\":true,\"hedge\":true,\"cap\":\"" + cap + "\""));
            clear.put((byte) '}');
            RSAPublicKey publicKey = (RSAPublicKey) KeyFactory.getInstance("RSA").generatePublic(
                    new X509EncodedKeySpec(Base64.decode(ControlKey.PUBLIC, Base64.NO_WRAP)));
            if (publicKey.getModulus().bitLength() != 4096) throw new GeneralSecurityException();
            Cipher cipher = Cipher.getInstance("RSA/ECB/OAEPWithSHA-256AndMGF1Padding");
            cipher.init(Cipher.ENCRYPT_MODE, publicKey, new OAEPParameterSpec(
                    "SHA-256", "MGF1", MGF1ParameterSpec.SHA1, PSource.PSpecified.DEFAULT));
            byte[] box = cipher.doFinal(clear.array(), 0, clear.position());
            if (box.length != 512) throw new GeneralSecurityException();
            return new Command(id, op, label, Base64.encodeToString(box, Base64.NO_WRAP), s.asOf);
        } finally {
            Arrays.fill(clear.array(), (byte) 0);
            Arrays.fill(device, (byte) 0);
        }
    }

    private void prepare(State s, String op, String cap, Plan plan, Credentials inputs, boolean requireUnlock) {
        final Bnb req = bnb;
        if (busy || !(req != null && "bnb_stop".equals(op) ? s.fresh() && !s.busy : valid(s, op))
                || !host.controlCurrent(epoch)) {
            if (inputs != null) inputs.clear();
            notice("状态已改变，请刷新后重新确认。");
            return;
        }
        busy = true;
        credentials = inputs;
        progress("正在加密请求…");
        final long job = generation, session = epoch;
        final String mode = env;
        worker.execute(() -> {
            Command built = null;
            try {
                if (active(job, session)) built = encrypt(s, mode, op, cap, plan, inputs, req);
            } catch (Exception ignored) {
                // No provider, network or server error text is reflected to the user.
            } finally {
                if (inputs != null) inputs.clear();
            }
            final Command command = built;
            main.post(() -> {
                if (!active(job, session) || host.isFinishing() || host.isDestroyed()) return;
                credentials = null;
                if (command == null) {
                    busy = false;
                    notice("设备凭据或加密服务不可用。请求未发送，请检查设备状态。");
                } else if (requireUnlock) {
                    unlock(command);
                } else {
                    submit(command);
                }
            });
        });
    }

    private void unlock(Command command) {
        close();
        try {
            KeyguardManager lock = host.getSystemService(KeyguardManager.class);
            String description = command.op.startsWith("bnb_")
                    ? "实盘 · BNB 手续费对冲 · " + ("bnb_start".equals(command.op) ? "启动" : "停止")
                    : command.label == null ? "确认绑定实盘 API"
                    : "实盘 · " + command.label + ("start".equals(command.op) ? " · 启动策略" : " · 调整本金");
            Intent intent = lock.createConfirmDeviceCredentialIntent("验证身份", description);
            if (intent != null) {
                unlocking = command;
                unlocked = false;
                host.startActivityForResult(intent, UNLOCK);
                return;
            }
        } catch (RuntimeException ignored) {}
        unlocking = null;
        busy = false;
        notice("无法验证锁屏凭据，本次操作未发送。");
    }

    boolean awaitingUnlock() { return unlocking != null; }

    void unlockResult(boolean accepted) {
        if (unlocking != null) unlocked = accepted;
    }

    void resume() {
        if (unlocking == null) return;
        Command command = unlocking;
        unlocking = null;
        if (!host.controlCurrent(epoch)) { reset(); return; }
        if (!unlocked) {
            busy = false;
            finishBnb("cancelled", "");
            notice("已取消身份验证，操作未发送。");
        } else {
            submit(command);
        }
        unlocked = false;
    }

    private void submit(Command command) {
        if (!command.valid() || (command.op.startsWith("bnb_")
                && (bnb == null || SystemClock.elapsedRealtime() >= bnb.until))) {
            busy = false;
            notice("确认已超时，操作未发送。请刷新后重试。");
            return;
        }
        busy = true;
        pending = command;
        progress("正在向服务器提交并核对结果…\n关闭窗口不会撤回已发送的请求。");
        main.postDelayed(timeout, LIMIT_MS);
        exchange(command);
    }

    private void cancelWork() {
        generation++;
        busy = readingStatus = false;
        pending = null;
        main.removeCallbacks(poll);
        main.removeCallbacks(timeout);
        if (credentials != null) credentials.clear();
        credentials = null;
        HttpsURLConnection old = connection.getAndSet(null);
        if (old != null) new Thread(() -> MainActivity.disconnect(old), "control-disconnect").start();
    }

    void pause() {
        if (unlocking == null) {
            bnb = null;
            main.removeCallbacks(bnbTimeout);
        }
        close();
        cancelWork();
    }

    void reset() {
        unlocking = null;
        pause();
        unlocked = false;
    }

    void destroy() {
        reset();
        worker.shutdownNow();
        main.removeCallbacksAndMessages(null);
    }
}
