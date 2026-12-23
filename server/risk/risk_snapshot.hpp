#pragma once
#include "risk.hpp"

// One complete validation grants a short-lived, single-use entry permit.
// Binance sends deltas, not a full availableBalance on every change. A
// private event immediately revokes the old permit, even on a parse error.
// A reconciliation that races any event must never republish old state.
class RiskSnapshot {
public:
    struct Stamp {
        uint64_t link=0, revision=0;
        bool operator==(const Stamp& x)const{return link==x.link&&revision==x.revision;}
    };
    static constexpr double lifetime=3000;
private:
    mutable std::mutex mu;
    Stamp stamp;
    double began=-1;
    Risk::Batch rows;
    uint64_t changes=0,updates=0,rejected=0;
    std::string last="INIT";
    void retire(const char* why) {
        ++stamp.revision; began=-1; last=why;
    }
public:
    void connect(uint64_t gen){
        std::lock_guard<std::mutex> lk(mu);
        stamp.link=gen;retire("CONNECT");
    }
    void disconnect(uint64_t gen){
        std::lock_guard<std::mutex> lk(mu);
        if(stamp.link==gen){stamp.link=0;retire("DISCONNECT");}
    }
    bool event(uint64_t gen,const J& msg){
        std::lock_guard<std::mutex> lk(mu);
        if(!gen||stamp.link!=gen)return false;
        ++changes;
        // A foreign order, even one far from the market, can change the
        // available margin. Do not infer a clean account from a partial event.
        retire("EVENT");
        if(msg.is_object()&&msg["e"].is_string()){
            auto type=msg["e"].str();
            if(type=="ACCOUNT_UPDATE")last="BALANCE_OR_POSITION";
            if(type=="ORDER_TRADE_UPDATE"||type=="TRADE_LITE")last="ORDER";
            if(type=="ALGO_UPDATE"||type=="CONDITIONAL_ORDER_TRIGGER_REJECT")last="ALGO";
            if(type=="ACCOUNT_CONFIG_UPDATE")last="CONFIG";
        }
        return true;
    }
    Stamp version()const{std::lock_guard<std::mutex> lk(mu);return stamp;}
    void fail(Stamp old){
        std::lock_guard<std::mutex> lk(mu);
        if(old==stamp){++rejected;retire("CHECK_FAILED");}
    }
    bool publish(Stamp old,double start,Risk::Batch state,double now){
        try{Risk::funds(state);}catch(...){fail(old);return false;}
        std::lock_guard<std::mutex> lk(mu);
        if(!old.link||!(old==stamp)||start<began)return false;
        if(now<start||now-start>1500){retire("SLOW_CHECK");return false;}
        if(began<0 || Risk::funds(rows)!=Risk::funds(state))++stamp.revision;
        rows=std::move(state);began=start;last="VERIFIED";++updates;
        return true;
    }
    bool copy(Stamp old,double now,Risk::Batch& dst,double& age)const{
        std::lock_guard<std::mutex> lk(mu);
        if(!old.link||!(old==stamp)||began<0||now<began||now-began>=lifetime)return false;
        dst=rows;age=now-began;return true;
    }
    // Consume once, after the durable intent write, just before POST.
    bool take(Stamp old,double until,double now=-1){
        std::lock_guard<std::mutex> lk(mu);
        if(!(old==stamp)||(now<0?mono_ms():now)>=until)return false;
        retire("USED");return true;
    }
    void invalidate(){std::lock_guard<std::mutex> lk(mu);retire("LOCAL_CHANGE");}
    J stats(double now)const{
        std::lock_guard<std::mutex> lk(mu);
        return J::object({{"accountAgeMs",began<0?J():J(now-began)},{"verified",updates},
            {"events",changes},{"declined",rejected},{"reason",last}});
    }
};
