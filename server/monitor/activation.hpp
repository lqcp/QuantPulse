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
    check(run.bound(previous),"RUN_PLUGIN_CHANGED");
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
inline void freshActivation(Book& book,const Risk::Batch& data,long long now,const string& legacy={}) {
    auto& s=book.state;
    const auto run=current();
    check(now>=run.issuedAt-5 && now-run.issuedAt<=120,"RUN_EXPIRED");
    check(!resuming(s,run),"RUN_DUPLICATE");
    // A venue snapshot showing no position cannot prove a timed-out POST
    // failed. Only reconciliation of the original intent can clear pending.
    check(s["pending"].is_null(),"PREVIOUS_INTENT_UNRESOLVED");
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
    check(s["done"].i()<=now,"LEDGER_CLOCK");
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
    if(!legacy.empty()){
        check(run.plugin.is_null() && legacy.size()==64 &&
              legacy.find_first_not_of("0123456789abcdef")==string::npos,"LEGACY_RELEASE");
        s["activation"]["legacyRelease"]=legacy;
    }
    if(!run.plugin.is_null()){
        s["activation"]["plugin"]=run.plugin;
        s["done"]=now/run.cadence()*run.cadence();
        s["slot_status"]="INACTIVE";s["reason"]="WAIT_NEXT_SLOT";
    }
#ifdef HH_LIVE
    s["activation"]["params"]=run.params.json();
    s["allocationPnl"]="0";
    s["done"]=now/run.cadence()*run.cadence(); // start at the first full slot after activation
    s["slot_status"]="INACTIVE";s["reason"]="WAIT_NEXT_SLOT";
#endif
    check(running(),"RUN_REVOKED");
    book.save("ACTIVATE",J::object({{"activation",s["activation"]},{"previous",history}}));
}
// ABI 1 predates the signed package field. Pin the installed executable
// on first activation (including the first migration of a legacy ledger).
inline void pinLegacy(Book& book,const string& digest) {
    auto& activation=book.state["activation"];
    check(active.plugin.is_null() && activation["id"].str()==active.id &&
          digest.size()==64 && digest.find_first_not_of("0123456789abcdef")==string::npos,"LEGACY_RELEASE");
    if(activation.contains("legacyRelease")){
        check(activation["legacyRelease"].str()==digest,"RUN_PLUGIN_CHANGED");
        return;
    }
    check(running(),"RUN_REVOKED");
    activation["legacyRelease"]=digest;
    book.save("LEGACY_RELEASE",digest);
}
// A restart may recover only the exact session's existing claims when
// its worker is missing. It may never grant that session to a new package.
inline bool guardOnly(const J& state,const Run& run){
    return resuming(state,run) && (state["pos"].is_object() ||
           state["pending"].is_object() || !state["cleanup"].is_null());
}
inline void activate(Book& book,const string& path,const J& plugin=J(),const string& legacy={}) {
#ifdef HH_LIVE
    hh_share::Lock sharedLock;
#endif
    active=readRun();
    check(active.plugin.dump()==plugin.dump(),"RUN_PLUGIN_CHANGED");
    if(resuming(book.state,active)){
        if(active.plugin.is_null())pinLegacy(book,legacy);
        return;
    }
    check(now_s()-active.issuedAt<=120,"RUN_EXPIRED");
    Risk preflight(path);
    const auto data=preflight.account();
    freshActivation(book,data,now_s(),legacy);
}
} // namespace hh_control
#endif
