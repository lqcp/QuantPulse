import android.app.Activity;
import android.app.AlertDialog;
import android.app.KeyguardManager;
import android.content.ClipboardManager;
import android.content.SharedPreferences;
import android.os.Handler;
import android.text.InputType;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.webkit.WebView;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.math.BigDecimal;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.spec.MGF1ParameterSpec;
import java.util.ArrayList;
import java.util.Base64;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.function.BooleanSupplier;
import javax.crypto.Cipher;
import javax.crypto.spec.OAEPParameterSpec;
import javax.crypto.spec.PSource;
import org.json.JSONObject;

/** Offline controls test. All "credentials", responses and keys exist only in this mock. */
final class ControlExercise extends Exercise {
  static KeyPair keys;
  private static final String IP="192.0.2.1";
  private static final String KEY="DummyTestKey".repeat(5), SECRET="DummyTestSecret".repeat(4);
  private static final Set<String> seen=new HashSet<>();
  private static volatile String previousProof="",expected="",lastId="",cap="0";
  private static volatile String expectedCap="",expectedStrategy="",outcome="idle";
  private static final Map<String,String> principals=new ConcurrentHashMap<>();
  private static final String ZHIPU="智谱专版",ROTATE="原版 236 合约轮选";
  private static final String REVIEW="确认参数，填写本金";
  private static final String BASE="{\"days\":60,\"stop\":30,\"samples\":1,\"score\":0,\"usage\":100,\"side\":\"both\"}";
  private static final String ROTATE_BASE="{\"days\":60,\"stop\":25,\"samples\":1,\"score\":0,\"usage\":100,\"side\":\"both\"}";
  private static final String MIN="{\"days\":60,\"stop\":1,\"samples\":1,\"score\":0,\"usage\":1,\"side\":\"both\"}";
  private static final String MAX="{\"days\":90,\"stop\":100,\"samples\":90,\"score\":50,\"usage\":100,\"side\":\"both\"}";
  private static volatile String expectedParams="";
  private static final String PLUGIN_ID="sample_"+"x".repeat(41);
  private static final String DIGEST="0123456789abcdef".repeat(4),PAPER_DIGEST="a".repeat(64);
  private static final String PLUGIN_LABEL="测试插件 · rotate236",START_PLUGIN="启动插件 · "+PLUGIN_LABEL;
  private static final String RISK="{\"stop\":100,\"usage\":100}";
  private static volatile String catalog="",expectedDigest="";
  private static volatile boolean stopRoute;
  private static String plugin(String mode,String route){
    boolean active=mode.equals("paper")?paper:principals.containsKey(route);
    return new JSONObject().put("env",mode).put("strategyRoute",route).put("name","测试插件")
        .put("strategyId",PLUGIN_ID).put("strategyVersion","2.7.1").put("strategyAbi",2)
        .put("strategyCadenceSec",60).put("running",active).put("entryAuthorized",active)
        .put("strategyState",active?"READY":"UNKNOWN")
        .put("pluginDigest",mode.equals("paper")?PAPER_DIGEST:DIGEST).toString();
  }
  private static String extensions(){
    if(catalog.equals("single"))return ",\"plugins\":["+plugin("live","zhipu")+"],\"blockedRoutes\":[\"live/rotate236\"]";
    if(catalog.equals("v2"))return ",\"plugins\":["+plugin("paper","rotate236")+","+plugin("live","rotate236")+"]";
    return catalog;
  }
  private static volatile boolean bound,running,paper,busy;
  private static volatile boolean mismatch,ready=true;
  private static volatile String echoed="",serverIP=IP;
  private static volatile int submitted,asOfOffset,statusCode=200;
  private static volatile Throwable failure;
  private static volatile MainActivity activity;
  private static MainActivity.Bridge bridge;
  private static WebView view;

  private static long now(){return System.currentTimeMillis()/1000L;}
  private static void clean(String s){
    assert !s.contains(KEY)&&!s.contains(SECRET)&&!s.contains("synthetic");
    assert previousProof.isEmpty()||!s.contains(previousProof);
  }
  private static volatile boolean bnbPaper,bnbLive,bnbWrong;
  private static String hedge(String mode,boolean active){
    return new JSONObject().put("mode",bnbWrong?"mismatch":mode)
        .put("active",active).put("state",active?"running":"stopped")
        .put("ready",true).put("reason","").put("budget",active?"50.00":"0")
        .put("remaining",active?"32.90":"0").put("quantity",active?"0.02":"0")
        .put("rounds",active?48:0).put("privateField","UNTRUSTED_NOTE").toString();
  }
  private static String status(){
    // Unknown server fields and raw messages are deliberately hostile to pass-through.
    String data=new JSONObject().put("ip",serverIP).put("asOf",now()+asOfOffset).put("liveBound",bound)
        .put("liveRunning",running).put("paperRunning",paper).put("busy",busy)
        .put("bnbPaper",hedge("paper",bnbPaper)).put("bnbLive",hedge("live",bnbLive))
        .put("lastId",lastId).put("result",outcome).put("strategy","UNTRUSTED_SCOPE")
        .put("available",bound?"75.25":"0").put("cap",cap).put("ready",ready)
        .put("key",KEY).put("secret",SECRET).put("message","UNTRUSTED_NOTE").toString();
    return data.substring(0,data.length()-1)+extensions()+"}";
  }

