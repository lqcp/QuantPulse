#!/usr/bin/env python3
"""Offline JVM regression tests for Updater and ReleaseProvider. Requires JDK 17+.

Compile the production Java sources unchanged. The test supplies synthetic package
bytes and signer identities, a flat-JSON fixture reader and Android API doubles.
No actual APK parsing, signing, installation or network connection takes place.
"""
from pathlib import Path
import subprocess
import tempfile

ANDROID = Path(__file__).resolve().parents[1] / "android"
PACKAGE = "cn.gqlab.pulse."

STUBS = {
    "android.os.SystemClock": """
public class SystemClock {
    public static long elapsedRealtime(){return System.nanoTime()/1000000L;}
}""",
    "android.net.Uri": """
public class Uri {
    private final String s;
    private Uri(String s){this.s=s;}
    public static Uri parse(String s){return new Uri(s);}
    public String getLastPathSegment(){return s.substring(s.lastIndexOf('/')+1);}
    public String toString(){return s;}
}""",
    "android.content.Intent": """
public class Intent {
    public static final String ACTION_VIEW="android.intent.action.VIEW";
    public static final int FLAG_GRANT_READ_URI_PERMISSION=1;
    public String action,type;
    public android.net.Uri uri;
    public int flags;
    public Intent(String action){this.action=action;}
    public Intent(String action,android.net.Uri uri){this(action);this.uri=uri;}
    public Intent setDataAndType(android.net.Uri uri,String type){this.uri=uri;this.type=type;return this;}
    public Intent addFlags(int flags){this.flags|=flags;return this;}
}""",
    "android.content.pm.Signature": """
public class Signature {
    final String id;
    public Signature(String id){this.id=id;}
    public boolean equals(Object other){return other instanceof Signature && id.equals(((Signature)other).id);}
    public int hashCode(){return id.hashCode();}
}""",
    "android.content.pm.PackageInfo": """
public class PackageInfo {
    public String packageName,versionName;
    public int versionCode;
    public Signature[] signatures;
}""",
    "android.content.pm.PackageManager": """
public class PackageManager {
    public static final int GET_SIGNATURES=64;
    public PackageInfo installed,archive;
    public boolean allowed=true;
    public int parsed;
    public PackageInfo getPackageInfo(String name,int flags){
        assert flags==GET_SIGNATURES && installed.packageName.equals(name);
        return installed;
    }
    public PackageInfo getPackageArchiveInfo(String path,int flags){
        assert flags==GET_SIGNATURES && new java.io.File(path).isFile();
        parsed++;
        return archive;
    }
    public boolean canRequestPackageInstalls(){return allowed;}
}""",
    "android.app.AlertDialog": """
public class AlertDialog {
    public static AlertDialog showing;
    public String title,message,positive,negative;
    public interface Button {void click(AlertDialog d,int which);}
    public interface Dismiss {void dismissed(AlertDialog d);}
    Button yes,no;
    Dismiss listener;
    public static class Builder {
        final AlertDialog dialog=new AlertDialog();
        public Builder(android.content.Context context){}
        public Builder setTitle(String s){dialog.title=s;return this;}
        public Builder setMessage(String s){dialog.message=s;return this;}
        public Builder setPositiveButton(String s,Button b){dialog.positive=s;dialog.yes=b;return this;}
        public Builder setNegativeButton(String s,Button b){dialog.negative=s;dialog.no=b;return this;}
        public AlertDialog create(){return dialog;}
    }
    public void setOnDismissListener(Dismiss d){listener=d;}
    public void show(){assert showing==null;showing=this;}
    public void dismiss(){if(showing==this)showing=null;if(listener!=null)listener.dismissed(this);}
    public void choose(boolean accept){
        assert showing==this;
        Button b=accept?yes:no;
        if(b!=null)b.click(this,accept?-1:-2);
        dismiss();
    }
}""",
    "android.widget.Toast": """
public class Toast {
    public static final int LENGTH_LONG=1;
    public static String last;
    public static Toast makeText(android.content.Context host,String text,int duration){last=text;return new Toast();}
    public void show(){}
}""",
    "android.provider.Settings": """
public class Settings {
    public static final String ACTION_MANAGE_UNKNOWN_APP_SOURCES="android.settings.MANAGE_UNKNOWN_APP_SOURCES";
}""",
    "android.provider.OpenableColumns": """
public interface OpenableColumns {String DISPLAY_NAME="_display_name",SIZE="_size";}""",
    "android.content.Context": """
public class Context {
    private final java.io.File cache;
    public Context(){
        try{cache=java.nio.file.Files.createTempDirectory("host-").toFile();}
        catch(java.io.IOException e){throw new IllegalStateException(e);}
    }
    public java.io.File getCacheDir(){return cache;}
}""",
    "android.content.ContentValues": "public class ContentValues {}",
    "android.database.Cursor": "public interface Cursor {}",
    "android.database.MatrixCursor": """
public class MatrixCursor implements Cursor {
    public final String[] names;
    public final java.util.List<Object> row=new java.util.ArrayList<>();
    public MatrixCursor(String[] columns){names=columns;}
    public RowBuilder newRow(){return new RowBuilder();}
    public class RowBuilder {
        public RowBuilder add(Object value){row.add(value);return this;}
    }
}""",
    "android.os.ParcelFileDescriptor": """
public class ParcelFileDescriptor {
    public static final int MODE_READ_ONLY=268435456;
    public java.io.File file;
    public static ParcelFileDescriptor open(java.io.File f,int mode) throws java.io.FileNotFoundException {
        assert mode==MODE_READ_ONLY;
        if(!f.isFile())throw new java.io.FileNotFoundException();
        ParcelFileDescriptor d=new ParcelFileDescriptor();d.file=f;return d;
    }
}""",
    "android.content.ContentProvider": """
import android.net.Uri;
import android.database.Cursor;
import android.os.ParcelFileDescriptor;
public abstract class ContentProvider {
    public Context context;
    public Context getContext(){return context;}
    public abstract boolean onCreate();
    public abstract String getType(Uri uri);
    public abstract ParcelFileDescriptor openFile(Uri uri,String mode) throws java.io.FileNotFoundException;
    public abstract Cursor query(Uri uri,String[] projection,String selection,String[] args,String sort);
    public abstract Uri insert(Uri uri,ContentValues values);
    public abstract int update(Uri uri,ContentValues values,String where,String[] args);
    public abstract int delete(Uri uri,String where,String[] args);
}""",
    "org.json.JSONObject": r"""
// Only the controlled, flat test fixtures with unescaped strings and integer fields are supported.
public class JSONObject {
    private final java.util.Map<String,String> fields=new java.util.HashMap<>();
    public JSONObject(String json){
        if(!json.startsWith("{") || !json.endsWith("}"))throw new IllegalArgumentException();
        for(String field:json.substring(1,json.length()-1).split(",")){
            String[] pair=field.split(":",2);
            fields.put(pair[0].replace("\"",""),pair[1].replace("\"",""));
        }
    }
    public String getString(String key){return java.util.Objects.requireNonNull(fields.get(key));}
    public int getInt(String key){return Integer.parseInt(getString(key));}
    public String optString(String key,String fallback){return fields.getOrDefault(key,fallback);}
}""",
    PACKAGE + "BuildConfig": """
class BuildConfig {static String ENDPOINT;}""",
    PACKAGE + "MainActivity": """
import android.content.pm.PackageManager;
import android.content.Intent;
import java.util.concurrent.*;
class MainActivity extends android.content.Context {
    final PackageManager pm=new PackageManager();
    final BlockingQueue<Runnable> ui=new LinkedBlockingQueue<>();
    final java.util.List<Intent> started=new java.util.ArrayList<>();
    final Thread main=Thread.currentThread();
    boolean isFinishing(){return false;}
    boolean isDestroyed(){return false;}
    String getPackageName(){return "cn.gqlab.pulse";}
    PackageManager getPackageManager(){return pm;}
    void startActivity(Intent i){assert Thread.currentThread()==main;started.add(i);}
    void runOnUiThread(Runnable r){ui.add(r);}
    void callback() throws Exception {
        Runnable r=ui.poll(3,TimeUnit.SECONDS);
        assert r!=null : "worker did not complete";
        r.run();
    }
}""",
}

