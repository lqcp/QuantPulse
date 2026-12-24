#pragma once
#include "api.hpp"

// A failed close must never turn into an entry or a stream of market orders.
// Store the deadline in the position ledger. A new bar, reason or restart
// must not reset the time remaining until the next permitted submission.
namespace hh::exit_policy {
inline long long delayMs(long long failures){
    constexpr long long delays[]={5000,10000,20000,40000,80000,120000};
    check(failures>0,"EXIT_RETRY_COUNT");
    return delays[std::min(failures,6LL)-1];
}

inline bool refused(const DemoError& e){
    // Duplicate client IDs can mean the original request already reached
    // the venue. Resolve that exact ID even if the duplicate was rejected.
    if(e.uncertain || e.code==-4116 || e.code==-4111)return false;
    return e.kind=="not_sent" || (e.kind=="rejected" && e.code<0);
}

inline void defer(J& p,long long now){
    const auto count=p["exitFailures"].i(0);
    check(count>=0 && count<LLONG_MAX,"EXIT_RETRY_COUNT");
    p["exitFailures"]=count+1;
    p["nextExitMs"]=now+delayMs(count+1);
}

// Repeated terminal no-fills must not generate unlimited market orders.
// Keep reconciling, and keep the protective stop armed for manual review.
inline constexpr long long maxNoProgress=6;
inline bool exhausted(const J& p){
    return p["exitNoProgress"].i(0)>=maxNoProgress;
}

inline bool waiting(const J& p,long long now){
    return p["nextExitMs"].i(0)>now;
}

// Two fills can share a venue timestamp. Use the immutable entry slot
// in the client ID, never the rounded fill time or a later hold slot.
inline std::string closeId(const J& p){
    const std::string prefix=std::string(CLIENT_PREFIX)+"e";
    const auto entry=p["id"].str();
    check(entry.size()>prefix.size() && entry.rfind(prefix,0)==0 &&
          entry.find_first_not_of("0123456789",prefix.size())==std::string::npos,"EXIT_ENTRY_ID");
    const auto cid=std::string(CLIENT_PREFIX)+"x"+entry.substr(prefix.size())+"_"+p["attempt"].str();
    check(cid.size()<=36,"EXIT_CLIENT_ID");
    return cid;
}

// A replacement on the same slot cannot reuse a canceled stop's client ID.
inline std::string stopId(J& p,bool restoring){
    std::string cid=std::string(CLIENT_PREFIX)+"s"+p["opened"].str()+"_"+p["slot"].str();
    if(restoring){
        const auto seq=p["stopGeneration"].i(0);
        check(seq>=0 && seq<9999999,"STOP_SEQUENCE");
        p["stopGeneration"]=seq+1;
        cid+="_"+p["stopGeneration"].str();
    }
    check(cid.size()<=36,"STOP_CLIENT_ID");
    return cid;
}
} // namespace hh::exit_policy