  static final class Transport extends Offline {
    private final ByteArrayOutputStream output=new ByteArrayOutputStream();
    private String answer;
    Transport(URL url){super(url);}
    public OutputStream getOutputStream(){return output;}
    public InputStream getInputStream(){return new ByteArrayInputStream(answer.getBytes(StandardCharsets.UTF_8));}
    public int getResponseCode(){
      try{
        assert !Thread.currentThread().getName().equals("main");
        assert "Bearer synthetic".equals(getRequestProperty("Authorization"));
        assert !getInstanceFollowRedirects()&&!getUseCaches();
        assert getConnectTimeout()>0&&getReadTimeout()>0;
        if("GET".equals(getRequestMethod())){
          assert "control=status".equals(url.getQuery())&&output.size()==0;
          answer=status();
          if(mismatch){
            answer=answer.replace(lastId,"a".repeat(32));
            mismatch=false;
          }else echoed=lastId;
          return statusCode;
        }
        assert "PUT".equals(getRequestMethod())&&"control=submit".equals(url.getQuery());
        assert getDoOutput()&&getRequestProperty("Content-Type").startsWith("application/json");
        String body=output.toString("UTF-8");
        clean(body);
        JSONObject outer=new JSONObject(body);
        assert !outer.has("strategy")&&!outer.has("cap")&&!outer.has("ip")&&!outer.has("params");
        String id=outer.getString("id");
        assert id.matches("[a-f0-9]{32}")&&seen.add(id);
        String box=outer.getString("box").replace("\\/","/");
        byte[] ciphertext=Base64.getDecoder().decode(box);
        assert ciphertext.length==512;
        Cipher rsa=Cipher.getInstance("RSA/ECB/OAEPPadding");
        rsa.init(Cipher.DECRYPT_MODE,keys.getPrivate(),new OAEPParameterSpec(
            "SHA-256","MGF1",MGF1ParameterSpec.SHA1,PSource.PSpecified.DEFAULT));
        byte[] message=rsa.doFinal(ciphertext);
        assert message.length<=446;
        JSONObject inner=new JSONObject(new String(message,StandardCharsets.UTF_8));
        assert id.equals(inner.getString("id"))&&Math.abs(now()-inner.getLong("ts"))<=60;
        assert IP.equals(inner.getString("ip"));
        String proof=inner.getString("proof");
        assert proof.matches("[0-9a-f]{64}");
        assert previousProof.isEmpty()||previousProof.equals(proof) : "device proof unexpectedly rotated";
        previousProof=proof;
        String env=inner.getString("env"),op=inner.getString("op");
        assert expected.equals(env+"/"+op) : "unexpected or repeated control action";
        assert !inner.has("key")&&!inner.has("secret")||op.equals("bind");
        boolean funds=env.equals("live")&&(op.equals("start")||op.equals("budget"));
        boolean plugin=!expectedDigest.isEmpty();
        if(plugin){
          assert ("start".equals(op)||"budget".equals(op))&&PLUGIN_ID.equals(inner.getString("strategy"));
          assert expectedDigest.equals(inner.getString("plugin"))&&!inner.has("params")&&!inner.has("schedule");
          if(funds){
            assert expectedStrategy.equals(inner.getString("route"));
            if("start".equals(op))assert RISK.equals(inner.optJSONObject("risk").toString())&&inner.length()==13;
            else assert !inner.has("risk")&&inner.length()==12;
          }else assert env.equals("paper")&&!inner.has("route")&&!inner.has("risk")&&inner.length()==8;
          expectedDigest="";
        }else{
          assert !inner.has("risk")&&!inner.has("plugin")&&stopRoute==inner.has("route");
        }
        if(funds&&op.equals("start")&&!plugin){
          assert !expectedParams.isEmpty()&&expectedParams.equals(inner.optJSONObject("params").toString());
          if (expectedStrategy.equals("zhipu")) {
            assert "zhipu-fixed-20261222-v1".equals(inner.getString("schedule"));
          } else assert !inner.has("schedule");
          assert message.length<=390;
          expectedParams="";
        }else assert !inner.has("params")&&!inner.has("schedule")&&expectedParams.isEmpty();
        boolean bnb=op.equals("bnb_start")||op.equals("bnb_stop");
        if(bnb){
          assert inner.getString("strategy").equals("bnb_fee_hedge");
          assert !inner.has("isolated")&&!inner.has("hedge");
          if(op.equals("bnb_start")){
            assert "50.00".equals(inner.getString("cap"))&&inner.getLong("rounds")==48;
            assert Boolean.TRUE.equals(inner.opt("dedicated"));
          }else assert !inner.has("cap")&&!inner.has("dedicated")&&!inner.has("rounds");
        }else if(funds){
          assert Set.of("zhipu","rotate236").contains(expectedStrategy);
          if(!plugin)assert expectedStrategy.equals(inner.getString("strategy"));
          assert Boolean.TRUE.equals(inner.opt("isolated")) && Boolean.TRUE.equals(inner.opt("hedge"));
          assert !expectedCap.isEmpty() && expectedCap.equals(inner.getString("cap"));
        }else{
          assert !inner.has("cap") && !inner.has("isolated") && !inner.has("hedge");
          if(env.equals("live")&&op.equals("stop")&&!expectedStrategy.isEmpty()){
            if(stopRoute){
              assert expectedStrategy.equals(inner.getString("route"))&&!inner.has("strategy")&&inner.length()==7;
              stopRoute=false;
            }else assert expectedStrategy.equals(inner.getString("strategy"));
          }else if(!plugin)assert !inner.has("strategy");
        }
        outcome="ok";
        if(bnb){
          if(env.equals("live")){assert bound;bnbLive=op.equals("bnb_start");}
          else bnbPaper=op.equals("bnb_start");
        }else if(op.equals("bind")){
          assert env.equals("live")&&!running&&!inner.has("cap");
          assert KEY.equals(inner.getString("key"))&&SECRET.equals(inner.getString("secret"));
          bound=true;
        }else if(env.equals("paper")){
          assert !inner.has("cap");
          paper=op.equals("start");
        }else if(op.equals("stop")){
          assert !inner.has("cap");
          if(expectedStrategy.isEmpty())principals.clear();
          else if(principals.remove(expectedStrategy)==null)outcome="not_running";
          expectedStrategy="";
        }else{
          assert bound;
          assert funds;
          if(op.equals("budget")&&!principals.containsKey(expectedStrategy)){
            outcome="strategy_mismatch";
          }else if(op.equals("start")&&principals.containsKey(expectedStrategy)){
            outcome="already_running";
          }else{
            principals.put(expectedStrategy,inner.getString("cap"));
          }
          expectedCap="";
          expectedStrategy="";
        }
        running=!principals.isEmpty();
        BigDecimal sum=BigDecimal.ZERO;
        for(String principal:principals.values())sum=sum.add(new BigDecimal(principal));
        cap=sum.stripTrailingZeros().toPlainString();
        lastId=id;
        mismatch=op.equals("bind");
        expected="";
        submitted++;
        answer=new JSONObject().put("id",id).toString();
        return 202;
      }catch(Throwable t){failure=t;return 500;}
    }
  }

