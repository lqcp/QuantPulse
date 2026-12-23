import android.content.SharedPreferences;
import android.os.Build;
import android.os.Handler;
import android.view.WindowManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.widget.Button;
import android.widget.LinearLayout;
import java.net.*;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.BooleanSupplier;
import javax.net.ssl.HttpsURLConnection;

public class Exercise {
  static final String PAGE="https://appassets.androidplatform.net/assets/index.html";
  static AtomicBoolean started = new AtomicBoolean();
  static volatile String reply;
  static volatile int http=200;
  static volatile Offline lastRequest;
  static class Offline extends HttpsURLConnection {
    final String body=reply;
    final int response=http;
    volatile boolean closed;
    Offline(URL u) { super(u); }
    public String getCipherSuite() {return "";}
    public java.security.cert.Certificate[] getLocalCertificates(){return null;}
    public java.security.cert.Certificate[] getServerCertificates(){return null;}
    public boolean usingProxy(){return false;}
    public void disconnect(){closed=true;}
    public void connect(){}
    public int getResponseCode() throws IOException {
      assert "GET".equals(getRequestMethod()) && !getInstanceFollowRedirects() && !getUseCaches();
      assert "Bearer synthetic".equals(getRequestProperty("Authorization"));
      lastRequest=this;
      started.set(true);
      if(body!=null)return response;
      while(!closed)try {Thread.sleep(20);} catch(InterruptedException ignored){}
      throw new IOException("mock offline");
    }
    public InputStream getInputStream(){return new java.io.ByteArrayInputStream(body.getBytes(StandardCharsets.UTF_8));}
  }
  static void until(BooleanSupplier done) throws InterruptedException {
    for(int i=0;i<400;i++){
      Runnable next=Handler.todo.poll();
      if(next!=null)next.run();
      if(done.getAsBoolean())return;
      Thread.sleep(5);
    }
    throw new AssertionError("timed out waiting on mock");
  }
  static MainActivity start(int sdk) throws Exception {
    Build.VERSION.SDK_INT=sdk;
    MainActivity a=new MainActivity();
    WebView.last=null;
    Updater.last=null;
    a.onCreate(null);
    assert a.container!=null&&a.container.children.size()==1;
    assert sdk<30||a.container.top==54&&a.container.bottom==400;
    assert sdk<33||a.back.call!=null;
    a.onResume();
    until(()->WebView.last!=null || a.container.children.get(0) instanceof LinearLayout);
    screenshots(a);
    return a;
  }
  static void screenshots(MainActivity a){
    assert (a.window.flags & WindowManager.LayoutParams.FLAG_SECURE)==0 : "window blocks screenshots";
    assert a.recentsScreenshotEnabled : "preview disabled in Recents";
  }
  static void document(WebView v) throws IOException {
    assert PAGE.equals(v.loadedUrl) : "wrong launch URL";
    assert "Native".equals(v.bridgeName);
    assert v.getSettings().js && !v.getSettings().blockNetworkLoads;
    assert !v.getSettings().fileAccess && !v.getSettings().contentAccess;
    WebResourceRequest request=new WebResourceRequest(v.loadedUrl,"GET",true);
    assert !v.client.shouldOverrideUrlLoading(v,request) : "local page navigation blocked";
    assert !v.client.shouldOverrideUrlLoading(v,v.loadedUrl) : "legacy local page navigation blocked";
    WebResourceResponse response=v.client.shouldInterceptRequest(v,request);
    assert response!=null && response.getStatusCode()==200 : "main page not served locally";
    assert "text/html".equals(response.getMimeType());
    assert "UTF-8".equalsIgnoreCase(response.getEncoding());
    assert "no-store".equals(response.getResponseHeaders().get("Cache-Control"));
    try(InputStream stream=response.getData()){
      String html=new String(stream.readAllBytes(),StandardCharsets.UTF_8);
      int csp=html.indexOf("Content-Security-Policy");
      assert csp>=0 && csp<html.indexOf("<script") : "missing policy before scripts";
      String policy=html.substring(csp,html.indexOf('>',csp));
      assert policy.contains("default-src 'none'") && policy.contains("connect-src 'none'");
      assert html.contains("量化视窗") && html.contains("window.Native") && html.contains(".ready(");
    }
  }
  static void denied(WebView v,WebResourceRequest request) throws IOException {
    assert v.client.shouldOverrideUrlLoading(v,request) : "navigation allowed: "+request.getUrl();
    WebResourceResponse result=v.client.shouldInterceptRequest(v,request);
    assert result!=null && result.getStatusCode()==403 : "request escaped local deny rule: "+request.getUrl();
    try(InputStream stream=result.getData()){
      assert stream==null || stream.read()==-1 : "unexpected content in denied request";
    }
  }
  static void restrictions(WebView v) throws IOException {
    denied(v,new WebResourceRequest(PAGE,"POST",true));
    denied(v,new WebResourceRequest(PAGE,"GET",false));
    for(String url:new String[]{
      PAGE+"?query=1",PAGE+"#fragment",PAGE+".bak",
      "https://appassets.androidplatform.net/assets/other.html",
      "https://appassets.androidplatform.net.example.invalid/assets/index.html",
      "http://appassets.androidplatform.net/assets/index.html",
      "https://example.invalid/","file:///android_asset/index.html","content://other/index.html"
    }){
      WebResourceRequest request=new WebResourceRequest(url,"GET",true);
      denied(v,request);
      assert v.client.shouldOverrideUrlLoading(v,url) : "legacy navigation allowed: "+url;
    }
  }
  static void loadFailure(boolean http) throws Exception {
    MainActivity a=start(35);
    WebView v=WebView.last;
    MainActivity.Bridge bridge=(MainActivity.Bridge)v.bridge;
    WebResourceResponse failure=new WebResourceResponse("text/plain","UTF-8",403,"Forbidden",null,null);
    WebResourceRequest sub=new WebResourceRequest(PAGE,"GET",false);
    v.client.onReceivedHttpError(v,sub,failure);
    v.client.onReceivedError(v,sub,new WebResourceError());
    until(()->Handler.todo.isEmpty());
    assert !v.disposed && Handler.timers.containsKey(15000L) : "subresource error closed page";
    WebResourceRequest main=new WebResourceRequest(PAGE,"GET",true);
    if(http)v.client.onReceivedHttpError(v,main,failure);
    else v.client.onReceivedError(v,main,new WebResourceError());
    until(()->v.disposed);
    assert v.getParent()==null && !Handler.timers.containsKey(15000L);
    bridge.ready();
    until(()->Handler.todo.isEmpty());
    assert !bridge.sync("") && a.container.children.size()==1 : "late ready revived failed page";
    retry(a);
  }
  static void retry(MainActivity a){
    LinearLayout panel=(LinearLayout)a.container.children.get(0);
    Button retry=(Button)panel.children.get(1);
    retry.click.click(retry);
    assert a.recreated;
    a.onPause();a.onDestroy();
  }
  static void result(WebView v,String method,String status,String env,String nonce,String query) throws Exception {
    until(()->!v.script.isEmpty());
    assert v.script.contains("window."+method+"('"+status+"',") : v.script;
    assert v.script.endsWith(",'"+env+"','"+nonce+"')") : v.script;
    assert lastRequest.getURL().getQuery().equals("env="+env+query) : lastRequest.getURL();
    if("ok".equals(status))assert v.script.contains(org.json.JSONObject.quote(reply));
    else assert v.script.contains(",'"+env+"'") && v.script.contains(",\"\",");
    v.script="";
  }
  static void modes() throws Exception {
    final String paper="{\"mode\":\"paper\",\"asOf\":1,\"market\":{},\"strategies\":[{\"run\":\"paper/demo/1\"}]}";
    final String live=paper.replace("paper","live").replace("\"asOf\"","\"connected\":true,\"asOf\"");
    final String history="{\"mode\":\"live\",\"connected\":true,\"run\":\"live/demo/1\",\"trades\":[],\"more\":false}";
    final String unavailable="{\"mode\":\"live\",\"connected\":false,\"reason\":\"not_configured\"}";
    final String query="&history=live%2Fdemo%2F1&before=42";
    MainActivity a=start(35);
    WebView v=WebView.last;
    MainActivity.Bridge b=(MainActivity.Bridge)v.bridge;
    b.ready();until(()->!Handler.timers.containsKey(15000L));
    assert !b.paired() && !b.selectMode("live","1") && !b.history("paper/demo/1","");
    assert b.selectMode("paper","0");
    reply=paper;
    assert b.sync("synthetic");
    result(v,"onSync","ok","paper","0","");
    assert b.paired() && Updater.last.automaticChecks>0;
    String stored=SharedPreferences.mockStored;
    assert !stored.isEmpty() && !stored.contains("synthetic");
    assert !b.history("live/demo/1","42");
    // Hold a completed paper response in the UI queue through a paper-live-paper switch.
    assert b.sync("");
    Runnable staleTimeout=Handler.timers.get(18000L);
    for(int i=0;i<400 && Handler.todo.isEmpty();i++)Thread.sleep(5);
    assert !Handler.todo.isEmpty();
    assert b.selectMode("live","1") && b.selectMode("paper","2");
    staleTimeout.run();
    until(()->Handler.todo.isEmpty());
    assert v.script.isEmpty() && !Handler.timers.containsKey(18000L);
    assert !b.selectMode(null,"2") && !b.selectMode("LIVE","2") && !b.selectMode("paper&env=live","2");
    for(String bad:new String[]{null,"","-1"," 1","1.2","1\n","1'","1234567890123","２"})assert !b.selectMode("live",bad);
    reply=null;lastRequest=null;
    assert b.sync("");
    until(()->lastRequest!=null);
    assert lastRequest.getURL().getQuery().equals("env=paper");
    assert b.selectMode("live","000000000003");
    until(()->lastRequest.closed);
    assert !b.sync("synthetic") && !b.history("paper/demo/1","") && !b.history("live/demo/1","42&env=paper");
    for(String disabled:new String[]{unavailable,unavailable.replace("not_configured","not_authorized")}){
      reply=disabled;
      assert b.sync("");
      result(v,"onSync","ok","live","000000000003","");
    }
    assert b.selectMode("live","4");
    for(String bad:new String[]{paper,live.replace("\"connected\":true,",""),live.replace("live/demo","paper/demo"),
        unavailable.replace("not_configured","other")}){
      reply=bad;assert b.sync("");result(v,"onSync","error","live","4","");
    }
    http=403;assert b.sync("");result(v,"onSync","error","live","4","");
    http=200;reply=live;assert b.sync("");result(v,"onSync","ok","live","4","");
    reply=history;assert b.history("live/demo/1","42");result(v,"onHistory","ok","live","4",query);
    reply=unavailable;assert b.history("live/demo/1","42");result(v,"onHistory","ok","live","4",query);
    for(String bad:new String[]{history.replace("live/demo","paper/demo"),history.replace("\"live\"","\"paper\"")}){
      reply=bad;assert b.history("live/demo/1","42");result(v,"onHistory","error","live","4",query);
    }
    reply=null;lastRequest=null;
    assert b.history("live/demo/1","42");
    until(()->lastRequest!=null);
    Handler.timers.remove(26000L).run();
    result(v,"onHistory","pending","live","4",query);
    lastRequest=null;
    assert b.sync("");
    until(()->lastRequest!=null);
    Handler.timers.remove(18000L).run();
    result(v,"onSync","network","live","4","");
    lastRequest=null;
    assert b.history("live/demo/1","42");
    until(()->lastRequest!=null);
    assert b.selectMode("paper","5");
    until(()->lastRequest.closed);
    assert b.paired() && SharedPreferences.mockStored.equals(stored) && !Handler.timers.containsKey(26000L);
    reply=history.replace("live","paper");
    assert b.history("paper/demo/1","42");
    result(v,"onHistory","ok","paper","5",query.replace("live","paper"));
    assert b.selectMode("live","6");
    b.forget();until(()->!SharedPreferences.exists);
    assert !b.paired() && !b.selectMode("live","7");
    reply=paper;assert b.sync("synthetic");result(v,"onSync","ok","paper","0","");
    b.forget();until(()->!SharedPreferences.exists);
    a.onPause();a.onDestroy();
    System.out.println("Mock paper pairing, live isolation, nonce, delayed replies, cancellation, history and timeout routing PASS");
  }
  static void test() throws Exception {
    URL.setURLStreamHandlerFactory(p->p.equals("https")?new URLStreamHandler(){
      protected URLConnection openConnection(URL u){
        assert "invalid.invalid".equals(u.getHost()) : "unexpected destination";
        return u.getQuery()!=null&&u.getQuery().startsWith("control=")
             ?new ControlExercise.Transport(u):new Offline(u);
      }
    }:null);
    for(int sdk:new int[]{26,27,28,29,30,31,32,33,34,35,36}){
      MainActivity a=start(sdk);
      WebView v=WebView.last;
      document(v);
      restrictions(v);
      assert Handler.timers.containsKey(15000L) && a.container.children.size()==2;
      MainActivity.Bridge b=(MainActivity.Bridge)v.bridge;
      assert !b.paired() && Updater.last.automaticChecks==0;
      b.ready();
      until(()->!Handler.timers.containsKey(15000L));
      assert a.container.children.size()==1 && a.container.children.get(0)==v;
      screenshots(a);
      a.onPause();assert !b.sync("") && v.script.contains("onVisibility(false)");
      screenshots(a);
      a.onResume();assert v.script.contains("onVisibility(true)");
      screenshots(a);
      if(sdk>=33)a.back.call.run();else a.onBackPressed();
      assert v.script.contains("appBack");
      a.onPause();a.onDestroy();assert v.disposed;
    }
    System.out.println("Mock API 26 through 36: local HTML, CSP, request restrictions, screenshot flags, insets, ready, pause, resume, back, cleanup PASS");
    loadFailure(true);
    loadFailure(false);
    MainActivity background=start(33);
    WebView loading=WebView.last;
    background.onPause();
    assert !Handler.timers.containsKey(15000L);
    ((MainActivity.Bridge)loading.bridge).ready();
    until(()->loading.script.contains("onVisibility(false)"));
    background.onResume();
    assert loading.script.contains("onVisibility(true)") && !Handler.timers.containsKey(15000L);
    background.onPause();background.onDestroy();
    System.out.println("Mock main-frame HTTP/load errors, subresource errors, late ready, and background startup PASS");
    WebView.missing=true;
    retry(start(33));
    WebView.missing=false;
    MainActivity timeout=start(35);
    Handler.timers.remove(15000L).run();assert WebView.last.disposed;
    retry(timeout);
    SharedPreferences.exists=true;
    MainActivity a=start(34);
    WebView v=WebView.last;
    MainActivity.Bridge b=(MainActivity.Bridge)v.bridge;
    assert b.paired()&&SharedPreferences.reads==0;
    b.ready();until(()->!Handler.timers.containsKey(15000L));
    Updater updater=Updater.last;
    assert updater.resumed && updater.userChecks==0 && updater.automaticChecks>0;
    CompletableFuture.runAsync(b::checkUpdate).join();
    until(()->updater.userChecks==1);
    assert b.sync("");
    until(()->v.script.contains("'storage'"));
    assert SharedPreferences.reads==1;
    assert b.sync("synthetic");
    until(()->started.get());
    assert !b.sync("synthetic");
    Handler.timers.remove(18000L).run();
    assert v.script.contains("'network'");
    assert b.history("paper/demo/1","");
    Handler.timers.remove(26000L).run();
    assert v.script.contains("'pending'");
    assert b.sync("synthetic");
    a.onPause();assert !b.sync("synthetic") && !updater.resumed;
    int checks=updater.automaticChecks;
    a.onResume();assert updater.resumed && updater.automaticChecks>checks;
    CompletableFuture.runAsync(b::forget).join();
    until(()->updater.resets==1);
    assert !b.paired();
    assert v.client.onRenderProcessGone(v,null);
    assert v.disposed&&v.getParent()==null&&!b.sync("synthetic");
    retry(a);
    assert updater.destroyed;
    b.checkUpdate();
    until(()->Handler.todo.isEmpty());
    assert updater.userChecks==1 : "update dispatched after destroy";
    System.out.println("Mock missing WebView, timeouts, credential read off UI, retry, renderer exit, updater dispatch/lifecycle PASS");
    modes();
    ControlExercise.test();
  }
  public static void main(String[] args){
    try{test();System.exit(0);}catch(Throwable t){t.printStackTrace();System.exit(1);}
  }
}
