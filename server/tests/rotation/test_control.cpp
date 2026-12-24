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

void activationChecks(){
    Scene s;
    refused([]{readRun();},"disabled by default");
    s.save();chmod(s.path.c_str(),0660);
    refused([]{readRun();},"writable by group");
    filesystem::rename(s.path,s.path+".other");filesystem::create_symlink("RUN.json.other",s.path);
    refused([]{readRun();},"symlink");
    filesystem::remove(s.path);
    s.save("start.1","10",121);active=readRun();
    refused([&]{freshActivation(s.book,s.batch(),s.now);},"expired activation");
    s.save();active=readRun();
    for(int k=0;k<5;k++){
        auto b=s.batch();
        if(k==0)b[1]=J::array({J::object({{"symbol",""},{"positionSide","BOTH"},{"positionAmt","0.01"}})});
        if(k==1)b[2]=J::array({J::object()});
        if(k==2)b[3]=J::array({J::object()});
        if(k==3)b[0]["dualSidePosition"]=!b[0]["dualSidePosition"].flag();
        if(k==4)b[0]["multiAssetsMargin"]=true;
        refused([&]{freshActivation(s.book,b,s.now);},"unclean account activation");
    }
    check(!s.book.state.contains("activation") && s.api.orders==0,"no failed activation side effects");
    s.start();
    s.save("changed");check(!running(),"changed id continued");
    s.save();check(!running(),"revoked run cannot restart in process");
}
void stopNow(){
    for(int action:{0,1,2}){
        Scene s;s.start();s.enter();
        const auto qty=s.api.qty;
        const auto stop=s.book.state["pos"]["stop"].str();
        if(action==0)filesystem::remove(s.path);
        if(action==1)ofstream(ROOT+"/PAUSE_ENTRIES").put('\n');
        if(action==2)stopping=true;
        refused([&]{s.engine.watch();},"no stop watch");
        refused([&]{s.engine.close("PAUSE");},"no automatic exit");
        refused([&]{s.engine.cancel(stop);},"no stop cancellation");
        refused([&]{s.engine.protect();},"no stop replacement");
        check(s.api.qty==qty && s.engine.listedStop(stop) && s.api.orders==1,"manual handover");
    }
}
void manualRecovery(){
    Scene s;s.start();s.enter(-1);
    auto stop=s.book.state["pos"]["stop"].str();
    s.book.state["done"]=s.now/BAR*BAR;
    s.save("start.2");active=readRun();
    refused([&]{freshActivation(s.book,s.batch(),s.now);},"leftover position and stop");
    check(s.engine.hasPosition() && s.engine.listedStop(stop) && s.api.orders==1,"foreign order touched");
    s.api.qty=0; // simulated manual flatten on the venue
    refused([&]{freshActivation(s.book,s.batch(),s.now);},"leftover stop");
    s.api.del(hh::A,{{"clientAlgoId",stop}}); // simulated manual removal on the venue
    s.book.state["pending"]=J::object({{"cid","old-intent"},{"symbol",SYM},{"target",SYM}});
    s.book.state["cleanup"]=stop;
    freshActivation(s.book,s.batch(),s.now);
    check(!s.engine.hasPosition() && !s.engine.pending() && s.book.state["cleanup"].is_null() &&
          s.book.state["handedOver"]["reason"].str()=="HANDOVER","old position adopted");
    s.engine.watch();
    check(s.api.orders==1,"manual exit duplicated");
    publish(s.book.state,SUCCESS,s.now);
    phone_projection::Database db;
    check(sqlite3_open_v2((ROOT+"/view.db").c_str(),&db.p,SQLITE_OPEN_READONLY,nullptr)==SQLITE_OK,"view");
    phone_projection::Query q(db,"SELECT data FROM public_view");
    check(q.next(),"view empty");auto v=q.read();
    check(v["run"].str()==RUN_NAME && v["status"].str()==SUCCESS &&
          v["account"]["position"].is_null(),"venue projection");
    phone_projection::Query t(db,"SELECT data FROM trades");check(t.next(),"history");
    J row=t.read();check(row["reason"].str()=="HANDOVER"&&row["closed"].is_null(),"invented close");
}
void preSend(){
    Scene s;s.start();
    auto q=J::object({{"opening","50"}});
    auto prep=s.prepare();
    refused([&]{s.engine.enter(SYM,1,q,prep);},"no unguarded entry");
    refused([&]{s.engine.enter(SYM,1,q,prep,[&]{
        check(s.engine.pending(),"intent missing");filesystem::remove(s.path);return true;
    });},"revoked at send");
    check(!s.engine.pending() && !s.engine.hasPosition() && !s.api.orders,"pre-send block");
}
#ifdef HH_LIVE
#define HH_TEST_ROTATION 1
#include "test_funding.hpp"
#include "test_shared.hpp"
void executionSettings(){
    using Settings=hh_control::Params;
    {
        Scene s;s.start();
        const J doc=readjson(s.path);
        check(Settings{}.stop==25 && hh_control::parse(doc.dump()).params==Settings{},"approved 2.5% defaults");
        J broken=doc;broken.erase("params");
        refused([&]{hh_control::parse(broken.dump());},"unsigned defaults");
        for(const char* extra:{"fee","slippage","symbol","leverage"}){
            broken=doc;broken["params"][extra]=0;
            refused([&]{hh_control::parse(broken.dump());},"unapproved parameter");
        }
        for(auto field:{"days","stop","samples","score","usage","side"}){
            broken=doc;broken["params"].erase(field);
            refused([&]{hh_control::parse(broken.dump());},"missing parameter");
            for(auto bad:{J(false),J(true),J(),J(4294967326LL),J(-1),J(5.2),J("30"),J("BOTH")}){
                broken=doc;broken["params"][field]=bad;
                refused([&]{hh_control::parse(broken.dump());},"non-canonical setting");
            }
        }
        for(auto field:{"days","stop","samples","score","usage"}){
            const string name=field;
            const int lower=name=="days"?30:name=="score"?0:1;
            const int upper=name=="score"?50:(name=="stop"||name=="usage")?100:90;
            for(int n=lower-1;n<=upper+1;++n){
                broken=doc;broken["params"][name]=n;
                if(n<lower||n>upper)refused([&]{hh_control::parse(broken.dump());},"range");
                else check(hh_control::parse(broken.dump()).params.json()[name].i()==n,"integer range");
            }
        }
        auto changed=active;changed.params.usage=99;
        refused([&]{resuming(s.book.state,changed);},"changed params on restart");
        auto r=s.prepare();
        r["params"]["stop"]=1;
        check(!entryAllowed(r,s.book.state),"unexpected prepared stop");
        refused([&]{s.engine.enter(SYM,1,J::object({{"opening","50"}}),s.prepare(),[&]{
            s.settings.days=45;s.save();return true;
        });},"changed settings before send");
        check(!s.api.orders&&!s.engine.pending()&&!running(),"revoked settings");
    }
    {
        Scene s;
        const string chosen=string("R11111111111A")+string(48,'L');
        const string other=string("Z1111111A")+string(48,'L');
        s.settings.tune=chosen;
        s.start();
        const J doc=readjson(s.path);
        check(active.params.tune==chosen && doc["params"]["tune"].str()==chosen,
              "custom schedule round trip");
        for(const auto& value:{J(),J(false),J(1),J(""),J(other),J(chosen+"0"),J(chosen.substr(1)),
                               J(chosen.substr(0,chosen.size()-1)+"Q"),J(string("R11111111111A")+string(48,'0'))}){
            J bad=doc;bad["params"]["tune"]=value;
            refused([&]{hh_control::parse(bad.dump());},"invalid schedule");
        }
        auto changed=active;
        changed.params.tune.back()='S';
        check(changed.params.valid()&&!active.sameSession(changed),"distinct schedule approval");
        refused([&]{resuming(s.book.state,changed);},"changed schedule on restart");
        auto plan=s.prepare();plan["params"].erase("tune");
        check(!entryAllowed(plan,s.book.state),"schedule removed before entry");
        s.enter();
        Book reopened(ROOT+"/ledger.db");
        check(resuming(reopened.state,active) &&
              reopened.state["pos"]["params"]["tune"].str()==chosen,"custom settings through restart");
        reopened.state["pos"]["params"]["tune"]=changed.params.tune;
        refused([&]{resuming(reopened.state,active);},"different position schedule");
        s.save("start.1","15");
        check(current().params.tune==chosen,"budget edits keep schedule");
        s.settings.tune.clear();s.save();
        check(!running(),"legacy fallback invalidates session");
    }
    cout<<"PASS schedule validation, immutable consent, budget edit, position recovery\n";
    for(int side:{1,-1})for(int stop:{1,17,25,30,100}){
        Scene s;
        s.settings={90,3,5,stop,40,side==1?"long":"short"};
        s.start();
        check(Settings::from(s.book.state["activation"]["params"])==s.settings,"ledger params");
        refused([&]{s.prepare(-side);},"direction policy at risk");
        auto plan=s.prepare(side);
        check(plan["strategyCapital"].num()==25 && plan["budget"].num()==10 &&
              plan["qty"].num()*50.01L<=10 && plan["qty"].num()*50>9.9L,"fractional entry");
        plan["budget"]="10.00000001";
        check(!entryAllowed(plan,s.book.state),"fractional cap bypass");
        s.enter(side);
        auto& p=s.book.state["pos"];
        check(p["budget"].num()==10 && p["notional"].num()<=10 && p["navBefore"].num()==25,
              "entry retains full strategy equity");
        check(Settings::from(p["params"])==s.settings,"durable position settings");
        // First fill at 50.01 or 49.99, price tick 0.01, rounded toward entry.
        const int raw=(5000+side)*(1000-side*stop);
        const int ticks=side==1?(raw+999)/1000:raw/1000;
        check(llround(p["trigger"].num()*100)==ticks,"adjusted stop after fill");
        Book reopened(ROOT+"/ledger.db");
        check(resuming(reopened.state,active),"resume planned position");
        reopened.state["pos"]["params"]["usage"]=12;
        refused([&]{resuming(reopened.state,active);},"corrupted live position params");
        s.save("start.1","12"); // setting changes locked, cap edits remain allowed
        s.engine.watch();
        check(s.api.orders==1&&s.engine.hasPosition(),"existing size unchanged");
        if(stop==17){
            s.engine.close("FLAT");
        }else{
            s.api.hit();s.engine.watch();
        }
        check(s.api.orders==2&&s.api.qty==0&&!s.engine.hasPosition(),"permitted direction must not inhibit exit");
        s.save("start.1","30");
        auto next=s.prepare(side);
        check(next["budget"].str()==usable(next["strategyCapital"].str(),s.settings),"changed allocation and PnL");
    }
    Settings one;one.usage=1;
    check(usable("10.00000099",one)=="0.1","round fractions down");
    check(usable("92233720368.54775807",one)=="922337203.68547758","large fraction");
    refused([&]{usable("0.00000099",one);},"tiny usage");
    cout<<"PASS required immutable live parameters, usage and stop for both legs, restart and exit\n";
}

