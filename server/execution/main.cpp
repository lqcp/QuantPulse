#ifdef HH_OFFLINE_TEST
#error Do not link a service against an offline test
#endif
#include "engine.hpp"
#include "activation.hpp"
#include "decision.hpp"
#include "observer.hpp"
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
    RollingMarket ws;
    Demo api;
    Public pub;
    FastRisk risk;
    Book book;
    Engine<Demo> engine;
    Decisions<Demo,RollingMarket,Public,FastRisk> decisions;
    J& s;
    std::unique_ptr<Signals> signals;
    T cadence=BAR,requested=-1,nextWatch=0,healthAt=0,lastSync=0;
    T lastAudit=0,releaseQuotesAt=0;
    RiskSnapshot::Stamp audited;
    J observation;
    std::optional<SignalResult> answer;
    double compute=0;
    bool auditFailed=true,guarding=false;

    explicit Session(const string& path):
        ws(StrategyPort::subscriptions()),api(path),risk(path),book(ROOT+"/ledger.db"),
        engine(book,api),decisions(engine,ws,pub,risk),s(book.state){}

    bool attach(const string& path){
        StrategyPort::Identity id;
        bool installed=false;
        try{id=StrategyPort::inspect();installed=true;}
        catch(...){/* A broken installation cannot receive trading authority. */}
        hh_control::Params params;
#ifdef HH_CONTROL
        const auto permit=hh_control::readRun();
        const J& previous=static_cast<const J&>(s)["activation"];
        const bool swapped=previous["id"].str("")==permit.id && previous.contains("legacyRelease") &&
                           previous["legacyRelease"].str()!=id.digest;
        if(!installed||swapped||permit.plugin.dump()!=Signals::binding(id).dump()){
            if(!hh_control::guardOnly(s,permit))return false;
            hh_control::active=permit;
            cadence=permit.cadence();guarding=true;
            return true;
        }
        hh_control::activate(book,path,Signals::binding(id),id.abi==1?id.digest:"");
        params=hh_control::active.params;
#else
        // An unpaired legacy demo must not silently adopt a new package.
        if(!installed||id.abi!=1)return false;
#endif
        cadence=id.cadence;
        signals=std::make_unique<Signals>(std::move(id),std::move(params));
        return true;
    }

    void health(){
#ifndef HH_LIVE
        hh_candles::buffer().flush(ROOT,now_s());
#endif
        J out=ws.stats();
        out["at"]=now_ms();out["apiRequests"]=api.requests;out["apiConnections"]=api.connections;
        out["riskRequests"]=risk.requests();out["riskConnections"]=risk.connections();
        const J& ledger=s;
        out["pending"]=ledger["pending"].is_object();out["position"]=ledger["pos"].is_object();
        out["planSlot"]=requested;
        out["build"]=BUILD;out["architecture"]=6;out["controlVersion"]=6;out["venue"]=VENUE;
#ifdef QP_PG
        out["database"]="postgresql";
#endif
        out["entryAuthorized"]=false;
        if(signals||guarding){
            if(signals)signals->health(out);
            else out["strategyState"]="DETACHED";
            out["state"]=s["status"];
#ifdef HH_CONTROL
            if(!hh_control::active.plugin.is_null())out["plugin"]=hh_control::active.plugin;
            out["activationId"]=hh_control::active.id;out["issuedAt"]=hh_control::active.issuedAt;
#ifdef HH_LIVE
            out["params"]=hh_control::active.params.json();
#endif
            if(!hh_control::running())out["strategyState"]="REVOKED";
#endif
            const auto phase=out["strategyState"].str();
            out["entryAuthorized"]=(phase=="READY"||phase=="BUSY")&&!paused()&&!auditFailed&&
                !engine.pending()&&s["status"].str("")!="BLOCKED"&&!stopping&&
                ledger["cleanup"].is_null() && ledger["pos"]["forceExit"].is_null() &&
                !ledger["pos"]["quarantined"].flag(false);
        }else{
            out["strategyState"]="OBSERVING";out["state"]="READ_ONLY";
            out["observation"]=observation;
        }
        if((signals||guarding)&&ledger["pos"].is_object()){
            out["exitAlert"]=ledger["pos"]["exitAlert"];
            out["exitReview"]=exit_policy::exhausted(ledger["pos"]);
        }
        out["risk"]=risk.stats();out["engine"]="cpp17";out["rankMs"]=compute;
        auto tmp=ROOT+"/health.tmp";
        std::ofstream f(tmp);f<<out.dump()<<std::endl;f.close();
        check(bool(f)&&rename(tmp.c_str(),(ROOT+"/health.json").c_str())==0,"heartbeat write");
    }

    void observe(){
        // No readRun, activate, Engine::watch, account stream listen-key
        // mutation or strategy process. This mode never promotes itself.
        ws.start();
        while(!stopping){
            const auto now=mono_ms();
            if(now>=nextWatch){
                nextWatch=static_cast<T>(now)+30000;
                try{observation=hh_observer::inspect(api,book.state);}
                catch(...){observation=J::object({{"at",now_s()},{"readOnly",true},
                    {"status","INCOMPLETE"},{"manualReview",true}});}
                healthAt=0;
            }
            if(now_ms()>=healthAt){health();healthAt=now_ms()+5000;}
            delay(100);
        }
        ws.close();
    }

    void request(T t){
        if(auditFailed||requested==t||answer||!signals->idle()||!signals->current()||paused()||
           engine.pending()||!s["cleanup"].is_null()||s["done"].i()>=t)return;
        if(engine.hasPosition()&&(!s["pos"]["forceExit"].is_null()||
           s["pos"]["quarantined"].flag(false)))return;
        const auto now=now_ms();
        J input;
        if(signals->identity().abi==2)input=snapshot(s,ws.snapshot(now),now);
        if(signals->submit({t,positionKey(s),std::move(input)}))requested=t;
    }

    void update(T t,bool audit){
        engine.t=t;
        string state="BLOCKED";
        auto completed=takeDue(answer,t); // never retry this reply after a failed watch
        try{
            const bool exposed=engine.hasPosition()||engine.pending()||!s["cleanup"].is_null();
            if(audit){
                engine.watch(); // independent of the calculation clock
                if(exposed&&!engine.hasPosition())risk.changed();
            }
            check(s["done"].i()<=t,"CLOCK_ROLLBACK");
            state=s["done"].i()==t?s["slot_status"].str(SUCCESS):"INACTIVE";
            if(paused()){answer.reset();state="PAUSED";}
            else if(!signals||!signals->current()){
                answer.reset();state="BLOCKED";s["reason"]="STRATEGY_DETACHED";
            }else if(completed && s["done"].i()<t){
                compute=completed->elapsed;
                if(completed->intent["action"].str("")=="target"&&!releaseQuotesAt)
                    releaseQuotesAt=now_ms()+10000;
                state=decisions.apply(*completed,signals->identity().abi,cadence,
                                      [this,&completed]{return signals->permits(*completed);});
            }else if(s["done"].i()<t && !inWindow(t,cadence,now_s())){
                state=engine.finish("DECISION_EXPIRED","BLOCKED");
            }
            const auto stamp=risk.current();
            if(!(stamp==audited)||now_s()-lastAudit>=60||!lastAudit||exposed!=engine.hasPosition()){
                const auto available=engine.balance();
                check(s["wallet"].num()>0&&(engine.hasPosition()||available>0),"USDT unavailable");
                audited=stamp;lastAudit=now_s();
            }
            if(audit)auditFailed=false;
            s.erase("error");
        }catch(const std::exception& ex){
            auditFailed=true;audit=true;answer.reset();
            string why=ex.what();if(why.size()>120)why="service error";
            if(s["error"].str("")!=why)book.save("BLOCK",why);
            s["error"]=why;
            state="BLOCKED";
            std::cerr<<VENUE<<" blocked "<<why<<std::endl;
        }
        s["status"]=state;s["updated"]=now_s();
        book.save();publish(s,state,now_s());
        const auto period=engine.pending()?3000:engine.hasPosition()?5000:state=="BLOCKED"?15000:30000;
        const T deadline=now_ms()+period;
        nextWatch=audit?deadline:std::min(nextWatch,deadline);
    }

    void serve(){
        ws.start();risk.start();
        T prior=-1;
        while(!stopping){
#ifdef HH_CONTROL
            if(!hh_control::running())break;
#endif
            const auto now=now_ms(),t=now/(1000*cadence)*cadence;
            if(guarding){
                if(now>=nextWatch)update(t,true);
                if(now_ms()>=healthAt){health();healthAt=now_ms()+5000;}
                delay(100);
                continue;
            }
            if(auto ready=signals->take()){
                if(!auditFailed && ready->slot>=t){
                    answer=std::move(ready);
                    if(answer->slot>t && signals->current()){
                        try{decisions.prefetch(*answer);}
                        catch(...){/* A failed prefetch must pass a fresh check at the boundary. */}
                        releaseQuotesAt=answer->slot*1000+10000;
                    }
                }
                healthAt=0;
            }
            if(answer&&(answer->slot<t||answer->slot<=s["done"].i()))answer.reset();
            const auto account=risk.current();
            const bool changed=account.link&&!(account==audited)&&now_s()>lastAudit+1&&
                               s["status"].str("")!="BLOCKED"&&!engine.pending();
            const bool boundary=t!=prior;
            const bool due=answer&&answer->slot==t;
            // Short calculation cadences must not turn HOLD into an account poll.
            // Mutating replies still re-check ownership and the venue before action.
            const bool audit=now>=nextWatch||changed||
                (boundary && signals->identity().abi==1 && !auditFailed);
            if(audit||due){
                prior=t;
                update(t,audit);
            }
            // A slow venue may span a full calculation slot. Always service
            // health and account maintenance even if this decision is too late.
            const auto after=now_ms();
            if(releaseQuotesAt && after>=releaseQuotesAt){risk.select("",0);releaseQuotesAt=0;}
            if(inWindow(t,cadence,after/1000))request(t);
            const auto remaining=(t+cadence)*1000-after;
            if(signals->identity().abi==1 && remaining>4000 && remaining<14000)
                request(t+cadence);
            if(now_ms()>=healthAt){health();healthAt=now_ms()+5000;}
            if(now_s()>=lastSync+12&&(cadence<=4||remaining>4000)){
                lastSync=now_s();
                try{api.get("/fapi/v1/time");}catch(const DemoError&){std::cerr<<VENUE<<" keepalive unavailable"<<std::endl;}
            }
            delay(signals->idle()?50:10);
        }
        signals.reset();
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
        if(r.abi()==2){
            std::cout<<J::object({{"version",r.version()},{"plugin",Signals::binding(r.identity())},
                {"subscriptions",r.subscriptions().size()},{"architecture",6},{"venue",VENUE}}).dump()<<std::endl;
            return 0;
        }
        auto slot=now_s()/BAR*BAR;
        std::cout<<J::object({{"version",r.version()},{"active",r.active(slot)},{"subscriptions",r.subscriptions().size()},
          {"architecture",6},{"venue",VENUE}}).dump()<<std::endl; return 0;}
    if(op=="--check"){StrategyPort r;if(r.abi()==2){std::cout<<Signals::binding(r.identity()).dump()<<std::endl;return 0;}std::cout<<r.day(now_s()).dump()<<std::endl;return 0;}
    check(op=="--serve"||op=="--observe","unknown operation");
#ifndef HH_CONTROL
    for(auto f:{"/managed","/PAUSE_ENTRIES","/RUN.json"})
        check(!std::filesystem::exists(ROOT+f),"legacy paper activation revoked");
#endif
    Guard guard("job.lock");
    const char* dir=getenv("CREDENTIALS_DIRECTORY");check(dir,"missing credential directory");
    const string path=string(dir)+"/binance";
    Session process(path);
    if(op=="--observe"){process.observe();return 0;}
#ifdef HH_CONTROL
    if(!std::filesystem::exists(ROOT+"/RUN.json")){
        process.observe();return 0;
    }
#endif
    bool attached;
    try{attached=process.attach(path);}
    catch(const std::exception& ex){
        std::cerr<<VENUE<<" activation blocked "<<ex.what()<<std::endl;
        return 78;
    }
    if(attached)process.serve();else process.observe();
 }catch(const std::exception& e){std::cerr<<"service error "<<e.what()<<std::endl;return 1;}
}
