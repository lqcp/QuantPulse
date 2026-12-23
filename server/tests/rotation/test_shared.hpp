#ifdef HH_LIVE
struct Sibling {
    const string sym="ZHIPUUSDT";
    Scene s;
    Book other{hh_share::peerRoot()+"/ledger.db"};
    J p, stop;
    int side;
    explicit Sibling(int direction,int ownerSide=0):side(direction){
#ifdef HH_TEST_ROTATION
        s.api.choose(sym);
#endif
        J peerSettings=s.settings.json();
        if(ownerSide){
            string z="Z1111111A", r="R11111111111A";
            s.settings.tune=(hh_share::rotationService()?r:z)+string(48,ownerSide==1?'L':'S');
            peerSettings["tune"]=(hh_share::rotationService()?z:r)+string(48,side==1?'L':'S');
        }
        s.start();
        const string leg=hh_funds::hedgeLeg(side);
        const string id="peer.42",prefix=hh_share::peerPrefix();
        const auto run=J::object({{"run",true},{"id",id},{"symbol",hh_share::peerSymbol()},
            {"issuedAt",s.now-5},{"notional","25"},{"params",peerSettings}});
        const auto path=hh_share::peerRoot()+"/RUN.json";
        ofstream(path)<<run.dump();check(chmod(path.c_str(),0640)==0,"peer run");
        p=J::object({{"id",prefix+"e1234"},{"symbol",sym},{"target",sym},{"activationId",id},
            {"oid",904},{"qty","0.2"},{"positionSide",leg},{"entry","55"},{"side",side},
            {"params",peerSettings},{"entryFee","0.0044"},{"stop",prefix+"s1234_1234"},
            {"stopQty","0.2"},{"stopAlgoId",6500},{"trigger",side==1?"48":"60"}});
        other.state["activation"]=J::object({{"id",id},{"issuedAt",s.now-5},{"params",peerSettings}});
        other.state["pos"]=p;
        const auto trade=J::object({{"id",304},{"orderId",904},{"qty","0.2"},{"symbol",sym},
             {"positionSide",leg},{"side",side==1?"BUY":"SELL"},{"price","55"},{"quoteQty","11"},
             {"commissionAsset","USDT"},{"commission","0.0044"},{"realizedPnl","0"},{"time",s.now*1000-1500}});
        other.fills(J::array({trade}),sym,904,.2L);
        other.save("ENTRY",p);
        s.api.peerQty=side*.2L;
        stop=J::object({{"symbol",sym},{"clientAlgoId",p["stop"]},{"positionSide",leg},
              {"side",side==1?"SELL":"BUY"},{"algoId",6500},{"quantity","0.2"},{"orderType","STOP_MARKET"},
              {"algoType","CONDITIONAL"},{"workingType","CONTRACT_PRICE"},{"algoStatus","NEW"},
              {"triggerPrice",p["trigger"]},{"closePosition",false}});
        s.api.externalAlgos.push_back(stop);
    }
    J prepare(int direction){
        return Risk::evaluate(s.api.get("/fapi/v1/exchangeInfo")["symbols"][0],sym,direction,s.batch(),s.book.state);
    }
    void enter(int direction){
        hh_share::Lock guard;
        auto r=prepare(direction);
        s.engine.enter(sym,direction,J::object({{"opening","50"}}),r,[]{
            check(hh_share::Lock::held(),"cross-engine authorization lock");
            return true;
        });
    }
};
void sharedPositionChecks(){
    for(int direction:{1,-1})for(int partner:{1,-1})for(int exit:{0,1,2}){
        Sibling x(partner);auto& scene=x.s;auto& venue=scene.api;
        x.enter(direction);auto mine=scene.book.state["pos"];
        check(scene.engine.hasPosition() && venue.orders==1 && scene.engine.owned(mine),"concurrent owned quantity");
        check(venue.sentOrders.at(1).at("quantity")==mine["qty"].str(),"stop covers own quantity");
        scene.engine.watch();
        if(exit==0)scene.engine.close("FLAT");
        else if(exit==1){venue.hit();scene.engine.watch();}
        else{
            venue.triggerOnCancel=true;
            refused([&]{scene.engine.close("FLAT");},"stop won cancellation race");
            scene.engine.watch();
        }
        check(!scene.engine.hasPosition()&&!scene.engine.pending()&&venue.orders==2&&venue.qty==0&&
              venue.peerQty==partner*.2L&&venue.externalAlgos.size()==1&&
              venue.externalAlgos[0].dump()==x.stop.dump(),"sibling after bounded close");
        const auto& last=scene.book.state["last_trade"];
        check(last["qty"].str()==mine["qty"].str()&&
              hh::near(last["gross"].num(),direction*(last["exitNotional"].num()-last["notional"].num())),
              "actual strategy fill accounting");
        x.prepare(direction); // Remaining sibling retains the exchange's blended basis.
    }
    for(int direction:{1,-1})for(int partner:{1,-1}){
        Sibling x(partner,direction);
        const auto other=readRun(true,hh_share::peerRoot(),hh_share::peerSymbol());
        check(!other.params.valid() && other.params.validFor(hh_share::peerSymbol()),
              "peer schedule belongs only to its strategy");
        x.enter(direction);
        x.s.engine.close("FLAT");
        check(!x.s.engine.hasPosition() && x.s.api.peerQty==partner*.2L && x.s.api.orders==2,
              "independent custom schedules share quantity safely");
        x.other.state["pos"]["params"]["tune"]=x.s.settings.tune;
        x.other.save();
        refused([&]{x.enter(direction);},"wrong strategy for peer schedule");
    }
    for(int problem=0;problem<11;++problem){
        Sibling x(1);auto& api=x.s.api;
        auto& peer=x.other.state;
        if(problem==0)api.peerQty+=.001L;
        if(problem==1)api.externalAlgos[0]["quantity"]="0.3";
        if(problem==2)peer["pos"]["activationId"]="different";
        if(problem==3)peer["pending"]=J::object({{"symbol","ZHIPUUSDT"}});
        if(problem==4)peer["pos"]["oid"]=999;
        if(problem==5)api.externalAlgos=J::array();
        if(problem==6)peer["pos"]["quarantined"]=true;
        if(problem==7)peer["pos"]["positionSide"]="SHORT";
        if(problem==8)filesystem::remove(hh_share::peerRoot()+"/RUN.json");
        if(problem==9)api.externalAlgos.push_back(x.stop);
        if(problem==10)peer["pos"]["params"]["usage"]=3;
        x.other.save();
        refused([&]{x.enter(1);},"unproved peer " + to_string(problem));
        check(!api.orders&&!x.s.engine.hasPosition(),"no ambiguous opening");
    }
    for(int problem:{0,1,2,3}){
        Sibling x(1);x.enter(1);
        auto& e=x.s.engine;auto& api=x.s.api;auto old=x.s.book.state["pos"]["stop"].str();
        if(problem==0)api.peerQty+=.001L;
        if(problem==1)api.externalOrders.push_back(J::object({{"symbol",x.sym}}));
        if(problem==2)filesystem::remove(hh_share::peerRoot()+"/RUN.json");
        if(problem==3)api.externalAlgos[0]["quantity"]="0.3";
        refused([&]{e.close("FLAT");},"unknown post-entry exposure");
        check(api.orders==1 && e.listedStop(old) && e.hasPosition() &&
              x.s.book.state["pos"]["quarantined"].flag(),"freeze kept existing stops");
    }
    {
        Scene s;s.start();
        const auto path=hh_share::sharedRoot()+"/positions.lock";
        hh_share::Lock first;
        {hh_share::Lock nested;}
        int other=open(path.c_str(),O_RDONLY|O_CLOEXEC);
        check(other>=0 && flock(other,LOCK_EX|LOCK_NB)!=0,"nested lock released outer lock");
        ::close(other);
    }
    cout<<"PASS two strategies, combined LONG/SHORT totals, shared price basis, stop race, manual freeze and lock\n";
}
#endif
