#pragma once
#include "common.hpp"
#include "market_reader.hpp"
#ifndef HH_LIVE
#error This schedule is for the single-contract ZHIPUUSDT engine only
#endif
#include "parameters.hpp"

// One Beijing half-hour decision per slot. The signed run can override the
// baseline timetable. The history cache remains solely a live feed guard.
class Rank {
    using T = long long;
    static constexpr T daySeconds = 86400, bar = 1800, beijing = 28800;
    static constexpr int slots = 48;
    static constexpr auto scheduleVersion = "zhipu-fixed-20261222-v1";
    std::array<int,slots> sides{};
    std::set<T> holidays;
    T firstDay, lastDay, splitDay = -1;
    hh_control::Params params;

    static void requireRank(bool ok, const char* error) {
        if (!ok) throw std::runtime_error(error);
    }
    static int digits(const std::string& s, int at, int n) {
        int result=0;
        for (int j=at; j<at+n; ++j) {
            requireRank(s.at(j)>='0' && s.at(j)<='9',"invalid calendar digit");
            result=result*10+s[j]-'0';
        }
        return result;
    }
    static int hh(const std::string& s) {
        requireRank(s.size()==5 && s[2]==':',"invalid baseline slot");
        int h=digits(s,0,2), m=digits(s,3,2);
        requireRank((m==0 || m==30) && h*60+m<=1440,"invalid half-hour slot");
        return h*2+m/30;
    }
    static T parseDate(const std::string& s) {
        requireRank(s.size()==10 && s[4]=='-' && s[7]=='-',"invalid calendar date");
        int y=digits(s,0,4), m=digits(s,5,2), d=digits(s,8,2);
        requireRank(y>=2007 && y<=2200,"unsupported exchange year");
        std::tm v{};
        v.tm_year=y-1900; v.tm_mon=m-1; v.tm_mday=d;
        T t=timegm(&v);
        requireRank(v.tm_year==y-1900 && v.tm_mon==m-1 && v.tm_mday==d,"invalid calendar date");
        return t/daySeconds;
    }
    static T midnightBJ(T t) { return t-(t+beijing)%daySeconds; }
    static int slotBJ(T t) { return int((t+beijing)%daySeconds/bar); }

    int sideAt(T t) const {
        requireRank(t>=0 && t<=std::numeric_limits<T>::max()-daySeconds,"invalid timestamp");
        const T d=(t+beijing)/daySeconds;
        requireRank(firstDay<=d && d<=lastDay,"exchange calendar expired");
        if (d==splitDay || (t+bar+beijing)/daySeconds==splitDay) return 0;
        const int weekday=int((d+3)%7);
        const bool trading=weekday<5 && !holidays.count(d);
        const auto& tune=params.tune;
        const int k=slotBJ(t);
        int side=sides[k];
        if(tune.empty()){
            if(!trading) return 0;
        }else{
            if(tune[1+weekday]!='1' || (tune[8]=='T' && !trading) ||
               (tune[8]=='H' && trading)) return 0;
            const char choice=tune[9+k];
            side=choice=='L' ? 1 : choice=='S' ? -1 : 0;
        }
        return params.permits(side) ? side : 0;
    }
    J signal(int side) const {
        if(!side) return J();
        return J::object({{"symbol",TRADE_SYMBOL},{"side",side},{"market","HK"},
                          {"schedule",params.tune.empty()?scheduleVersion:params.tune}});
    }

public:
    std::vector<std::string> symbols;
    Rank() {
        const J cfg=readjson("strategies/baseline.json");
        requireRank(cfg.size()==5 && cfg["version"].str()==scheduleVersion &&
                    cfg["symbol"].str()==TRADE_SYMBOL && cfg["calendar"].str()=="HK" &&
                    cfg["timezone"].str()=="Asia/Shanghai" && cfg["windows"].is_array() &&
                    cfg["windows"].size()==3,"unrecognized fixed schedule");
        int previousEnd=0;
        for (const auto& w:cfg["windows"].arr()) {
            const int start=hh(w["start"].str()), end=hh(w["end"].str());
            const auto label=w["side"].str();
            requireRank(w.size()==3 && start>=previousEnd && end>start &&
                        (label=="long" || label=="short"), "invalid fixed window");
            std::fill(sides.begin()+start,sides.begin()+end,label=="long" ? 1 : -1);
            previousEnd=end;
        }
        // A changed time or direction requires a separately confirmed timetable.
        for(int k=0;k<slots;++k){
            const int agreed=(k==16 ? 1 : ((k>=19 && k<22) || k==26 ? -1 : 0));
            requireRank(sides[k]==agreed,"schedule differs from mobile confirmation");
        }
        const J cal=readjson("holidays.json");
        firstDay=parseDate(cal["from"].str());
        lastDay=parseDate(cal["through"].str());
        requireRank(firstDay<=lastDay,"invalid calendar limits");
        for(const auto& item:cal["HK"].arr()) holidays.insert(parseDate(item.str()));

        // The public feed identifies all 236 instruments, even though this
        // engine can only hold ZHIPUUSDT. Preserve that exact integrity check.
        const J u=readjson("universe.json");
        requireRank(u["groups"].size()==4,"invalid market groups");
        bool inHK=false;
        for(const std::string group:{"US","HK","CN","KR"}) {
            for(const auto& symbol:u["groups"][group].arr()) {
                const auto s=symbol.str();
                symbols.push_back(s);
                if(group=="HK" && s==TRADE_SYMBOL) inHK=true;
            }
        }
        std::sort(symbols.begin(),symbols.end());
        requireRank(inHK && symbols.size()==236 &&
                    std::adjacent_find(symbols.begin(),symbols.end())==symbols.end(),
                    "invalid live universe");
        if(u["splits"].contains(TRADE_SYMBOL))
            splitDay=(u["splits"][TRADE_SYMBOL].arr().at(0).i()+beijing)/daySeconds;
    }
    void configure(const hh_control::Params& p) {
        requireRank(p.valid(),"invalid strategy parameters");
        // Preserve the signed approval format. Days, samples and score do
        // not choose, block, or reverse a fixed signal.
        params=p;
    }
    bool active(T t) const { return sideAt(t)!=0; }
    J choose(T t) const {
        requireRank(t>=0 && t%bar==0,"unaligned slot");
        const int side=sideAt(t);
        if(!side) return J();
        hh_storage::MarketReader marketData;
        marketData.verifyInstrument(t,midnightBJ(t),symbols,TRADE_SYMBOL);
        return signal(side);
    }
    J day(T t) const {
        // A schedule preview requires neither account access nor a live
        // feed. Execution through choose() still verifies the current feed.
        (void)sideAt(t);
        const T start=midnightBJ(t);
        J result=J::object();
        for(int k=0;k<slots;++k) {
            const T slot=start+k*bar;
            const int side=sideAt(slot);
            if(side) result[std::to_string(slot)]=signal(side);
        }
        return result;
    }
};