EXERCISE = r"""
import android.app.AlertDialog;
import android.content.Intent;
import android.content.pm.*;
import android.database.MatrixCursor;
import android.net.Uri;
import android.provider.Settings;
import android.widget.Toast;
import java.io.*;
import java.net.*;
import java.nio.file.Files;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;

public class UpdateTest {
    static final String BASE="https://updates.invalid/app";
    static final String PACKAGE="cn.gqlab.pulse";
    static final String TOKEN="A".repeat(24);
    static final byte[] APK=new byte[4096];
    static String hash;
    static Session server;

    static PackageInfo info(int code,String name){
        PackageInfo result=new PackageInfo();
        result.packageName=PACKAGE;
        result.versionCode=code;
        result.versionName=name;
        result.signatures=new Signature[]{new Signature("installed signer")};
        return result;
    }

    static class Connection extends HttpsURLConnection {
        final byte[] body;
        final int status;
        boolean disconnected,read;
        Connection(URL url,Session s){
            super(url);
            boolean latest="update=latest".equals(url.getQuery());
            body=latest?s.metadata.getBytes(StandardCharsets.UTF_8):s.download;
            status=latest?s.latestStatus:s.downloadStatus;
        }
        public String getCipherSuite(){return "";}
        public java.security.cert.Certificate[] getLocalCertificates(){return null;}
        public java.security.cert.Certificate[] getServerCertificates(){return null;}
        public boolean usingProxy(){return false;}
        public void connect(){}
        public int getResponseCode(){return status;}
        public InputStream getInputStream(){read=true;return new ByteArrayInputStream(body);}
        public void disconnect(){disconnected=true;}
        void verify(String query){
            assert getURL().toString().equals(BASE+"?update="+query);
            assert "GET".equals(getRequestMethod()) && !getInstanceFollowRedirects() && !getUseCaches();
            assert getConnectTimeout()>0 && getReadTimeout()>0;
            assert ("Bearer "+TOKEN).equals(getRequestProperty("Authorization"));
            assert "no-store".equals(getRequestProperty("Cache-Control"));
            assert "identity".equals(getRequestProperty("Accept-Encoding"));
            assert disconnected && read==(status==200);
        }
    }

    static class Session implements AutoCloseable {
        final MainActivity host=new MainActivity();
        final List<Connection> calls=new ArrayList<>();
        String token=TOKEN;
        int latestStatus=200,downloadStatus=200;
        byte[] download=APK;
        String metadata="{\"versionCode\":5,\"versionName\":\"1.0.4\",\"size\":4096,"
                +"\"packageName\":\""+PACKAGE+"\",\"sha256\":\""+hash+"\",\"notes\":\"Test release\"}";
        final Updater updater=new Updater(host,()->{
            assert Thread.currentThread()!=host.main : "token requested on UI";
            return token;
        });
        Session(){
            assert AlertDialog.showing==null;
            host.pm.installed=info(4,"1.0.3");
            host.pm.archive=info(5,"1.0.4");
            BuildConfig.ENDPOINT=BASE;
            Toast.last=null;
            server=this;
            updater.resume();
        }
        void offer() throws Exception {
            updater.check(false);
            host.callback();
            assert AlertDialog.showing!=null && AlertDialog.showing.title.contains("1.0.4");
            assert AlertDialog.showing.positive!=null && AlertDialog.showing.negative!=null;
            assert calls.size()==1 && host.started.isEmpty() && host.pm.parsed==0;
        }
        void noOffer(int expectedCalls) throws Exception {
            updater.check(true);
            host.callback();
            assert AlertDialog.showing==null && host.started.isEmpty();
            assert calls.size()==expectedCalls && host.pm.parsed==0;
        }
        void refuseDownload(boolean parsed) throws Exception {
            offer();
            AlertDialog.showing.choose(true);
            host.callback();
            assert calls.size()==2 && host.started.isEmpty() && Toast.last.contains("失败");
            assert host.pm.parsed==(parsed?1:0);
            File[] cache=ReleaseProvider.directory(host).listFiles();
            assert cache==null || cache.length==0 : "rejected package retained";
        }
        public void close(){
            updater.destroy();
            assert AlertDialog.showing==null;
            assert calls.size()<=2;
            for(int i=0;i<calls.size();i++)calls.get(i).verify(i==0?"latest":"apk&versionCode=5");
        }
    }

    static void network() throws Exception {
        for(String url:new String[]{"http://updates.invalid/app","https://user@updates.invalid/app",
                                   BASE+"?other=1",BASE+"#fragment"}){
            try(Session s=new Session()){BuildConfig.ENDPOINT=url;s.noOffer(0);}
        }
        for(String token:new String[]{null,"","malformed"}){
            try(Session s=new Session()){s.token=token;s.noOffer(0);}
        }
        for(int status:new int[]{302,401,403,500}){
            try(Session s=new Session()){s.latestStatus=status;s.noOffer(1);}
            try(Session s=new Session()){s.downloadStatus=status;s.refuseDownload(false);}
        }
        System.out.println("Mock HTTPS endpoint, pairing, headers, redirects, HTTP failures, disconnect PASS");
    }

    static void invalidReleases() throws Exception {
        for(String[] edit:new String[][]{
                {PACKAGE,"other.package"},{"4096","1023"},{"4096","8388609"},
                {"1.0.4","bad-version"},{hash,"not-a-hash"},{"Test release","x".repeat(501)},
                {":5,",":0,"},{":5,",":3,"},{":5,",":4,"}
        }){
            try(Session s=new Session()){
                s.metadata=s.metadata.replace(edit[0],edit[1]);
                s.noOffer(1);
            }
        }
        try(Session s=new Session()){
            s.metadata=" ".repeat(8193);
            s.noOffer(1);
        }
        try(Session s=new Session()){
            s.download=APK.clone();s.download[37]^=1;
            s.refuseDownload(false);
        }
        for(int size:new int[]{APK.length-1,APK.length+1}){
            try(Session s=new Session()){s.download=Arrays.copyOf(APK,size);s.refuseDownload(false);}
        }
        try(Session s=new Session()){s.host.pm.archive=null;s.refuseDownload(true);}
        try(Session s=new Session()){s.host.pm.archive.packageName="other.package";s.refuseDownload(true);}
        try(Session s=new Session()){s.host.pm.archive.versionCode++;s.refuseDownload(true);}
        try(Session s=new Session()){s.host.pm.archive.versionName="1.1.0";s.refuseDownload(true);}
        for(Signature[] signers:new Signature[][]{
                null,{}, {new Signature("other signer")},
                {new Signature("installed signer"),new Signature("other signer")}
        }){
            try(Session s=new Session()){s.host.pm.archive.signatures=signers;s.refuseDownload(true);}
        }
        try(Session s=new Session()){
            s.host.pm.installed.signatures=null;
            s.host.pm.archive.signatures=null;
            s.refuseDownload(true);
        }
        // An intervening installation must also block the already offered version.
        try(Session s=new Session()){
            s.offer();
            s.host.pm.installed=info(5,"1.0.4");
            AlertDialog.showing.choose(true);
            s.host.callback();
            assert s.host.started.isEmpty() && s.host.pm.parsed==1;
        }
        System.out.println("Release package, signer, version, digest, byte count, rejection and cleanup PASS");
    }

    static void provider(MainActivity host,Intent install) throws Exception {
        assert Intent.ACTION_VIEW.equals(install.action);
        assert install.flags==Intent.FLAG_GRANT_READ_URI_PERMISSION;
        assert "application/vnd.android.package-archive".equals(install.type);
        String path="content://cn.gqlab.pulse.updates/"+hash+".apk";
        assert install.uri.toString().equals(path);
        ReleaseProvider provider=new ReleaseProvider();
        provider.context=host;
        assert provider.onCreate() && install.type.equals(provider.getType(install.uri));
        File file=provider.openFile(install.uri,"r").file;
        assert Arrays.equals(APK,Files.readAllBytes(file.toPath()));
        MatrixCursor c=(MatrixCursor)provider.query(install.uri,null,null,null,null);
        assert c.row.equals(Arrays.asList("QuantPulse.apk",(long)APK.length));
        for(String mode:new String[]{"w","rw","wa"}){
            try{provider.openFile(install.uri,mode);throw new AssertionError("write permitted");}
            catch(FileNotFoundException expected){}
        }
        for(String uri:new String[]{path+"?x",path+"#bad",path.replace(".updates/",".other/"),
                path.replace(".updates/",".updates/subdir/"),path.replace(hash,"pending-1234")}){
            try{provider.openFile(Uri.parse(uri),"r");throw new AssertionError("invalid URI permitted");}
            catch(IllegalArgumentException expected){}
        }
        try{provider.insert(install.uri,null);throw new AssertionError("insert accepted");}
        catch(UnsupportedOperationException expected){}
        try{provider.update(install.uri,null,null,null);throw new AssertionError("update accepted");}
        catch(UnsupportedOperationException expected){}
        try{provider.delete(install.uri,null,null);throw new AssertionError("delete accepted");}
        catch(UnsupportedOperationException expected){}
    }

    static void consent() throws Exception {
        try(Session s=new Session()){
            s.offer();
            AlertDialog.showing.choose(false);
            s.updater.check(false);
            assert AlertDialog.showing==null && s.calls.size()==1 && s.host.started.isEmpty();
        }
        try(Session s=new Session()){
            s.updater.check(true);
            s.updater.pause();
            s.host.callback();
            assert AlertDialog.showing==null && s.calls.size()==1 && s.host.started.isEmpty();
            s.updater.resume();
            assert AlertDialog.showing!=null;
            s.updater.reset();
            assert AlertDialog.showing==null && s.calls.size()==1 && s.host.started.isEmpty();
        }
        try(Session s=new Session()){
            s.offer();
            AlertDialog.showing.choose(true);
            s.host.callback();
            assert s.host.pm.parsed==1 && s.calls.size()==2 && s.host.started.size()==1;
            provider(s.host,s.host.started.get(0));
        }
        for(boolean grant:new boolean[]{false,true}){
            try(Session s=new Session()){
                s.host.pm.allowed=false;
                s.offer();
                AlertDialog.showing.choose(true);
                assert s.calls.size()==1 && s.host.started.size()==1;
                Intent settings=s.host.started.get(0);
                assert Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES.equals(settings.action);
                assert ("package:"+PACKAGE).equals(settings.uri.toString());
                s.updater.pause();
                s.host.pm.allowed=grant;
                s.updater.resume();
                if(grant){
                    s.host.callback();
                    assert s.host.started.size()==2 && s.calls.size()==2;
                    provider(s.host,s.host.started.get(1));
                }else{
                    assert s.host.started.size()==1 && s.calls.size()==1;
                }
            }
        }
        try(Session s=new Session()){
            s.offer();
            AlertDialog.showing.choose(true);
            s.updater.reset();
            s.host.callback();
            assert s.host.started.isEmpty() : "stale result opened installer";
        }
        System.out.println("Opt-in, permission, reset, intact update handoff and read-only provider PASS");
    }

    public static void main(String[] args) throws Exception {
        new Random(21).nextBytes(APK);
        hash=HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(APK));
        URL.setURLStreamHandlerFactory(protocol->{
            if(!protocol.equals("https") && !protocol.equals("http"))return null;
            return new URLStreamHandler(){
                protected URLConnection openConnection(URL url){
                    Connection c=new Connection(url,server);
                    server.calls.add(c);
                    return c;
                }
            };
        });
        network();
        invalidReleases();
        consent();
    }
}
"""


def main():
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        out = root / "classes"
        out.mkdir()
        sources = [ANDROID / "Updater.java", ANDROID / "ReleaseProvider.java"]
        for name, body in {**STUBS, PACKAGE + "UpdateTest": EXERCISE}.items():
            source = root / (name.replace(".", "/") + ".java")
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("package " + name.rsplit(".", 1)[0] + ";\n" + body, encoding="utf-8")
            sources.append(source)
        subprocess.run(
            ["java", "-m", "jdk.compiler/com.sun.tools.javac.Main", "-encoding", "UTF-8",
             "-d", str(out), *map(str, sources)],
            cwd=root, check=True, timeout=30,
        )
        subprocess.run(
            ["java", "-ea", "-Djava.io.tmpdir=" + work, "-cp", str(out), PACKAGE + "UpdateTest"],
            cwd=root, check=True, timeout=20,
        )


if __name__ == "__main__":
    main()