void exposureChecks(){
    Scene s;s.start();
    auto evaluate=[&](Risk::Batch b){
        auto info=s.api.get("/fapi/v1/exchangeInfo")["symbols"][0];
        return Risk::evaluate(info,SYM,1,b,s.book.state);
    };
    auto mustSkip=[&](Risk::Batch b){
        try{evaluate(b);}catch(const Risk::Skip&){return;}
        throw runtime_error("expected skip");
    };
    auto base=s.batch();
    for(J add:{J(true),J("true"),J("False"),J(0),J(),J("")}){
        auto b=base;b[7][0]["isAutoAddMargin"]=add;mustSkip(b);
    }
    base[7][0]["isAutoAddMargin"]="false";evaluate(base);
    for(int i:{0,1,2,3,4,5}){
        auto b=base;
        if(i==0)b[7][0].erase("isAutoAddMargin");
        if(i==1)b[7][0]["marginType"]="CROSSED";
        if(i==2)b[7][0]["symbol"]="ETHUSDT";
        if(i==3)b[7].push_back(base[7][0]);
        if(i==4)b[7]=J();
        if(i==5)b[7]=J::array();
        mustSkip(b);
    }
    for(int i:{1,2,3}){
        auto b=base;
        b[i]=J::array({J::object({{"symbol",SYM},{"positionSide","BOTH"},{"positionAmt","-0.01"}})});
        mustSkip(b);b[i][0]["symbol"]="";mustSkip(b);b[i][0].erase("symbol");mustSkip(b);
        b[i][0]["symbol"]="BTCUSDT";evaluate(b);
    }
    check(!s.api.orders && !s.engine.hasPosition(),"exposure rejection side effects");
    s.enter();
    auto stop=s.api.get("/fapi/v1/openAlgoOrders")[0];
    auto p=s.book.state["pos"];
    check(!stop["closePosition"].flag() && stop["positionSide"].str()=="LONG" &&
          stop["quantity"].num()==p["qty"].num(),"bounded stop");
    stop["quantity"]="7";
    check(!s.engine.validStop(p,stop),"stop qty mismatch");
    stop=s.api.get("/fapi/v1/openAlgoOrders")[0];stop["algoId"]=42;
    check(!s.engine.validStop(p,stop),"stop exchange ID mismatch");
    refused([&]{s.engine.cancel("hhR11s000_111");},"unowned cancel");
    check(s.engine.listedStop(p["stop"].str()),"protected");
    s.api.hit();s.engine.watch();
    check(!s.engine.hasPosition() && s.api.orders==2 && s.api.qty==0,"stop settlement");
}
void hedgeChecks(){
    for(int side:{1,-1}){
        const string leg=side==1?"LONG":"SHORT";
        const string opposite=side==1?"SHORT":"LONG";
        const string open=side==1?"BUY":"SELL",close=side==1?"SELL":"BUY";
        for(bool conditional:{false,true}){
            Scene s;s.start();
            auto b=s.batch();
            auto info=s.api.get("/fapi/v1/exchangeInfo")["symbols"][0];
            auto evaluate=[&]{Risk::evaluate(info,SYM,side,b,s.book.state);};
            b[0]["dualSidePosition"]=false;
            refused(evaluate,"one-way account");
            b[0]["dualSidePosition"]="true";
            refused(evaluate,"malformed hedge flag");
            b[0]["dualSidePosition"]=true;
            b[1]=J::array({J::object({{"symbol",SYM},{"positionSide","LONG"},{"positionAmt","0"}}),
                           J::object({{"symbol",SYM},{"positionSide","SHORT"},{"positionAmt","0"}})});
            evaluate();
            for(int i:{0,1}){
                b[1][i]["positionAmt"]=i==0?"1":"-1";
                refused(evaluate,"occupied target leg");
                b[1][i]["positionAmt"]="0";
            }
            auto prep=s.prepare(side);
            refused([&]{s.engine.enter(SYM,-side,J::object({{"opening","50"}}),prep,[]{return true;});},"leg changed");
            check(!s.engine.pending() && s.api.sentOrders.empty(),"refusal sent order");
            s.enter(side);
            auto p=s.book.state["pos"];
            auto orders=s.api.sentOrders;
            check(orders.size()==2&&orders[0].at("side")==open && orders[1].at("side")==close,"open and protect");
            auto stop=s.api.get(hh::A,{{"clientAlgoId",p["stop"].str()}});
            stop["positionSide"]=opposite;
            check(!s.engine.validStop(p,stop),"mismatched stop");
            s.api.overrideLeg=opposite;
            check(!s.engine.owned(p),"wrong venue leg is not owned");
            s.api.overrideLeg="";
            for(auto& order:orders)
                check(order.at("positionSide")==leg && order.at("quantity")==p["qty"].str() &&
                      !order.count("reduceOnly")&&!order.count("closePosition"),"wire guard");
            if(conditional){
                s.api.hit();s.engine.watch();
            }else{
                s.engine.close("FLAT");
                const auto& exit=s.api.sentOrders.at(2);
                check(exit.at("side")==close&&exit.at("positionSide")==leg&&
                      exit.at("quantity")==p["qty"].str() && !exit.count("reduceOnly") &&
                      !exit.count("closePosition"),"bounded market exit");
            }
            check(!s.engine.hasPosition() && s.api.orders==2 && !s.engine.pending() &&
                  s.book.state["last_trade"]["positionSide"].str()==leg,"settled leg");
            auto fills=s.book.cashFills(SYM,p["oid"].i());
            fills[0]["positionSide"]=opposite;
            hh_funds::Settlement invalid(SYM);
            refused([&]{invalid.order(fills,p["oid"].i(),p["qty"].num(),side,true);},"wrong fill leg");
        }
    }
    cout<<"PASS hedge LONG and SHORT, explicit quantity, market and stop exits, no one-way fallback\n";
}
void interferenceChecks(){
    for(int i=0;i<5;i++){
        Scene s;s.start();s.enter();
        auto p=s.book.state["pos"];
        auto original=p["entry"].num(),qty=p["qty"].num();
        if(i==0)s.api.intervene(qty*2,original);
        if(i==1)s.api.intervene(-qty,original);
        if(i==2)s.api.intervene(qty,original+0.001L);
        if(i==3)s.api.externalOrders.push_back(J::object({{"symbol",SYM}}));
        if(i==4)s.api.externalAlgos.push_back(J::object({{"symbol",SYM},{"algoId",777}}));
        auto after=s.api.qty;
        refused([&]{s.engine.close("FLAT");},"outside intervention");
        check(s.api.qty==after && s.api.orders==1 && s.book.state["pos"]["quarantined"].flag() &&
              s.engine.listedStop(p["stop"].str()),"freeze must preserve protective stop");
        check((i!=3 || s.api.externalOrders.size()==1) && (i!=4 || s.api.externalAlgos.size()==1),
              "external orders untouched");
        s.api.intervene(qty,original);
        refused([&]{s.engine.watch();},"sticky conflict");
        check(s.api.orders==1 && s.engine.hasPosition(),"no re-adoption");
    }
    Scene s;s.start();s.enter(-1);
    s.api.externalOrders.push_back(J::object({{"symbol","BTCUSDT"}}));
    s.api.externalAlgos.push_back(J::object({{"symbol","BTCUSDT"}}));
    s.engine.close("FLAT");
    check(!s.engine.hasPosition()&&s.api.orders==2&&s.api.externalAlgos.size()==1 &&
          s.api.externalOrders.size()==1,"unrelated markets");
}
void allocations(){
    Scene s;s.start();
    for(string bad:{"","-1","0","0.00000000","2e1","000.1.2","NaN","1x","1.234567891",".01"}){
        s.save("start.1",bad);refused([]{readRun();},"bad allocation");
    }
    s.save();
    auto r=s.prepare();
    check(r["budget"].num()==25 && r["wallet"].num()==10000 && r["qty"].num()*50.01L<=25,"fixed cap");
    auto data=s.batch();
    data[4][0]["availableBalance"]="12.50";
    auto info=s.api.get("/fapi/v1/exchangeInfo")["symbols"][0];
    check(Risk::evaluate(info,SYM,-1,data,s.book.state)["budget"].num()==12.5L,"available cap");
    auto q=J::object({{"opening","50"}});
    refused([&]{s.engine.enter("SOXLUSDT",1,q,r,[]{return true;});},"other symbol");
    refused([&]{s.engine.enter(SYM,1,q,r,[&]{s.save("start.1","10.00");return true;});},"changed cap at send");
    check(!s.engine.pending() && !s.engine.hasPosition() && !s.api.orders && running(),"cap edit failed");
    s.enter();
    check(s.book.state["pos"]["notional"].num()<=10,"updated cap");
    auto qty=s.api.qty;auto oldStop=s.book.state["pos"]["stop"].str();
    s.save("start.1","6");s.engine.watch();s.engine.protect();
    check(s.api.qty==qty && s.engine.listedStop(oldStop) && s.api.orders==1,"existing position resized");
    s.engine.close("FLAT");
    check(!s.engine.hasPosition() && !s.engine.pending() && s.api.orders==2,"normal exit");
    check(s.prepare()["budget"].num()<6 && s.book.state["allocationPnl"].num()<0 &&
        hh::near(s.prepare()["budget"].num(),6+s.book.state["last_trade"]["net"].num()),"loss reduces next trade");
}
void fundedSizing() {
    using namespace hh_funds;
    Scene s;s.start();
    check(s.book.state["allocationPnl"].str()=="0","missing PnL seed");
    check(units("0.00000001")==1 && cash(-100000001)=="-1.00000001","precision");
    for(string v:{"-","1e10","-.9","1.1.2","-0.000000001","99999999999"})
        refused([&]{units(v);},"cash input");
    refused([&]{add(LLONG_MAX,1);},"cash overflow");
    const string path=ROOT+"/allocation.lock";
    int lock=open(path.c_str(),O_RDONLY|O_CLOEXEC);
    check(lock>=0&&flock(lock,LOCK_EX|LOCK_NB)==0,"controller fixture lock");
    refused([&]{s.enter();},"busy controller");
    check(!s.api.orders&&!s.engine.pending(),"lock rejection pre-order");
    flock(lock,LOCK_UN);::close(lock);
    filesystem::rename(path,path+".old");filesystem::create_symlink("allocation.lock.old",path);
    refused([&]{s.enter();},"symlink lock");
    filesystem::remove(path);filesystem::rename(path+".old",path);
    auto& st=s.book.state;
    auto prep=s.prepare();
    st["allocationPnl"]="-1.05";
    check(!entryAllowed(prep,st),"stale capital");
    check(s.prepare()["strategyCapital"].str()=="23.95","no wallet refill");
    st["allocationPnl"]="-25";
    refused([&]{s.prepare();},"loss exhausted capital");
    st.erase("allocationPnl");
    refused([&]{s.prepare();},"unconfirmed capital");
    st["allocationPnl"]="0";
    s.api.fundingIn=500;
    s.enter();
    const auto fundingCharge=st["pos"]["qty"].num()*50.L*.0001L;
    s.api.price=52;
    s.api.wallet+=700; // unrelated deposit must not affect the result
    s.api.clock_ms+=1000;
    refused([&]{s.engine.close("FLAT");},"funding calendar delayed");
    check(s.api.qty==0&&s.api.orders==2&&s.engine.pending(),"waiting to settle");
    J event=J::object({{"symbol",SYM},{"fundingTime",s.api.clock_ms-500},{"fundingRate","0.0001"},{"markPrice","50"}});
    s.api.rates=J::array({event});
    refused([&]{s.engine.watch();},"actual funding missing");
    J row=J::object({{"incomeType","FUNDING_FEE"},{"time",s.api.clock_ms-500},{"symbol",SYM},
        {"asset","USDT"},{"income",fmt(-fundingCharge)},{"tranId",9987LL}});
    s.api.income=J::array({row,row});
    refused([&]{s.engine.watch();},"duplicate funding transaction");
    row["symbol"]="OTHERUSDT";s.api.income=J::array({row});
    refused([&]{s.engine.watch();},"other symbol funding");
    row["symbol"]=SYM;s.api.income=J::array({row});
    s.engine.watch();
    auto& last=st["last_trade"];
    auto expected=last["gross"].num()-last["entryFee"].num()-last["exitFee"].num()-fundingCharge;
    check(s.api.orders==2 && !s.engine.pending() && !s.engine.hasPosition() &&
          hh::near(expected,st["allocationPnl"].num())&&hh::near(expected,last["net"].num())&&
          hh::near(25+expected,last["navAfter"].num())&&expected>0,"funding net");
    s.engine.watch();s.api.wallet+=400;
    check(hh::near(s.prepare()["budget"].num(),25+expected),"compound own profit only");
    s.save("start.1","20");
    check(hh::near(s.prepare()["budget"].num(),20+expected),"principal edit preserves profit");
    Book reopened(ROOT+"/ledger.db");
    check(reopened.state["allocationPnl"].str()==st["allocationPnl"].str(),"durable net");
    s.save("start.2");active=readRun();st["done"]=s.now/BAR*BAR;
    freshActivation(s.book,s.batch(),s.now);
    check(st["allocationPnl"].str()=="0","new activation");
    ::Params p={{"symbol",SYM},{"startTime","1797510000000"},{"endTime","1797513600000"},{"limit","1000"}};
    check(!hh_api::authorize(true,hh_api::Method::Get,"/fapi/v1/fundingRate",p),"unsigned public funding");
    p["incomeType"]="FUNDING_FEE";
    check(hh_api::authorize(true,hh_api::Method::Get,"/fapi/v1/income",p),"signed funding fees");
    p["incomeType"]="TRANSFER";
    refused([&]{hh_api::authorize(true,hh_api::Method::Get,"/fapi/v1/income",p);},"foreign cash flows");
    cout<<"PASS activation capital, exact net PnL, lock, foreign cash isolation, funding and retries\n";
}
void rotationIdentity(){
    check(rotation::symbols().size()==236,"compiled universe");
    for(const auto& pair:rotation::symbols()){
        const auto& selected=pair.first;
        check(rotation::allows(selected)&&rotation::market(selected)==pair.second,"allowlist lookup");
        ::Params p={{"symbol",selected},{"type","MARKET"},{"side","BUY"},{"positionSide","LONG"},
                  {"quantity","0.01"},{"newOrderRespType","RESULT"},{"newClientOrderId","hhR11e1234"}};
        check(hh_api::authorize(true,hh_api::Method::Post,hh::O,p),"approved candidate");
    }
    for(auto bad:{"BTCUSDT","ROTATE236","soxlusdt","ZHIPUUSDT ","HK0700USDT/",""}){
        ::Params p={{"symbol",bad},{"type","MARKET"},{"side","BUY"},{"positionSide","LONG"},
                  {"quantity","0.01"},{"newOrderRespType","RESULT"},{"newClientOrderId","hhR11e1234"}};
        refused([&]{hh_api::authorize(true,hh_api::Method::Post,hh::O,p);},"unapproved candidate");
        refused([&]{hh_funds::Settlement invalid(bad);},"unapproved cash symbol");
    }
    for(string name:{"AAPLUSDT","ZHIPUUSDT","SAMSUNGUSDT","CXMTUSDT","HK0700USDT"}){
        Scene s;s.start();
        auto run=readjson(s.path);
        run["symbol"]="ZHIPUUSDT";
        refused([&]{hh_control::parse(run.dump());},"nonrotation activation");
        const string other=name=="ZHIPUUSDT"?"CXMTUSDT":"ZHIPUUSDT";
        s.api.choose(name);
        auto getData=[&]{return s.batch();};
        auto info=s.api.get("/fapi/v1/exchangeInfo")["symbols"][0];
        auto risk=[&](const Risk::Batch& b,int side){return Risk::evaluate(info,name,side,b,s.book.state);};
        auto b=getData();
        b[1].push_back(J::object({{"symbol",other},{"positionSide","LONG"},{"positionAmt","0.02"}}));
        for(int i:{2,3})b[i].push_back(J::object({{"symbol",other}}));
        auto first=risk(b,1);
        for(int i:{1,2,3}){
            auto occupied=b;occupied[i][0]["symbol"]=name;
            refused([&]{risk(occupied,1);},"occupied selected asset");
        }
        auto mismatch=b;mismatch[7][0]["symbol"]=other;
        refused([&]{risk(mismatch,1);},"other symbol margin type");
        auto q=J::object({{"opening","50"}});
        refused([&]{s.engine.enter(other,1,q,first,[]{return true;});},"allowed symbol swapped after sizing");
        auto tampered=first;tampered["activationId"]="different";
        refused([&]{s.engine.enter(name,1,q,tampered,[]{return true;});},"activation replaced");
        check(!s.engine.pending()&&s.api.sentOrders.empty(),"clean rejection");
        int side=(name=="CXMTUSDT"||name=="HK0700USDT")?-1:1;
        auto plan=risk(b,side);
        s.engine.enter(name,side,q,plan,[]{return true;});
        check(s.engine.hasPosition() && s.api.sentOrders.size()==2,"rotation order and stop");
        const auto& pos=s.book.state["pos"];
        check(pos["target"].str()==name&&pos["symbol"].str()==name&&
              pos["activationId"].str()==active.id,"position assignment");
        auto foreign=s.book.cashFills(name,pos["oid"].i());
        foreign[0]["symbol"]=other;
        foreign[0]["commission"]="1";
        s.book.fills(foreign,other,pos["oid"].i(),pos["qty"].num());
        check(s.book.cashFills(name,pos["oid"].i())[0]["symbol"].str()==name &&
              s.book.cashFills(other,pos["oid"].i())[0]["symbol"].str()==other,
              "same order ID on distinct books");
        auto wrong=s.book.state;wrong["pos"]["symbol"]=other;
        refused([&]{resuming(wrong,active);},"stale target");
        auto stop=s.api.get(hh::A,{{"clientAlgoId",pos["stop"].str()}});
        stop["symbol"]=other;
        check(!s.engine.validStop(pos,stop),"other symbol stop");
        Book restored(ROOT+"/ledger.db");
        check(resuming(restored.state,active),"resuming correct activation");
        hh::Engine<Fake> resumed(restored,s.api);
        resumed.t=s.engine.t;resumed.watch();
        if(side<0){s.api.hit();resumed.watch();}
        else resumed.close("FLAT");
        check(!resumed.pending()&&!resumed.hasPosition()&&s.api.orders==2,"recovery settled");
        for(const auto& req:s.api.sentOrders)check(req.at("symbol")==name,"firm assigned market");
        const auto& last=restored.state["last_trade"];
        check(last["symbol"].str()==name && last["target"].str()==name &&
              last["entryFee"].num()<1,"same-ID fill not mixed");
    }
    cout<<"PASS all 236 allowed, no sentinel at venue, target binding, foreign exposure, symbol-scoped fill IDs and restart across 4 markets\n";
}
void venuePolicy(){
    using hh_api::Method;
    using hh_api::authorize;
    ::Params p={{"symbol",SYM},{"type","MARKET"},{"side","BUY"},{"positionSide","LONG"},{"quantity","1"},
              {"newOrderRespType","RESULT"},{"newClientOrderId","hhR11e1234"}};
    check(authorize(true,Method::Post,hh::O,p),"live entry policy");
    for(auto path:{"/fapi/v1/leverage","/fapi/v1/marginType","/fapi/v1/order/test","/fapi/v1/positionSide/dual"})
        refused([&]{authorize(true,Method::Post,path,p);},"account mode mutation");
    auto wrong=p;wrong["symbol"]="BTCUSDT";
    refused([&]{authorize(true,Method::Post,hh::O,wrong);},"foreign order");
    for(auto leg:{"SHORT","BOTH",""}){
        wrong=p;wrong["positionSide"]=leg;
        refused([&]{authorize(true,Method::Post,hh::O,wrong);},"wrong entry leg");
    }
    p["newClientOrderId"]="hhR11x1234_1";
    refused([&]{authorize(true,Method::Post,hh::O,p);},"non-reducing exit");
    p["side"]="SELL";
    check(authorize(true,Method::Post,hh::O,p),"long exit");
    p["reduceOnly"]="true";
    refused([&]{authorize(true,Method::Post,hh::O,p);},"reduceOnly forbidden");
    p.erase("reduceOnly");
    ::Params a={{"symbol",SYM},{"type","STOP_MARKET"},{"side","SELL"},{"positionSide","LONG"},
              {"algoType","CONDITIONAL"},{"workingType","CONTRACT_PRICE"},{"triggerPrice","48.50"},
              {"clientAlgoId","hhR11s1234_1234"},{"closePosition","true"}};
    refused([&]{authorize(true,Method::Post,hh::A,a);},"close all forbidden");
    a.erase("closePosition");
    refused([&]{authorize(true,Method::Post,hh::A,a);},"unbounded stop");
    a["quantity"]="1";a["reduceOnly"]="true";
    refused([&]{authorize(true,Method::Post,hh::A,a);},"reduceOnly stop forbidden");
    a.erase("reduceOnly");
    wrong=a;wrong["positionSide"]="SHORT";
    refused([&]{authorize(true,Method::Post,hh::A,wrong);},"stop would open short");
    check(authorize(true,Method::Get,"/fapi/v1/symbolConfig",{{"symbol",SYM}}),"read-only margin type");
    refused([&]{authorize(true,Method::Get,"/fapi/v1/symbolConfig",{});},"blank symbol");
    check(authorize(true,Method::Post,hh::A,a),"stop policy");
    check(authorize(true,Method::Del,hh::A,{{"clientAlgoId",a["clientAlgoId"]}}),"own stop");
    refused([&]{authorize(true,Method::Del,hh::A,{{"clientAlgoId","hhB1s1234_1234"}});},"demo stop");
    refused([&]{authorize(true,Method::Del,hh::O,p);},"arbitrary cancel");
}
#endif
#include "test_exit.hpp"
int main(int count,char** args){
    try{
#ifdef HH_LIVE
        if(count==3){
            MARKET_ROOT=args[1];
            auto slot=stoll(args[2]);Rank rank;
            const auto choice=rank.choose(slot);
            check(choice["symbol"].str()=="HK0700USDT"&&choice["side"].i()==1 &&
                choice["market"].str()=="HK","236 live ranking");
            check(rank.symbols.size()==236,"rotation scope");
            refused([&]{rank.choose(slot+BAR*2);},"stale marker");
            cout<<"PASS live rank, HK session and stale snapshot guard\n";return 0;
        }
        exitChecks();sharedSettlementChecks();sharedPositionChecks();executionSettings();venuePolicy();rotationIdentity();allocations();fundedSizing();exposureChecks();hedgeChecks();interferenceChecks();
#endif
        activationChecks();stopNow();manualRecovery();preSend();
        cout<<"PASS "<<VENUE<<" controlled activation, fresh exposure, revocation, manual handover, projection\n";
    }catch(const exception& ex){cerr<<"FAIL "<<ex.what()<<'\n';return 1;}
}