  private static void waitFor(BooleanSupplier done)throws Exception{
    for(int i=0;i<2500;i++){
      if(failure!=null)throw new AssertionError("mock server assertion",failure);
      Runnable next=Handler.todo.poll();
      if(next!=null)next.run();
      if(done.getAsBoolean())return;
      // Advance only the status poll delay, leaving real timeout tests independent.
      Runnable poll=Handler.timers.remove(3000L);
      if(poll!=null)poll.run();
      Thread.sleep(4L);
    }
    throw new AssertionError("control state did not arrive");
  }
  private static void walk(View v,List<TextView> result){
    if(v instanceof TextView)result.add((TextView)v);
    if(v instanceof ViewGroup)for(View child:((ViewGroup)v).children)walk(child,result);
  }
  private static List<TextView> fields(){
    List<TextView> out=new ArrayList<>();
    if(AlertDialog.showing!=null)walk(AlertDialog.showing.content,out);
    return out;
  }
  private static String text(){
    StringBuilder s=new StringBuilder();
    if(AlertDialog.showing!=null)s.append(AlertDialog.showing.title);
    for(TextView v:fields())if(!(v instanceof EditText))s.append(v.getText());
    return s.toString();
  }
  private static List<EditText> inputs(){
    List<EditText> result=new ArrayList<>();
    for(TextView v:fields())if(v instanceof EditText)result.add((EditText)v);
    return result;
  }
  private static Button button(String label){
    for(TextView t:fields())if(t instanceof Button&&label.contentEquals(t.getText())&&t.enabled)return (Button)t;
    return null;
  }
  private static void tap(String label)throws Exception{
    waitFor(()->button(label)!=null);
    Button b=button(label);
    b.click.click(b);
  }
  private static void close(){
    if(AlertDialog.showing!=null)AlertDialog.showing.dismiss();
  }
  private static void noAddress(){
    assert !text().contains(IP)&&!text().contains("白名单")&&button("复制 IP")==null;
    assert !view.script.contains(IP)&&!view.script.contains("\\\"ip\\\":");
    assert !view.script.contains("UNTRUSTED_SCOPE")&&!view.script.contains("\\\"strategy\\\":");
    assert !view.script.contains("\\\"params\\\":");
  }
  private static void noLiveStart(){
    assert button("启动"+ZHIPU)==null&&button("启动"+ROTATE)==null;
  }
  private static void open(String action)throws Exception{
    close();
    assert bridge.openControl();
    waitFor(()->button(action)!=null);
    assert (AlertDialog.showing.window.flags&WindowManager.LayoutParams.FLAG_SECURE)==0;
    noAddress();
    screenshots(activity);
  }
  private static void blocked(boolean old)throws Exception{
    close();
    asOfOffset=old?-240:0;
    busy=!old;
    view.script="";
    assert bridge.openControl();
    waitFor(()->view.script.contains("onControl(")&&AlertDialog.showing!=null);
    assert button("绑定 API")==null&&button("启动策略")==null&&submitted==0;
    noLiveStart();
    noAddress();
    close();
    asOfOffset=0;busy=false;
  }
  private static void unverified(String reported,boolean isReady)throws Exception{
    close();
    serverIP=reported;ready=isReady;view.script="";
    assert bridge.openControl();
    waitFor(()->view.script.contains("onControl(")&&AlertDialog.showing!=null);
    assert view.script.contains("onControl('ok'");
    noAddress();
    assert view.script.contains("\\\"ready\\\":false");
    assert !view.script.contains(reported)&&!text().contains(reported);
    assert button("复制 IP")==null&&button("绑定 API")==null&&button("启动策略")==null;
    noLiveStart();
    assert submitted==0&&ClipboardManager.writes.isEmpty();
    close();
    serverIP=IP;ready=true;
  }
  private static void unlock(String action)throws Exception{
    waitFor(()->activity.launched!=null);
    assert expected.isEmpty() : "action submitted before lock-screen confirmation";
    clean(String.valueOf(activity.launched.title)+activity.launched.description);
    if(!expectedDigest.isEmpty()){
      assert String.valueOf(activity.launched.description).contains(DIGEST.substring(0,8));
      assert String.valueOf(activity.launched.description).contains("2.7.1");
    }else if(!expectedStrategy.isEmpty()){
      assert String.valueOf(activity.launched.description).contains(expectedStrategy.equals("zhipu")?ZHIPU:ROTATE);
    }
    activity.onPause();
    assert !bridge.openControl()&&!bridge.loadControl();
    activity.launched=null;
    boolean allow=!action.isEmpty();
    activity.onActivityResult(activity.requestCode,allow?Activity.RESULT_OK:Activity.RESULT_CANCELED,null);
    expected=action;
    activity.onResume();
  }
  private static void complete(String action,String confirmation,boolean lock)throws Exception{
    int count=submitted;
    view.script="";
    if(!lock)expected=action;
    Button original=button(confirmation);
    assert original!=null&&original.filter;
    tap(confirmation);
    // A queued second click on the old view must not issue another command.
    original.click.click(original);
    if(lock)unlock(action);
    waitFor(()->submitted==count+1&&view.script.contains("onControl('ok'"));
    assert expected.isEmpty()&&!mismatch&&echoed.equals(lastId);
    assert !Handler.timers.containsKey(45000L);
    noAddress();
    for(String script:view.scripts){
      clean(script);
      assert !script.contains("UNTRUSTED_NOTE");
      assert !script.contains(PLUGIN_ID)&&!script.contains(PAPER_DIGEST)&&!script.contains(DIGEST);
      assert !script.contains("UNTRUSTED_SCOPE")&&!script.contains("\\\"strategy\\\":");
      assert !script.contains(IP)&&!script.contains("\\\"ip\\\":");
    }
    for(String s:SharedPreferences.writes)clean(s);
    for(String s:Toast.messages)clean(s);
    assert ClipboardManager.writes.size()==1&&IP.equals(ClipboardManager.writes.get(0));
    assert SharedPreferences.stores.get("cn.gqlab.pulse.device.v1").contains("proof");
  }

