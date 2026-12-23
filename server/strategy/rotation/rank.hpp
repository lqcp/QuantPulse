#pragma once
#include "common.hpp"
#include "market_reader.hpp"
#ifdef HH_LIVE
#include "parameters.hpp"
#endif
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

// Fixed Beijing slots. Exchange time zones affect trading dates, never the slots.
// Compile with -fno-fast-math -ffp-contract=off to preserve the baseline scores.
class Rank {
    using T = long long;
    static constexpr T daySeconds = 86400, bar = 1800, beijing = 28800;
    static constexpr int slots = 48, maxDays = 90, scanDays = 180;
    struct Market {
        std::string name;
        std::array<bool,slots> window{};
        std::set<T> holidays;
    };
    struct Contract {
        int market;
        double penalty;
        T splitDay;
        bool leveraged=false;
    };
    struct Winner {
        std::string symbol;
        int side, count, market;
        double score;
    };
    std::array<Market,4> markets{};
    std::map<std::string,Contract> contracts;
    std::vector<std::pair<T,T>> daylight;
    T firstDay, lastDay;
    int days, minSamples=1, direction=0;
    double threshold;
    std::string tune;

    bool permitted(const Winner& w,T t,int k) const {
        if(tune.empty()) return true;
        // Local exchange dates belong to ranking. The additional user filter
        // is applied to the original winner using the Beijing weekday.
        const auto weekday=((t+beijing)/daySeconds+3)%7;
        if(tune[1+weekday]!='1' || tune[8+w.market]!='1') return false;
        const bool leveraged=contracts.at(w.symbol).leveraged;
        if((tune[12]=='N' && leveraged) || (tune[12]=='L' && !leveraged)) return false;
        const char choice=tune[13+k];
        return choice=='B' || (choice=='L' && w.side==1) || (choice=='S' && w.side==-1);
    }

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
    // Under the US rule effective since 2007, EDT starts on the second
    // Sunday in March at 07:00 UTC, ends first Sunday in November at 06:00.
    static T sundayUTC(int year, int month, int nth, int hour) {
        std::tm v{};
        v.tm_year=year-1900; v.tm_mon=month-1; v.tm_mday=1; v.tm_hour=hour;
        T first=timegm(&v);
        return first + ((7-v.tm_wday)%7 + 7*(nth-1))*daySeconds;
    }
    static T midnightBJ(T t) { return t-(t+beijing)%daySeconds; }
    static int slotBJ(T t) { return int((t+beijing)%daySeconds/bar); }
    T date(const Market& market,T t) const {
        int offset=market.name=="KR" ? 9 : 8;
        if (market.name=="US") {
            offset=-5;
            for (const auto& period: daylight) {
                if (period.first<=t && t<period.second) { offset=-4; break; }
            }
        }
        return (t+offset*3600)/daySeconds;
    }
    bool session(const Market& m, T t) const {
        T d=date(m,t);
        requireRank(firstDay<=d && d<=lastDay,"exchange calendar expired");
        return (d+3)%7<5 && !m.holidays.count(d) && m.window[slotBJ(t)];
    }
    using Dates = std::array<std::vector<T>,4>;
    Dates training(T start, T only) const {
        Dates result;
        for (int i=0;i<4;++i) {
            const auto& m=markets[i];
            for (int k=0;k<slots;++k) {
                T t=start+k*bar;
                if (!m.window[k] || (only>=0 && only!=t) || !session(m,t)) continue;
                int n=0;
                for (int j=1;j<=scanDays && n<days;++j) {
                    T x=t-j*daySeconds;
                    if (date(m,x)<firstDay) break;
                    if (session(m,x)) { result[i].push_back(x); ++n; }
                }
            }
            // Count scheduled dates, never backfill a missing observation
            // with an older date outside the user's rolling window.
            std::sort(result[i].rbegin(),result[i].rend());
        }
        return result;
    }

