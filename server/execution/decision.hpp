#pragma once
#include "engine.hpp"
#include "signals.hpp"

// Trading side of the process boundary. This class has no strategy instance,
// child process, RPC wait or plugin callback. It accepts one completed reply.
namespace hh {
inline string positionKey(const J& state){
    const J& p=state["pos"];
    // A stop, partial fill, handover or new position invalidates a pending reply.
    return J::array({state["activation"]["id"],p["id"],p["oid"],p["qty"],p["stop"],
                     state["pending"]["cid"],state["last_trade"]["exitOid"]}).dump();
}

inline J snapshot(const J& state,J prices,T at){
    J pos;
    if(const auto& p=state["pos"];p.is_object()){
        pos=J::object();
        for(auto field:{"symbol","side","qty","entry","opened"})pos[field]=p[field];
    }
    // Whitelist only. In particular no balance, authorization, client IDs,
    // filesystem names, run tokens or previous strategy parameters.
    return J::object({{"as_of_ms",at},{"position",pos},{"prices",std::move(prices)}});
}

inline bool inWindow(T t,T cadence,T now){
    return cadence>=1 && cadence<=DAY && t>0 && t%cadence==0 &&
           now>=t && now-t<std::min<T>(cadence,120);
}

template<class Venue,class Market,class PublicFeed,class RiskService>
struct Decisions {
    Engine<Venue>& engine;
    Market& ws;
    PublicFeed& pub;
    RiskService& risk;
    Venue& api;
    J& s;
    Book& book;
    explicit Decisions(Engine<Venue>& e,Market& m,PublicFeed& f,RiskService& r):
        engine(e),ws(m),pub(f),risk(r),api(e.api),s(e.s),book(e.book){}
    J listing(const string& sym){
        const J list=api.get("/fapi/v1/exchangeInfo");
        check(list["symbols"].is_array()&&list["symbols"].size()>0,"listing unavailable");
        J info;
        for(const J& x:list["symbols"].arr())if(x["symbol"].str()==sym&&x["status"].str()=="TRADING"){
            check(info.is_null(),"ambiguous listing");info=x;
        }
        return info;
    }
    // Only the ABI 1 calendar can produce a plan before its boundary.
    // Never reuse listing data for a different slot or instrument.
    T stagedSlot=0;
    string stagedSymbol;
    J staged;
    void prefetch(const SignalResult& reply){
        if(reply.failed||reply.intent["action"].str("")!="target"||reply.slot*1000<=now_ms())return;
        const auto sym=reply.intent["symbol"].str();
        check(rotation::allows(sym),"TARGET_SCOPE");
        auto info=listing(sym);
        if(info.is_null())return;
        risk.select(sym,reply.slot*1000);
        if(reply.slot*1000-now_ms()>3000)risk.warm();
        staged=std::move(info);stagedSlot=reply.slot;stagedSymbol=sym;
    }
    J legacyQuote(const string& sym,T slot){
        // A new candle is valid only after a trade. Let the stream deliver
        // the first valid print; use a bounded HTTP read on outage or silence.
        auto q=ws.quote(sym,slot);
        if(!q.is_null())return q;
        if(now_ms()-slot*1000<1300&&ws.stats()["connected"].flag())return J();
        auto k=pub.get("/fapi/v1/klines",{{"symbol",sym},{"interval","30m"},
            {"startTime",to_string(slot*1000)},{"endTime",to_string((slot+BAR)*1000-1)},{"limit","1"}});
        check(k.is_array()&&k.size()<=1,"fallback shape");
        if(!k.size())return J();
        const auto& row=k[0];
        check(row.size()>=9&&row[0].i()==slot*1000&&row[6].i()==(slot+BAR)*1000-1&&
              row[8].is_integer()&&row[8].i()>=0,"fallback slot");
        if(!row[8].i())return J();
        check(row[3].num()>0&&row[3].num()<=row[1].num()&&row[1].num()<=row[2].num()
              &&row[3].num()<=row[4].num()&&row[4].num()<=row[2].num(),"fallback price");
        return J::object({{"opening",row[1]},{"recvMs",now_ms()},{"source","REST"}});
    }
    J latest(const string& sym){
        const auto prices=ws.snapshot(now_ms());
        const auto& rec=prices[sym];
        if(rec.is_null())return {};
        check(rec.is_array() && rec.size()==3 && rec[0].num()>0,"MARKET_QUOTE");
        return J::object({{"opening",rec[0]},{"eventMs",rec[1]},{"recvMs",rec[2]},{"source","STREAM"}});
    }
    // The authorization is re-read again by the transport just before send.
    template<class Current>
    string apply(const SignalResult& result,int abi,T cadence,const Current& current){
        auto& e=engine;
        const T t=result.slot;
        check(t==e.t && t>s["done"].i(),"OBSOLETE_SLOT");
        auto permit=[&]{
            return !hh_control::stopping && !paused() && inWindow(t,cadence,now_s()) &&
                   (abi==1 || mono_ms()<result.deadline) &&
#ifdef HH_CONTROL
                   hh_control::running() &&
#endif
                   current();
        };
        if(result.failed)return e.finish("STRATEGY_FAULT","BLOCKED");
        if(!permit() || result.position!=positionKey(s))return e.finish("STALE_SIGNAL","BLOCKED");
        check(!e.pending() && s["cleanup"].is_null(),"ORDER_RECONCILIATION_REQUIRED");
        const J& plan=result.intent;
        const auto action=plan["action"].str();
        check((abi==1||abi==2) && (action=="flat"||action=="hold"||action=="target"),"ACTION");
        s["calculation_ms"]=result.elapsed;
        book.save("SIGNAL",J::object({{"slot",t},{"signal",plan},{"compute_ms",result.elapsed}}));
        if(action=="hold")return e.finish("HOLD");
        if(action=="flat"){
            // Once accepted, a command is never replayed after a crash.
            if(e.hasPosition()){
                e.finish("EXIT_REQUESTED","BLOCKED");
                check(permit(),"STALE_SIGNAL");
                e.close("FLAT",permit);risk.changed();
            }
            return e.finish("FLAT");
        }
        const string sym=plan["symbol"].str();
        check(rotation::allows(sym) && plan["side"].is_integer() &&
              (plan["side"].i()==1 || plan["side"].i()==-1),"TARGET_SCOPE");
        const int side=static_cast<int>(plan["side"].i());
#ifdef HH_LIVE
        check(hh_control::active.params.permits(side),"PARAMS_SIDE");
#endif
        const bool switching=e.hasPosition();
        const bool same=switching && s["pos"]["symbol"].str()==sym;
        const bool holding=same && s["pos"]["side"].i()==side;
        // An ABI 2 target expresses direction only. Do not replace an
        // existing protective stop every time the calculation clock ticks.
        if(holding && abi==2)return e.finish("HOLD");
        if(abi==2&&!result.quoted)return e.finish("NO_PRINT","BLOCKED");
        const bool cached=abi==1 && stagedSlot==t && stagedSymbol==sym && now_s()<=t+1;
        const auto meta=cached?staged:listing(sym);
        if(meta.is_null())return e.finish("UNLISTED","BLOCKED");
        if(!cached)risk.select(sym,t*1000);
        J q;
        if(abi==1){
            do{
                q=legacyQuote(sym,t);
                if(!q.is_null() || now_ms()-t*1000>=1300 || !permit())break;
                delay(5);
            }while(true);
        }else q=latest(sym);
        if(q.is_null())return e.finish("NO_PRINT","BLOCKED");
        if(!permit())return e.finish("STALE_SIGNAL","BLOCKED");
        if(holding){
            auto& p=s["pos"];
            if(p["slot"].i()!=t){
                p["opening"]=q["opening"];p["slot"]=t;p["lastHold"]=t;
                p["holds"]=p["holds"].i(0)+1;
                if(p["firstHold"].is_null())p["firstHold"]=t;
            }
            e.protect();return e.finish("HOLD");
        }
        const auto trigger=now_ms();
        e.finish("DISPATCH","BLOCKED");
        if(switching){
            e.close(same?"REVERSE":"SWITCH",permit);risk.changed();
        }
        check(!e.hasPosition()&&!e.pending()&&s["cleanup"].is_null(),"exposure unknown");
        if(!permit())return e.finish("STALE_SIGNAL","BLOCKED");
#ifdef HH_LIVE
        hh_share::Lock sharedLock;
        check(permit(),"RUN_REVOKED");
#endif
        const auto ready=mono_ms();
#ifdef HH_LIVE
        typename RiskService::Decision prepared;
        try {prepared=risk.prepare(meta,sym,side,false,s);}
        catch(const Risk::Skip& conflict){return e.finish(conflict.what(),"BLOCKED");}
#else
        auto prepared=risk.prepare(meta,sym,side,!switching,s);
#endif
        prepared.order["triggerMs"]=trigger;
        check(permit()&&std::abs(api.offset_ms)<5000&&mono_ms()-ready<1500,"final check");
        e.enter(sym,side,q,prepared.order,[&]{
            if(abi==2){
                if(latest(sym).is_null())return false;
            }else if(!q.contains("source")){
                auto currentPrice=ws.quote(sym,t);
                if(currentPrice.is_null()||currentPrice["opening"].str()!=q["opening"].str())return false;
            }
#ifdef HH_LIVE
            const auto stamp=risk.current();
            if(!stamp.link||!(stamp==prepared.stamp))return false;
#endif
            return permit()&&std::abs(api.offset_ms)<5000&&mono_ms()-ready<1500&&risk.consume(prepared);
        });
        return e.finish("ENTER");
    }
};
} // namespace hh
