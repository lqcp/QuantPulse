// Offline tests for the two one-way demo builds. No live-shaped legs here.
#if defined(HH_LIVE) || !defined(HH_OFFLINE_TEST)
#error Compile this fixture in offline demo mode only
#endif
#include "rotation/fake.hpp"
#include "engine.hpp"
static_assert(std::string_view(VENUE)=="demo");

namespace {
using std::string;

template<typename Fn> void blocked(Fn fn,const string& expected){
    try{fn();}
    catch(const std::exception& e){
        check(string(e.what()).find(expected)!=string::npos,"unexpected block: "+string(e.what()));
        return;
    }
    throw std::runtime_error("expected block: "+expected);
}

struct FaultVenue:Fake {
    std::vector<Params> closes;
    std::vector<string> queries;
    bool filter=false,partial=false,hide=false;
    int stops=0,cancels=0;
    J post(string path,Params p){
        check(p.at("positionSide")=="BOTH","wrong demo leg");
        check(hh_api::authorize(true,hh_api::Method::Post,path,p),"demo wire policy");
        if(path==hh::A){
            check(p.at("closePosition")=="true" && !p.count("quantity") &&
                  !p.count("reduceOnly"),"demo stop must track the entire residual");
            ++stops;
            return Fake::post(path,p);
        }
        check(path==hh::O && p.at("reduceOnly")=="true" &&
              p.at("side")==hh::dir(qty<0?1:-1) &&
              p.at("quantity")==fmt(fabsl(qty)),"demo exit must reduce the residual only");
        closes.push_back(p);
        if(filter)throw DemoError("rejected",400,-4131);
        if(std::exchange(partial,false)){
            const auto request=p.at("quantity");
            p["quantity"]="0.125";
            auto order=Fake::post(path,p);
            order["origQty"]=request;
            order["status"]="EXPIRED";
            return order;
        }
        return Fake::post(path,p);
    }
    J get(string path,Params p={}){
        if(path==hh::O && p.count("origClientOrderId")){
            queries.push_back(p.at("origClientOrderId"));
            if(hide)throw DemoError("rejected",400,-2013);
        }
        return Fake::get(path,p);
    }
    J del(string path,Params p){
        check(path==hh::A && qty==0,"never cancel a guard while exposure remains");
        ++cancels;
        return Fake::del(path,p);
    }
};

struct Scene {
    FaultVenue api;
    std::unique_ptr<Book> book;
    std::unique_ptr<hh::Engine<FaultVenue>> engine;
    string guard;
    explicit Scene(int side=-1,bool rejectGuards=false){
        char dir[]="demo-fixture-XXXXXX";
        check(mkdtemp(dir)!=nullptr,"fixture directory");
        ROOT=dir;
#ifdef HH_CONTROL
        const auto path=ROOT+"/RUN.json";
        std::ofstream(path)<<J::object({{"run",true},{"id","demo.test"},{"issuedAt",now_s()}}).dump();
        check(chmod(path.c_str(),0600)==0,"fixture run file");
        hh_control::active=hh_control::readRun();
#endif
        open(true);
        auto plan=J::object({{"wallet","10000"},{"budget","50"},{"qty","0.5"},{"tick","0.01"}});
        auto enter=[&]{engine->enter("SOXLUSDT",side,J::object({{"opening","50"}}),plan,[]{return true;});};
        if(rejectGuards){
            api.filter=api.stopFail=true;
            blocked(enter,"-4131");
            return;
        }
        enter();
        check(engine->hasPosition() && api.orders==1 && api.qty==side*0.5L,"demo entry");
        // Fills are 50.01 long and 49.99 short. Round 2.5% toward the entry.
        check(book->state["pos"]["trigger"].str()==(side==1?"48.76":"51.23"),
              "demo rotation stop");
        guard=book->state["pos"]["stop"].str();
        protectedNow();
    }
    void open(bool fresh=false){
        engine.reset();book.reset();
        book=std::make_unique<Book>(ROOT+"/ledger.db",fresh);
        engine=std::make_unique<hh::Engine<FaultVenue>>(*book,api);
        engine->t=now_s()+(fresh?0:BAR);
    }
    void protectedNow(){
        const auto open=api.get("/fapi/v1/openAlgoOrders");
        check(open.size()==1 && api.stops==1 && api.cancels==0 &&
              open[0]["clientAlgoId"].str()==guard && open[0]["closePosition"].flag() &&
              open[0]["positionSide"].str()=="BOTH" &&
              engine->validStop(book->state["pos"],open[0]),"original close-all stop no longer active");
    }
    void flat(int fills,int cancels){
        check(!engine->hasPosition() && !engine->pending() && api.qty==0 && api.orders==fills &&
              api.cancels==cancels && api.get("/fapi/v1/openAlgoOrders").size()==0 &&
              book->state["last_trade"]["exitQty"].str()=="0.5","unsettled or duplicated demo exit");
    }
    ~Scene(){
        engine.reset();book.reset();
        std::error_code ec;std::filesystem::remove_all(ROOT,ec);
    }
};

void priceFilter(){
    Scene s;s.api.filter=true;
    const auto before=now_ms();
    blocked([&]{s.engine->close("FLAT");},"-4131");
    s.open();
    auto& p=s.book->state["pos"];
    check(!s.engine->pending() && p["exitAlert"]["code"].i()==-4131 &&
          p["nextExitMs"].i()>=before+5000 && p["exitFailures"].i()==1,"first durable cooldown");
    for(int i=0;i<97;++i)blocked([&]{s.engine->close("PAUSE");},"EXIT_BACKOFF");
    blocked([&]{s.engine->watch();},"EXIT_BACKOFF");
    check(s.api.closes.size()==1 && s.api.orders==1,"duplicate requests during cooldown");
    s.protectedNow();
    p["nextExitMs"]=0; // advance this fixture without wall-clock sleeps
    blocked([&]{s.engine->watch();},"-4131");
    check(s.api.closes.size()==2 && p["nextExitMs"].i()>=before+10000 &&
          p["exitFailures"].i()==2,"subsequent cooldown");
    s.protectedNow();
    s.api.hit();s.engine->watch();
    s.flat(2,0);
}

void partialExit(int side,bool trigger){
    Scene s(side);s.api.partial=true;
    blocked([&]{s.engine->close("FLAT");},"PARTIAL_EXIT");
    s.open();s.protectedNow();
    auto& p=s.book->state["pos"];
    check(p["qty"].str()=="0.375" && s.api.qty==side*0.375L && p["partials"].size()==1 &&
          !s.engine->pending() && s.api.closes.size()==1,"partial fill bookkeeping");
    blocked([&]{s.engine->watch();},"EXIT_BACKOFF");
    if(trigger){
        s.api.hit();s.engine->watch();
        check(s.api.closes.size()==1 && s.book->state["last_trade"]["reason"].str()=="STOP",
              "original protection did not settle the residual");
        s.flat(3,0);
    }else{
        p["nextExitMs"]=0;
        blocked([&]{s.engine->watch();},"exit recovered");
        check(s.api.closes.size()==2 && s.api.closes[1].at("quantity")=="0.375",
              "resent the original size");
        s.flat(3,1);
    }
    check(s.book->state["last_trade"]["partials"].size()==1,"partial counted twice");
}

void lostReceipt(){
    Scene s;s.api.ambiguous=true;s.api.hide=true;
    blocked([&]{s.engine->close("FLAT");},"timeout");
    s.open();
    const string id=s.book->state["pending"]["cid"].str();
    blocked([&]{s.engine->watch();},"-2013");
    blocked([&]{s.engine->close("PAUSE");},"ORDER_RECONCILIATION_REQUIRED");
    check(s.engine->pending() && s.api.closes.size()==1 && s.api.cancels==0 &&
          s.book->state["pos"]["exitAlert"]["pending"].flag(),"lost original exit intent");
    s.api.hide=false;s.engine->watch();
    check(s.api.queries==std::vector<string>{id,id} && s.api.closes.size()==1,
          "reconciliation requires the original client ID");
    s.flat(2,1);
}

void rejectedProtection(bool guardFirst){
    Scene s(-1,true);
    s.open();
    auto& p=s.book->state["pos"];
    check(s.api.orders==1 && s.api.qty==-0.5L && s.api.stops==2 &&
          s.api.closes.size()==1 && s.api.get("/fapi/v1/openAlgoOrders").size()==0 &&
          !s.engine->pending() && p["stop"].is_null() && p["forceExit"].str()=="STOP_UNAVAILABLE" &&
          p["exitAlert"]["kind"].str()=="EXIT_PROTECTION_UNCONFIRMED" && p["exitAlert"]["code"].i()==-2021 &&
          p["nextGuardMs"].i()>now_ms(),"phantom guard or missing failure alert");
    s.api.stopFail=false;
    blocked([&]{s.engine->watch();},"EXIT_BACKOFF");
    check(s.api.stops==2 && s.api.closes.size()==1,"recursive emergency retry");
    if(guardFirst){
        p["nextGuardMs"]=0; // independent guard clock during a longer exit delay
        blocked([&]{s.engine->watch();},"EXIT_BACKOFF");
        check(s.api.closes.size()==1 && p["exitAlert"]["kind"].str()=="EXIT_PROTECTION_RECOVERED",
              "guard recovery submitted another close");
    }else{
        p["nextExitMs"]=0;
        blocked([&]{s.engine->watch();},"-4131");
        check(s.api.closes.size()==2 && p["exitFailures"].i()==2,"repeated emergency rejection");
    }
    const auto open=s.api.get("/fapi/v1/openAlgoOrders");
    check(open.size()==1 && s.api.stops==3 && s.engine->validStop(p,open[0]),
          "failed to restore a real protective order");
    s.api.hit();s.engine->watch();
    s.flat(2,0);
}
} // namespace

int main(){
    try{
        priceFilter();lostReceipt();
        rejectedProtection(false);rejectedProtection(true);
        for(int side:{1,-1})for(bool trigger:{true,false})partialExit(side,trigger);
#ifdef HH_CONTROL
        std::cout<<"PASS controlled demo ";
#else
        std::cout<<"PASS legacy demo ";
#endif
        std::cout<<"-4131 cooldown, restart, missing receipt, retained close-all stop and residual-only exits\n";
        return 0;
    }catch(const std::exception& e){std::cerr<<"FAIL demo "<<e.what()<<'\n';return 1;}
}