  private static List<EditText> bind()throws Exception{
    open("绑定 API");
    noLiveStart();
    tap("绑定 API");
    waitFor(()->inputs().size()==2);
    assert (AlertDialog.showing.window.flags&WindowManager.LayoutParams.FLAG_SECURE)!=0;
    assert text().contains(IP)&&text().indexOf(IP)==text().lastIndexOf(IP)&&button("复制 IP")!=null;
    screenshots(activity);
    List<EditText> data=inputs();
    for(EditText e:data){
      assert (e.inputType&InputType.TYPE_TEXT_VARIATION_PASSWORD)!=0;
      assert (e.inputType&InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS)!=0;
      assert (e.imeOptions&EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING)!=0;
      assert e.filter&&!e.save&&!e.parentSave;
      assert e.autofill==View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS;
      assert e.capture==(android.os.Build.VERSION.SDK_INT>=29
          ?View.IMPORTANT_FOR_CONTENT_CAPTURE_NO_EXCLUDE_DESCENDANTS:0);
    }
    data.get(0).setText(KEY);
    data.get(1).setText(SECRET);
    return data;
  }
  private static void cleared(List<EditText> data){
    for(EditText e:data)assert e.getText().length()==0 : "secret field retained";
  }
  private static void scope(String strategy){
    noAddress();
    assert !text().contains("UNTRUSTED_SCOPE");
    assert text().contains(strategy);
    if(strategy.equals(ZHIPU)){
      assert text().contains("只交易智谱合约 ZHIPUUSDT")&&!text().contains(ROTATE);
    }else{
      assert strategy.equals(ROTATE)&&text().contains("236 个合约")&&text().contains("智谱以外");
      assert !text().contains(ZHIPU)&&!text().contains("ZHIPUUSDT");
    }
  }
  private static String proposal(String id,String params){
    return "{\"strategy\":\""+id+"\",\"params\":"+params+"}";
  }
  private static void reviewed(String params){
    String t=text();
    assert t.contains("手续费和滑点设置仅用于回测试算");
    if(t.contains("固定时段")){
      assert t.contains("08:00–08:30 做多")&&t.contains("09:30–11:00 做空")&&t.contains("13:00–13:30 做空");
      assert !t.contains("回看")&&!t.contains("最少样本")&&!t.contains("入选分数");
      if(params.equals(BASE))assert t.contains("止损 3.0%")&&t.contains("多空双向")&&t.contains("资金使用比例 100%");
      else assert params.equals(MIN)&&t.contains("止损 0.1%")&&t.contains("多空双向")&&t.contains("资金使用比例 1%");
    }else if(params.equals(ROTATE_BASE)){
      assert t.contains("回看 60 天")&&t.contains("止损 2.5%")&&t.contains("最少样本 1");
      assert t.contains("入选分数 > 0.0%")&&t.contains("资金使用比例 100%")&&t.contains("多空双向");
    }else if(params.equals(MAX)){
      assert t.contains("回看 90 天")&&t.contains("止损 10.0%")&&t.contains("最少样本 90");
      assert t.contains("入选分数 > 5.0%")&&t.contains("资金使用比例 100%")&&t.contains("多空双向");
    }else{
      assert params.equals(MIN)&&t.contains("回看 30 天")&&t.contains("止损 0.1%")&&t.contains("最少样本 1");
      assert t.contains("入选分数 > 0.0%")&&t.contains("资金使用比例 1%")&&t.contains("多空双向");
    }
  }
  private static void invalidPlans()throws Exception{
    close();
    int before=submitted;
    assert !bridge.openPlan("")&&!bridge.openPlan(null)&&!bridge.openPlan("a".repeat(513));
    String p=proposal("zhipu",BASE);
    for(String bad:new String[]{"{}",p.replace("zhipu","unknown"),p.replace("params","unexpected"),
        p.replace("both","long"),p.replace("both","short"),
        proposal("rotate236",MAX.replace("both","long")),proposal("rotate236",BASE.replace("both","short")),
        proposal("zhipu",BASE.replace("}",",\"tune\":\"Z1111111T"+"L".repeat(48)+"\"}")),
        proposal("rotate236",BASE.replace("}",",\"tune\":\"R11111111111A"+"B".repeat(48)+"\"}")),
        proposal("zhipu",BASE.replace("}",",\"calendar\":\"A\"}")),
        proposal("rotate236",BASE.replace("}",",\"market\":\"US\"}")),
        p.replace("60","30"),p.replace("60","29"),p.replace("60","91"),p.replace("60","60.5"),p.replace("60","\"60\""),
        p.replace("60","false"),p.replace("60","4294967356"),p.replace("30","0"),p.replace("30","101"),
        p.replace("samples\":1","samples\":0"),p.replace("samples\":1","samples\":91"),
        p.replace("score\":0","score\":-1"),p.replace("score\":0","score\":51"),
        p.replace("100","0"),p.replace("100","101"),p.replace("both","any"),p.replace("\"side\":\"both\"","\"side\":null"),
        p.replace("\"days\":60,",""),p.replace("\"days\"","\"fee\":1,\"days\""),p.replace("\"params\"","\"cap\":\"20\",\"params\"")}){
      assert bridge.openPlan(bad);
      waitFor(()->text().contains("策略参数无效"));
      assert button(REVIEW)==null&&inputs().isEmpty()&&submitted==before&&activity.launched==null;
      noLiveStart();close();
    }
  }
  private static void amount(String strategy,String op,String value,String target)throws Exception{
    amount(strategy,op,value,target,null);
  }
  private static void amount(String strategy,String op,String value,String target,String custom)throws Exception{
    boolean start=op.equals("start");
    String label=start?"启动"+strategy:"调整单个策略本金";
    String id=strategy.equals(ZHIPU)?"zhipu":"rotate236";
    Map<String,String> after= new java.util.HashMap<>(principals);
    boolean duplicate=start&&after.containsKey(id),inactive=!start&&!after.containsKey(id);
    if(!duplicate&&!inactive)after.put(id,target);
    int before=submitted;
    String params=custom==null?(strategy.equals(ROTATE)?ROTATE_BASE:BASE):custom;
    if(custom!=null){
      close();
      assert start&&bridge.loadControl()&&bridge.openPlan(proposal(id,custom));
    }else{
      open(label);
      assert button("启动策略")==null&&inputs().isEmpty();
    }
    if(start&&custom==null){
      assert button("启动"+ZHIPU)!=null&&button("启动"+ROTATE)!=null;
      assert button("追加本金")==null&&button("减少本金")==null;
      tap(label);
    }
    if(start){
      waitFor(()->button(REVIEW)!=null);
      assert inputs().isEmpty()&&submitted==before&&activity.launched==null;
      scope(strategy);reviewed(params);
      if(running)assert text().contains("同时交易")&&text().contains("重复启动");
      if(custom!=null){
        assert bridge.openPlan(proposal(strategy.equals(ZHIPU)?"rotate236":"zhipu",BASE));
        until(()->Handler.todo.isEmpty());
        scope(strategy);reviewed(params); // later JS proposals cannot change an open review
      }
      tap(REVIEW);
    }else{
      assert button("启动"+ZHIPU)!=null&&button("启动"+ROTATE)!=null;
      assert text().contains("智谱和轮选净投入本金合计（不含 BNB）  "+cap+" USDT");
      tap(label);
      noAddress();
      assert inputs().isEmpty()&&button(ZHIPU)!=null&&button(ROTATE)!=null;
      tap(strategy);
    }
    waitFor(()->inputs().size()==1);
    scope(strategy);
    assert text().contains("75.25 USDT");
    if(start)assert text().contains("双向持仓")&&text().contains("关闭自动追加保证金");
    else assert text().contains("空仓")&&text().contains("没有挂单")&&text().contains("不会转出钱包资金");
    for(String bad:new String[]{"","0","05","00.5","0.00000000","-1","1e9","1.234567891","123456789"}){
      inputs().get(0).setText(bad);
      tap("下一步");
      assert inputs().size()==1&&button("下一步")!=null&&activity.launched==null;
    }
    if(!start)assert text().contains("不要填增减差额")&&!text().contains("净投入本金  "+cap+" USDT");
    inputs().get(0).setText(value);
    tap("下一步");
    waitFor(()->button(start?"确认启动":"确认调整")!=null);
    scope(strategy);
    assert text().contains("实盘")&&text().contains("净投入本金  "+target+" USDT");
    assert text().contains("双向持仓")&&text().contains("逐仓")&&text().contains("不划转资金");
    assert text().contains("关闭自动追加保证金")&&text().contains("逐仓保证金和强平风险");
    assert text().contains("各自的成交明细")&&text().contains("请勿手动操作");
    if(start){
      assert text().contains("真实合约订单");
      reviewed(params);
      expectedParams=params;
    }
    else{
      assert text().contains("本策略调整后净投入本金  "+target+" USDT")&&text().contains("其他策略本金保持不变");
      assert text().contains("仅影响后续新开仓")&&!text().contains("本次追加")&&!text().contains("本次减少");
    }
    assert submitted==before&&activity.launched==null;
    expectedStrategy=id;
    expectedCap=target;
    complete(start?"live/start":"live/budget",start?"确认启动":"确认调整",true);
    assert expectedCap.isEmpty()&&expectedStrategy.isEmpty()&&expectedParams.isEmpty()&&running;
    assert principals.equals(after);
    if(inactive)assert text().contains("所选策略未运行");
    else if(duplicate)assert text().contains("未重复启动或覆盖参数");
    else assert text().contains(strategy);
  }

