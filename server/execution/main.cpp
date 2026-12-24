#ifdef HH_OFFLINE_TEST
#error Do not link a service against an offline test
#endif
#include "engine.hpp"
#include "activation.hpp"
#include "strategy_port.hpp"
#include "history.hpp"
#include "fast_risk.hpp"
#include "rolling_market.hpp"
#include "candle_tap.hpp"
#include <csignal>
#include <fcntl.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
namespace hh {
static_assert(std::atomic<bool>::is_always_lock_free);
using hh_control::stopping;
void terminate(int){stopping.store(true,std::memory_order_relaxed);}
struct Guard {
    int fd;
    explicit Guard(string name){
        fd=open((ROOT+"/"+name).c_str(),O_CREAT|O_RDWR|O_CLOEXEC|O_NOFOLLOW,0600);
        check(fd>=0&&flock(fd,LOCK_EX|LOCK_NB)==0,"service already active");
    }
    ~Guard(){::close(fd);}
};
struct Session {
    StrategyPort rank;
    RollingMarket ws;
    Demo api;
    Public pub;
    FastRisk risk;
    Book book;
    Engine<Demo> engine;
    J& s;
    T planSlot=-1,planTime=0,healthAt=0,lastSync=0;
    J plan,meta;
    bool riskSelected=false;
    RiskSnapshot::Stamp audited;
    T checkedAt=0;
    long double available=0;
    double compute=0;
    Session(const string& path):
        ws(rank.subscriptions()),
        api(path),risk(path),book(ROOT+"/ledger.db"),engine(book,api),s(book.state){}
    void planFor(T t){
        if(planSlot==t&&now_s()-planTime<120)return;
        auto tic=mono_ms();
        J chosen=rank.choose(t);
        compute=mono_ms()-tic;
        J info;
        if(!chosen.is_null()){
            auto list=api.get("/fapi/v1/exchangeInfo");
            check(list["symbols"].is_array()&&list["symbols"].size()>0,"listing unavailable");
            for(const J& x:list["symbols"].arr())if(x["symbol"].str()==chosen["symbol"].str()&&x["status"].str()=="TRADING"){
                check(info.is_null(),"ambiguous listing");info=x;
            }
        }
        risk.select(info.is_null()?"":chosen["symbol"].str(),t*1000);
        if(!info.is_null()){
            if(t*1000-now_ms()>3000)risk.warm();
            api.get("/fapi/v1/time");
        }
        riskSelected=!info.is_null();planSlot=t;planTime=now_s();plan=chosen;meta=info;
        std::cout<<"prepared slot="<<t<<" rank_ms="<<compute<<" listed="<<!meta.is_null()<<std::endl;
    }
    J quote(const string& sym,T slot){
        // A new candle is valid only after a trade. Let the stream deliver
        // the first valid print; use a bounded HTTP read on outage or silence.
        auto q=ws.quote(sym,slot);
        if(!q.is_null())return q;
        if(now_ms()-slot*1000<1300&&ws.stats()["connected"].flag())return J();
        auto k=pub.get("/fapi/v1/klines",{{"symbol",sym},{"interval","30m"},
            {"startTime",to_string(slot*1000)},{"endTime",to_string((slot+BAR)*1000-1)},{"limit","1"}});
        check(k.is_array()&&k.size()<=1,"fallback shape");
        if(!k.size())return J();
        const auto& row=k[0];
        check(row.size()>=9&&row[0].i()==slot*1000&&row[6].i()==(slot+BAR)*1000-1&&
              row[8].is_integer()&&row[8].i()>=0,"fallback slot");
        if(!row[8].i())return J();
        check(row[3].num()>0&&row[3].num()<=row[1].num()&&row[1].num()<=row[2].num()
              &&row[3].num()<=row[4].num()&&row[4].num()<=row[2].num(),"fallback price");
        return J::object({{"opening",row[1]},{"recvMs",now_ms()},{"source","REST"}});
    }
    string decision(T t){
        auto& e=engine;e.t=t;
        bool recovering=e.hasPosition()||e.pending()||!s["cleanup"].is_null();
        e.watch();
        if(recovering&&!e.hasPosition())risk.changed();
        if(paused()){
            if(e.hasPosition())e.close("PAUSE");
            return e.finish("PAUSED","PAUSED");
        }
        check(s["done"].i()<=t,"clock rollback");
        if(s["done"].i()==t)return s["slot_status"].str(SUCCESS);
        bool on;
        try{on=rank.active(t);}catch(...){if(e.hasPosition())e.close("CALENDAR");throw;}
        if(!on||now_s()-t>120){
            if(e.hasPosition())e.close(on?"LATE":"FLAT");
            return on?e.finish("LATE","LATE_SKIP"):e.finish("OFF_SESSION","OFF_SESSION");
        }
        string why="NO_SIGNAL",sym;int side=0;J q;T trigger=0;
        try{
            planFor(t);
            if(!plan.is_null()){
                sym=plan["symbol"].str();side=plan["side"].i();
                check(side==1||side==-1,"direction");
#ifdef HH_LIVE
                check(rotation::allows(sym) && rotation::market(sym)==plan["market"].str(),"unexpected live symbol");
                why="LIVE_UNLISTED";
#else
                why="DEMO_UNLISTED";
#endif
                if(!meta.is_null()){
                    auto until=mono_ms()+1350;
                    do{
                        q=quote(sym,t);
                        if(!q.is_null()||now_ms()-t*1000>=1300||stopping)break;
                        delay(3);
                    }while(mono_ms()<until);
                    why=q.is_null()?"NO_PRINT":"TARGET";
                }
            }
            trigger=now_ms();
            s["calculation_ms"]=compute;
            book.save("SIGNAL",J::object({{"slot",t},{"signal",plan},{"decision",why},{"compute_ms",compute},
               {"prepared",planTime},{"quote",q}}));
        }catch(...){if(e.hasPosition())e.close("SIGNAL_UNAVAILABLE");throw;}
        if(why!="TARGET"){
            if(e.hasPosition())e.close(plan.is_null()?"FLAT":why);
            if(why=="NO_PRINT"&&now_s()-t<90){s["reason"]="WAIT_PRINT";return "NO_DATA";}
            return e.finish(why);
        }
        bool switching=e.hasPosition();
        if(switching){
            J& p=s["pos"];
            bool same=p["symbol"].str()==sym;
            if(same&&p["side"].i()==side&&now_s()-t<=120&&!paused()){
                if(p["slot"].i()!=t){
                    p["opening"]=q["opening"];p["slot"]=t;p["lastHold"]=t;
                    p["holds"]=p["holds"].i(0)+1;
                    if(p["firstHold"].is_null())p["firstHold"]=t;
                }
                e.protect();return e.finish("HOLD");
            }
            e.close(same?"REVERSE":"SWITCH");risk.changed();
        }
        check(!e.hasPosition()&&!e.pending()&&s["cleanup"].is_null(),"exposure unknown");
        if(stopping||paused())return e.finish("PAUSED","PAUSED");
        if(now_s()-t>120)return e.finish("LATE","LATE_SKIP");
#ifdef HH_LIVE
        // Never hold a cross-engine lock while waiting for a candle. Once
        // selected, serialize fresh risk reads through durable order outcome.
        hh_share::Lock sharedLock;
        check(hh_control::running() && !paused(),"RUN_REVOKED");
#endif
        const auto ready=mono_ms();
#ifdef HH_LIVE
        // Always reconcile all eight reads on warm parallel connections.
        // The private feed still invalidates the permit up to the POST.
        FastRisk::Decision prepared;
        try { prepared=risk.prepare(meta,sym,side,false,s); }
        catch(const Risk::Skip& conflict){return e.finish(conflict.what(),"BLOCKED");}
#else
        auto prepared=risk.prepare(meta,sym,side,!switching&&!recovering,s);
#endif
        prepared.order["triggerMs"]=trigger;
        check(!stopping&&!paused()&&std::abs(api.offset_ms)<5000&&mono_ms()-ready<1500,"final check");
        e.enter(sym,side,q,prepared.order,[&]{
            if(!q.contains("source")){
                auto current=ws.quote(sym,t);
                if(current.is_null()||current["opening"].str()!=q["opening"].str())return false;
            }
#ifdef HH_LIVE
            const auto currentAccount=risk.current();
            if(!currentAccount.link || !(currentAccount==prepared.stamp))return false;
#endif
            return !stopping&&!paused()&&std::abs(api.offset_ms)<5000&&mono_ms()-ready<1500&&risk.consume(prepared);
        });
        return e.finish("ENTER");
    }
    void health(){
#ifndef HH_LIVE
        hh_candles::buffer().flush(ROOT,now_s());
#endif
        J out=ws.stats();out["at"]=now_ms();out["apiRequests"]=api.requests;out["apiConnections"]=api.connections;
        out["riskRequests"]=risk.requests();out["riskConnections"]=risk.connections();out["state"]=s["status"];
        out["pending"]=engine.pending();out["position"]=engine.hasPosition();out["planSlot"]=planSlot;
#ifdef HH_LIVE
        out["params"]=hh_control::active.params.json();

#endif
        out["build"]=BUILD;
        out["architecture"]=6;
#ifdef QP_PG
        out["database"]="postgresql";
#endif
        out["strategyVersion"]=rank.version();
        out["strategyWorker"]=rank.worker();
        out["strategyRestarts"]=rank.restarts();
        out["strategyFaults"]=rank.faults();
        if(engine.hasPosition())out["exitAlert"]=s["pos"]["exitAlert"];
#ifdef HH_CONTROL
        out["controlVersion"]=6;out["venue"]=VENUE;
        out["activationId"]=hh_control::active.id;out["issuedAt"]=hh_control::active.issuedAt;
#endif
        out["risk"]=risk.stats();out["engine"]="cpp17";out["rankMs"]=compute;
        auto tmp=ROOT+"/health.tmp";
        std::ofstream f(tmp);f<<out.dump()<<std::endl;f.close();
        check(bool(f)&&rename(tmp.c_str(),(ROOT+"/health.json").c_str())==0,"heartbeat write");
    }
    void update(T t){
        string status="BLOCKED";
        try{
            auto result=decision(t);
            const auto stamp=risk.current();
            if(!stamp.link||!(stamp==audited)||now_s()-checkedAt>=300||engine.hasPosition()||engine.pending()){
                available=engine.balance();
                audited=stamp;checkedAt=now_s();
            }
            check(s["wallet"].num()>0&&(engine.hasPosition()||available>0),"USDT unavailable");
            status=result;s.erase("error");
        }catch(const std::exception& ex){
            string why=ex.what();if(why.size()>120)why="service error";
            if(s["error"].str("")!=why)book.save("BLOCK",why);
            s["error"]=why;
            std::cerr<<VENUE<<" blocked "<<why<<std::endl;
        }
        s["status"]=status;s["updated"]=now_s();
        book.save();publish(s,status,now_s());
        std::cout<<"cpp17 "<<VENUE<<" slot="<<t<<" "<<status<<" "<<s["reason"].str("")<<" pending="<<engine.pending()
                 <<" position="<<engine.hasPosition()<<std::endl;
    }
    void serve(){
        ws.start();risk.start();
        T next=0,nextPlan=0,prior=-1;
        while(!stopping){
#ifdef HH_CONTROL
            if(!hh_control::running())break;
#endif
            auto now=now_ms(),t=now/(1000*BAR)*BAR,remain=(t+BAR)*1000-now;
            // Private events invalidate the account mirror immediately. Pull
            // a complete signed update outside the entry-critical 2s window.
            auto account=risk.current();
            bool changed=account.link&&!(account==audited)&&now_s()>checkedAt+1&&remain>2000&&
                         s["status"].str("")!="BLOCKED"&&!engine.pending();
            if(t!=prior||now>=next||changed){
                prior=t;update(t);
                auto period=engine.pending()?3000:engine.hasPosition()?5000:
                   s["status"].str()=="NO_DATA"?2500:s["status"].str()=="BLOCKED"?15000:30000;
                next=now_ms()+period;
                if(s["status"].str()=="PAUSED")next=now_ms()+10000;
                if(t!=now_s()/BAR*BAR)continue;
            }
            if(remain<14000&&remain>4000&&planSlot!=t+BAR&&now_s()>=nextPlan&&!paused()){
                nextPlan=now_s()+5;
                try{planFor(t+BAR);}
                catch(const std::exception&){std::cerr<<"preparation unavailable, will recheck at boundary"<<std::endl;}
            }
            if(planSlot>=0&&now_ms()-planSlot*1000>125000&&riskSelected){
                risk.select("",0);riskSelected=false;
            }
            if(now_ms()>=healthAt){healthAt=now_ms()+5000;health();}
            if(now_s()>=lastSync+12&&remain>4000){
                lastSync=now_s();
                try{api.get("/fapi/v1/time");}catch(const DemoError&){std::cerr<<VENUE<<" keepalive unavailable"<<std::endl;}
            }
            auto left=(t+BAR)*1000-now_ms();
            if(left>0)delay(std::min<T>(left,150));
        }
        ws.close();
    }
};
}
int main(int argc,char**argv){
 using namespace hh;
 umask(0077);signal(SIGPIPE,SIG_IGN);signal(SIGTERM,terminate);signal(SIGINT,terminate);
 try{
    check(argc==2,"expected operation");
#ifdef HH_LIVE
    const J cfg=readjson("config-live.json");
    check(cfg["venue"].str()=="binance-usdm" && cfg["mode"].str()=="live" && !cfg["enabled"].flag() &&
        cfg["symbol"].str()==STRATEGY_ID &&
#else
    const J cfg=readjson("config.json");
    check(cfg["venue"].str()=="binance-demo"&&cfg["mode"].str()=="paper"&&cfg["enabled"].flag()&&
#endif
        cfg["strategy"].str()=="baseline"&&cfg["notional_cap"].num()==1&&cfg["max_delay_seconds"].i()==120&&
        hh_control::validBaselineStop(cfg["stop"]),"configuration guard");
    string op=argv[1];
#ifdef HH_LIVE
    if(op=="--init"){
        Guard guard("job.lock");
        const auto db=ROOT+"/ledger.db";
#ifndef QP_PG
        int fd=::open(db.c_str(),O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW|O_RDWR,0600);
        check(fd>=0,"live ledger exists or not writable");
        ::close(fd);
#endif
        Book b(db,true);
        b.state["venue"]=VENUE;b.state["symbol"]=STRATEGY_ID;
        b.save("INIT");
        publish(b.state,"BLOCKED",now_s());
        return 0;
    }
#else
    if(op=="--refresh"){Guard lock("feed.lock");refresh(StrategyPort::universe());return 0;}
#endif
    if(op=="--probe"){StrategyPort r;
        auto slot=now_s()/BAR*BAR;
        std::cout<<J::object({{"version",r.version()},{"active",r.active(slot)},{"subscriptions",r.subscriptions().size()},
          {"architecture",6},{"venue",VENUE}}).dump()<<std::endl; return 0;}
    if(op=="--check"){StrategyPort r;std::cout<<r.day(now_s()).dump()<<std::endl;return 0;}
    check(op=="--serve","unknown operation");
#ifndef HH_CONTROL
    for(auto f:{"/managed","/PAUSE_ENTRIES","/RUN.json"})
        check(!std::filesystem::exists(ROOT+f),"legacy paper activation revoked");
#endif
    Guard guard("job.lock");
    const char* dir=getenv("CREDENTIALS_DIRECTORY");check(dir,"missing credential directory");
    const string path=string(dir)+"/binance";
    Session process(path);
#ifdef HH_CONTROL
    try{
        hh_control::activate(process.book,path);
#ifdef HH_LIVE
        // Read the approved window before the first plan is prepared or cached.
        process.rank.configure(hh_control::active.params);
#endif
    }
    catch(const std::exception& ex){
        std::cerr<<VENUE<<" activation blocked "<<ex.what()<<std::endl;
        return 78; // a failed new activation must not auto-retry after manual flattening
    }
#endif
    process.serve();
 }catch(const std::exception& e){std::cerr<<"service error "<<e.what()<<std::endl;return 1;}
}
