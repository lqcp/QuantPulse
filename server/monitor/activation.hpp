#pragma once
#include "control.hpp"
#include "risk.hpp"
#include "book.hpp"

#ifdef HH_CONTROL
namespace hh_control {
inline bool resuming(const J& state,const Run& run) {
#ifdef HH_LIVE
    check(state["venue"].str("")==VENUE && state["symbol"].str("")==STRATEGY_ID,
          "LIVE_LEDGER_IDENTITY");
#else
    check(state["venue"].str(VENUE)==VENUE,"DEMO_LEDGER_IDENTITY");
#endif
    const J& previous=state["activation"];
    if(previous.is_null() || previous["id"].str("")!=run.id)return false;
    check(previous["issuedAt"].i()==run.issuedAt,"RUN_REUSED");
#ifdef HH_LIVE
    check(Params::from(previous["params"])==run.params,"RUN_PARAMS_CHANGED");
    for(const auto* name:{"pos","pending"}){
        const auto& job=state[name];
        if(job.is_null() || (std::string(name)=="pending" && job["kind"].str()=="EXIT"))continue;
        check(Params::from(job["params"])==run.params && job["side"].is_integer() &&
              run.params.permits(job["side"].i()),"RESUME_PARAMS");
    }
#endif
#ifdef HH_LIVE
    // Only resume the exact symbol and activation written to the durable
    // intent. A newly ranked winner is never used to reconcile older fills.
    for(const auto* field:{"pos","pending"}){
        const auto& row=state[field];
        if(row.is_null())continue;
        check(row.is_object() && row["activationId"].str()==run.id &&
              rotation::allows(row["symbol"].str()) && row["symbol"].str()==row["target"].str(),
              "RESUME_SYMBOL");
    }
    if(state["pos"].is_object()&&state["pending"].is_object())
        check(state["pos"]["symbol"].str()==state["pending"]["symbol"].str() &&
              state["pending"]["kind"].str()=="EXIT","RESUME_EXIT");
#endif
    return true;
}
inline void freshActivation(Book& book,const Risk::Batch& data,long long now) {
    auto& s=book.state;
    const auto run=current();
    check(now>=run.issuedAt-5 && now-run.issuedAt<=120,"RUN_EXPIRED");
    check(!resuming(s,run),"RUN_DUPLICATE");
#ifdef HH_LIVE
    const auto money=Risk::funds(data,FUNDS_SYMBOL);
#else
    const auto money=Risk::funds(data);
#endif
#ifdef HH_LIVE
    // Fresh starts never take ownership of an old leg or ambiguous request.
    for(const auto* field:{"pos","pending"}){
        const auto& row=s[field];
        if(row.is_null())continue;
        check(row.is_object()&&rotation::allows(row["symbol"].str()) &&
              row["symbol"].str()==row["target"].str(),"HANDOVER_SYMBOL");
        (void)Risk::funds(data,row["symbol"].str());
    }
#endif
    check(s["done"].i()<=now/BAR*BAR,"LEDGER_CLOCK");
    // A stop hands control over to the user. Never try to settle an old
    // intent by submitting another order or cancel its old protective stop.
    J history=J::object();
    for(const auto* key: {"activation","pending","pos","cleanup"}) {
        if(!s[key].is_null())history[key]=s[key];
    }
    if(s["pos"].is_object()){
        s["handedOver"]=s["pos"];
        s["handedOver"]["reason"]="HANDOVER";
    }
    s["pos"]=J();s.erase("pending");s.erase("cleanup");
    s["venue"]=VENUE;
    s["wallet"]=fmt(money.first);
    if(s["initial"].num(0)==0)s["initial"]=s["wallet"];
    s["activation"]=J::object({{"id",run.id},{"issuedAt",run.issuedAt}});
#ifdef HH_LIVE
    s["activation"]["params"]=run.params.json();
    s["allocationPnl"]="0";
    s["done"]=now/BAR*BAR; // start at the first full slot after activation
    s["slot_status"]="INACTIVE";s["reason"]="WAIT_NEXT_SLOT";
#endif
    check(running(),"RUN_REVOKED");
    book.save("ACTIVATE",J::object({{"activation",s["activation"]},{"previous",history}}));
}
inline void activate(Book& book,const string& path) {
#ifdef HH_LIVE
    hh_share::Lock sharedLock;
#endif
    active=readRun();
    if(resuming(book.state,active))return; // crash recovery for this approval only
    check(now_s()-active.issuedAt<=120,"RUN_EXPIRED");
    Risk preflight(path);
    const auto data=preflight.account();
    freshActivation(book,data,now_s());
}
} // namespace hh_control
#endif
