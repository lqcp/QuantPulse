#pragma once
#include "api.hpp"
#include "book.hpp"
#include "exit_policy.hpp"
#include "projection.hpp"
#include "sizing.hpp"
#ifdef HH_LIVE
#include "risk.hpp"
#endif
namespace hh {
using std::string;
using std::to_string;
using T=long long;
using Money=long double;
inline const string O="/fapi/v1/order", A="/fapi/v1/algoOrder";
inline string dir(int d){check(d==1||d==-1,"direction");return d==1?"BUY":"SELL";}
inline void delay(int n){std::this_thread::sleep_for(std::chrono::milliseconds(n));}
inline bool near(Money a,Money b){return fabsl(a-b)<1e-11L;}
inline bool truth(const J& x){return x.is_bool()?x.flag():(x.is_string()&&x.str()=="true");}
inline bool paused(){return std::filesystem::exists(ROOT+"/PAUSE");}
template<class Venue>
struct Engine {
    Book& book; Venue& api; J& s; T t=0;
    Engine(Book& b,Venue& a):book(b),api(a),s(b.state){}
    bool hasPosition()const{return s["pos"].is_object();}
    bool pending()const{return s["pending"].is_object();}
    void wallet(Money w){
        check(std::isfinite(w),"invalid wallet");
        s["wallet"]=fmt(w);
        if(w>0&&s["initial"].num(0)==0)s["initial"]=fmt(w);
    }
    Money balance(){
        auto bals=api.get("/fapi/v3/balance");
        for(const J& row:bals.arr())if(row["asset"].str()=="USDT"){
            wallet(row["balance"].num());return row["availableBalance"].num();}
        throw std::runtime_error("missing USDT balance");
    }
#ifdef HH_LIVE
    static bool assigned(const J& intent) {
        return intent["symbol"].is_string() && rotation::allows(intent["symbol"].str()) &&
               intent["target"].str()==intent["symbol"].str() &&
               intent["activationId"].str()==hh_control::active.id;
    }
#endif
    bool owned(const J& p){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
        auto rows=api.get("/fapi/v3/positionRisk");
        bool found=false;
#ifdef HH_LIVE
        using D=sizing_detail::Decimal;
        check(assigned(p) && p["id"].str().rfind(string(CLIENT_PREFIX)+"e",0)==0 &&
              p["oid"].i()>0 && (p["side"].i()==1||p["side"].i()==-1),"LEDGER_IDENTITY");
        const auto leg=hh_funds::hedgeLeg(p["side"].i());
        check(p["positionSide"].str()==leg,"LEDGER_LEG");
        auto other=verifiedSibling(p["symbol"].str());
        found=hh_share::positions(rows,p["symbol"].str(),p,other,p["registering"].flag(false));
#else
        for(const J& r:rows.arr())if(r["symbol"].str()==p["symbol"].str()&&r["positionAmt"].num()!=0){
            if(found||r["positionSide"].str()!="BOTH"||!near(r["positionAmt"].num(),p["qty"].num()*p["side"].i())
                    ||fabsl(r["entryPrice"].num()-p["entry"].num())>p["tick"].num())return false;
            found=true;
        }
#endif
        return found;
    }
    bool flatSymbol(const string& sym){
        auto rows=api.get("/fapi/v3/positionRisk");
#ifdef HH_LIVE
        check(rotation::allows(sym),"LEDGER_IDENTITY");
        // Our fills may be complete while the sibling still owns quantity.
        return hh_share::positions(rows,sym,J(),hh_share::sibling(sym));
#else
        for(const J& r:rows.arr())if(r["symbol"].str()==sym&&r["positionAmt"].num()!=0)return false;
#endif
        return true;
    }
#ifdef HH_LIVE
    // Persist an ownership loss. A later matching quantity must never
    // silently re-enable automation on a different person's position.
    void quarantine(){
        auto& p=s["pos"];
        if(!p["quarantined"].flag(false)){
            p["quarantined"]=true;
            book.save("MANUAL_REVIEW",p["id"]);
        }
        // Preserve existing venue protection. No order or cancellation is
        // permitted until the operator resolves an unexplained discrepancy.
        throw std::runtime_error("POSITION_REVIEW_REQUIRED");
    }
    J verifiedSibling(const string& symbol){
        try{return hh_share::sibling(symbol);}
        catch(const std::exception& ex){
            const string why=ex.what();
            // A known in-flight peer intent is a temporary block. Loss of
            // attribution (a revoked peer or changed ledger) is sticky.
            if(why!="SIBLING_PENDING" && why!="SIBLING_CLEANUP" &&
               hasPosition() && !pending() && hh_control::running())quarantine();
            throw;
        }
    }
    void noExternalOrders(const J& p){
        check(assigned(p),"LEDGER_IDENTITY");
        const auto symbol=p["symbol"].str();
        const auto peer=verifiedSibling(symbol);
        int others=0,own=0;
        for(auto path:{"/fapi/v1/openOrders","/fapi/v1/openAlgoOrders"}){
            const auto orders=api.get(path,{{"symbol",symbol}});
            check(orders.is_array(),"INVALID_ORDER_ARRAY");
            for(const J& row:orders.arr())if(Risk::target(row,symbol)){
                if(string(path)=="/fapi/v1/openAlgoOrders"){
                    if(p["stopAlgoId"].is_integer() &&
                       row["algoId"].i(0)==p["stopAlgoId"].i() && validStop(p,row) && ++own==1)continue;
                    if(hh_share::matchesStop(peer,row) && ++others==1)continue;
                }
                quarantine();
            }
        }
        check(others==int(peer.is_object()),"SIBLING_STOP_CHANGED");
    }
#endif
    void confirm(const J& p){
#ifdef HH_LIVE
        if(p["quarantined"].flag(false))quarantine();
#endif
        for(int wait:{0,180,400,900}){
            if(wait)delay(wait);
            try{if(owned(p))return;}
            catch(const DemoError& e){if(e.kind!="network"&&e.kind!="timeout"&&e.kind!="server")throw;}
        }
#ifdef HH_LIVE
        // Never infer ownership or remove protection on a transport error.
        // Flat may reflect a stop fill in transit; let watch() reconcile it.
        if(!owned(p)){
            if(!p["stop"].is_null()){
                const J stop=api.get(A,{{"clientAlgoId",p["stop"].str()}});
                const auto status=stop["algoStatus"].str();
                if(status=="TRIGGERING"||status=="TRIGGERED"||(!stop["actualOrderId"].str("").empty() && stop["actualOrderId"].i()>0))
                    throw std::runtime_error("STOP_IN_PROGRESS");
            }
            quarantine();
        }
#endif
        throw std::runtime_error("position ownership mismatch");
    }
    FillTotals fills(const string& sym,T oid,Money qty){
        auto rows=api.get("/fapi/v1/userTrades",{{"symbol",sym},{"orderId",to_string(oid)},{"limit","1000"}});
        return book.fills(rows,sym,oid,qty);
    }
    void fee(){
        J& p=s["pos"];
        if(p["entryFee"].is_null()){
            auto totals=fills(p["symbol"].str(),p["oid"].i(),p["qty"].num());
            p["entryFee"]=fmt(totals.usdt);
            J record=J::object({{"oid",p["oid"]},{"fee",p["entryFee"]}});
#ifdef HH_LIVE
            p["entryFeeBNB"]=hh_funds::cash(totals.bnb);
            record["feeBNB"]=p["entryFeeBNB"];
#endif
            book.save("ENTRY_FEE",record);
        }
    }
    bool listedStop(const string& cid){
        auto open=api.get("/fapi/v1/openAlgoOrders");
        for(auto& x:open.arr())if(x["clientAlgoId"].str("")==cid)return true;
        return false;
    }
    void cancel(const string& cid){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
#ifdef HH_CONTROL
        check(hh_control::running(),"RUN_REVOKED");
#endif
        check(cid.rfind((string(CLIENT_PREFIX)+"s"),0)==0,"foreign stop");
#ifdef HH_LIVE
        const J& owner=hasPosition()?s["pos"]:s["last_trade"];
        check(owner["stop"].str("")==cid && owner["stopAlgoId"].is_integer() &&
              validStop(owner,api.get(A,{{"clientAlgoId",cid}})),"STOP_OWNER");
        check(hh_control::running(),"RUN_REVOKED");
#endif
        api.del(A,{{"clientAlgoId",cid}});
        check(!listedStop(cid),"stop remains open");
#ifdef HH_LIVE
        const auto after=api.get(A,{{"clientAlgoId",cid}});
        check(terminalCancellation(owner,after),"STOP_CANCEL_UNCONFIRMED");
#endif
    }
#ifdef HH_LIVE
    bool terminalCancellation(const J& p,const J& order){
        return order["algoStatus"].str()=="CANCELED" && stopIdentity(p,order) &&
               (order["actualOrderId"].is_null() || order["actualOrderId"].str().empty() ||
                order["actualOrderId"].str()=="0");
    }
#endif
    void cleanup(){
        string cid=s["cleanup"].str("");
        if(cid.empty())return;
        if(listedStop(cid))cancel(cid);
        s.erase("cleanup");book.save("STOP_CLEARED",cid);
    }
    bool validStop(const J& p,const J& a){
        return a["algoStatus"].str("")=="NEW"&&stopIdentity(p,a);
    }
    bool stopIdentity(const J& p,const J& a){
        return a["symbol"].str()==p["symbol"].str()&&
          a["clientAlgoId"].str()==p["stop"].str()&&a["side"].str()==dir(-p["side"].i())&&
#ifdef HH_LIVE
          assigned(p) && p["positionSide"].str()==hh_funds::hedgeLeg(p["side"].i()) &&
          a["positionSide"].str()==p["positionSide"].str() &&
          a["orderType"].str()=="STOP_MARKET" && a["algoType"].str()=="CONDITIONAL" &&
          a["algoId"].is_integer() && a["algoId"].i()>0 && a["algoId"].i()==p["stopAlgoId"].i() &&
          ((a["closePosition"].is_bool()&&!a["closePosition"].flag())||
             (a["closePosition"].is_string()&&a["closePosition"].str()=="false")) &&
          sizing_detail::Decimal::field(a["quantity"]).str()==sizing_detail::Decimal::field(p["stopQty"]).str() &&
#else
          a["orderType"].str()=="STOP_MARKET"&&truth(a["closePosition"])&&
#endif
          a["workingType"].str()=="CONTRACT_PRICE"&&near(a["triggerPrice"].num(),p["trigger"].num());
    }
    static void clearStop(J& p){
        for(auto field:{"stop","stopAlgoId","stopQty","stopIntent","closing","replacing"})p.erase(field);
    }
    void exitAlert(const string& kind,int code=0){
        auto& p=s["pos"];
        const auto& previous=p["exitAlert"];
        if(previous.is_object() && previous["kind"].str()==kind &&
           previous["attempt"].i()==p["attempt"].i(0) && previous["code"].i()==code)return;
        auto alert=J::object({{"kind",kind},{"code",code},{"atMs",now_ms()},
            {"symbol",p["symbol"]},{"attempt",p["attempt"].i(0)},{"ledgerQty",p["qty"]},
            {"pending",pending()},{"nextExitMs",pending()?J():p["nextExitMs"]}});
        if(pending()){
            auto& job=s["pending"];
            alert["order"]=job["stopOrder"].is_null()?job["cid"]:job["stopOrder"];
        }
        p["exitAlert"]=alert;
        std::cerr<<"EXIT_ALERT "<<alert.dump()<<std::endl;
        book.save("EXIT_ALERT",alert);
    }
    void restoreProtection(){
        auto& p=s["pos"];
        if(pending() || !p["stop"].is_null() || p["quarantined"].flag(false))return;
        try{
            protect(true);
        }catch(const DemoError& e){
            p["nextGuardMs"]=now_ms()+30000;
            exitAlert("EXIT_PROTECTION_UNCONFIRMED",e.code);
        }catch(const std::exception&){
            p["nextGuardMs"]=now_ms()+30000;
            exitAlert("EXIT_PROTECTION_UNCONFIRMED");
        }
    }
    void guardConfirmed(J& p){
        p.erase("nextGuardMs");
        const J& alert=p["exitAlert"];
        if(alert.is_object() && alert["kind"].str()=="EXIT_PROTECTION_UNCONFIRMED")
            exitAlert("EXIT_PROTECTION_RECOVERED");
    }
    // Only for a definitive rejection or a terminal order with verified
    // fills. Save the reduced quantity and retry deadline together before
    // attempting to re-arm the remaining leg.
    void deferExit(const J& job,const string& event,const J& data,int code=0){
        auto& p=s["pos"];
        if(!job["stopOrder"].is_null())clearStop(p);
        p["forceExit"]=job["reason"];
        const auto failures=p["exitNoProgress"].i(0);
        check(failures>=0 && failures<LLONG_MAX,"EXIT_ATTEMPTS");
        p["exitNoProgress"]=event=="PARTIAL_EXIT"?0LL:failures+1;
        exit_policy::defer(p,now_ms());
        if(exit_policy::exhausted(p))p.erase("nextExitMs");
        s.erase("pending");
        book.save(event,data);
        exitAlert(exit_policy::exhausted(p)?"EXIT_MANUAL_REVIEW":
                  code==-4131?"EXIT_PRICE_FILTER":event,code);
        restoreProtection();
    }
    void protect(bool restoring=false){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
#ifdef HH_CONTROL
        check(hh_control::running(),"RUN_REVOKED");
#endif
        check(!pending(),"ORDER_RECONCILIATION_REQUIRED");
        auto& p=s["pos"];
#ifdef HH_LIVE
        noExternalOrders(p);
#endif
        confirm(p);
#ifdef HH_LIVE
        if(p["registering"].flag(false)){
            p.erase("registering");
            book.save("LEG_CONFIRMED",p["id"]);
        }
#endif
        if(!restoring && p["notional"].num()>p["budget"].num()+1e-10L){
            close("CAP");throw std::runtime_error("slippage cap");
        }
        try{
#ifdef HH_LIVE
            // Preserve the approved stop on the filled position across a crash,
            // partial fill or hold. Do not read a new activation for an old leg.
            const auto settings=hh_control::Params::from(p["params"]);
            check(settings==hh_control::active.params,"STOP_PARAMS");
            const int stop=settings.stop;
#else
            constexpr int stop=hh_control::baselineStop;
#endif
            string trigger=stop_price(p["opening"].num(),p["side"].i(),p["tick"].num(),stop);
            if(restoring && !p["trigger"].is_null())trigger=p["trigger"].str();
            string old=p["stop"].str("");
            if(!old.empty()){
                if(near(p["trigger"].num(),J(trigger).num())){
                    check(validStop(p,api.get(A,{{"clientAlgoId",old}})),"stop verification");return;
                }
                p["replacing"]=true;book.save("STOP_REPLACE",old);cancel(old);
            }
            string cid=exit_policy::stopId(p,restoring);
#ifdef HH_LIVE
            // A failed preflight is not an ambiguous POST. Do not create
            // an order intent until the ownership check has succeeded.
            confirm(p);
            p.erase("stopAlgoId");p["stopQty"]=p["qty"];p["stopIntent"]=true;
#endif
            p["stop"]=cid;p["trigger"]=trigger;book.save("PROTECT",J::object({{"cid",cid},{"price",trigger}}));
#ifdef HH_CONTROL
            check(hh_control::running(),"RUN_REVOKED");
#endif
#ifdef HH_LIVE
            // A close-all trigger would cover future same-symbol manual fills.
            // Only protect our confirmed quantity and bind the exchange ID.
            book.save("STOP_INTENT",cid);
            J reply;
            try{
                reply=api.post(A,{{"clientAlgoId",cid},{"symbol",p["symbol"].str()},{"side",dir(-p["side"].i())},
                    {"positionSide",p["positionSide"].str()},{"type","STOP_MARKET"},{"algoType","CONDITIONAL"},
                    {"triggerPrice",trigger},{"workingType","CONTRACT_PRICE"},
                    {"quantity",p["stopQty"].str()}});
            }catch(const DemoError& e){
                if(exit_policy::refused(e)){
                    clearStop(p);
                    p["forceExit"]=p["forceExit"].str("STOP_UNAVAILABLE");
                    book.save("STOP_REJECTED",e.code);
                }
                throw;
            }
            check(reply["algoId"].is_integer() && reply["algoId"].i()>0 &&
                  reply["clientAlgoId"].str()==cid && reply["symbol"].str()==p["symbol"].str() &&
                  reply["positionSide"].str()==p["positionSide"].str() &&
                  reply["side"].str()==dir(-p["side"].i()),"STOP_IDENTITY");
            p["stopAlgoId"]=reply["algoId"];p.erase("stopIntent");book.save("STOP_ID",reply["algoId"]);
#else
            try{
                api.post(A,{{"clientAlgoId",cid},{"symbol",p["symbol"].str()},{"side",dir(-p["side"].i())},
                    {"positionSide","BOTH"},{"type","STOP_MARKET"},{"algoType","CONDITIONAL"},
                    {"triggerPrice",trigger},{"workingType","CONTRACT_PRICE"},{"closePosition","true"}});
            }catch(const DemoError& e){
                // A rejected protective order has no working exchange ID.
                // Keep ambiguous IDs for lookup, never duplicate that stop.
                if(exit_policy::refused(e)){
                    clearStop(p);
                    p["forceExit"]=p["forceExit"].str("STOP_UNAVAILABLE");
                    book.save("STOP_REJECTED",e.code);
                }else{
                    exitAlert("EXIT_PROTECTION_UNCONFIRMED",e.code);
                }
                throw;
            }
#endif
            bool ok=false;
            for(int wait:{0,350,850}){
                if(wait)delay(wait);
                try{ok=validStop(p,api.get(A,{{"clientAlgoId",cid}}));break;}
                catch(const DemoError& e){if(e.code!=-2013)throw;}
            }
            check(ok,"stop unavailable");p.erase("replacing");
            if(restoring)guardConfirmed(p);
            book.save("PROTECTED",cid);
        }catch(...){
            if(restoring)throw; // Never recursively submit another market order.
            if(p["stopIntent"].flag(false)){
                p["forceExit"]="STOP_UNAVAILABLE";
                exitAlert("EXIT_PROTECTION_UNCONFIRMED");
                throw;
            }
            close("STOP_UNAVAILABLE");throw;
        }
    }
    void closed(J job,const J& executed,Money price,T when,T oid){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
        auto& p=s["pos"];string sym=p["symbol"].str();
        using Decimal=sizing_detail::Decimal;
        auto remaining=Decimal::field(p["qty"])-Decimal::field(executed);
        auto qty=executed.num();
        fee();
        auto totals=fills(sym,oid,qty);
        Money cost=totals.usdt,gross=totals.realized,total=qty*price;
        if(!remaining.zero()){
            if(p["partials"].is_null())p["partials"]=J::array();
            J part=J::object({{"oid",oid},{"qty",fmt(qty)},{"total",fmt(total)},
                    {"fee",fmt(cost)},{"gross",fmt(gross)}});
#ifdef HH_LIVE
            part["feeBNB"]=hh_funds::cash(totals.bnb);
#endif
            p["partials"].push_back(part);
            p["qty"]=remaining.str();
            deferExit(job,"PARTIAL_EXIT",p);
            throw std::runtime_error("PARTIAL_EXIT");
        }
        check(flatSymbol(sym),"exit mismatch");
        if(p["partials"].is_array())for(const auto& r:p["partials"].arr()){
            total+=r["total"].num();qty+=r["qty"].num();cost+=r["fee"].num();gross+=r["gross"].num();
        }
        Money net=gross-cost-p["entryFee"].num();
        balance();J last=p;
        last["qty"]=fmt(qty);last["closed"]=when;last["exit"]=fmt(total/qty);last["exitQty"]=fmt(qty);
        last["exitNotional"]=fmt(total);last["exitFee"]=fmt(cost);last["gross"]=fmt(gross);
#ifdef HH_LIVE
        hh_funds::Settlement settlement(sym);
        auto attach=[&](T order,Money amount,bool start) {
            settlement.order(book.cashFills(sym,order),order,amount,(start?1:-1)*p["side"].i(),start);
        };
        attach(p["oid"].i(),qty,true);
        if(p["partials"].is_array())for(const auto& part:p["partials"].arr())
            attach(part["oid"].i(),part["qty"].num(),false);
        attach(oid,p["qty"].num(),false);
        auto funding=settlement.funding(api,p["nextFundingTime"].i(),p["side"].i());
        auto netUnits=hh_funds::add(hh_funds::add(settlement.gross,-settlement.fees),funding);
        auto cumulative=hh_funds::add(hh_funds::units(s["allocationPnl"].str()),netUnits);
        auto after=hh_funds::add(hh_funds::units(p["navBefore"].str()),netUnits);
        net=J(hh_funds::cash(netUnits)).num();
        last["funding"]=hh_funds::cash(funding);
        last["gross"]=hh_funds::cash(settlement.gross);
        last["notional"]=hh_funds::cash(settlement.entryQuote);
        last["exitNotional"]=hh_funds::cash(settlement.exitQuote);
        last["entryFee"]=hh_funds::cash(settlement.entryFees);
        last["exitFee"]=hh_funds::cash(settlement.exitFees);
        // Derive these from original fills even for partial exits or restart.
        last["entryFeeBNB"]=hh_funds::cash(settlement.entryFeesBNB);
        last["exitFeeBNB"]=hh_funds::cash(settlement.exitFeesBNB);
#endif
        last["net"]=fmt(net);last["returnPct"]=fmt(100*net/p["navBefore"].num());
        last["reason"]=job["reason"];last["navAfter"]=s["wallet"];last["exitOid"]=oid;
#ifdef HH_LIVE
        last["net"]=hh_funds::cash(netUnits);
        last["navAfter"]=hh_funds::cash(after);
        s["allocationPnl"]=hh_funds::cash(cumulative);
#endif
        s["last_trade"]=last;s["cleanup"]=p["stop"];s["pos"]=J();
        s["reason"]=job["reason"];s.erase("pending");book.save("EXIT",last);cleanup();
    }
    void settle(J o){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
        J job=s["pending"];T oid=o["orderId"].i();bool entering=job["kind"].str()=="ENTER";
        bool stop=!job["stopOrder"].is_null();
        check(oid>0&&o["symbol"].str()==job["symbol"].str()&&o["side"].str()==dir(job["side"].i())&&
#ifdef HH_LIVE
          assigned(job) && o["positionSide"].str()==job["positionSide"].str() &&
          job["positionSide"].str()==hh_funds::hedgeLeg((entering?1:-1)*job["side"].i()) &&
          (entering || (assigned(s["pos"]) && job["symbol"].str()==s["pos"]["symbol"].str() &&
                        job["positionSide"].str()==s["pos"]["positionSide"].str())) &&
#else
          o["positionSide"].str()=="BOTH"&&
#endif
          (stop?oid==job["stopOrder"].i():o["clientOrderId"].str()==job["cid"].str()),"order identity");
        static const std::set<string> terminal={"FILLED","EXPIRED","EXPIRED_IN_MATCH","CANCELED","REJECTED"};
        check(terminal.count(o["status"].str()),"order still pending");
        Money qty=o["executedQty"].num();
        if(entering){
            using D=sizing_detail::Decimal;
            const auto intent=D::field(job["qty"]);
            const auto executed=D::field(o["executedQty"],true);
            check(D::field(o["origQty"]).str()==intent.str() && !(intent<executed) &&
                  (o["status"].str()!="FILLED" || executed.str()==intent.str()) &&
                  (o["status"].str()!="REJECTED" || executed.zero()),"ENTRY_RECEIPT_MISMATCH");
        }
#ifdef HH_LIVE
        if(!entering){
            using D=sizing_detail::Decimal;
            check(D::field(o["origQty"]).str()==D::field(job["qty"]).str() &&
                  D::field(job["qty"]).str()==D::field(s["pos"]["qty"]).str() &&
                  (o["status"].str()!="FILLED" || qty>0),"EXIT_RECEIPT_MISMATCH");
        }
#endif
        if(qty==0){
            if(!entering){
                deferExit(job,stop?"STOP_NOT_FILLED":"EXIT_NO_FILL",oid);
                throw std::runtime_error("EXIT_NO_FILL");
            }
            s.erase("pending");
            finish("NO_FILL","BLOCKED");
            book.save("NO_FILL",oid);throw std::runtime_error("no fill");
        }
        Money price=o["avgPrice"].num();T when=o["updateTime"].i()/1000;
        check(qty>0&&qty<=job["qty"].num()+1e-11L&&price>0&&when>0,"bad fill");
        if(!entering){closed(job,o["executedQty"],price,when,oid);return;}
        J p=J::object({{"id",job["cid"]},{"oid",oid},{"symbol",job["symbol"]},{"side",job["side"]},
            {"opened",when},{"entry",fmt(price)},{"qty",fmt(qty)},{"notional",fmt(price*qty)},
            {"entryFee",J()},{"navBefore",job["wallet"]},{"holds",0},{"slot",job["t"]},{"tick",job["tick"]},
            {"opening",fmt(price)},{"publicOpen",job["reference"]},{"budget",job["budget"]}});
#ifdef HH_LIVE
        p["entry"]=sizing_detail::Decimal::field(o["avgPrice"]).str();
        p["qty"]=sizing_detail::Decimal::field(o["executedQty"]).str();
        p["target"]=job["target"];p["activationId"]=job["activationId"];
        p["positionSide"]=job["positionSide"];
        p["nextFundingTime"]=job["nextFundingTime"];
        p["navBefore"]=job["strategyCapital"];
        p["principal"]=job["allocation"];
        p["params"]=job["params"];
        p["registering"]=true;
#endif
        s["pos"]=p;s["done"]=std::max(s["done"].i(0),job["t"].i());s["reason"]="ENTER";s["slot_status"]=SUCCESS;
        s.erase("pending");book.save("ENTRY",p);
        protect();fee();
    }
    J lookup(const J& job){
#ifdef HH_LIVE
        check(assigned(job),"LOOKUP_IDENTITY");
#endif
        Params p={{"symbol",job["symbol"].str()}};
        if(!job["stopOrder"].is_null())p["orderId"]=job["stopOrder"].str();
        else p["origClientOrderId"]=job["cid"].str();
        return api.get(O,p);
    }
    void submit(J job,const std::function<bool()>& authorize={}){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
#ifdef HH_CONTROL
        check(hh_control::running(),"RUN_REVOKED");
#endif
        check(!pending(),"pending order");
        bool opening=job["kind"].str()=="ENTER";
#ifdef HH_LIVE
        hh_funds::AllocationLock allocationGuard(opening);
#endif
        check(opening!=hasPosition(),"local position");
        Params params={{"symbol",job["symbol"].str()},{"side",dir(job["side"].i())},
             {"quantity",job["qty"].str()},{"type","MARKET"},
             {"newClientOrderId",job["cid"].str()},{"newOrderRespType","RESULT"}};
#ifdef HH_LIVE
        const auto leg=hh_funds::hedgeLeg((opening?1:-1)*job["side"].i());
        if(opening){
            check(job["positionSide"].str()==leg,"ENTRY_LEG");
            check(!s["pos"].is_object() && !s["pending"].is_object(),"EXISTING_POSITION");
        }
        else {
            const auto& p=s["pos"];
            check(assigned(p) && job["kind"].str()=="EXIT" && p["positionSide"].str()==leg &&
                  p["side"].i()==-job["side"].i() && p["symbol"].str()==job["symbol"].str() &&
                  p["qty"].str()==job["qty"].str()&&!p["quarantined"].flag(false),"EXIT_LEG");
            job["target"]=p["target"];job["activationId"]=p["activationId"];
            job["positionSide"]=leg;
        }
        params["positionSide"]=leg;
#else
        params["positionSide"]="BOTH";
        if(!opening)params["reduceOnly"]="true";
#endif
#ifdef HH_CONTROL
        if(opening)check(bool(authorize) && hh_control::entryAllowed(job,s),"RUN_ENTRY");
#endif
        if(opening)check(!paused()&&now_s()>=t&&now_s()-t<=120,"entry deadline");
        s["pending"]=job;book.save("INTENT",job);
        J result;
        auto sent=now_ms();double toc=mono_ms();
        try{
            if(opening&&authorize){
                result=api.guardedOrder(params,[&]{
                    bool allowed=!paused()&&now_s()>=t&&now_s()-t<=120&&authorize();
#ifdef HH_CONTROL
                    allowed=allowed&&hh_control::entryAllowed(job,s);
#endif
                    return allowed;
                });
            }else result=api.post(O,params);
        }
        catch(const DemoError& e){
            if(!opening){
                if(exit_policy::refused(e)){
                    deferExit(job,"EXIT_REJECTED",J::object({{"cid",job["cid"]},{"code",e.code}}),e.code);
                }else{
                    // Persist the original ID and let watch() issue GET only.
                    // Do not sleep while holding the cross-strategy lock.
                    book.save("AMBIGUOUS",job["cid"]);
                }
                throw;
            }
            if(e.kind=="not_sent"&&!e.uncertain){
                s.erase("pending");book.save("NOT_SENT",job["cid"]);
                throw std::runtime_error("entry state changed before POST");
            }
            if(!exit_policy::refused(e)){
                // Unknown transport outcome or duplicate ID. Release account
                // locks, keep the intent and resolve only the original ID.
                book.save("AMBIGUOUS",job["cid"]);
            }else if(e.kind=="rejected"&&e.code<0){
                s.erase("pending");
                if(opening)finish("REJECTED","BLOCKED");
                book.save("REJECTED",J::object({{"cid",job["cid"]},{"code",e.code}}));
            }
            throw;
        }
        auto recv=now_ms();
        J receipt=J::object({{"cid",job["cid"]},{"oid",result["orderId"]},{"status",result["status"]},
            {"elapsed_ms",mono_ms()-toc},{"since_slot_ms",recv-job["t"].i()*1000},
            {"sendMs",sent},{"receivedMs",recv},{"venueUpdateMs",result["updateTime"]}});
        if(opening){
            for(const auto& k:{"riskSource","accountAgeMs","markAgeMs","bookAgeMs","localRiskMs"})
                if(job.contains(k))receipt[k]=job[k];
            if(job["triggerMs"].is_number())receipt["fromTriggerMs"]=recv-job["triggerMs"].i();
            receipt["riskMs"]=job["elapsedMs"];receipt["quote"]=job["quote"];
            if(job["quote"]["recvMs"].is_number())receipt["fromQuoteMs"]=recv-job["quote"]["recvMs"].i();
            if(job["quote"]["eventMs"].is_number())receipt["fromEventMs"]=recv-job["quote"]["eventMs"].i();
        }
        book.save("RECEIPT",receipt);settle(result);
    }
    void close(string reason,const std::function<bool()>& authorized={}){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
#ifdef HH_CONTROL
        check(hh_control::running(),"RUN_REVOKED");
#endif
        check(!pending() && hasPosition(),"ORDER_RECONCILIATION_REQUIRED");
        J& p=s["pos"];
        if(exit_policy::exhausted(p) || exit_policy::waiting(p,now_ms())){
            // A crash may have interrupted the re-arm after deferExit().
            if(p["stop"].is_null() && p["nextGuardMs"].i(0)<=now_ms())
                restoreProtection();
            if(exit_policy::exhausted(p)){
                if(!p["stop"].is_null())exitAlert("EXIT_MANUAL_REVIEW",p["exitAlert"]["code"].i(0));
                throw std::runtime_error("EXIT_MANUAL_REVIEW");
            }
            throw std::runtime_error("EXIT_BACKOFF");
        }
#ifdef HH_LIVE
        noExternalOrders(p);
#endif
        confirm(p);
        if(authorized)check(authorized(),"STALE_EXIT");
#ifdef HH_LIVE
        // When the venue holds the other strategy's quantity too, a stop
        // racing a second close can consume that quantity. Never submit the
        // discretionary exit until the exact stop is terminal and unfilled.
        const auto stop=p["stop"].str("");
        if(!stop.empty()){
            auto current=api.get(A,{{"clientAlgoId",stop}});
            if(validStop(p,current)){
                // Once the original protection has been cancelled, finish
                // the already committed exit or restore protection.
                if(authorized)check(authorized(),"STALE_EXIT");
                p["closing"]=true;p["forceExit"]=reason;
                book.save("CANCEL_FOR_EXIT",stop);
                cancel(stop);
            }else if(!(p["closing"].flag(false) || p["replacing"].flag(false)) ||
                     !terminalCancellation(p,current)){
                throw std::runtime_error("STOP_NOT_CANCELED");
            }
            clearStop(p);
            book.save("CANCELED_FOR_EXIT",stop);
            try{
                noExternalOrders(p);
                confirm(p);
            }catch(...){
                exitAlert("EXIT_PROTECTION_UNCONFIRMED");
                throw;
            }
        }
#endif
        p["attempt"]=p["attempt"].i(0)+1;p["forceExit"]=reason;
        if(reason=="STOP_UNAVAILABLE"||reason=="CAP")finish(reason,"BLOCKED");
        try{
            submit(J::object({{"kind","EXIT"},{"cid",exit_policy::closeId(p)},
                {"t",t},{"symbol",p["symbol"]},{"side",-p["side"].i()},{"qty",p["qty"]},{"reason",reason}}));
        }catch(...){
            if(pending())exitAlert("EXIT_RECONCILIATION_REQUIRED");
            throw;
        }
    }
    void reconcile(){
        try{settle(lookup(s["pending"]));}
        catch(...){
            if(pending() && s["pending"]["kind"].str()=="EXIT")exitAlert("EXIT_RECONCILIATION_REQUIRED");
            throw;
        }
    }
    void watch(){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
#ifdef HH_CONTROL
        check(hh_control::running(),"RUN_REVOKED");
#endif
        if(pending())reconcile();
        cleanup();
        if(!hasPosition())return;
        auto& p=s["pos"];string cid=p["stop"].str("");
#ifdef HH_LIVE
        if(p["quarantined"].flag(false))quarantine();
#endif
        if(!cid.empty()){
            J a;
            try{a=api.get(A,{{"clientAlgoId",cid}});}
            catch(const DemoError& e){if(e.code!=-2013&&e.code!=-2011)throw;a=J::object({{"algoStatus","UNKNOWN"}});}
#ifdef HH_LIVE
            if(p["stopIntent"].flag(false)){
                // Recover a lost protective POST response, but never bind a
                // stop by client ID alone. Verify leg, type, qty and trigger.
                if(a["algoStatus"].str("")=="UNKNOWN"){
                    exitAlert("EXIT_PROTECTION_UNCONFIRMED");
                    throw std::runtime_error("STOP_RECONCILIATION_REQUIRED");
                }
                J candidate=p;candidate["stopAlgoId"]=a["algoId"];
                if(!stopIdentity(candidate,a))quarantine();
                p["stopAlgoId"]=a["algoId"];p.erase("stopIntent");
                book.save("STOP_ID_RECOVERED",a["algoId"]);
            }
#endif
            string actual=a["actualOrderId"].str("");
            if(!actual.empty()&&J(actual).i()>0){
                check(a["symbol"].str()==p["symbol"].str()&&a["clientAlgoId"].str()==cid,"stop identity");
#ifdef HH_LIVE
                check(stopIdentity(p,a),"STOP_IDENTITY");
#endif
                s["pending"]=J::object({{"kind","EXIT"},{"reason","STOP"},{"symbol",p["symbol"]},
                    {"side",-p["side"].i()},{"stopOrder",J(actual).i()},{"qty",p["qty"]},{"t",t}});
#ifdef HH_LIVE
                s["pending"]["target"]=p["target"];s["pending"]["activationId"]=p["activationId"];
                s["pending"]["positionSide"]=p["positionSide"];
#endif
                book.save("STOP_HIT",actual);reconcile();return;
            }
            check(a["algoStatus"].str()!="TRIGGERING"&&a["algoStatus"].str()!="TRIGGERED","stop processing");
#ifdef HH_LIVE
            noExternalOrders(p);
#endif
            confirm(p);
#ifdef HH_LIVE
            if(!p["replacing"].flag(false) && !p["closing"].flag(false) && !validStop(p,a))quarantine();
#endif
            if(p["replacing"].flag(false)||!validStop(p,a)){
                close("STOP_UNAVAILABLE");throw std::runtime_error("stop unavailable");
            }
            guardConfirmed(p);
        }else if(p["forceExit"].is_null())protect();
        if(!p["forceExit"].is_null()){close(p["forceExit"].str());throw std::runtime_error("exit recovered");}
        // The strategy clock has no authority over an existing leg. A stale
        // slot, missing plugin or late callback must never manufacture an exit.
        if(!paused())fee();
    }
    void enter(const string& sym,int side,const J& quote,J prep,const std::function<bool()>& authorize={}){
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
#endif
#ifdef HH_LIVE
        check(assigned(prep) && sym==prep["symbol"].str() && hh_control::entryAllowed(prep,s),"RUN_ENTRY");
#endif
        wallet(prep["wallet"].num());
        check(!hasPosition()&&!pending()&&s["cleanup"].is_null(),"unsettled");
        check(prep["budget"].num()<=s["wallet"].num()&&prep["budget"].num()>0&&prep["qty"].num()>0,"budget");
        prep["kind"]="ENTER";prep["t"]=t;prep["cid"]=(string(CLIENT_PREFIX)+"e")+to_string(t);
        prep["symbol"]=sym;prep["side"]=side;prep["reference"]=quote["opening"];prep["quote"]=quote;
        submit(prep,authorize);
    }
    string finish(const string& why,const string& status=SUCCESS){
        s["done"]=std::max(t,s["done"].i(0));s["reason"]=why;s["slot_status"]=status;
        book.save("SLOT",J::object({{"slot",t},{"why",why},{"status",status}}));return status;
    }
};
}
