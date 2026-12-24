#!/usr/bin/env python3
"""Run MainActivity and Control in a JVM with fake Android framework boundaries.
The HTTP handler uses only synthetic data and a disposable test RSA key pair.
The optional argument is the original source ZIP. This is not an emulator/device test."""
import os, subprocess, sys, tempfile, zipfile
from pathlib import Path
base=Path(__file__).resolve().parents[1]
original=Path(sys.argv[1]).resolve() if sys.argv[1:] else None
os.chdir(base)
def run(w,legacy=False):
 def src(name,body):
    package, cls = name.rsplit('.',1)
    path = w/(name.replace('.','/')+'.java')
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text('package '+package+';\n'+body)
 def stub(name,body='',extends=''):
    cls=name.rsplit('.',1)[-1]
    src('android.'+name, 'public class '+cls+(' extends '+extends if extends else '')+'{'+body+'}')
 def noop(names,typ='boolean'):
    return ''.join('public void '+name+'('+typ+' a){}' for name in names.split())
 for name in ['android.annotation.TargetApi','android.annotation.SuppressLint','android.webkit.JavascriptInterface']:
    attr='int value();' if 'Target' in name else 'String[] value() default {};'
    src(name,'public @interface '+name.split('.')[-1]+'{'+attr+'}')
 for name in ['os.Message','os.Bundle','webkit.RenderProcessGoneDetail','webkit.WebResourceError','graphics.drawable.Drawable']:stub(name)
 stub('os.Build','public static class VERSION{public static int SDK_INT=30;}')
 stub('os.SystemClock','public static long elapsedRealtime(){return System.nanoTime()/1000000;}')
 stub('os.Looper','public static Looper getMainLooper(){return new Looper();}')
 stub('os.Handler','''
 public static final java.util.Queue<Runnable> todo=new java.util.concurrent.ConcurrentLinkedQueue<>();
 public static final java.util.Map<Long,Runnable> timers=new java.util.concurrent.ConcurrentHashMap<>();
 public Handler(Looper l){}
 public boolean post(Runnable r){todo.add(r); return true;}
 public boolean postDelayed(Runnable r,long t){timers.put(t,r);return true;}
 public void removeCallbacks(Runnable r){timers.values().remove(r);}
 public void removeCallbacksAndMessages(Object o){todo.clear();timers.clear();}
 ''')
 stub('graphics.Color','public static final int TRANSPARENT=0,WHITE=-1;')
 stub('graphics.Insets','public int left=8,top=54,right=5,bottom=400;')
 stub('graphics.drawable.GradientDrawable',noop('setColor','int'),'Drawable')
 stub('graphics.drawable.ColorDrawable','public ColorDrawable(int c){}','Drawable')
 stub('graphics.drawable.LayerDrawable','public LayerDrawable(Drawable[] ds){} public void setLayerGravity(int a,int b){} public void setLayerHeight(int a,int b){} public void setBounds(int a,int b,int c,int d){}','Drawable')
 stub('net.Uri','''
 private final String value;
 private Uri(String value){this.value=value;}
 public static Uri parse(String value){return new Uri(value);}
 public String toString(){return value;}
 public static String encode(String a){return a.replace("/","%2F");}
 ''')
 stub('util.Base64','public static final int DEFAULT=0,NO_WRAP=2; public static String encodeToString(byte[] b,int flags){return java.util.Base64.getEncoder().encodeToString(b);}public static byte[] decode(String s,int flags){return java.util.Base64.getDecoder().decode(s);}')
 stub('security.keystore.KeyProperties','public static final String KEY_ALGORITHM_AES="", BLOCK_MODE_GCM="",ENCRYPTION_PADDING_NONE="";public static final int PURPOSE_ENCRYPT=1,PURPOSE_DECRYPT=2;')
 src('android.security.keystore.KeyGenParameterSpec','public class KeyGenParameterSpec implements java.security.spec.AlgorithmParameterSpec {public static class Builder{ public Builder(String a,int b){} public Builder setKeySize(int a){return this;} public Builder setBlockModes(String a){return this;}public Builder setEncryptionPaddings(String a){return this;}public Builder setRandomizedEncryptionRequired(boolean b){return this;}public KeyGenParameterSpec build(){return new KeyGenParameterSpec();}}}')
 stub('content.SharedPreferences','''
 public static volatile boolean exists=false;
 public static volatile String mockStored="";
 public static volatile int reads=0;
 public static final java.util.Map<String,SharedPreferences> stores=new java.util.concurrent.ConcurrentHashMap<>();
 private final java.util.Map<String,String> saved=new java.util.concurrent.ConcurrentHashMap<>();
 public static final java.util.List<String> writes=new java.util.concurrent.CopyOnWriteArrayList<>();
 private final boolean pairingStore;
 public SharedPreferences(String name){pairingStore=name.equals("pulse.private.v1");}
 public boolean contains(String key){return pairingStore&&key.equals("pairing")?exists:saved.containsKey(key);}
 public String getString(String key,String d){
   if(Thread.currentThread().getName().equals("main"))throw new AssertionError("credential read on UI");
   reads++;
   return pairingStore&&key.equals("pairing")?mockStored:saved.getOrDefault(key,d);
 }
 public Editor edit(){return new Editor();}
 public class Editor{
   public Editor putString(String k,String v){
     if(k.equals("pairing")){mockStored=v;exists=true;}
     saved.put(k,v);writes.add(k+"="+v);return this;
   }
   public Editor clear(){if(contains("pairing"))remove("pairing");saved.clear();return this;}
   public Editor remove(String key){
     saved.remove(key);
     if(key.equals("pairing")){exists=false;mockStored="";}
     return this;
   }
   public boolean commit(){return true;}
 }
 ''')
 stub('content.ClipData','''
 public String text;
 public static ClipData newPlainText(CharSequence label,CharSequence value){
   ClipData c=new ClipData();c.text=value.toString();return c;
 }
 ''')
 stub('content.ClipboardManager','''
 public static final java.util.List<String> writes=new java.util.ArrayList<>();
 public void setPrimaryClip(ClipData clip){writes.add(clip.text);}
 ''')
 stub('content.Intent','public CharSequence title,description;')
 stub('app.KeyguardManager','''
 public static boolean secure=true;
 public boolean isDeviceSecure(){return secure;}
 public android.content.Intent createConfirmDeviceCredentialIntent(CharSequence title,CharSequence desc){
   if(!secure)return null;
   android.content.Intent i=new android.content.Intent();
   i.title=title;i.description=desc;return i;
 }
 ''')
 stub('content.res.Resources','public Resources getDisplayMetrics(){return this;}public float density=3;')
 stub('content.res.AssetManager','public java.io.InputStream open(String path) throws java.io.IOException {if(Thread.currentThread().getName().equals("main"))throw new AssertionError("disk read on UI"); return new java.io.FileInputStream("assets/"+path);}')
 stub('view.Gravity','public static final int TOP=1,FILL_HORIZONTAL=2,CENTER=3;')
 stub('view.WindowManager','public static class LayoutParams{public static final int FLAG_SECURE=1,SOFT_INPUT_ADJUST_RESIZE=2;}')
 stub('view.WindowInsetsController','''public static final int APPEARANCE_LIGHT_STATUS_BARS=1,APPEARANCE_LIGHT_NAVIGATION_BARS=2;int a; public int getSystemBarsAppearance(){return a;}public void setSystemBarsAppearance(int x,int y){a=x;}''')
 stub('view.WindowInsets','''public static WindowInsets CONSUMED=new WindowInsets();public android.graphics.Insets getInsets(int t){if(t!=7)throw new AssertionError();return new android.graphics.Insets();}public static class Type{public static int systemBars(){return 1;}public static int displayCutout(){return 2;}public static int ime(){return 4;}}''')
 stub('view.View','''
 public static final int SYSTEM_UI_FLAG_LIGHT_STATUS_BAR=1,SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR=2, IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS=1,IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS=1;
 public ViewGroup parent;public int top,bottom,autofill,capture;
 public boolean attached,enabled=true,save=true,parentSave=true,filter;
 public void setImportantForAutofill(int i){autofill=i;}
 public void setImportantForContentCapture(int i){capture=i;}
 public void setSaveEnabled(boolean b){save=b;}
 public void setSaveFromParentEnabled(boolean b){parentSave=b;}
 public void setEnabled(boolean b){enabled=b;}
 public void setFilterTouchesWhenObscured(boolean b){filter=b;}
 public ViewGroup getParent(){return parent;}
 public interface OnClickListener{void click(View v);}
 public OnClickListener click;
 public void setOnClickListener(OnClickListener r){click=r;}
 public interface OnApplyWindowInsetsListener{WindowInsets apply(View v,WindowInsets w);}
 public OnApplyWindowInsetsListener listener;
 public void setOnApplyWindowInsetsListener(OnApplyWindowInsetsListener l){listener=l;}
 public void setPadding(int l,int t,int r,int b){top=t;bottom=b;}
 public WindowInsetsController getWindowInsetsController(){if(!attached)throw new AssertionError("not attached");return new WindowInsetsController();}
 public void requestApplyInsets(){if(listener!=null)listener.apply(this,new WindowInsets());}
 public int getWidth(){return 1;}public int getHeight(){return 1;}public void invalidate(){}public void setBackground(Object b){}
 '''+noop('setBackgroundColor setSystemUiVisibility','int'))
 stub('view.ViewGroup','''
 public static class LayoutParams{public LayoutParams(int a,int b){}}
 public java.util.List<View> children=new java.util.ArrayList<>();
 public void addView(View v){v.parent=this;children.add(v);}
 public void addView(View v,LayoutParams p){addView(v);}
 public void addView(View v,int i,LayoutParams p){v.parent=this;children.add(i,v);}
 public void removeView(View v){children.remove(v);v.parent=null;}
 public void removeAllViews(){children.clear();}
 ''','View')
 stub('view.Window','''
 public View decor;
 public int flags;
 public void addFlags(int value){flags|=value;}
 public View getDecorView(){if(decor==null)decor=new View();decor.attached=true;return decor;}
 // Mirrors AOSP PhoneWindow.getInsetsController, which dereferences mDecor directly.
 public WindowInsetsController getInsetsController(){return decor.getWindowInsetsController();}
 '''+noop('setSoftInputMode setStatusBarColor setNavigationBarColor','int')+noop('setDecorFitsSystemWindows setNavigationBarContrastEnforced'))
 stub('window.OnBackInvokedDispatcher','public static final int PRIORITY_DEFAULT=0; public Runnable call;public void registerOnBackInvokedCallback(int a,Runnable r){call=r;}')
 stub('app.Activity','''
 public static final int MODE_PRIVATE=0,RESULT_OK=-1,RESULT_CANCELED=0;
 public int requestCode=-1;
 public android.content.Intent launched;
 public <T>T getSystemService(Class<T> type){
   if(type==KeyguardManager.class)return type.cast(new KeyguardManager());
   if(type==android.content.ClipboardManager.class)return type.cast(new android.content.ClipboardManager());
   throw new AssertionError("Unexpected system service");
 }
 public void startActivityForResult(android.content.Intent i,int request){
   assert i!=null&&launched==null&&Thread.currentThread().getName().equals("main");
   launched=i;requestCode=request;
 }
 protected void onActivityResult(int request,int result,android.content.Intent data){}
 public android.view.Window window=new android.view.Window();
 public android.view.ViewGroup container;
 public android.window.OnBackInvokedDispatcher back=new android.window.OnBackInvokedDispatcher();
 public android.window.OnBackInvokedDispatcher getOnBackInvokedDispatcher(){return back;}
 public boolean finished,destroyed,recreated;
 protected void onCreate(android.os.Bundle b){} protected void onDestroy(){destroyed=true;} protected void onResume(){}protected void onPause(){}public void onBackPressed(){}
 public boolean isFinishing(){return finished;}public boolean isDestroyed(){return destroyed;}public void recreate(){recreated=true;}public void finish(){finished=true;}
 public android.content.SharedPreferences getSharedPreferences(String s,int flags){
   return android.content.SharedPreferences.stores.computeIfAbsent(s,android.content.SharedPreferences::new);
 }
 public android.content.res.AssetManager getAssets(){return new android.content.res.AssetManager();}
 public android.content.res.Resources getResources(){return new android.content.res.Resources();}
 public android.view.Window getWindow(){return window;}
 public void setContentView(android.view.View root){window.getDecorView();container=(android.view.ViewGroup)root;root.attached=true;}
 public boolean recentsScreenshotEnabled=true;
 public void setRecentsScreenshotEnabled(boolean enabled){recentsScreenshotEnabled=enabled;}
 public void runOnUiThread(Runnable r){android.os.Handler.todo.add(r);}
 ''')
 for c in ['FrameLayout','LinearLayout','ScrollView']:
    stub('widget.'+c,'public '+c+'(Object o){} public static final int VERTICAL=1;'+noop('setOrientation setGravity','int'),'android.view.ViewGroup')
 src('android.text.Editable','''public class Editable implements CharSequence{
 private String value="";
 public void clear(){value="";}
 public void set(CharSequence s){value=s==null?"":s.toString();}
 public int length(){return value.length();}
 public char charAt(int i){return value.charAt(i);}
 public CharSequence subSequence(int a,int b){return value.subSequence(a,b);}
 public String toString(){return value;}
 }''')
 stub('text.InputType','public static final int TYPE_CLASS_TEXT=1,TYPE_CLASS_NUMBER=2,TYPE_TEXT_VARIATION_PASSWORD=128,TYPE_TEXT_FLAG_NO_SUGGESTIONS=524288,TYPE_NUMBER_FLAG_DECIMAL=8192;')
 stub('view.inputmethod.EditorInfo','public static final int IME_FLAG_NO_PERSONALIZED_LEARNING=16777216,IME_FLAG_NO_EXTRACT_UI=268435456,IME_ACTION_NEXT=5,IME_ACTION_DONE=6;')
 stub('widget.TextView','''
 private final android.text.Editable value=new android.text.Editable();
 public TextView(Object o){}
 public void setText(CharSequence s){value.set(s);}
 public CharSequence getText(){return value;}
 public void setTextSize(float s){}
 '''+noop('setTextColor setHintTextColor setGravity','int'),'android.view.View')
 stub('widget.Button','public Button(Object o){super(o);}'+noop('setAllCaps'),'TextView')
 stub('widget.EditText','''
 public int imeOptions,inputType;
 public CharSequence hint;
 public EditText(Object o){super(o);}
 public android.text.Editable getText(){return (android.text.Editable)super.getText();}
 public void setHint(CharSequence h){hint=h;}
 public void setInputType(int t){inputType=t;}
 public void setImeOptions(int t){imeOptions=t;}
 public void setSingleLine(){}
 '''+noop('setSingleLine'),'TextView')
 stub('widget.Toast','''
 public static final int LENGTH_LONG=1,LENGTH_SHORT=0;
 public static final java.util.List<String> messages=new java.util.ArrayList<>();
 public static Toast makeText(Object o,CharSequence message,int duration){
   messages.add(message.toString());return new Toast();
 }
 public void show(){}
 ''')
 stub('app.AlertDialog','''
 public static AlertDialog showing;
 public android.view.View content;
 public CharSequence title;
 public final android.view.Window window=new android.view.Window();
 public interface Dismiss{void dismissed(AlertDialog dialog);}
 private Dismiss listener;
 public static class Builder{
   private final AlertDialog dialog=new AlertDialog();
   public Builder(Object activity){}
   public Builder setTitle(CharSequence s){dialog.title=s;return this;}
   public Builder setView(android.view.View v){dialog.content=v;return this;}
   public AlertDialog create(){return dialog;}
 }
 public boolean isShowing(){return showing==this;}
 public android.view.Window getWindow(){return window;}
 public void setOnDismissListener(Dismiss l){listener=l;}
 public void setCanceledOnTouchOutside(boolean b){}
 public void show(){
   assert Thread.currentThread().getName().equals("main") && showing==null;
   showing=this;
 }
 public void dismiss(){
   if(!isShowing())return;
   showing=null;
   if(listener!=null)listener.dismissed(this);
 }
 ''')
 stub('webkit.WebSettings','''
 public static final int LOAD_NO_CACHE=1,MIXED_CONTENT_NEVER_ALLOW=0;
 public boolean js,blockNetworkLoads,fileAccess=true,contentAccess=true;
 public void setJavaScriptEnabled(boolean enabled){js=enabled;}
 public void setBlockNetworkLoads(boolean block){blockNetworkLoads=block;}
 public void setAllowFileAccess(boolean allow){fileAccess=allow;}
 public void setAllowContentAccess(boolean allow){contentAccess=allow;}
 '''+noop('setCacheMode setMixedContentMode','int')+noop('setJavaScriptCanOpenWindowsAutomatically setSupportMultipleWindows setBlockNetworkImage setAllowFileAccessFromFileURLs setAllowUniversalAccessFromFileURLs setDomStorageEnabled setDatabaseEnabled setSaveFormData setSavePassword setGeolocationEnabled'))
 stub('webkit.CookieManager','public static CookieManager getInstance(){return new CookieManager();}public void setAcceptThirdPartyCookies(WebView w,boolean b){}public void removeAllCookies(Object c){}'+noop('setAcceptCookie'))
 stub('webkit.WebStorage','public static WebStorage getInstance(){return new WebStorage();}public void deleteAllData(){}')
 stub('webkit.WebViewDatabase','public static WebViewDatabase getInstance(Object o){return new WebViewDatabase();}public void clearFormData(){}')
 stub('webkit.WebResourceResponse','''
 private final String mime,encoding,reason;
 private final int status;
 private final java.util.Map<String,String> headers;
 private final java.io.InputStream data;
 public WebResourceResponse(String mime,String encoding,int status,String reason,
                            java.util.Map<String,String> headers,java.io.InputStream data){
   this.mime=mime;this.encoding=encoding;this.status=status;this.reason=reason;
   this.headers=headers;this.data=data;
 }
 public WebResourceResponse(String mime,String encoding,java.io.InputStream data){
   this(mime,encoding,200,"OK",null,data);
 }
 public int getStatusCode(){return status;}
 public String getReasonPhrase(){return reason;}
 public String getMimeType(){return mime;}
 public String getEncoding(){return encoding;}
 public java.util.Map<String,String> getResponseHeaders(){return headers;}
 public java.io.InputStream getData(){return data;}
 ''')
 stub('webkit.WebResourceRequest','''
 private final android.net.Uri url;
 private final String method;
 private final boolean mainFrame;
 public WebResourceRequest(String url,String method,boolean mainFrame){
   this.url=android.net.Uri.parse(url);this.method=method;this.mainFrame=mainFrame;
 }
 public android.net.Uri getUrl(){return url;}
 public String getMethod(){return method;}
 public boolean isForMainFrame(){return mainFrame;}
 ''')
 stub('webkit.JsResult','public void cancel(){}')
 stub('webkit.JsPromptResult','','JsResult')
 src('android.webkit.ValueCallback','public interface ValueCallback<T>{void onReceiveValue(T t);}')
 stub('webkit.WebViewClient','''public boolean onRenderProcessGone(WebView v,RenderProcessGoneDetail d){return false;} public void onReceivedError(WebView v,WebResourceRequest q,WebResourceError e){}
 public void onReceivedHttpError(WebView v,WebResourceRequest q,WebResourceResponse r){}
 public boolean shouldOverrideUrlLoading(WebView v,WebResourceRequest q){return false;} public boolean shouldOverrideUrlLoading(WebView v,String u){return false;} public WebResourceResponse shouldInterceptRequest(WebView v,WebResourceRequest q){return null;}''')
 stub('webkit.WebChromeClient','''public static class FileChooserParams{} public boolean onCreateWindow(WebView v,boolean d,boolean g,android.os.Message m){return false;}
 public boolean onShowFileChooser(WebView v,ValueCallback<android.net.Uri[]> cb,FileChooserParams p){return false;}
 public boolean onJsAlert(WebView v,String u,String m,JsResult r){return false;} public boolean onJsConfirm(WebView v,String u,String m,JsResult r){return false;}public boolean onJsPrompt(WebView v,String u,String m,String d,JsPromptResult r){return false;}''')
 stub('webkit.WebView','''
 public static boolean missing=false;
 public static WebView last;
 public Object bridge;public WebViewClient client;public boolean disposed;public String script="";
 public final java.util.List<String> scripts=new java.util.ArrayList<>();
 public String loadedUrl,bridgeName;
 public WebView(Object o){if(missing)throw new NoClassDefFoundError();last=this;}
 public static void setWebContentsDebuggingEnabled(boolean e){}
 private final WebSettings settings=new WebSettings();
 public WebSettings getSettings(){return settings;}
 public interface Download{void on(String u,String a,String d,String t,long l);}
 public void setDownloadListener(Download d){} public void setWebChromeClient(WebChromeClient c){}
 public void setWebViewClient(WebViewClient c){client=c;}
 public void addJavascriptInterface(Object b,String name){bridge=b;bridgeName=name;}
 public void loadUrl(String url){
   if(disposed||client==null||bridge==null||loadedUrl!=null)throw new AssertionError("loadUrl order");
   loadedUrl=url;
 }
 // Keep the old method available for the optional original-source comparison.
 public void loadDataWithBaseURL(String a,String b,String c,String d,String e){throw new AssertionError("legacy document load");}
 public void evaluateJavascript(String s,Object o){if(disposed)throw new AssertionError("disposed");script=s;scripts.add(s);}
 public void onResume(){}public void onPause(){}public void destroy(){disposed=true;}public void pauseTimers(){} public void resumeTimers(){}public void clearHistory(){}public void clearFormData(){}public void clearCache(boolean b){}public void removeJavascriptInterface(String s){}public void stopLoading(){}
 ''','android.view.View')
 # Compact mock documents with primitives and one level of nested objects or arrays.
 src('org.json.JSONObject',r'''
 public class JSONObject {
   private String text;
   public JSONObject(String s){text=s;}
   public JSONObject(){this("{}");}
   public JSONObject put(String key,Object value){
     text=text.substring(0,text.length()-1)+(text.length()>2?",":"")+quote(key)+":"+
       (value instanceof String?quote((String)value):String.valueOf(value))+"}";
     return this;
   }
   public String toString(){return text;}
   public static String quote(String s){return "\""+s.replace("\\","\\\\").replace("\"","\\\"")+"\"";}
   private java.util.regex.Matcher entries(){
     return java.util.regex.Pattern.compile("\"([^\"]+)\":(\"(?:[^\"\\\\]|\\\\.)*\"|\\[[^\\]]*\\]|\\{[^{}]*\\}|-?[0-9]+(?:\\.[0-9]+)?|true|false|null)").matcher(text);
   }
   public int length(){int n=0;java.util.regex.Matcher m=entries();while(m.find())n++;return n;}
   private String raw(String k){
     java.util.regex.Matcher m=entries();
     while(m.find())if(k.equals(m.group(1)))return m.group(2);
     return "";
   }
   public Object opt(String k){
     String s=raw(k);
     if(s.startsWith("\""))return s.substring(1,s.length()-1).replace("\\\"","\"").replace("\\\\","\\");
     if("true".equals(s)||"false".equals(s))return Boolean.valueOf(s);
     if(s.matches("-?[0-9]+"))return Long.valueOf(s);
     if(s.matches("-?[0-9]+\\.[0-9]+"))return Double.valueOf(s);
     return null;
   }
   public boolean has(String k){return !raw(k).isEmpty();}
   public String getString(String k){return (String)java.util.Objects.requireNonNull(opt(k));}
   public String optString(String k,String d){return opt(k)==null?d:opt(k).toString();}
   public String optString(String k){return optString(k,"");}
   public boolean getBoolean(String k){return (Boolean)opt(k);}
   public boolean optBoolean(String k,boolean d){return opt(k) instanceof Boolean?(boolean)opt(k):d;}
   public boolean optBoolean(String k){return optBoolean(k,false);}
   public long getLong(String k){return (long)opt(k);}
   public long optLong(String k){return optLong(k,0L);}
   public boolean isNull(String k){return opt(k)==null;}
   public JSONArray optJSONArray(String k){String s=raw(k);return s.startsWith("[")?new JSONArray(s):null;}
   public JSONObject optJSONObject(String k){String s=raw(k);return s.startsWith("{")?new JSONObject(s):null;}
   public long optLong(String k,long l){String s=raw(k);return s.matches("[0-9]+")?Long.parseLong(s):l;}
 }''')
 src('org.json.JSONArray',r'''public class JSONArray{
   private final String[] entries;
   public JSONArray(String s){entries=s.equals("[]")?new String[0]:s.substring(1,s.length()-1).split(s.startsWith("[{")?"(?<=\\}),(?=\\{)":",");}
   public int length(){return entries.length;}
   public Object opt(int i){String raw=entries[i];return raw.startsWith("\"")?raw.substring(1,raw.length()-1):null;}
   public JSONObject optJSONObject(int i){return entries[i].startsWith("{")?new JSONObject(entries[i]):null;}
 }''')
 src('cn.gqlab.pulse.BuildConfig','public class BuildConfig{public static final String ENDPOINT="https://invalid.invalid/";}')
 # Only test lifecycle and bridge dispatch here. Never invoke the real updater or token supplier.
 src('cn.gqlab.pulse.Updater','''
 final class Updater{
   static Updater last;
   final Thread ui=Thread.currentThread();
   int userChecks,automaticChecks,resets;
   boolean resumed,destroyed;
   Updater(MainActivity activity,java.util.concurrent.Callable<String> token){
     assert activity.container!=null && token!=null;
     last=this;
   }
   void check(boolean user){
     assert Thread.currentThread()==ui : "update check dispatched off UI";
     assert !destroyed;
     if(user)userChecks++;else automaticChecks++;
   }
   void resume(){resumed=true;}
   void pause(){resumed=false;}
   void destroy(){destroyed=true;}
   void reset(){assert Thread.currentThread()==ui;resets++;}
 }
 ''')
 mainpath=w/'cn/gqlab/pulse/MainActivity.java'
 if legacy:
    with zipfile.ZipFile(original) as z:mainpath.write_bytes(z.read('mobile/android/MainActivity.java'))
 else:
    # Substitute only the AndroidKeyStore boundary and production public key. The app's
    # authorization, payload encryption, validation, polling and callbacks run unchanged.
    mainpath.with_name('Control.java').write_bytes(Path('android/Control.java').read_bytes())
    src('cn.gqlab.pulse.ControlExercise', Path(__file__).with_name('ControlExercise.java').read_text())
    src('cn.gqlab.pulse.ControlKey','''
    final class ControlKey{
        static final String PUBLIC=java.util.Base64.getEncoder().encodeToString(
            ControlExercise.keys.getPublic().getEncoded());
    }''')
    activity=Path('android/MainActivity.java').read_text()
    start=activity.index('    private SecretKey key(')
    end=activity.index('    private static String sealCode(',start)
    mainpath.write_text(activity[:start]+'''
    private static final java.util.Map<String,SecretKey> mockKeys=new java.util.HashMap<>();
    private SecretKey key(String alias,boolean create) throws GeneralSecurityException, IOException {
        if(Thread.currentThread().getName().equals("main"))throw new AssertionError("Keystore on UI");
        if(!mockKeys.containsKey(alias)&&create)mockKeys.put(alias,KeyGenerator.getInstance("AES").generateKey());
        if(!mockKeys.containsKey(alias))throw new GeneralSecurityException();
        return mockKeys.get(alias);
    }
    '''+activity[end:])
 src('cn.gqlab.pulse.Exercise', (Path(__file__).with_name('Exercise.java').read_text() if not legacy else '''
 public class Exercise{public static void main(String[] args){for(int n: new int[]{30,31,33,34,35}){
 android.os.Build.VERSION.SDK_INT=n;
 try {new MainActivity().onCreate(null);throw new AssertionError("expected original startup risk");}
 catch(NullPointerException e){if(!e.getStackTrace()[0].getMethodName().equals("getInsetsController"))throw e;}
 } System.out.println("Original 1.0.1 on AOSP-style empty decor mock: NPE in getInsetsController (API 30,31,33,34,35)");}}
 '''))
 classes=w/'out';classes.mkdir()
 subprocess.run(['java','-m','jdk.compiler/com.sun.tools.javac.Main','-source','8','-target','8','-Xlint:-options','-encoding','UTF-8','-d',str(classes)]+[str(p) for p in w.rglob('*.java')],check=True)
 subprocess.run(['java','-ea','-cp',str(classes),'cn.gqlab.pulse.Exercise'],check=True,timeout=90)
for old in ([True,False] if original else [False]):
 with tempfile.TemporaryDirectory() as d:run(Path(d),old)
