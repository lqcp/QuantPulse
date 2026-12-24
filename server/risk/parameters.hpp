#pragma once
#include "common.hpp"

// Integers preserve the exact settings approved by the phone. Stop and score
// are in tenths of a percentage point. Usage is in whole percentage points.
namespace hh_control {
inline constexpr bool rotationBaseline=std::string_view(STRATEGY_ID)=="ROTATE236";
inline constexpr int baselineStop=rotationBaseline ? 25 : 30;

// Static host configuration is a startup guard only. Older rotation installs
// contain 0.03. Accept that exact JSON value without copying it to a plan.
// Live orders always use the explicit stop in the approved run.
inline bool validBaselineStop(const J& value) {
    if constexpr(rotationBaseline) {
        // JSON decimals are read as doubles by J::convert.
        return value.is_number() && (value.num()==baselineStop/1000.0 || value.num()==0.03);
    }
    return fabsl(value.num()-baselineStop/1000.L)<1e-12L;
}

struct Params {
    int days=60, samples=1, score=0, stop=baselineStop, usage=100;
    std::string side="both";
    // Empty internally denotes a legacy six-field plan. An explicit empty
    // tune is invalid and must not silently fall back to legacy behavior.
    std::string tune="";

    // Z + Beijing weekdays (Monday first) + HK day type + 48 half-hours.
    bool zhipuTune() const {
        if(tune.size()!=57 || tune[0]!='Z' || days!=60 || samples!=1 || score!=0) return false;
        const auto weekdays=tune.substr(1,7);
        if(weekdays.find_first_not_of("01")!=std::string::npos ||
           weekdays.find('1')==std::string::npos ||
           (tune[8]!='T' && tune[8]!='H' && tune[8]!='A') ||
           (tune[8]=='T' && weekdays.find('1')>=5)) return false;
        if(tune.find_first_not_of("0LS",9)!=std::string::npos) return false;
        return (permits(1) && tune.find('L',9)!=std::string::npos) ||
               (permits(-1) && tune.find('S',9)!=std::string::npos);
    }
    // R + Beijing weekdays + markets (US/HK/CN/KR) + product + 48 half-hours.
    bool rotationTune() const {
        if(tune.size()!=61 || tune[0]!='R' || tune.find_first_not_of("01",1)<12 ||
           tune.find('1',1)>=8 || tune.find('1',8)>=12 ||
           (tune[12]!='A' && tune[12]!='N' && tune[12]!='L') ||
           tune.find_first_not_of("0BLS",13)!=std::string::npos) return false;
        return tune.find('B',13)!=std::string::npos ||
               (permits(1) && tune.find('L',13)!=std::string::npos) ||
               (permits(-1) && tune.find('S',13)!=std::string::npos);
    }
    // When the two strategies share the same contract, each one audits the
    // other's activation and position against the *other* strategy's rules.
    static std::string_view owner() {
#ifdef HH_LIVE
        return STRATEGY_ID;
#else
        return {};
#endif
    }
    bool validFor(std::string_view strategy) const {
        return days>=30 && days<=90 && samples>=1 && samples<=90 &&
               score>=0 && score<=50 && stop>=1 && stop<=100 && usage>=1 && usage<=100 &&
               (side=="both" || side=="long" || side=="short") &&
               (tune.empty() || (strategy=="ZHIPUUSDT" && zhipuTune()) ||
                                (strategy=="ROTATE236" && rotationTune()));
    }
    bool valid() const { return validFor(owner()); }
    bool permits(long long direction) const {
        return (direction==1 || direction==-1) &&
               (side=="both" || side==(direction==1 ? "long" : "short"));
    }
    bool operator==(const Params& other) const {
        return days==other.days && samples==other.samples && score==other.score &&
               stop==other.stop && usage==other.usage && side==other.side && tune==other.tune;
    }
    static Params from(const J& doc,std::string_view strategy=owner()) {
        const bool extended=doc.contains("tune");
        check(doc.is_object() && doc.size()==(extended?7u:6u) && doc["side"].is_string(),"PARAMS_FIELDS");
        auto integer=[&](const char* name){
            const J& field=doc[name];
            check(field.is_integer() && field.i()>=0 && field.i()<=100,"PARAMS_INT");
            return static_cast<int>(field.i());
        };
        Params p{integer("days"),integer("samples"),integer("score"),integer("stop"),
                 integer("usage"),doc["side"].str()};
        if(extended){
            check(doc["tune"].is_string() && doc["tune"].size()>0,"PARAMS_TUNE");
            p.tune=doc["tune"].str();
        }
        check(p.validFor(strategy),"PARAMS_RANGE");
        return p;
    }
    J json() const {
        check(valid(),"PARAMS_RANGE");
        auto out=J::object({{"days",days},{"samples",samples},{"score",score},
                            {"stop",stop},{"usage",usage},{"side",side}});
        if(!tune.empty()) out["tune"]=tune;
        return out;
    }
};
}