    J run(T start,T only) const {
        const Dates dates=training(start,only);
        hh_storage::MarketReader marketData;
        if (only>=0) marketData.verifyAll(only,start,symbols);
        std::array<Winner,slots> winners{};
        // Evaluate the entire fixed universe before execution checks. An
        // ineligible winner cannot be replaced by a lower-ranked contract.
        for (const auto& s:symbols) {
            const auto& c=contracts.at(s);
            if (dates[c.market].empty()) continue;
            const auto& market=markets[c.market];
            auto suspended=[&](T t) { return c.splitDay>=0 && c.splitDay==date(market,t); };
            std::array<std::array<double,maxDays>,slots> ratios;
            std::array<int,slots> counts{};
            for (T x:dates[c.market]) {
                if (suspended(x)) continue;
                // Require a real print on entry. Exit at the next traded bar,
                // even outside a session, never on or after today's midnight.
                const auto pair=marketData.tradedPair(s,x,start);
                if (!pair || suspended(pair->exitTime)) continue;
                const double ratio=pair->exitPrice/pair->entryPrice;
                requireRank(ratio>0.5 && ratio<2.0,"check corporate action");
                int k=slotBJ(x);
                requireRank(counts[k]<days && counts[k]<maxDays,"invalid training count");
                ratios[k][counts[k]++]=ratio;
            }
            for (int k=0;k<slots;++k) {
                T t=start+k*bar;
                if (!counts[k] || suspended(t) || suspended(t+bar)) continue;
                // Compound oldest first. The penalty applies to both legs.
                double bull=1.0,bear=1.0;
                for (int j=counts[k]-1;j>=0;--j) {
                    const double r=ratios[k][j], cost=c.penalty*(1.0+r);
                    bull*=std::max(0.0,r-cost);
                    bear*=std::max(0.0,2.0-r-cost);
                }
                // Strict comparison preserves the first symbol and side in a tie.
                auto& w=winners[k];
                if (bull-1.0>w.score) w={s,1,counts[k],c.market,bull-1.0};
                if (bear-1.0>w.score) w={s,-1,counts[k],c.market,bear-1.0};
            }
        }
        J result=J::object();
        for (int k=0;k<slots;++k) {
            const auto& w=winners[k];
            // Apply the filters to the single winner. Never promote another
            // symbol or direction when the original winner is ineligible.
            if (!w.side || w.count<minSamples || !(w.score>threshold) ||
                (direction && w.side!=direction) || !permitted(w,start+k*bar,k)) continue;
            result[std::to_string(start+k*bar)]=J::object({
                {"symbol",w.symbol},{"side",w.side},{"market",markets[w.market].name},
                {"score",w.score},{"n",w.count}});
        }
        return result;
    }
public:
    std::vector<std::string> symbols;
    Rank() {
        const J cfg=readjson("strategies/baseline.json");
        const J cal=readjson("holidays.json");
        const J u=readjson("universe.json");
        firstDay=parseDate(cal["from"].str());
        lastDay=parseDate(cal["through"].str());
        requireRank(firstDay<=lastDay,"invalid calendar limits");
        for (int y=digits(cal["from"].str(),0,4)-1;y<=digits(cal["through"].str(),0,4)+1;++y)
            daylight.emplace_back(sundayUTC(y,3,2,7),sundayUTC(y,11,1,6));
        T period=cfg["days"].i();
        const double penalty=double(cfg["penalty"].num()), lever=double(cfg["leveraged_penalty"].num());
        threshold=double(cfg["min_score"].num());
        requireRank(period>=1 && period<=maxDays && penalty>=0 && penalty<=lever && lever<.1
                    && threshold>=0 && threshold<100,"invalid baseline settings");
        days=int(period);
        const std::array<std::string,4> names={"US","HK","CN","KR"};
        requireRank(cfg["sessions"].size()==4 && u["groups"].size()==4,"invalid market groups");
        for (int i=0;i<4;++i) {
            auto& m=markets[i];
            m.name=names[i];
            for (const auto& x:cal[m.name].arr()) m.holidays.insert(parseDate(x.str()));
            for (const auto& x:cfg["sessions"][m.name].arr()) {
                const auto range=x.str();
                requireRank(range.size()==11 && range[5]=='-',"invalid baseline session");
                int a=hh(range.substr(0,5)), b=hh(range.substr(6));
                requireRank(a<b,"invalid baseline session range");
                for (int k=a;k<b;++k) m.window[k]=true;
            }
            for (const auto& x:u["groups"][m.name].arr()) {
                requireRank(x.is_string(),"invalid contract");
                const auto s=x.str();
#ifdef HH_LIVE
                requireRank(rotation::allows(s) && rotation::market(s)==m.name,
                            "contract outside live universe or wrong market");
#endif
                requireRank(contracts.emplace(s,Contract{i,penalty,-1}).second,
                            "duplicate or invalid contract");
            }
        }
        requireRank(contracts.size()==236,"invalid baseline universe");
        for (const auto& e:contracts) symbols.push_back(e.first);
        for (const auto& x:u["leveraged"].arr()) {
            auto& contract=contracts.at(x.str());
            contract.penalty=lever;
            contract.leveraged=true;
        }
        for (const auto& event:u["splits"].obj()) {
            auto& c=contracts.at(event.first);
            c.splitDay=date(markets[c.market],event.second.arr().at(0).i());
        }
    }
#ifdef HH_LIVE
    void configure(const hh_control::Params& p) {
        requireRank(p.valid() && p.days>=30 && p.days<=maxDays &&
                    p.samples>=1 && p.samples<=maxDays && p.score>=0 && p.score<=50 &&
                    (p.side=="both" || p.side=="long" || p.side=="short"),
                    "invalid ranking parameters");
        days=p.days;
        tune=p.tune;
        minSamples=p.samples;
        threshold=double(p.score)/1000.0;
        direction=p.side=="long" ? 1 : p.side=="short" ? -1 : 0;
    }
#endif
    bool active(T t) const {
        requireRank(t>=0,"negative timestamp");
        bool any=false;
        for (const auto& m:markets) if (session(m,t)) any=true;
        return any;
    }
    J choose(T t) const {
        requireRank(t>=0 && t%bar==0,"unaligned slot");
        if (!active(t)) return J();
        const J choices=run(midnightBJ(t),t);
        return choices[std::to_string(t)];
    }
    J day(T t) const {
        requireRank(t>=0,"negative timestamp");
        return run(midnightBJ(t),-1);
    }
};
