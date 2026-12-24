#pragma once
#ifndef HH_OFFLINE_TEST
#error Test build only
#endif
#include "activation.hpp"
#include "fake.hpp"
#include "engine.hpp"
#include "rank.hpp"
using namespace hh_control;
using namespace std;
#ifdef HH_LIVE
constexpr auto SYM="AAPLUSDT";
#else
constexpr auto SYM="SOXLUSDT";
#endif

template<class F> void refused(F fn,const string& why) {
    try{fn();} catch(const std::exception&){return;}
    throw runtime_error("expected refusal: "+why);
}
struct Temp {
    string dir;
    Temp() {
        char name[]=".control-test-XXXXXX";
        check(mkdtemp(name)!=nullptr,"fixture");
        ROOT=dir=name;active={};stopping=false;
    }
    ~Temp(){std::error_code ec;std::filesystem::remove_all(dir,ec);}
};
struct Scene {
    Temp tmp;
    Book book{ROOT+"/ledger.db",true};
    Fake api;
    hh::Engine<Fake> engine{book,api};
    long long now=now_s();
    string path=ROOT+"/RUN.json";
    Scene(){
        book.state["venue"]=VENUE;
#ifdef HH_LIVE
        book.state["symbol"]=STRATEGY_ID;
        filesystem::create_directory(hh_share::sharedRoot());
        filesystem::create_directory(hh_share::peerRoot());
        const auto lockPath=hh_share::sharedRoot()+"/positions.lock";
        ofstream(lockPath).put('0');check(chmod(lockPath.c_str(),0600)==0,"positions lock setup");
        Book other(hh_share::peerRoot()+"/ledger.db",true);
        other.state["venue"]=VENUE;other.state["symbol"]=hh_share::peerSymbol();
        other.save("INIT");
        ofstream(ROOT+"/allocation.lock").put('0');
        check(chmod((ROOT+"/allocation.lock").c_str(),0640)==0,"allocation fixture");
#endif
        engine.t=now;api.clock_ms=now*1000;
    }
    hh_control::Params settings;
    void save(string id="start.1",string amount="25.00",int age=0) {
        J doc=J::object({{"id",id},{"run",true},{"issuedAt",now-age}});
#ifdef HH_LIVE
        doc["symbol"]=STRATEGY_ID;doc["notional"]=amount;doc["params"]=settings.json();
#endif
        string tmp=path+".tmp";
        ofstream(tmp)<<doc.dump()<<'\n';
        check(chmod(tmp.c_str(),0640)==0 && rename(tmp.c_str(),path.c_str())==0,"test run file");
    }
    Risk::Batch batch(){
        const auto& SYM=api.symbol;
        return {api.get("/fapi/v1/accountConfig"),api.get("/fapi/v3/positionRisk"),
            api.get("/fapi/v1/openOrders"),api.get("/fapi/v1/openAlgoOrders"),api.get("/fapi/v3/balance"),
            api.get("/fapi/v1/premiumIndex",{{"symbol",SYM}}),api.get("/fapi/v1/ticker/bookTicker",{{"symbol",SYM}})
#ifdef HH_LIVE
            ,api.get("/fapi/v1/symbolConfig",{{"symbol",SYM}})
#endif
        };
    }
    void start(){
        save();active=readRun();
        freshActivation(book,batch(),now);
        check(resuming(book.state,active),"activation persistence");
#ifdef HH_LIVE
        check(book.state["done"].i()==now/BAR*BAR,"must wait for next slot");
#endif
        book.state["done"]=now/BAR*BAR-BAR; // simulate the next eligible slot
    }
    J prepare(int side=1){
        return Risk::evaluate(api.get("/fapi/v1/exchangeInfo")["symbols"][0],SYM,side,batch(),book.state);
    }
    void enter(int side=1){
        engine.enter(SYM,side,J::object({{"opening",fmt(api.price)}}),prepare(side),[]{return true;});
        check(engine.hasPosition() && api.orders==1 && !engine.pending(),"owned entry");
        check(engine.validStop(book.state["pos"],api.get("/fapi/v1/openAlgoOrders")[0]),"owned stop");
    }
};
