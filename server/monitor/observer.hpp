#pragma once
#include "common.hpp"

// A point-in-time report for an idle route. Never call Engine::watch, adopt
// fills, edit a book or touch an order here, even if the venue looks flat.
// Deliberately only depends on common types and a GET-only capability.
namespace hh_observer {
using std::string;

namespace detail {
#ifdef HH_LIVE
constexpr bool hedge=true;
#else
constexpr bool hedge=false;
#endif

inline string leg(int side) { return hedge ? (side>0?"LONG":"SHORT") : "BOTH"; }

inline int direction(const J& record){
    const auto& value=record["side"];
    check(value.is_integer() && (value.i()==1 || value.i()==-1),"direction");
    return int(value.i());
}

inline bool isFlag(const J& v,bool expected){
    return v.is_bool()?v.flag()==expected:v.is_string() && v.str()==(expected?"true":"false");
}

// Preserve decimal precision for position, order and trigger comparisons.
// Only constrained numerical text and allow-listed symbols leave the observer.
inline string decimal(const J& field,bool signedAmount=false){
    check(field.is_string() && field.size() && field.size()<=64,"decimal");
    auto s=field.str();
    const bool negative=s.front()=='-';
    if(negative)s.erase(0,1);
    const auto dot=s.find('.');
    check(!s.empty() && s.find_first_not_of("0123456789.")==string::npos &&
          (dot==string::npos || (dot>0 && dot+1<s.size() && s.rfind('.')==dot)),"decimal");
    if(dot!=string::npos){
        while(s.back()=='0')s.pop_back();
        if(s.back()=='.')s.pop_back();
    }
    auto start=s.find_first_not_of('0');
    if(start==string::npos){
        check(signedAmount,"zero");
        return "0";
    }
    check(!negative || signedAmount,"negative");
    s.erase(0,start-(s[start]=='.'));
    return negative?"-"+s:s;
}

inline bool scoped(const J& row){
    const auto& sym=row["symbol"];
    check(sym.is_string() && sym.size()>0 && sym.size()<=96 &&
          sym.str().find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")==string::npos,"symbol");
    return rotation::allows(sym.str());
}

inline bool clientId(const J& value,const char* kind){
    if(!value.is_string())return false;
    const auto id=value.str(),prefix=string(CLIENT_PREFIX)+kind;
    return id.size()>prefix.size() && id.size()<=36 && id.rfind(prefix,0)==0 &&
           id.find_first_not_of("0123456789_",prefix.size())==string::npos;
}

inline bool matchesStop(const J& p,const J& order){
    const int side=direction(p);
    if(!clientId(p["stop"],"s") || order["clientAlgoId"].str()!=p["stop"].str() ||
       order["symbol"].str()!=p["symbol"].str() || order["side"].str()!=(side>0?"SELL":"BUY") ||
       order["positionSide"].str()!=leg(side) || order["orderType"].str()!="STOP_MARKET" ||
       order["algoType"].str()!="CONDITIONAL" || order["algoStatus"].str()!="NEW" ||
       order["workingType"].str()!="CONTRACT_PRICE" || !isFlag(order["closePosition"],!hedge) ||
       decimal(order["triggerPrice"])!=decimal(p["trigger"]) ||
       !order["algoId"].is_integer() || order["algoId"].i()<=0 ||
       (order["actualOrderId"].str("")!="" && order["actualOrderId"].str()!="0"))return false;
    if(!hedge)return order["quantity"].is_null() || decimal(order["quantity"],true)=="0";
    return p["stopAlgoId"].is_integer() && order["algoId"].i()==p["stopAlgoId"].i() &&
           decimal(order["quantity"])==decimal(p["qty"]) && decimal(p["qty"])==decimal(p["stopQty"]);
}

template<class Api>
inline string pendingStatus(Api& api,const J& request){
    check(scoped(request),"symbol");
    const auto symbol=request["symbol"].str();
    const bool entry=request["kind"].str()=="ENTER";
    check(entry || request["kind"].str()=="EXIT","order kind");
    const int side=direction(request);
    const string expected=leg(entry?side:-side);
    if(hedge)check(request["positionSide"].str()==expected && request["target"].str()==symbol,"leg");
    const bool fromStop=!request["stopOrder"].is_null();
    Params args{{"symbol",symbol}};
    if(fromStop){
        check(!entry && request["stopOrder"].is_integer() && request["stopOrder"].i()>0,"stop");
        args["orderId"]=request["stopOrder"].str();
    }else{
        check(clientId(request["cid"],entry?"e":"x"),"id");
        args["origClientOrderId"]=request["cid"].str();
    }
    const J order=api.get("/fapi/v1/order",args);
    check(order["orderId"].is_integer() && order["orderId"].i()>0 &&
          (fromStop ? order["orderId"].i()==request["stopOrder"].i()
                    : order["clientOrderId"].str()==request["cid"].str()) &&
          order["symbol"].str()==symbol && order["side"].str()==(side>0?"BUY":"SELL") &&
          order["positionSide"].str()==expected &&
          decimal(order["origQty"])==decimal(request["qty"]),"receipt");
    static const std::set<string> statuses={"NEW","PARTIALLY_FILLED","FILLED","CANCELED",
                                            "EXPIRED","EXPIRED_IN_MATCH","REJECTED"};
    const string status=order["status"].str();
    check(statuses.count(status),"status");
    return status;
}

inline J positions(const J& rows){
    std::set<std::pair<string,string>> seen;
    J result=J::array();
    for(const auto& row:rows.arr()){
        if(!scoped(row))continue;
        const auto symbol=row["symbol"].str(), side=row["positionSide"].str();
        const auto amount=decimal(row["positionAmt"],true);
        check(seen.emplace(symbol,side).second && (hedge?(side=="LONG" || side=="SHORT"):side=="BOTH"),"leg");
        if(amount=="0")continue;
        check((!hedge || (side=="SHORT")== (amount.front()=='-')) &&
              row["marginAsset"].str()=="USDT","position");
        result.push_back(J::object({{"symbol",symbol},{"positionSide",side},{"positionAmt",amount},
            {"entryPrice",decimal(row["entryPrice"])},{"markPrice",decimal(row["markPrice"])}}));
    }
    return result;
}

inline bool positionMatches(const J& p,const J& rows){
    const int side=direction(p);
    const auto amount=(side<0?"-":"")+decimal(p["qty"]);
    if(hedge && (p["positionSide"].str()!=leg(side) || p["target"].str()!=p["symbol"].str()))return false;
    // A merged position may legitimately differ. Without a peer ledger we must
    // request review rather than claim that this route owns the whole leg.
    for(const auto& row:rows.arr()){
        if(row["symbol"].str()==p["symbol"].str() && row["positionSide"].str()==leg(side))
            return row["positionAmt"].str()==amount && row["entryPrice"].str()==decimal(p["entry"]);
    }
    return false;
}
} // namespace detail

template<class Api>
J inspect(Api& api,const J& state){
    using namespace detail;
    J out=J::object({{"at",now_s()},{"readOnly",true},{"venue",VENUE},
        {"status","INCOMPLETE"},{"manualReview",true},{"reasons",J::array()},
        {"positions",J()},{"openOrders",J()},{"openAlgoOrders",J()},
        {"pendingStatus","UNKNOWN"},{"protection","UNVERIFIED"}});
    const auto review=[&](const char* reason){out["reasons"].push_back(reason);};
    const char* stage="POSITIONS_UNAVAILABLE";
    try{
        // Query the venue even if there is no trustworthy local position.
        // Never pass through exception text, raw replies or arbitrary IDs.
        Params scope;
#ifdef QP_SINGLE
        scope["symbol"]=TRADE_SYMBOL;
#endif
        const auto rows=positions(api.get("/fapi/v3/positionRisk",scope));
        out["positions"]=rows;
        if(rows.size())review("EXPOSURE");
        stage="ORDERS_UNAVAILABLE";
        const auto orders=api.get("/fapi/v1/openOrders",scope);
        const auto count=std::count_if(orders.arr().begin(),orders.arr().end(),scoped);
        out["openOrders"]=count;
        if(count)review("OPEN_ORDERS");
        stage="ALGOS_UNAVAILABLE";
        const auto algos=api.get("/fapi/v1/openAlgoOrders",scope);
        const auto guards=std::count_if(algos.arr().begin(),algos.arr().end(),scoped);
        out["openAlgoOrders"]=guards;
        stage="ACCOUNT_UNAVAILABLE";
        const auto config=api.get("/fapi/v1/accountConfig");
        check(config["canTrade"].is_bool() && config["dualSidePosition"].is_bool() &&
              config["multiAssetsMargin"].is_bool(),"account");
        out["canTrade"]=config["canTrade"];
        if(config["dualSidePosition"].flag()!=hedge || config["multiAssetsMargin"].flag())review("ACCOUNT_MODE");
        stage="LEDGER_UNAVAILABLE";
        check(state.is_object() && state.contains("pos") && state["venue"].str(VENUE)==VENUE,"ledger");
#ifdef HH_LIVE
        check(state["symbol"].str()==STRATEGY_ID && state["venue"].str()==VENUE,"route");
#endif
        if(!state["cleanup"].str("").empty())review("CLEANUP_PENDING");
        const auto& p=state["pos"];
        if(p.is_null()){
            if(rows.size())review("UNATTRIBUTED_POSITION");
            else out["protection"]="NOT_REQUIRED";
            if(guards)review("UNATTRIBUTED_ALGOS");
        }else{
            check(scoped(p),"symbol");
            const bool aligned=positionMatches(p,rows);
            if(!aligned)review("POSITION_MISMATCH");
            if(rows.size()>size_t(aligned))review("UNATTRIBUTED_POSITION");
            if(p["quarantined"].flag(false))review("QUARANTINED");
            if(p["stopIntent"].flag(false) || p["replacing"].flag(false) ||
               p["closing"].flag(false) || !p["forceExit"].is_null())review("EXIT_UNSETTLED");
            stage="STOP_UNVERIFIED";
            int linked=0, valid=0;
            for(const auto& order:algos.arr()){
                if(!scoped(order) || p["stop"].is_null() ||
                   order["clientAlgoId"].str("")!=p["stop"].str())continue;
                ++linked;
                if(matchesStop(p,order))++valid;
            }
            if(guards!=linked)review("UNATTRIBUTED_ALGOS");
            if(!linked){out["protection"]="MISSING";review("STOP_MISSING");}
            else if(!aligned || linked!=1 || valid!=1){out["protection"]="CONFLICT";review("STOP_CONFLICT");}
            else out["protection"]="MATCHED";
#ifdef HH_LIVE
            stage="MARGIN_UNAVAILABLE";
            const auto settings=api.get("/fapi/v1/symbolConfig",{{"symbol",p["symbol"].str()}});
            check(settings.is_array() && settings.size()==1 &&
                  settings[0]["symbol"].str()==p["symbol"].str(),"margin");
            if(settings[0]["marginType"].str()!="ISOLATED" ||
               !isFlag(settings[0]["isAutoAddMargin"],false))review("MARGIN_MODE");
#endif
        }
        if(state["pending"].is_null())out["pendingStatus"]="NONE";
        else{
            stage="PENDING_UNCONFIRMED";
            review("PENDING_RECONCILIATION");
            out["pendingStatus"]=pendingStatus(api,state["pending"]);
        }
        const bool manual=out["reasons"].size()!=0;
        out["manualReview"]=manual;
        out["status"]=manual?"MANUAL_REVIEW":"FLAT";
    }catch(...){
        review(stage);
    }
    return out;
}
} // namespace hh_observer
