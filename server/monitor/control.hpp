#pragma once

#include "common.hpp"
#include "allocation.hpp"
#include "parameters.hpp"
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

// The control worker verifies the phone signature and creates a new, root-owned
// RUN.json for each approved start. The engine never accepts a phone credential,
// URL, symbol selector, leverage setting, or a user-supplied command line.
namespace hh_control {
inline std::atomic<bool> stopping{false};
#ifdef HH_CONTROL
using std::string;
#ifdef HH_LIVE
inline constexpr auto& runSymbol=STRATEGY_ID;
#else
inline constexpr char runSymbol[]="";
#endif
struct Run {
    string id;
    long long issuedAt=0;
    string allocation;
    Params params;
    // Null is reserved for the existing ABI 1 phone protocol.
    J plugin;
    long long cadence() const {return plugin.is_null()?BAR:plugin["cadence"].i();}
    bool bound(const J& activation) const {
        return activation["plugin"].dump()==plugin.dump();
    }
    bool sameSession(const Run& other) const {
        return !id.empty() && id==other.id && issuedAt==other.issuedAt && params==other.params &&
               plugin.dump()==other.plugin.dump();
    }
};
inline Run active;
inline bool decimal(const string& value) {
    const auto point=value.find('.');
    return !value.empty() && value.size()<=48 &&
        value.find_first_not_of("0123456789.")==string::npos &&
        (point==string::npos || (point>0 && point+1<value.size() &&
             value.size()-point-1<=8 && value.rfind('.')==point)) &&
        value.find_first_not_of("0.")!=string::npos;
}
inline Run parse(const string& bytes,const string& expected=runSymbol) {
    const J j=J::parse(bytes);
    check(j.is_object() && j["run"].is_bool() && j["run"].flag() &&
          j["id"].is_string() && j["issuedAt"].is_integer(), "RUN_FIELDS");
    Run r{j["id"].str(),j["issuedAt"].i(),"",{}};
    check(r.issuedAt>0 && r.issuedAt<=now_s()+5 && !r.id.empty() && r.id.size()<=96 &&
          r.id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")==string::npos,
          "RUN_ID");
#ifdef HH_LIVE
    check(j.size()==6+j.contains("plugin") && j["symbol"].is_string() && j["symbol"].str()==expected &&
          j["notional"].is_string() && decimal(j["notional"].str()),"RUN_CAP");
    r.allocation=j["notional"].str();
    r.params=Params::from(j["params"],expected);
#else
    check(j.size()==3+j.contains("plugin"),"RUN_DEMO_FIELDS");
#endif
    if(j.contains("plugin")){
        const auto& pin=j["plugin"];
        check(pin.is_object() && pin.size()==4 && pin["id"].is_string() &&
              pin["version"].is_string() && pin["digest"].is_string() &&
              pin["cadence"].is_integer() && pin["cadence"].i()>=1 &&
              pin["cadence"].i()<=DAY,"PLUGIN_FIELDS");
        const auto id=pin["id"].str(),version=pin["version"].str(),hash=pin["digest"].str();
        check(!id.empty() && id.size()<=48 && id.front()>='a' && id.front()<='z' &&
              id.find_first_not_of("abcdefghijklmnopqrstuvwxyz0123456789_-")==string::npos &&
              !version.empty() && version.size()<=64 &&
              std::isalnum(static_cast<unsigned char>(version[0])) &&
              version.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-")==string::npos &&
              hash.size()==64 && hash.find_first_not_of("0123456789abcdef")==string::npos &&
              r.params.tune.empty() && r.params.days==60 && r.params.samples==1 &&
              r.params.score==0 && r.params.side=="both", "PLUGIN_PIN");
        r.plugin=pin;
    }
    return r;
}
inline Run readRun(bool retry=true,const string& base=ROOT,const string& expected=runSymbol) {
    struct stat st{};
    check(!stopping.load(std::memory_order_relaxed) &&
          ::lstat((base+"/PAUSE_ENTRIES").c_str(),&st)<0 && errno==ENOENT,"RUN_STOP");
    const string path=base+"/RUN.json";
    struct Handle {int fd; ~Handle(){if(fd>=0)::close(fd);}} h{
        ::open(path.c_str(),O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK)};
    check(h.fd>=0 && ::fstat(h.fd,&st)==0 && S_ISREG(st.st_mode) &&
          st.st_nlink==1 && (st.st_mode&0027)==0 && st.st_size>0 && st.st_size<=2048,
          "RUN_UNSAFE");
#ifdef HH_OFFLINE_TEST
    check(st.st_uid==geteuid(),"RUN_TEST_OWNER");
#else
    check(st.st_uid==0,"RUN_OWNER");
#endif
    char raw[2049];
    const auto n=::read(h.fd,raw,sizeof(raw));
    check(n==st.st_size,"RUN_READ");
    const auto run=parse(string(raw,static_cast<size_t>(n)),expected);
    struct stat after{};
    check(::lstat(path.c_str(),&after)==0 && !stopping.load(std::memory_order_relaxed), "RUN_REVOKED");
    // A cap edit installs a new inode atomically, without changing activation.
    if(after.st_dev!=st.st_dev || after.st_ino!=st.st_ino) {
        check(retry,"RUN_REVOKED");
        return readRun(false,base,expected);
    }
    return run;
}
inline Run current() {
    auto r=readRun();
    check(active.sameSession(r),"RUN_CHANGED");
    return r;
}
inline bool running() noexcept {
    try{ (void)current(); return true; }
    catch(...){ stopping.store(true,std::memory_order_relaxed);return false; }
}
#ifdef HH_LIVE
// Apply usage to the assigned strategy capital, never to external deposits.
// Floor before any exchange rounding, even at the largest supported balance.
inline string usable(const string& capital,const Params& p) {
    check(p.valid(),"PARAMS_RANGE");
    auto amount=hh_funds::units(capital);
    check(amount>0,"ALLOCATION_EXHAUSTED");
    const auto limited=static_cast<long long>(static_cast<__int128>(amount)*p.usage/100);
    check(limited>0,"USAGE_EXHAUSTED");
    return hh_funds::cash(limited);
}
inline string capital(const Run& run,const J& state) {
    check(run.bound(state["activation"]) && Params::from(state["activation"]["params"])==run.params &&
          state["activation"]["id"].str()==run.id && state["activation"]["issuedAt"].i()==run.issuedAt &&
          state["allocationPnl"].is_string() && state["venue"].str()==VENUE && state["symbol"].str()==STRATEGY_ID,
          "ALLOCATION_IDENTITY");
    auto units=hh_funds::add(hh_funds::units(run.allocation),hh_funds::units(state["allocationPnl"].str()));
    check(units>0,"ALLOCATION_EXHAUSTED");
    return hh_funds::cash(units);
}
#endif
inline bool entryAllowed(const J& plan,const J& state) noexcept {
    try{
        const auto run=current();
        if(!run.bound(state["activation"]))return false;
#ifdef HH_LIVE
        return plan["target"].is_string() && rotation::allows(plan["target"].str()) &&
               plan["activationId"].str()==run.id && plan["symbol"].str()==plan["target"].str() &&
               plan["allocation"].is_string() && plan["allocation"].str()==run.allocation &&
               plan["strategyCapital"].is_string() && plan["strategyCapital"].str()==capital(run,state) &&
               Params::from(plan["params"])==run.params &&
               plan["side"].is_integer() && run.params.permits(plan["side"].i()) &&
               plan["positionSide"].str()==hh_funds::hedgeLeg(plan["side"].i()) &&
               plan["budget"].num()>0 &&
               plan["budget"].num()<=J(usable(plan["strategyCapital"].str(),run.params)).num();
#else
        (void)plan;
        return true;
#endif
    }catch(...){return false;}
}
#endif
}
