#if !defined(HH_OFFLINE_TEST) || !defined(QP_FIXTURE)
#error Offline process integration only
#endif
#include "rotation/scene.hpp"
#include "decision.hpp"

namespace {
struct Prices {
    bool stale=false;
    J snapshot(long long at){
        if(stale)return J::object();
        return J::object({{SYM,J::array({"50",at,at})}});
    }
    J quote(string,long long){return J::object({{"opening","50"}});}
    J stats(){return J::object({{"connected",true}});}
};
struct Offline {
    J get(string,::Params){throw runtime_error("no external HTTP in integration tests");}
};
struct Preflight {
    Scene& scene;
    struct Stamp {bool link=true; bool operator==(const Stamp& s)const{return link==s.link;}};
    struct Decision {J order;Stamp stamp;};
    void changed(){}
    void select(string,long long){}
    Stamp current(){return {};}
    Decision prepare(J,string sym,int side,bool,const J&){
        check(sym==SYM,"fixture symbol");
        return {scene.prepare(side),{}};
    }
    bool consume(Decision&){return true;}
};
template<class F>
void until(F ok,int ms=8000){
    const auto start=mono_ms();
    while(!ok()){
        check(mono_ms()-start<ms,"worker timed out in harness");
        hh::delay(2);
    }
}
// Cross-check the actual Python registry, executable and C++ grant parser.
// This harness never constructs a venue or touches the service ledger.
void loadPackage(string folder,string grant,bool bulk){
    auto id=StrategyPort::inspect(folder);
    auto run=hh_control::parse(grant);
    check(run.plugin.dump()==hh::Signals::binding(id).dump(),"package mismatch");
    hh::Signals signals(id,run.params,folder);
    until([&]{return signals.idle();});
    auto market=J::object();
    const auto symbols=StrategyPort::subscriptions();
    check(symbols.size()==236,"subscription scope");
    for(const auto& sym:symbols)market[sym]=J::array({"179.125",now_ms(),now_ms()});
    const auto first=now_s()/id.cadence*id.cadence;
    for(int i=0;i<(bulk?1000:1);++i){
        const auto t=first+i*id.cadence;
        auto msg=hh::snapshot(J::object(),market,t*1000);
        check(signals.submit({t,to_string(i),std::move(msg)}),"mailbox busy");
        check(!signals.submit({t,"duplicate",{}}),"second job accepted");
        optional<hh::SignalResult> result;
        until([&]{result=signals.take();return result.has_value();});
        check(!result->failed && result->slot==t && result->position==to_string(i) &&
              result->intent["action"].str()=="hold" && signals.permits(*result),"misrouted response");
    }
    J h=J::object();signals.health(h);
    check(h["strategyRestarts"].i()==0&&h["strategyFaults"].i()==0,"unexpected restart");
}
void exercise(string folder,string mode,int side){
    Scene scene;
    auto& engine=scene.engine;
    auto& s=scene.book.state;
    auto id=StrategyPort::inspect(folder);
    const auto pin=hh::Signals::binding(id);
    scene.save();
    if(id.abi==2){
        J doc=readjson(scene.path);
        doc["plugin"]=pin;
        ofstream(scene.path)<<doc.dump();
        J bad=doc;bad["params"]["days"]=30;
        refused([&]{hh_control::parse(bad.dump());},"no legacy optimization flags");
    }
    active=readRun();
    freshActivation(scene.book,scene.batch(),scene.now);
    if(id.abi==1){
        pinLegacy(scene.book,id.digest);
        Book db(ROOT+"/ledger.db");pinLegacy(db,id.digest);
        refused([&]{pinLegacy(db,string(64,'f'));},"legacy replacement needs new session");
    }
    const auto boundary=scene.now/id.cadence*id.cadence;
    check(s["done"].i()==boundary&&resuming(s,active),"wait first full slot");
    if(id.abi==2){
        auto swapped=active;
        swapped.plugin["digest"]=string(64,'f');
        Book db(ROOT+"/ledger.db");
        refused([&]{resuming(db.state,swapped);},"restarted with wrong package");
    }
    const bool entering=mode=="entry";
    if(!entering)scene.enter(side);
    check(guardOnly(s,active)==!entering,"detached recovery only for existing claims");
    auto other=active;other.id="new.run";
    check(!guardOnly(s,other),"detached recovery cannot adopt another session");
    const auto original=hh::positionKey(s);
    const auto count=scene.api.orders;
    engine.t=scene.now+BAR*3;
    engine.watch();
    check(original==hh::positionKey(s)&&scene.api.orders==count,"a calendar gap cannot exit");
    Prices market;Offline offline;Preflight risk{scene};
    hh::Decisions<Fake,Prices,Offline,Preflight> decisions(engine,market,offline,risk);
    hh::Signals signals(id,active.params,folder);
    until([&]{return signals.idle();});
    const auto t=now_s()/id.cadence*id.cadence;
    engine.t=t;s["done"]=t-id.cadence;
    auto snap=hh::snapshot(s,market.snapshot(now_ms()),now_ms());
    check(!snap.contains("activation")&&!snap.contains("wallet")&&
          !snap["position"].contains("stop")&&!snap["position"].contains("oid"),"snapshot redaction");
    if(mode=="absent")snap["prices"]=J::object();
    check(signals.submit({t,original,snap}),"submitted");
    check(!signals.submit({t,original,snap}),"one job at a time");
    if(mode=="race"){
        check(signals.status()=="BUSY","worker busy");
        scene.api.hit();engine.watch();
        check(!engine.hasPosition() && !signals.idle(),"stop reconciled while worker waiting");
    }
    optional<hh::SignalResult> result;
    until([&]{result=signals.take();return result.has_value();});
    if(mode=="dead"){
        J h=J::object();signals.health(h);
        const auto pid=h["strategyWorker"].i();
        check(pid>1 && ::kill(pid,SIGKILL)==0,"kill idle test worker");
        until([&]{return signals.status()=="FAULT";});
        until([&]{J info=J::object();signals.health(info);return info["strategyRestarts"].i()>0;});
        check(signals.status()=="READY"&&!signals.permits(*result),"new generation ready, old result invalid");
    }
    if(mode=="old")result->deadline=mono_ms()-1;
    if(mode=="replace"){
        ofstream(folder+"/worker-live",ios::app)<<"\n# new release\n";
        check(!signals.current() && signals.status()=="DETACHED","detach");
    }
    if(mode=="revoke")filesystem::remove(scene.path);
    if(mode=="stale")market.stale=true;
    if(mode=="expired"){result->slot=t-id.cadence;engine.t=result->slot;s["done"]=engine.t-id.cadence;}
    auto apply=[&]{return decisions.apply(*result,id.abi,id.cadence,[&]{return signals.permits(*result);});};
    apply();
    const auto reason=s["reason"].str();
    if(mode=="race"){
        check(reason=="STALE_SIGNAL"&&!engine.hasPosition()&&scene.api.orders==2,"no re-entry after stop");
    }else if(mode=="flat"){
        check(!engine.hasPosition()&&scene.api.orders==2&&reason=="FLAT","explicit exit");
    }else if(entering){
        check(engine.hasPosition()&&scene.api.orders==1&&reason=="ENTER","entry via risk");
    }else{
        check(original==hh::positionKey(s)&&scene.api.orders==count&&!engine.pending()&&
              engine.validStop(s["pos"],scene.api.get("/fapi/v1/openAlgoOrders")[0]),"no unintended mutation");
        if(mode=="active"||mode=="choose"){
            check(result->elapsed>3500 && result->failed && reason=="STRATEGY_FAULT","timeout is not flat");
        }else if(mode=="crash"||mode=="invalid"){
            check(result->failed && reason=="STRATEGY_FAULT","invalid result is not flat");
        }else if(mode=="hold"||mode=="same")check(reason=="HOLD","hold");
        else if(mode=="stale"||mode=="absent")check(reason=="NO_PRINT","stale quote");
        else check(reason=="STALE_SIGNAL","late, revoked or detached");
    }
    const auto after=scene.api.orders;
    refused([&]{apply();},"duplicate decision");
    check(after==scene.api.orders,"no replay");
    cout<<"PASS ABI "<<id.abi<<" "<<mode<<" "<<side<<" "<<reason<<endl;
}
}
int main(int argc,char** argv){
    try{
        check(argc==4,"fixture arguments");
        optional<hh::SignalResult> queue;
        queue.emplace();queue->slot=100;
        check(!hh::takeDue(queue,99)&&queue.has_value(),"keep future slot");
        check(hh::takeDue(queue,100).has_value()&&!hh::takeDue(queue,100),"never retry after failed watch");
        const string mode=argv[2];
        if(mode=="bulk"||mode=="verify")loadPackage(argv[1],argv[3],mode=="bulk");
        else exercise(argv[1],mode,stoi(argv[3]));
    }catch(const exception& ex){cerr<<ex.what()<<endl;return 1;}
}
