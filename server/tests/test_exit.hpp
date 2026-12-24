#pragma once
#if !defined(HH_OFFLINE_TEST) || !defined(HH_LIVE)
#error This test uses Scene, Sibling and the live-shape offline Fake only
#endif

// Inject transport and matching faults without changing the normal Fake.
struct ExitVenue {
    Fake& api;
    bool reject=false,partial=false,hide=false,noFill=false,lostGuard=false;
    bool stillFilling=false,wrongQty=false;
    vector<::Params> attempts;
    vector<string> queries;
    explicit ExitVenue(Fake& venue):api(venue){}
    J get(string path,::Params p={}){
        if(path==hh::O && p.count("origClientOrderId")){
            queries.push_back(p.at("origClientOrderId"));
            if(hide)throw DemoError("rejected",400,-2013);
        }
        J result=api.get(path,p);
        if(path==hh::O && stillFilling){
            result["status"]="PARTIALLY_FILLED";
            result["executedQty"]="0.1";
        }
        if(path==hh::O && wrongQty)result["origQty"]="7";
        return result;
    }
    J post(string path,::Params p){
        if(path==hh::A){
            auto result=api.post(path,p);
            if(exchange(lostGuard,false))throw DemoError("timeout",0,0,true);
            return result;
        }
        check(path==hh::O && p.at("type")=="MARKET","market only");
        check((api.qty<0 && p.at("side")=="BUY" && p.at("positionSide")=="SHORT") ||
              (api.qty>0 && p.at("side")=="SELL" && p.at("positionSide")=="LONG"),
              "exit never opens another leg");
        check(p.at("quantity")==fmt(fabsl(api.qty)),"quantity must match remaining leg");
        attempts.push_back(p);
        if(reject)throw DemoError("rejected",400,-4131);
        if(noFill){
            return J::object({{"clientOrderId",p.at("newClientOrderId")},{"orderId",10400},
                {"symbol",p.at("symbol")},{"side",p.at("side")},{"positionSide",p.at("positionSide")},
                {"origQty",p.at("quantity")},{"executedQty","0"},{"status","EXPIRED"}});
        }
        if(exchange(partial,false)){
            const auto requested=p.at("quantity");
            p["quantity"]="0.1";
            auto result=api.post(path,p);
            api.qty=J(fmt(api.qty)).num(); // venue decimal grid
            result["origQty"]=requested;result["status"]="EXPIRED";
            return result;
        }
        return api.post(path,p);
    }
    J del(string path,::Params p){return api.del(path,p);}
    J guardedOrder(::Params,const std::function<bool()>&){throw runtime_error("unexpected entry");}
};
struct ExitScene : Scene {
    ExitVenue venue{api};
    hh::Engine<ExitVenue> executor{book,venue};
    explicit ExitScene(int side=-1){
#ifdef HH_TEST_ROTATION
        const string sym="KORUUSDT";
        api.choose(sym);
#else
        const string sym=SYM;
#endif
        start();
        auto plan=Risk::evaluate(api.get("/fapi/v1/exchangeInfo")["symbols"][0],sym,side,batch(),book.state);
        engine.enter(sym,side,J::object({{"opening","50"}}),plan,[]{return true;});
        executor.t=engine.t;
    }
    void protectedAt(const string& initial){
        const auto& p=book.state["pos"];
        const auto open=api.get("/fapi/v1/openAlgoOrders");
        check(open.size()==1 && executor.validStop(p,open[0]) && p["trigger"].str()==initial &&
              open[0]["quantity"].str()==fmt(fabsl(api.qty)),"protection on remaining quantity");
    }
};
// Return corrupted receipts only after the venue has accepted the entry.
// A restart must recover the exact original fill, with no second POST.
struct EntryFault : Fake {
    int mode=0;
    J guardedOrder(::Params p,const std::function<bool()>& permit){
        auto result=Fake::guardedOrder(p,permit);
        if(mode==0)throw DemoError("rejected",400,-4116);
        if(mode==1)throw DemoError("rejected",400,-4111);
        if(mode==2)throw DemoError("timeout",0,0,true);
        if(mode==3)result["executedQty"]="0";
        if(mode==4)result["origQty"]="99";
        if(mode==5)result["executedQty"]="99";
        return result;
    }
};
inline void exitChecks(){
    for(int k=0;k<6;++k){
        Scene x;
        x.start();
        EntryFault api;api.mode=k;api.clock_ms=x.now*1000;
        hh::Engine<EntryFault> first(x.book,api);first.t=x.now;
        refused([&]{first.enter(SYM,1,J::object({{"opening","50"}}),x.prepare(1),[]{return true;});},
                "unverified receipt");
        check(first.pending() && api.orders==1 && !first.hasPosition(),"unresolved entry preserved");
        Book db(ROOT+"/ledger.db");check(resuming(db.state,active),"resume pending entry");
        hh::Engine<EntryFault> restarted(db,api);restarted.t=x.now;
        restarted.watch();
        check(!restarted.pending()&&api.orders==1&&restarted.hasPosition()&&
              restarted.validStop(db.state["pos"],api.get("/fapi/v1/openAlgoOrders")[0]),"entry reconciled");
        auto p=db.state["pos"];p["attempt"]=1;
        auto other=p;other["id"]=string(CLIENT_PREFIX)+"e"+to_string(x.now+1);
        check(hh::exit_policy::closeId(p)!=hh::exit_policy::closeId(other),"same fill second collision");
    }
    using hh::exit_policy::delayMs;
    {
        ExitScene x;
        const auto initial=x.book.state["pos"]["trigger"].str();
        x.venue.reject=true;
        for(int i=0;i<6;++i){
            x.book.state["pos"]["nextExitMs"]=0;
            refused([&]{x.executor.close("FLAT");},"definitive no fill");
            x.protectedAt(initial);
        }
        Book db(ROOT+"/ledger.db");
        hh::Engine<ExitVenue> restarted(db,x.venue);restarted.t=x.executor.t+BAR;
        x.venue.reject=false;
        for(int i=0;i<99;++i)
            refused([&]{restarted.close("REVERSE");},"manual review survives restart");
        refused([&]{restarted.watch();},"review never retries");
        check(x.venue.attempts.size()==6 && !restarted.pending() &&
              db.state["pos"]["exitAlert"]["kind"].str()=="EXIT_MANUAL_REVIEW",
              "bounded retries for a stuck exit");
        x.protectedAt(initial);
        x.api.hit();restarted.watch();
        check(!restarted.hasPosition() && x.venue.attempts.size()==6,"stop still reconciles");
    }
    check(delayMs(1)==5000 && delayMs(2)==10000 && delayMs(3)==20000 &&
          delayMs(4)==40000 && delayMs(5)==80000 && delayMs(6)==120000 &&
          delayMs(1000)==120000,"bounded retry delay");
    {
        ExitScene x;
        const auto initial=x.book.state["pos"]["trigger"].str();
        x.venue.reject=true;
        const auto before=now_ms();
        refused([&]{x.executor.close("FLAT");},"price filter");
        x.protectedAt(initial);
        auto& p=x.book.state["pos"];
        check(!x.executor.pending() && p["exitAlert"]["code"].i()==-4131 &&
              p["exitAlert"]["kind"].str()=="EXIT_PRICE_FILTER" &&
              p["nextExitMs"].i()>=before+5000 && p["exitFailures"].i()==1,"first alert and delay");
        Book db(ROOT+"/ledger.db");
        check(resuming(db.state,active),"restart after -4131");
        hh::Engine<ExitVenue> resumed(db,x.venue);resumed.t=x.executor.t+BAR;
        refused([&]{resumed.watch();},"restart cooldown");
        refused([&]{resumed.close("PAUSE");},"alternate reason cooldown");
        check(x.venue.attempts.size()==1 && x.api.orders==1,"duplicate close during cooldown");
        db.state["pos"]["nextExitMs"]=0;
        refused([&]{resumed.watch();},"second price filter");
        check(x.venue.attempts.size()==2 && db.state["pos"]["exitFailures"].i()==2 &&
              db.state["pos"]["nextExitMs"].i()>=before+10000,"retry deadline persisted");
        x.api.hit();resumed.watch();
        check(!resumed.hasPosition() && !resumed.pending() && x.api.qty==0 &&
              x.venue.attempts.size()==2,"stop remains active during cooldown");
    }
    for(int side:{1,-1}){
        ExitScene x(side);
        const auto initial=x.book.state["pos"];
        x.venue.partial=true;
        refused([&]{x.executor.close("FLAT");},"partial");
        const auto& p=x.book.state["pos"];
        check(x.venue.attempts.size()==1 && !x.executor.pending() &&
              p["partials"].size()==1 && p["qty"].str()==fmt(initial["qty"].num()-0.1L) &&
              p["exitAlert"]["kind"].str()=="PARTIAL_EXIT","partial residual only");
        x.protectedAt(initial["trigger"].str());
        Book db(ROOT+"/ledger.db");
        db.state["pos"]["nextExitMs"]=0;
        hh::Engine<ExitVenue> resumed(db,x.venue);resumed.t=x.executor.t;
        refused([&]{resumed.watch();},"exit recovered");
        check(!resumed.hasPosition() && x.venue.attempts.size()==2 && x.api.qty==0 &&
              x.venue.attempts[1].at("quantity")==p["qty"].str() &&
              db.state["last_trade"]["exitQty"].str()==initial["qty"].str() &&
              db.state["last_trade"]["partials"].size()==1,"settle exactly once including partial");
    }
    {
        ExitScene x;x.api.ambiguous=true;x.venue.hide=true;
        refused([&]{x.executor.close("FLAT");},"lost receipt");
        check(x.api.qty==0 && x.executor.pending() && x.book.state["pos"]["exitAlert"]["pending"].flag(),
              "timeout keeps intent");
        const auto client=x.book.state["pending"]["cid"].str();
        Book db(ROOT+"/ledger.db");hh::Engine<ExitVenue> resumed(db,x.venue);resumed.t=x.executor.t;
        refused([&]{resumed.watch();},"temporarily missing order");
        refused([&]{resumed.close("PAUSE");},"no second market order");
        x.venue.hide=false;x.venue.stillFilling=true;
        refused([&]{resumed.watch();},"nonterminal partial stays pending");
        x.venue.stillFilling=false;x.venue.wrongQty=true;
        refused([&]{resumed.watch();},"different original quantity cannot settle");
        check(resumed.pending() && !db.state["pos"]["partials"].is_array(),"no inferred fill");
        x.venue.wrongQty=false;resumed.watch();
        check(x.venue.queries==vector<string>(4,client) && x.venue.attempts.size()==1 &&
              !resumed.pending() && !resumed.hasPosition(),"reconcile by exact original ID");
    }
    {
        ExitScene x;x.venue.noFill=true;x.venue.lostGuard=true;
        refused([&]{x.executor.close("FLAT");},"expired and protection receipt lost");
        check(x.book.state["pos"]["stopIntent"].flag(),"pending protective ID");
        refused([&]{x.executor.watch();},"bind exact recovered protection during cooldown");
        check(!x.book.state["pos"]["stopIntent"].flag(false) && x.venue.attempts.size()==1 &&
              x.book.state["pos"]["exitAlert"]["kind"].str()=="EXIT_PROTECTION_RECOVERED",
              "no duplicate stop or exit");
        x.protectedAt(x.book.state["pos"]["trigger"].str());
    }
    {
        ExitScene x;x.venue.reject=true;x.api.stopFail=true;
        refused([&]{x.executor.close("FLAT");},"stop and market rejected");
        check(x.book.state["pos"]["exitAlert"]["kind"].str()=="EXIT_PROTECTION_UNCONFIRMED" &&
              x.book.state["pos"]["stop"].is_null() && !x.executor.pending() &&
              x.venue.attempts.size()==1,"no recursion or phantom guard");
        x.book.state["pos"]["nextExitMs"]=0;x.venue.reject=false;
        refused([&]{x.executor.watch();},"next safe opportunity");
        check(!x.executor.hasPosition() && x.api.qty==0,"close unprotected exposure");
    }
    {
        ExitScene x;
        const auto trigger=x.book.state["pos"]["trigger"].str();
        x.venue.reject=true;x.api.stopFail=true;
        refused([&]{x.executor.close("FLAT");},"stop unavailable");
        auto& p=x.book.state["pos"];
        p["nextExitMs"]=now_ms()+120000;
        x.api.stopFail=false;
        refused([&]{x.executor.watch();},"guard retry also rate-limited");
        check(p["stop"].is_null(),"no guard flood");
        p["nextGuardMs"]=0;
        refused([&]{x.executor.watch();},"restore guard during longer close cooldown");
        x.protectedAt(trigger);
        check(x.venue.attempts.size()==1,"restore never resubmits market close");
    }
    {
        Sibling x(-1);x.enter(-1);
        ExitVenue venue(x.s.api);venue.reject=true;
        hh::Engine<ExitVenue> executor(x.s.book,venue);executor.t=x.s.engine.t;
        refused([&]{executor.close("FLAT");},"peer, same leg");
        check(x.s.api.peerQty==-0.2L && x.s.api.externalAlgos[0].dump()==x.stop.dump() &&
              x.s.book.state["pos"]["stopQty"].str()==fmt(fabsl(x.s.api.qty)),"protect own residual only");
    }
    cout<<"PASS bounded -4131 retries, active guard, exact residuals, restart, lost receipts and sibling isolation\n";
}
