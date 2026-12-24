#ifndef HH_OFFLINE_TEST
#error Offline only
#endif
#include "observer.hpp"
using std::string;

namespace {
constexpr const char* sym="ZHIPUUSDT";
#ifdef HH_LIVE
constexpr bool hedge=true;
#else
constexpr bool hedge=false;
#endif

// No post, del, authorize, stop or ledger API exists on this test double.
struct Reads {
    J rows=J::array(), orders=J::array(), algos=J::array(), receipt;
    J config=J::object({{"canTrade",false},{"dualSidePosition",hedge},{"multiAssetsMargin",false}});
    J margin=J::array({J::object({{"symbol",sym},{"marginType","ISOLATED"},{"isAutoAddMargin","false"}})});
    string fail;
    int lookups=0,unexpected=0;
    J get(string path,Params p={}){
        if(fail==path)throw std::runtime_error("fixture-secret");
        if(path=="/fapi/v1/accountConfig" && p.empty())return config;
        if(path=="/fapi/v1/symbolConfig" && p==Params{{"symbol",sym}})return margin;
        if(path=="/fapi/v1/order" &&
           (p==Params{{"symbol",sym},{"origClientOrderId",string(CLIENT_PREFIX)+"x7_1"}} ||
            p==Params{{"symbol",sym},{"origClientOrderId",string(CLIENT_PREFIX)+"e7"}} ||
            p==Params{{"symbol",sym},{"orderId","789"}})){++lookups;return receipt;}
        Params scope;
#ifdef QP_SINGLE
        scope["symbol"]=sym;
#endif
        if(p==scope){
            if(path=="/fapi/v3/positionRisk")return rows;
            if(path=="/fapi/v1/openOrders")return orders;
            if(path=="/fapi/v1/openAlgoOrders")return algos;
        }
        ++unexpected;
        throw std::runtime_error("unexpected");
    }
};

struct Case {
    Reads api;
    J state=J::object({{"pos",J()},{"venue",VENUE},{"symbol",STRATEGY_ID},{"private","fixture-secret"}});
    explicit Case(int side=0){
        if(!side)return;
        const string leg=hedge ? (side>0?"LONG":"SHORT"):"BOTH";
        const string close=side>0?"SELL":"BUY";
        const string stop=string(CLIENT_PREFIX)+"s7_1";
        state["pos"]=J::object({{"symbol",sym},{"target",sym},{"side",side},{"entry","12.00"},{"qty","0.5"},
            {"stop",stop},{"stopQty","0.5"},{"positionSide",leg},{"trigger","10.200"},{"stopAlgoId",456}});
        api.rows.push_back(J::object({{"symbol",sym},{"positionSide",leg},{"marginAsset","USDT"},
            {"positionAmt",side>0?"0.5000":"-0.5000"},{"entryPrice","12"},{"markPrice","12.1200"},
            {"unknown","fixture-secret"}}));
        api.algos.push_back(J::object({{"symbol",sym},{"positionSide",leg},{"side",close},
            {"algoId",456},{"clientAlgoId",stop},{"algoStatus","NEW"},{"closePosition",!hedge},
            {"orderType","STOP_MARKET"},{"algoType","CONDITIONAL"},{"workingType","CONTRACT_PRICE"},
            {"triggerPrice","10.20"},{"quantity",hedge?"0.50":"0.00"},{"private","fixture-secret"}}));
    }
    void pending(int side,bool entry,bool triggered=false){
        const string leg=hedge ? (side>0?"LONG":"SHORT"):"BOTH";
        const string cid=string(CLIENT_PREFIX)+(entry?"e7":"x7_1");
        const int dir=entry?side:-side;
        state["pending"]=J::object({{"symbol",sym},{"target",sym},{"kind",entry?"ENTER":"EXIT"},
            {"positionSide",leg},{"qty","0.5"},{"side",dir}});
        if(triggered)state["pending"]["stopOrder"]=789;
        else state["pending"]["cid"]=cid;
        api.receipt=J::object({{"symbol",sym},{"positionSide",leg},{"side",dir>0?"BUY":"SELL"},
            {"orderId",789},{"clientOrderId",triggered?"unused":cid},{"status","FILLED"},
            {"origQty","0.500"},{"private","fixture-secret"}});
    }
    J read(string expected,string reason=""){
        const auto before=state.dump();
        const auto report=hh_observer::inspect(api,state);
        check(!api.unexpected && before==state.dump() && report["readOnly"].flag(),"side effects");
        check(report.dump().find("fixture-secret")==string::npos,"sensitive response");
        check(report["status"].str()==expected && report["manualReview"].flag()==(expected!="FLAT"),
              "unexpected status for "+reason+" "+report.dump());
        if(!reason.empty()){
            bool found=false;
            for(const auto& why:report["reasons"].arr())found|=why.str()==reason;
            check(found,"missing reason "+reason+" "+report.dump());
        }
        return report;
    }
};

void flatChecks(){
    Case f;
    const auto out=f.read("FLAT");
    check(!out["canTrade"].flag() && out["positions"].size()==0 && out["manualReview"].flag()==false &&
          out["protection"].str()=="NOT_REQUIRED" && out["pendingStatus"].str()=="NONE","flat");
    f.api.config["dualSidePosition"]=!hedge;
    f.read("MANUAL_REVIEW","ACCOUNT_MODE");
    f.api.config["dualSidePosition"]=hedge;
    f.state["cleanup"]="abc";
    f.read("MANUAL_REVIEW","CLEANUP_PENDING");
    f.state.erase("cleanup");
    f.api.orders.push_back(J::object({{"symbol",sym},{"key","fixture-secret"}}));
    f.read("MANUAL_REVIEW","OPEN_ORDERS");
    f.api.orders=J::array();
    f.api.algos.push_back(J::object({{"symbol",sym}}));
    f.read("MANUAL_REVIEW","UNATTRIBUTED_ALGOS");
    f.api.algos=J::array();
    f.api.rows.push_back(J::object({{"symbol","BTCUSDT"},{"positionAmt","3"}}));
    check(f.read("FLAT")["positions"].size()==0,"out of scope");
    f.api.rows[0]["symbol"]="zhipuusdt";
    f.read("INCOMPLETE","POSITIONS_UNAVAILABLE");
    f.api.rows=J::array();
    f.state=J();
    f.read("INCOMPLETE","LEDGER_UNAVAILABLE");
    for(auto endpoint:{"/fapi/v1/accountConfig","/fapi/v1/openOrders","/fapi/v1/openAlgoOrders",
                      "/fapi/v3/positionRisk"}){
        Case broken;broken.api.fail=endpoint;
        const auto bad=broken.read("INCOMPLETE");
        check(bad["reasons"].size()==1,"failure not recorded");
        if(broken.api.fail=="/fapi/v3/positionRisk")check(bad["positions"].is_null(),"missing is not zero");
    }
}

void positionChecks(int side){
    Case intact(side);
    const auto report=intact.read("MANUAL_REVIEW","EXPOSURE");
    check(report["protection"].str()=="MATCHED" && report["openAlgoOrders"].i()==1 &&
          report["positions"][0]["markPrice"].str()=="12.12" && report["reasons"].size()==1,"expected protection");
    for(const J& value:{J(""),J("-"),J(".1"),J("1.2.3"),J("1."),J("1e9"),J(0.5),J("fixture-secret")}){
        Case bad= intact;
        bad.api.rows[0]["positionAmt"]=value;
        bad.read("INCOMPLETE","POSITIONS_UNAVAILABLE");
    }
    Case duplicated=intact;
    duplicated.api.rows.push_back(intact.api.rows[0]);
    duplicated.read("INCOMPLETE","POSITIONS_UNAVAILABLE");
    auto same=intact;
    same.api.rows[0]["positionAmt"]=side>0?"0.5000000000000000001":"-0.5000000000000000001";
    const auto conflict=same.read("MANUAL_REVIEW","POSITION_MISMATCH");
    check(conflict["protection"].str()=="CONFLICT","false ownership");
    auto absent=intact;
    absent.api.rows=J::array();
    absent.read("MANUAL_REVIEW","POSITION_MISMATCH");
    absent=intact;
    absent.state["pos"]=J();
    absent.read("MANUAL_REVIEW","UNATTRIBUTED_POSITION");
    Case missing=intact;
    missing.api.algos=J::array();
    check(missing.read("MANUAL_REVIEW","STOP_MISSING")["protection"].str()=="MISSING","missing");
    for(auto field:{"side","workingType","algoStatus","positionSide","orderType","algoType","actualOrderId"}){
        Case wrong=intact;
        wrong.api.algos[0][field]="fixture-secret";
        wrong.read("MANUAL_REVIEW","STOP_CONFLICT");
    }
    for(auto field:{"triggerPrice","quantity","closePosition"}){
        Case wrong=intact;
        wrong.api.algos[0][field]=string(field)=="closePosition"?J(hedge):J("1.11");
        wrong.read("MANUAL_REVIEW","STOP_CONFLICT");
    }
    Case two=intact;
    two.api.algos.push_back(intact.api.algos[0]);
    two.read("MANUAL_REVIEW","STOP_CONFLICT");
    Case changed=intact;
    changed.state["pos"]["quarantined"]=true;
    changed.read("MANUAL_REVIEW","QUARANTINED");
    changed.state["pos"]["stopIntent"]=true;
    changed.read("MANUAL_REVIEW","EXIT_UNSETTLED");
#ifdef HH_LIVE
    Case margin=intact;
    margin.api.margin[0]["marginType"]="CROSSED";
    margin.read("MANUAL_REVIEW","MARGIN_MODE");
    margin.api.fail="/fapi/v1/symbolConfig";
    margin.read("INCOMPLETE","MARGIN_UNAVAILABLE");
    Case id=intact;
    id.api.algos[0]["algoId"]=123;
    id.read("MANUAL_REVIEW","STOP_CONFLICT");
    Case opposite(-side);
    opposite.api.rows.push_back(intact.api.rows[0]);
    check(opposite.read("MANUAL_REVIEW","UNATTRIBUTED_POSITION")["positions"].size()==2,"netted legs");
#endif
}

void pendingChecks(int side){
    for(bool entry:{true,false}){
        Case p(entry?0:side);
        p.pending(side,entry);
        for(auto status:{"FILLED","CANCELED","PARTIALLY_FILLED","NEW","EXPIRED","EXPIRED_IN_MATCH","REJECTED"}){
            p.api.receipt["status"]=status;
            const auto received=p.read("MANUAL_REVIEW","PENDING_RECONCILIATION");
            check(received["pendingStatus"].str()==status,"status not preserved");
        }
        Case unknown=p;
        unknown.api.fail="/fapi/v1/order";
        check(unknown.read("INCOMPLETE","PENDING_UNCONFIRMED")["pendingStatus"].str()=="UNKNOWN","false resolution");
        for(auto field:{"clientOrderId","status","symbol","positionSide","side","origQty"}){
            auto bad=p;bad.api.receipt[field]="fixture-secret";
            bad.read("INCOMPLETE","PENDING_UNCONFIRMED");
        }
        p.state["pending"]["cid"]="fixture-secret";
        const auto before=p.api.lookups;
        p.read("INCOMPLETE","PENDING_UNCONFIRMED");
        check(before==p.api.lookups,"untrusted lookup");
    }
    Case triggered(side);
    triggered.pending(side,false,true);
    triggered.read("MANUAL_REVIEW","PENDING_RECONCILIATION");
    triggered.api.receipt["orderId"]=123;
    triggered.read("INCOMPLETE","PENDING_UNCONFIRMED");
}
}

int main(){
    try{
        flatChecks();
        for(int side:{-1,1}){positionChecks(side);pendingChecks(side);}
        std::cout<<"PASS GET-only observation "<<VENUE<<" "<<STRATEGY_ID
                 <<" exact legs, stops, ambiguous fills, no mutation, no raw replies\n";
    }catch(const std::exception& e){std::cerr<<"FAIL "<<e.what()<<"\n";return 1;}
}