  private static void stopLive(String strategy)throws Exception{
    boolean all=strategy==null;
    int before=submitted;
    Map<String,String> after=new java.util.HashMap<>(principals);
    String label=all?"停止全部实盘策略":"停止单个策略";
    open(label);
    assert button("停止策略")==null&&button("绑定 API")==null;
    tap(label);
    if(all){
      after.clear();
      assert text().contains("全部运行中的实盘策略")&&text().contains("模拟盘保持原状");
      assert button("仅停止该策略")==null;
    }else{
      assert button(ZHIPU)!=null&&button(ROTATE)!=null&&button("确认停止全部实盘策略")==null;
      tap(strategy);
      scope(strategy);
      assert text().contains("只停止这套策略")&&button("确认停止全部实盘策略")==null;
      expectedStrategy=strategy.equals(ZHIPU)?"zhipu":"rotate236";
      after.remove(expectedStrategy);
    }
    assert text().contains("已有仓位和挂单保留")&&text().contains("不再止损或平仓");
    assert submitted==before&&activity.launched==null;
    complete("live/stop",all?"确认停止全部实盘策略":"仅停止该策略",false);
    assert expectedStrategy.isEmpty()&&principals.equals(after)&&running==!principals.isEmpty();
  }

  private static void launch(int api)throws Exception{
    activity=start(api);view=WebView.last;bridge=(MainActivity.Bridge)view.bridge;
    bridge.ready();until(()->!Handler.timers.containsKey(15000L));
    assert !bridge.loadControl()&&!bridge.openControl();
    assert !bridge.openPlan(proposal("zhipu",BASE));
    reply="{\"mode\":\"paper\",\"asOf\":1,\"market\":{},\"strategies\":[]}";
    assert bridge.sync("synthetic");
    result(view,"onSync","ok","paper","0","");
    assert !bridge.openPlan(proposal("zhipu",BASE));
  }
  private static void bnbTests()throws Exception{
    int count=submitted;
    String phrase="BNB专用并接受全账户扣费";
    assert !bridge.bnbRequest("start","0","1")&&!bridge.bnbRequest("start","50.000","48");
    assert !bridge.bnbRequest("start","50","49")&&!bridge.bnbRequest("start","50","0");
    assert !bridge.bnbRequest("start","50","1.1")&&!bridge.bnbRequest("stop","1","");
    assert !bridge.bnbRequest("status","","")&&!bridge.bnbRequest("start",null,null);
    view.script="";
    assert bridge.bnbStatus()&&!bridge.bnbStatus()&&!bridge.bnbRequest("start","50.00","48");
    waitFor(()->view.script.contains("onBnbStatus('ok'"));
    assert view.script.endsWith(",'live')")&&view.script.contains("\\\"state\\\":\\\"stopped\\\"");
    assert !view.script.contains("UNTRUSTED_NOTE");
    noAddress();
    // Suppress a queued response from an earlier mode, even if the mode switches back.
    view.script="";
    assert bridge.bnbStatus()&&bridge.selectMode("paper","91")&&bridge.selectMode("live","92");
    until(()->Handler.todo.isEmpty());
    assert !view.script.contains("onBnbStatus");
    for(int test=0; test<4; ++test){
      bnbWrong=test==0; asOfOffset=test==1?-240:0; busy=test==2; ready=test!=3;
      view.script="";
      assert bridge.bnbRequest("start","50.00","48");
      waitFor(()->view.script.contains("onBnbStatus('error'"));
      assert submitted==count&&AlertDialog.showing==null;
    }
    bnbWrong=false;asOfOffset=0;busy=false;ready=true;
    assert bridge.bnbRequest("start","50.00","48");
    waitFor(()->button("确认启动对冲")!=null);
    assert inputs().size()==1&&text().contains("50.00 USDT")&&text().contains("48 轮");
    assert text().contains("其他交易")&&text().contains(phrase);
    inputs().get(0).setText("启动");
    tap("确认启动对冲");
    assert activity.launched==null&&submitted==count;
    Button old=button("确认启动对冲");
    tap("取消");old.click.click(old);
    assert view.script.contains("onBnbStatus('cancelled'")&&AlertDialog.showing==null;
    assert bridge.bnbRequest("start","50.00","48");
    waitFor(()->button("确认启动对冲")!=null);
    inputs().get(0).setText(phrase);tap("确认启动对冲");
    unlock("");
    assert submitted==count&&!bnbLive;
    close();
    for(String env:new String[]{"live","paper"}){
      boolean real=env.equals("live");
      if(!real) assert bridge.selectMode("paper","93");
      for(boolean start:new boolean[]{true,false}){
        String action=start?"start":"stop", label=start?"确认启动对冲":"确认停止对冲";
        String op=env+"/bnb_"+action;
        view.script="";
        assert bridge.bnbRequest(action,start?"50.00":"",start?"48":"");
        waitFor(()->button(label)!=null);
        assert !bridge.bnbStatus()&&!bridge.bnbRequest("start","50.00","48");
        if(!start)assert text().contains("保留已有仓位");
        if(real&&start)inputs().get(0).setText(phrase);
        if(!real)expected=op;
        Button prior=button(label);
        tap(label);prior.click.click(prior);
        if(real)unlock(op);
        waitFor(()->view.script.contains("onBnbStatus('ok'"));
        assert submitted==++count&&!running&&!paper;
        assert (real?bnbLive:bnbPaper)==start&&!(real?bnbPaper:bnbLive);
        assert view.script.endsWith(",'"+env+"')")&&!view.script.contains("UNTRUSTED_NOTE");
        clean(view.script);noAddress();close();
      }
    }
    System.out.println("Mock BNB: validation, fresh state, mode isolation, exclusive budget confirmation, device unlock, encrypted start/stop, replay guard PASS");
  }
  private static void pluginFunds(boolean start,String route,boolean cancel)throws Exception{
    String label="测试插件 · "+route,button=start?"确认启动":"确认调整";
    String initial=start?"启动插件 · "+label:"调整单个策略本金";
    int before=submitted;
    open(initial);
    tap(initial);
    if(!start)tap(label);
    assert inputs().size()==(start?3:1);
    assert text().contains(DIGEST)&&text().contains(PLUGIN_ID)&&text().contains("2.7.1");
    assert !text().contains("每半小时")&&!text().contains("第一名");
    assert (AlertDialog.showing.window.flags&WindowManager.LayoutParams.FLAG_SECURE)!=0;
    String cap=start?"99999999.99999999":"3.00000001";
    inputs().get(0).setText(cap);
    if(start){
      for(int i=1;i<=2;i++){
        inputs().get(3-i).setText("100");
        for(String wrong:new String[]{"","0","101","1.0","01","-1"}){
          inputs().get(i).setText(wrong);
          tap("下一步");
          assert inputs().size()==3&&text().contains("均须")&&submitted==before;
        }
        inputs().get(i).setText("100");
      }
    }
    tap("下一步");
    assert inputs().size()==1&&text().contains(DIGEST)&&text().contains(PLUGIN_ID)&&text().contains(cap);
    assert start?text().contains("止损 10.0%")&&text().contains("资金使用比例 100%"):text().contains("保持不变");
    assert !text().contains("下一个半小时")&&!text().contains("第一名");
    for(String wrong:new String[]{"","启动"+ROTATE,"调整"+ZHIPU,"启动"+PLUGIN_ID+"-aaaaaaaa"}){
      inputs().get(0).setText(wrong);
      tap(button);
      assert button(button)!=null&&submitted==before&&activity.launched==null;
    }
    inputs().get(0).setText((start?"启动":"调整")+PLUGIN_ID+"-"+DIGEST.substring(0,8));
    KeyguardManager.secure=false;
    tap(button);
    assert text().contains("请先设置系统锁屏密码")&&submitted==before&&activity.launched==null;
    KeyguardManager.secure=true;
    expectedStrategy=route;
    expectedDigest=DIGEST;
    if(cancel){
      tap(button);
      unlock("");
      assert submitted==before;
      expectedStrategy=expectedDigest="";
      close();
      return;
    }
    expectedCap=cap;
    complete(start?"live/start":"live/budget",button,true);
    assert principals.get(route).equals(cap)&&text().contains("已授权开仓");
  }

