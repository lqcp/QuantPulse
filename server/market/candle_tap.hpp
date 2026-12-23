#pragma once
#include "common.hpp"
// Collect the last closed public 30m bars only. Never do disk I/O or DB
// work in the websocket reader. The feed remains the sole market.db writer.
namespace hh_candles {
struct Buffer {
    using T=long long;
    std::mutex mu;
    T lastSlot=0;
    std::map<std::string,J> closed;
    std::set<std::string> conflict;
    bool dirty=false;
    void accept(const J& ev,T recv) {
        const auto& k=ev["k"];
        if(!k.is_object()||!k["x"].is_bool()||!k["x"].flag())return;
        if(ev["e"].str()!="kline"||k["i"].str()!="30m"||!ev["E"].is_integer()||
           !k["t"].is_integer()||!k["T"].is_integer()||!k["n"].is_integer()||k["n"].i()<0)return;
        const auto sym=ev["s"].str();
        if(k["s"].str()!=sym||sym.size()>34||sym.empty())return;
        auto start=k["t"].i();
        if(start<recv-(BAR+120)*1000||start>recv||start%(BAR*1000)!=0)return;
        auto finish=start+BAR*1000;
        if(k["T"].i()!=finish-1||recv<finish-1000||ev["E"].i()<finish-1000||
           ev["E"].i()>recv+2500||recv-ev["E"].i()>30000)return;
        double o=k["o"].num(),h=k["h"].num(),l=k["l"].num(),c=k["c"].num();
        if(!(l>0&&l<=o&&o<=h&&l<=c&&c<=h&&std::isfinite(h)))return;
        auto row=J::array({start/1000,k["n"],k["o"],k["h"],k["l"],k["c"]});
        std::lock_guard<std::mutex> g(mu);
        if(finish/1000<lastSlot)return;
        if(finish/1000>lastSlot){closed.clear();conflict.clear();lastSlot=finish/1000;}
        if(conflict.count(sym)||closed.size()>=1024)return;
        auto prev=closed.find(sym);
        if(prev==closed.end())closed.emplace(sym,std::move(row));
        else if(prev->second.dump()!=row.dump()){
            conflict.insert(sym);closed.erase(prev);
        }
        dirty=true;
    }
    void flush(const std::string& dir,T now) {
        J doc;
        {
            std::lock_guard<std::mutex> g(mu);
            if(!dirty||now<lastSlot||now-lastSlot>=BAR)return;
            doc=J::object({{"slot",lastSlot},{"bars",J::object(closed)}});
            dirty=false;
        }
        const auto name=dir+"/closed30.json",tmp=name+".tmp";
        std::ofstream f(tmp);f<<doc.dump()<<"\n";f.close();
        if(!f||std::rename(tmp.c_str(),name.c_str())!=0){
            std::lock_guard<std::mutex> g(mu);dirty=true;
        }
    }
};
inline Buffer& buffer(){static Buffer buf;return buf;}
inline void capture(const J& ev,long long recv) noexcept {
    try{buffer().accept(ev,recv);}catch(...){}
}
}
