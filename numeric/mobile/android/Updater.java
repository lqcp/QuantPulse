package cn.gqlab.pulse;

import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.SystemClock;
import android.provider.Settings;
import android.widget.Toast;
import java.io.*;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONObject;

/** Optional, same-origin self-update for paired installations. No WebView dependency. */
@SuppressWarnings("deprecation")
final class Updater {
    static final int LIMIT = 8 * 1024 * 1024;
    private final MainActivity host;
    private final Callable<String> token;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private boolean active, busy, dead;
    private int generation;
    private long nextCheck;
    private AlertDialog prompt;
    private Release awaitingPermission;
    private Release queued;

    Updater(MainActivity host, Callable<String> token) {
        this.host = host;
        this.token = token;
    }
    static final class Release {
        final int code, size;
        final String name, hash, notes;
        Release(JSONObject data, String expected) throws Exception {
            code = data.getInt("versionCode");
            name = data.getString("versionName");
            size = data.getInt("size");
            hash = data.getString("sha256");
            notes = data.optString("notes","");
            if (!expected.equals(data.getString("packageName")) || code <= 0
                    || size < 1024 || size > LIMIT || !hash.matches("[0-9a-f]{64}")
                    || !name.matches("[0-9]+([.][0-9]+){1,3}") || name.length()>32 || notes.length()>500)
                throw new IOException("Invalid release");
        }
    }
    private boolean visible() { return active && !dead && !host.isFinishing() && !host.isDestroyed(); }
    private void message(String text) {
        if (visible()) Toast.makeText(host, text, Toast.LENGTH_LONG).show();
    }
    private HttpsURLConnection connect(String query) throws Exception {
        String pin = token.call();
        if (pin == null || !pin.matches("[A-Z2-9]{24}")) throw new IOException("Not paired");
        URL endpoint = new URL(BuildConfig.ENDPOINT);
        if (!"https".equals(endpoint.getProtocol()) || endpoint.getUserInfo()!=null
                || endpoint.getQuery()!=null || endpoint.getRef()!=null) throw new IOException();
        HttpsURLConnection c = (HttpsURLConnection) new URL(BuildConfig.ENDPOINT + "?update=" + query).openConnection();
        c.setConnectTimeout(6500);
        c.setReadTimeout(13000);
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setRequestProperty("Authorization", "Bearer " + pin);
        c.setRequestProperty("Cache-Control", "no-store");
        c.setRequestProperty("Accept-Encoding", "identity");
        return c;
    }
    private Release latest() throws Exception {
        HttpsURLConnection c = connect("latest");
        try {
            if (c.getResponseCode()!=200) throw new IOException();
            ByteArrayOutputStream raw = new ByteArrayOutputStream();
            try (InputStream in=c.getInputStream()) {
                copy(in,raw,8192,null);
            }
            return new Release(new JSONObject(new String(raw.toByteArray(),StandardCharsets.UTF_8)),host.getPackageName());
        } finally { c.disconnect(); }
    }
    static int copy(InputStream in, OutputStream out, int limit, MessageDigest digest) throws Exception {
        byte[] b = new byte[8192];
        int count=0;
        long end=SystemClock.elapsedRealtime()+30000;
        for (int n;(n=in.read(b))!=-1;) {
            if (Thread.currentThread().isInterrupted() || n>limit-count || SystemClock.elapsedRealtime()>end)
                throw new IOException("Too large or interrupted");
            count+=n;
            if (digest!=null) digest.update(b,0,n);
            out.write(b,0,n);
        }
        return count;
    }
    static String hex(byte[] hash) {
        StringBuilder b=new StringBuilder();
        for(byte v:hash)b.append(Character.forDigit((v>>>4)&15,16)).append(Character.forDigit(v&15,16));
        return b.toString();
    }
    static boolean matches(PackageInfo current, PackageInfo apk, Release r) {
        return current != null && apk != null && current.packageName.equals(apk.packageName)
                && apk.versionCode == r.code && r.code > current.versionCode
                && r.name.equals(apk.versionName) && current.signatures!=null && current.signatures.length==1
                && Arrays.equals(current.signatures,apk.signatures);
    }
    private PackageInfo current() throws Exception {
        return host.getPackageManager().getPackageInfo(host.getPackageName(), PackageManager.GET_SIGNATURES);
    }
    private void download(Release r) throws Exception {
        File dir=ReleaseProvider.directory(host);
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException();
        File temp=File.createTempFile("pending-", ".apk", dir);
        try {
            MessageDigest md=MessageDigest.getInstance("SHA-256");
            HttpsURLConnection c=connect("apk&versionCode="+r.code);
            try {
                if (c.getResponseCode()!=200) throw new IOException();
                try (InputStream in=c.getInputStream();FileOutputStream out=new FileOutputStream(temp)) {
                    if (copy(in,out,r.size,md)!=r.size || !hex(md.digest()).equals(r.hash))
                        throw new IOException("Release changed");
                    out.getFD().sync();
                }
            } finally { c.disconnect(); }
            PackageInfo apk=host.getPackageManager().getPackageArchiveInfo(temp.getAbsolutePath(),PackageManager.GET_SIGNATURES);
            if (!matches(current(),apk,r)) throw new IOException("Package mismatch");
            File dest=new File(dir,r.hash+".apk");
            if (!temp.renameTo(dest)) throw new IOException();
            File[] old=dir.listFiles();
            if (old!=null) for (File f:old) {
                if (!dest.equals(f) && f.getName().endsWith(".apk") &&
                    System.currentTimeMillis()-f.lastModified()>86400000L) f.delete();
            }
        } finally { temp.delete(); }
    }
    void check(boolean user) {
        if (!visible()) return;
        if (busy || prompt!=null || awaitingPermission!=null) {
            if (user) message("正在检查或准备更新");
            return;
        }
        long now=SystemClock.elapsedRealtime();
        if (!user && now<nextCheck) return;
        nextCheck=now+60000;
        if (user) message("正在检查更新…");
        int ticket=generation;
        busy=true;
        worker.execute(() -> {
            try {
                Release r=latest();
                boolean newer=r.code>current().versionCode;
                host.runOnUiThread(() -> {
                    if(dead || ticket!=generation) return;
                    busy=false;
                    if (newer) {
                        if(visible()) offer(r); else queued=r;
                    } else if (user) message("已是最新版本");
                });
            } catch (Exception e) {
                host.runOnUiThread(() -> {
                    if(dead || ticket!=generation) return;
                    busy=false;
                    nextCheck=SystemClock.elapsedRealtime()+15000;
                    if(user) message("未能检查更新，请确认配对和网络连接后重试");
                });
            }
        });
    }
    private void offer(Release r) {
        if (!visible() || prompt!=null) return;
        prompt = new AlertDialog.Builder(host).setTitle("量化视窗 "+r.name+" 可更新")
                .setMessage(r.notes+"\n\n安装包约 "+((r.size+1023)/1024)+" KB。安装前将验证应用签名。")
                .setNegativeButton("稍后",null)
                .setPositiveButton("下载并安装",(d,w)->begin(r)).create();
        prompt.setOnDismissListener(d -> { if (d==prompt) prompt=null; });
        prompt.show();
    }
    private void begin(Release r) {
        if(!visible() || busy) return;
        if(!host.getPackageManager().canRequestPackageInstalls()) {
            try {
                awaitingPermission=r;
                message("请允许量化视窗安装应用，返回后将继续更新");
                host.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:"+host.getPackageName())));
            } catch (RuntimeException ex) {
                awaitingPermission=null;
                message("请在系统设置中允许量化视窗安装应用，再检查更新");
            }
            return;
        }
        message("正在下载并验证安装包…");
        busy=true;
        int ticket=generation;
        worker.execute(() -> {
            boolean good;
            try { download(r); good=true; }
            catch(Exception e){ good=false; }
            final boolean ok=good;
            host.runOnUiThread(() -> {
                if(dead || ticket!=generation) return;
                busy=false;
                if(!visible()){ queued=r;return; }
                if(!ok){ message("下载或签名验证失败，已停止更新。请稍后重试");return; }
                try {
                    Intent i=new Intent(Intent.ACTION_VIEW);
                    i.setDataAndType(ReleaseProvider.uri(r.hash),ReleaseProvider.MIME);
                    i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                    host.startActivity(i);
                } catch(RuntimeException ex){ message("无法打开系统安装程序，请检查安装权限"); }
            });
        });
    }
    void resume() {
        active=true;
        if (awaitingPermission!=null) {
            Release r=awaitingPermission;
            awaitingPermission=null;
            if (host.getPackageManager().canRequestPackageInstalls()) begin(r);
            else message("未获得安装权限，可稍后重新检查更新");
        } else if (queued!=null) {
            Release r=queued;queued=null;offer(r);
        }
    }
    void pause() { active=false; }
    void reset() {
        generation++;
        nextCheck=0;
        awaitingPermission=null;queued=null;busy=false;
        if(prompt!=null)prompt.dismiss();
        prompt=null;
    }
    void destroy() {
        dead=true;active=false;reset();worker.shutdownNow();
    }
}
