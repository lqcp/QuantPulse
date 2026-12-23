#pragma once
#include "common.hpp"
#include "pg.hpp"

namespace hh_storage {
// Open the one read-only socket before the worker's syscall filter is installed.
// A lost connection fails the request. The host reconnects via a clean worker.
inline pg::Db& readerSocket(){
    static pg::Db session("qp_reader");
    return session;
}
class MarketReader {
    using T=long long;
    pg::Db& db;
    using Pair=std::pair<T,double>;
    struct Cache {
        T before=-1;
        T epoch=-1;
        std::map<std::string,std::vector<Pair>> data;
    };
    static Cache& cache(){static Cache c;return c;}
    T epoch;
    T firstAllowed=0;
    T verify(T t,T dayStart,const std::vector<std::string>& universe)const{
        auto r=db.query("SELECT slot,symbols,completed FROM qp_market.ready ORDER BY slot DESC LIMIT 1");
        check(r.size()==1,"market not ready");
        auto slot=r.integer(0,0),done=r.integer(0,2);
        check((slot==t || slot==t-BAR)&&slot>=dayStart&&done>=slot&&done<slot+BAR,"stale market snapshot");
        auto raw=r.text(0,1);
        check(raw.size()<65536,"invalid active symbols");
        auto list=J::parse(raw);
        check(list.is_array()&&list.size()==universe.size()&&!universe.empty(),"incomplete market list");
        std::vector<std::string> v;
        for(auto& e:list.arr()){check(e.is_string(),"symbol type");v.push_back(e.str());}
        std::sort(v.begin(),v.end());
        check(v==universe,"market membership changed");
        return slot-BAR;
    }
public:
    struct TradePair {double entryPrice;T exitTime;double exitPrice;};
    MarketReader():db(readerSocket()){
        db.exec("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY");
        try{
            epoch=db.query("SELECT version FROM qp_market.history_revision WHERE singleton").integer(0,0);
#ifdef HH_LIVE
            firstAllowed=db.query("SELECT max(slot) FROM qp_market.ready").integer(0,0)-180*DAY;
#endif
        }catch(...){db.exec("ROLLBACK");throw;}
    }
    MarketReader(const MarketReader&)=delete;
    ~MarketReader()noexcept{try{db.exec("ROLLBACK");}catch(...){std::_Exit(74);}}
    void verifyAll(T t,T dayStart,const std::vector<std::string>& names)const{
        auto stamp=verify(t,dayStart,names);
        auto rows=db.query("SELECT symbol FROM qp_market.bars WHERE t=$1 AND o>0 AND n>=0 ORDER BY symbol",
                           {std::to_string(stamp)});
        check((size_t)rows.size()==names.size(),"missing bars");
        for(int i=0;i<rows.size();++i)check(rows.text(i,0)==names[i],"wrong symbols");
    }
    void verifyInstrument(T t,T dayStart,const std::vector<std::string>& names,const std::string& symbol)const{
        auto stamp=verify(t,dayStart,names);
        check(std::binary_search(names.begin(),names.end(),symbol)&&
            db.query("SELECT 1 FROM qp_market.bars WHERE symbol=$1 AND t=$2 AND o>0 AND n>=0",
                     {symbol,std::to_string(stamp)}).size()==1,"missing instrument");
    }
    std::optional<TradePair> tradedPair(const std::string& symbol,T entry,T before){
        if(entry<firstAllowed)return std::nullopt;
        // Only historical trades strictly before Beijing midnight can train a slot.
        // The first call for a symbol reads at most 180 days in binary. A backfill
        // or correction to an older day invalidates every cached series atomically.
        auto& c=cache();
        if(before!=c.before||epoch!=c.epoch){c.data.clear();c.before=before;c.epoch=epoch;}
        auto it=c.data.find(symbol);
        if(it==c.data.end()){
#ifdef HH_LIVE
            const std::string view="qp_market.training";
#else
            const std::string view="qp_market.bars";
#endif
            auto rows=db.query("SELECT t,o FROM "+view+" WHERE symbol=$1 AND t>=$2 AND t<$3 AND n>=1 ORDER BY t",
                     {symbol,std::to_string(before-180*DAY),std::to_string(before)},1);
            check(rows.size()<=180*48,"history row limit");
            std::vector<Pair> entries;entries.reserve(rows.size());
            for(int i=0;i<rows.size();++i){
                T stamp=static_cast<T>(rows.bits(i,0));
                auto bits=rows.bits(i,1);double px;std::memcpy(&px,&bits,sizeof(px));
                check(px>0&&std::isfinite(px)&&stamp<before&&(entries.empty()||stamp>entries.back().first),"bad market data");
                entries.emplace_back(stamp,px);
            }
            it=c.data.emplace(symbol,std::move(entries)).first;
        }
        const auto& v=it->second;
        auto q=std::lower_bound(v.begin(),v.end(),entry,[](const Pair& p,T x){return p.first<x;});
        if(q==v.end()||q->first!=entry||q+1==v.end())return std::nullopt;
        return TradePair{q->second,(q+1)->first,(q+1)->second};
    }
};
}