  private static void pluginTests()throws Exception{
    catalog="v2";
    int before=submitted;
    open(START_PLUGIN);
    assert button("启动策略")==null&&text().contains(PAPER_DIGEST)&&!text().contains(DIGEST);
    tap(START_PLUGIN);
    assert text().contains("Demo")&&text().contains(PAPER_DIGEST)&&text().contains("2.5%");
    assert inputs().isEmpty();
    expectedDigest=PAPER_DIGEST;
    complete("paper/start","确认启动",false);
    assert paper&&!running;
    catalog=",\"blockedRoutes\":[\"paper/rotate236\",\"live/zhipu\"]";
    open("停止策略");tap("停止策略");
    complete("paper/stop","立即停止",false);
    assert !paper&&button("启动策略")==null&&button(START_PLUGIN)==null&&submitted==before+2;
    close();
    assert bridge.selectMode("live","120");
    catalog="v2";
    assert bridge.openPlan(proposal("rotate236",MAX));
    waitFor(()->button(START_PLUGIN)!=null);
    assert text().contains("旧卡片")&&button(REVIEW)==null&&button("启动"+ROTATE)==null;
    assert text().contains(DIGEST)&&!text().contains(PAPER_DIGEST)&&button("启动"+ZHIPU)!=null;
    pluginFunds(true,"rotate236",true);
    pluginFunds(true,"rotate236",false);
    pluginFunds(false,"rotate236",false);
    String item=plugin("live","rotate236"),single=",\"plugins\":["+item+"]";
    catalog=single+",\"exitReviewRoutes\":[\"live/rotate236\"]";
    open("停止单个策略");
    assert text().contains("已暂停自动重试")&&button("停止全部实盘策略")!=null;
    for(String broken:new String[]{single.replace(DIGEST,"0".repeat(63)),single.replace(DIGEST,"F".repeat(64)),
        single.replace("rotate236","unknown"),single.replace("测试插件","<unsafe>"),
        single.replace(PLUGIN_ID,"New"),single.replace("2.7.1","malformed version"),
        single.replace("strategyAbi\":2","strategyAbi\":1"),single.replace("CadenceSec\":60","CadenceSec\":0"),
        single.replace("live","paper"),single.replace("READY","REVOKED"),",\"plugins\":["+item+","+item+"]",
        ",\"plugins\":null",",\"blockedRoutes\":[\"live/rotate236\"]"+single}){
      catalog=broken;
      open("停止单个策略");
      assert text().contains("插件信息不完整")&&button("调整单个策略本金")==null;
      assert button(START_PLUGIN)==null&&button("停止全部实盘策略")!=null;
      noLiveStart();
      assert submitted==before+4;
    }
    // A malformed, stale catalog cannot impede emergency revocation.
    ready=false;asOfOffset=-240;
    open("停止单个策略");tap("停止单个策略");tap("交易通道 · rotate236");
    expectedStrategy="rotate236";stopRoute=true;
    complete("live/stop","仅停止该策略",false);
    assert !running&&!stopRoute;
    ready=true;asOfOffset=0;
    catalog="single";
    open("启动插件 · 测试插件 · zhipu");
    noLiveStart();
    assert text().contains("插件缺失或损坏");
    pluginFunds(true,"zhipu",false);
    catalog=",\"plugins\":["+plugin("live","zhipu")+"]";
    open("停止单个策略");tap("停止单个策略");tap("测试插件 · zhipu");
    assert text().contains(DIGEST)&&text().contains("已有仓位和挂单保留");
    expectedStrategy="zhipu";stopRoute=true;
    complete("live/stop","仅停止该策略",false);
    assert !running&&!paper&&!stopRoute&&submitted==before+7;
    catalog="";
    close();
    System.out.println("Mock ABI 2: status validation, route and digest binding, legacy proposal isolation, Demo, live risk, typed confirmation and device unlock, budget, stale and damaged plugin stops PASS");
  }

