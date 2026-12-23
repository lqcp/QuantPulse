#pragma once
#include "risk_snapshot.hpp"
#include "rolling_user.hpp"
#include "quote_cache.hpp"

// No order methods here. The caller retains the ledger, order API and all
// exposure/stop decisions. Each accepted snapshot is usable for one entry.
class FastRisk {
    Risk fallback,reader;
    RiskSnapshot account;
    QuoteCache quotes;
    std::mutex lock;
    std::condition_variable cv;
    bool exit=false,dirty=false;
    double end=0,focus=0;
    std::thread worker;
    RollingUser user;
    long long fast=0,slow=0;
    void refreshSoon(){
        std::lock_guard<std::mutex> lk(lock);
        if(mono_ms()<end){dirty=true;cv.notify_all();}
    }
    void run(){
        std::unique_lock<std::mutex> lk(lock);
        double last=-10000;
        while(!exit){
            auto now=mono_ms();
            // Keep account traffic bounded: regular reconciliation only
            // while an actual listed entry is imminent. Coalesce event bursts.
            double due=dirty?last+900:now<end?last+1600:now+60000;
            if(now<end&&last<focus-750) due=std::min(due, std::max(last+900,focus-750));
            if(now<due){
                cv.wait_for(lk,std::chrono::milliseconds(std::max(1LL,(long long)(due-now))));
                continue;
            }
            dirty=false;last=now;
            lk.unlock();
            auto stamp=account.version();
            if(stamp.link){
                try{
                    auto data=reader.account();
                    if(stamp.link==user.generation())account.publish(stamp,last,std::move(data),mono_ms());
                    else account.fail(stamp);
                }catch(...){account.fail(stamp);}
            }
            lk.lock();
        }
    }
public:
    struct Decision {
        J order;
        RiskSnapshot::Stamp stamp;
        std::string symbol;
        long long version=-1;
        double deadline=0;
        J original;
    };
    explicit FastRisk(const std::string& path,double rotate=RollingUser::rotateAfterMs):fallback(path),reader(path),
        user(path,
         [this](uint64_t g,const J& m){if(account.event(g,m))refreshSoon();},
         [this](uint64_t g){account.disconnect(g);},
         [this](uint64_t g){account.connect(g);refreshSoon();},rotate){}
    ~FastRisk(){
        {std::lock_guard<std::mutex> lk(lock);exit=true;cv.notify_all();}
        user.stop();quotes.close();
        if(worker.joinable())worker.join();
    }
    RiskSnapshot::Stamp current()const{
        auto a=account.version();
        return a.link&&a.link==user.generation()?a:RiskSnapshot::Stamp{};
    }
    void start(){user.start();worker=std::thread(&FastRisk::run,this);}
    void select(const std::string& sym,long long slotMs){
        quotes.select(sym);
        std::lock_guard<std::mutex> lk(lock);
        focus=mono_ms()+std::clamp<double>(slotMs-now_ms(),0,15000);
        end=sym.empty()?0:focus+9000;
        dirty=!sym.empty();cv.notify_all();
    }
    void warm(){fallback.warm();}
    void changed(){account.invalidate();refreshSoon();}
    Decision prepare(const J& info,const std::string& sym,int side,bool allowCache=true,const J& state=J()) {
        const double began=mono_ms();
        auto stamp=account.version();
        Risk::Batch data;
        double age=0;
        auto q=quotes.snapshot(sym);
        Decision d;d.symbol=sym;d.stamp=stamp;
        if(allowCache&&!q.is_null()&&stamp.link&&user.generation()==stamp.link&&
           account.copy(stamp,began,data,age)){
            data[5]=q["mark"];data[6]=q["book"];
            d.order=Risk::evaluate(info,sym,side,data,state);
            d.version=q["version"].i();d.original=q;
            auto remaining=std::min({RiskSnapshot::lifetime-age,1500.-double(q["markAgeMs"].i()),
                                    1000.-double(q["bookAgeMs"].i()),250.});
            d.deadline=began+remaining;
            d.order["accountAgeMs"]=age;
            d.order["bookAgeMs"]=q["bookAgeMs"];d.order["markAgeMs"]=q["markAgeMs"];
            d.order["riskSource"]="CACHE";++fast;
        }else{
            // No extrapolation or blind use of an expired price. A complete,
            // fresh seven-way REST check is mandatory before a degraded entry.
            ++slow;
            try{d.order=fallback.prepare(info,sym,side,state);}
            catch(...){account.fail(stamp);throw;}
            auto ttl=std::min(1500-d.order["markAgeMs"].i(),1000-d.order["bookAgeMs"].i());
            d.deadline=std::min(began+1500,mono_ms()+ttl);
            d.order["riskSource"]="REST_RECHECK";
        }
        d.order["elapsedMs"]=mono_ms()-began;
        return d;
    }
    bool consume(const Decision& d) noexcept {
        try{
            if(d.version>=0){
                auto q=quotes.snapshot(d.symbol);
                if(q.is_null()||q["version"].i()!=d.version||
                   q["mark"]["markPrice"].str()!=d.original["mark"]["markPrice"].str()||
                   q["book"]["bidPrice"].str()!=d.original["book"]["bidPrice"].str()||
                   q["book"]["askPrice"].str()!=d.original["book"]["askPrice"].str())return false;
                if(user.generation()!=d.stamp.link)return false;
            }
            return account.take(d.stamp,d.deadline);
        }catch(...){return false;}
    }
    J stats(){
        auto a=account.stats(mono_ms());
        a["user"]=user.stats();a["prices"]=quotes.stats();
        a["cacheChecks"]=fast;a["restChecks"]=slow;return a;
    }
    long long requests(){return reader.requests()+fallback.requests();}
    long long connections(){return reader.connections()+fallback.connections();}
};