  static void test()throws Exception{
    KeyPairGenerator gen=KeyPairGenerator.getInstance("RSA");
    gen.initialize(4096);
    keys=gen.generateKeyPair();
    launch(26);
    assert bridge.selectMode("live","1");
    assert bridge.openPlan(proposal("zhipu",MIN));
    waitFor(()->button("绑定 API")!=null);
    noLiveStart();noAddress();
    assert button(REVIEW)==null&&inputs().isEmpty()&&submitted==0;
    List<EditText> oldFields=bind();
    bridge.forget();until(()->!SharedPreferences.exists&&AlertDialog.showing==null);
    cleared(oldFields);
    assert !bridge.openControl()&&submitted==0;
    activity.onPause();activity.onDestroy();
    launch(35);
    assert bridge.loadControl();
    waitFor(()->view.script.contains("onControl('ok'"));
    assert view.script.endsWith(",'paper','0')")&&AlertDialog.showing==null;
    noAddress();
    assert submitted==0;
    view.script="";
    statusCode=403;
    assert bridge.loadControl();
    waitFor(()->view.script.contains("onControl("));
    assert !view.script.contains("onControl('ok'")&&bridge.paired();
    statusCode=200;
    view.script="";
    // Leave a completed status response in the UI queue, then change the selected mode.
    assert bridge.openControl();
    until(()->AlertDialog.showing!=null);
    for(int i=0;i<400&&Handler.todo.isEmpty();i++)Thread.sleep(5);
    assert !Handler.todo.isEmpty();
    assert bridge.selectMode("live","003");
    until(()->Handler.todo.isEmpty());
    assert AlertDialog.showing==null&&view.script.isEmpty();
    blocked(true);
    blocked(false);
    unverified("203.0.113.45",true);
    unverified(IP,false);
    open("绑定 API");
    assert view.script.endsWith(",'live','003')");
    tap("绑定 API");
    assert text().contains("币安 IP 白名单  "+IP)&&text().indexOf(IP)==text().lastIndexOf(IP);
    assert button("复制 IP").filter&&ClipboardManager.writes.isEmpty();
    Button copy=button("复制 IP");
    tap("复制 IP");
    assert text().contains("已复制  "+IP)&&text().indexOf(IP)==text().lastIndexOf(IP);
    assert ClipboardManager.writes.size()==1&&IP.equals(ClipboardManager.writes.get(0));
    assert button("启动策略")==null&&submitted==0;
    tap("取消");
    copy.click.click(copy);
    assert ClipboardManager.writes.size()==1;
    KeyguardManager.secure=false;
    open("绑定 API");tap("绑定 API");
    assert inputs().size()==3;
    inputs().get(0).setText(KEY);
    inputs().get(1).setText(SECRET);
    inputs().get(2).setText("错误确认");
    tap("验证并绑定");
    assert button("验证并绑定")!=null&&activity.launched==null&&submitted==0;
    close();
    KeyguardManager.secure=true;
    List<EditText> fields=bind();
    Button obsolete=button("验证并绑定");
    assert bridge.selectMode("paper","4");
    obsolete.click.click(obsolete);
    until(()->Handler.todo.isEmpty());
    cleared(fields);
    assert submitted==0&&AlertDialog.showing==null&&activity.launched==null;
    assert bridge.selectMode("live","5");
    fields=bind();
    activity.onPause();
    cleared(fields);
    assert AlertDialog.showing==null&&!bridge.openControl();
    assert !bridge.openPlan(proposal("rotate236",MAX));
    activity.onResume();
    fields=bind();
    fields.get(1).setText("not valid");
    tap("验证并绑定");
    assert submitted==0&&activity.launched==null;
    close();cleared(fields);
    fields=bind();
    tap("验证并绑定");
    waitFor(()->activity.launched!=null);
    activity.onPause();
    // An authorization result is tied to the mode that requested it.
    assert bridge.selectMode("paper","6");
    activity.launched=null;
    activity.onActivityResult(activity.requestCode,Activity.RESULT_OK,null);
    activity.onResume();
    until(()->Handler.todo.isEmpty());
    assert submitted==0&&AlertDialog.showing==null;
    cleared(fields);
    assert bridge.selectMode("live","7");
    fields=bind();
    tap("验证并绑定");
    unlock("");cleared(fields);
    assert submitted==0;
    fields=bind();
    complete("live/bind","验证并绑定",true);
    cleared(fields);
    assert bound&&!running&&submitted==1;
    invalidPlans();
    assert bridge.openPlan(proposal("zhipu",MIN));
    waitFor(()->button(REVIEW)!=null);
    Button cancelledPlan=button(REVIEW);
    tap("取消");cancelledPlan.click.click(cancelledPlan);
    assert AlertDialog.showing==null&&submitted==1;
    // Without a screen lock, neither an old generic phrase nor the other strategy can confirm rotation.
    KeyguardManager.secure=false;
    open("启动"+ROTATE);
    Button oldChoice=button("启动"+ZHIPU);
    tap("启动"+ROTATE);
    tap(REVIEW);
    inputs().get(0).setText("25");
    tap("下一步");
    oldChoice.click.click(oldChoice);
    scope(ROTATE);
    assert inputs().size()==1&&text().contains("请输入“启动"+ROTATE+"”");
    for(String wrong:new String[]{"启动实盘","启动"+ZHIPU}){
      inputs().get(0).setText(wrong);
      tap("确认启动");
      assert button("确认启动")!=null&&activity.launched==null&&submitted==1&&!running;
    }
    Button oldConfirmation=button("确认启动");
    tap("取消");
    oldConfirmation.click.click(oldConfirmation);
    assert AlertDialog.showing==null&&activity.launched==null&&submitted==1;
    KeyguardManager.secure=true;
    amount(ZHIPU,"start","25.00","25");
    amount(ZHIPU,"budget","37.50000001","37.50000001");
    amount(ZHIPU,"budget","12.500","12.5");
    assert running&&submitted==4;
    // Both strategy starts work while already running. Individual budgets never use the aggregate.
    amount(ROTATE,"start","35.00","35");
    assert principals.size()==2&&cap.equals("47.5");
    amount(ZHIPU,"budget","12.000","12");
    amount(ROTATE,"budget","30","30");
    assert cap.equals("42");
    amount(ZHIPU,"start","24","24",MIN); // Duplicate refused, no parameter overwrite.
    assert cap.equals("42");
    stopLive(ZHIPU);
    assert running&&cap.equals("30")&&principals.size()==1;
    amount(ZHIPU,"budget","1","1"); // Inactive strategy, no fallback.
    stopLive(ZHIPU);
    assert running&&cap.equals("30")&&principals.size()==1;
    asOfOffset=-240; // Stale status must not break a targeted stop.
    stopLive(ROTATE);
    asOfOffset=0;
    assert !running&&submitted==12;
    amount(ZHIPU,"start","10.00","10",MIN);
    amount(ROTATE,"start","65.12345678","65.12345678",MAX);
    assert principals.size()==2&&cap.equals("75.12345678");
    ready=false;
    stopLive(null); // Emergency all still works when the service says it is not ready.
    ready=true;
    assert !running&&submitted==15;
    close();
    bnbTests();
    bridge.forget();until(()->!SharedPreferences.exists);
    assert !bridge.openControl()&&!bridge.bnbStatus()&&!bridge.bnbRequest("start","50","48");
    view.script="";
    assert bridge.sync("synthetic");result(view,"onSync","ok","paper","0","");
    open("启动策略");noLiveStart();tap("启动策略");
    assert text().contains("模拟");
    complete("paper/start","确认启动",false);
    assert paper&&!running;
    open("停止策略");tap("停止策略");
    complete("paper/stop","立即停止",false);
    assert !paper&&submitted==21;
    close();
    pluginTests();
    bridge.forget();until(()->!SharedPreferences.exists);
    activity.onPause();activity.onDestroy();
    System.out.println("Mock native controls: IP only in binding form, secure input cleanup, lock confirmation, encrypted bind, concurrent Zhipu/236 live scopes, validated sliders, dual parameter review, individual budgets, duplicate refusal, paper isolation, isolated/hedge flags, targeted stop and emergency all, stable proof and callback sanitization PASS");
  }
}
