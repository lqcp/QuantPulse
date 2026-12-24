#pragma once
#include "stream.hpp"

// Keep the old public stream live while its successor subscribes. The server
// enforces its own 24-hour limit. A failed preconnect never stops the primary.
class RollingMarket {
#ifdef HH_OFFLINE_TEST
    friend struct MarketSnapshotTest;
#endif
    using Lock=std::lock_guard<std::mutex>;
    using Stream=std::unique_ptr<MarketStream>;
    const std::vector<std::string> symbols_;
    const long long rotate_after_;
    std::mutex life_,mutex_;
    std::condition_variable wake_;
    bool stop_=false;
    Stream active_,standby_;
    std::thread coordinator_;
    long long rolls_=0,messages_=0,reconnects_=0,last_roll_=0,failures_=0;
    double overlap_=0;

    Stream make_stream() const {
        auto s=std::make_unique<MarketStream>(symbols_);
        s->managed_=true;
        return s;
    }
    // Caller holds the coordinator lock and both stream locks. A candle from
    // either connection can invalidate a slot. Reconnects must still prove
    // freshness for each symbol after an actual interruption.
    static void merge(const MarketStream& old,MarketStream& next,bool continuous){
        auto prints=next.prints_;
        auto fresh=next.fresh_;
        for(const auto& entry:old.prints_){
            const auto& name=entry.first;
            const auto& a=entry.second;
            auto& b=prints[name];
            if(a.slot>b.slot||!b.event){
                b=a;fresh.erase(name);
            }else if(a.slot==b.slot){
                bool conflict=a.opening.empty()||b.opening.empty()||a.value!=b.value;
                const auto trades=std::max(a.trades,b.trades);
                if(a.recv<=b.recv) b=a;
                if(conflict) b.opening.clear();
                b.trades=trades;
            }
            if(continuous&&a.slot==b.slot&&old.fresh_.count(name)) fresh.insert(name);
        }
        // During a continuous overlap the standby can be several events
        // behind. Never carry a price across a real interruption.
        if(continuous)for(const auto& [name,tick]:old.latest_){
            if(old.fresh_.count(name))next.latest_[name].update(tick);
        }
        next.prints_.swap(prints);
        next.fresh_.swap(fresh);
    }
    Stream handover(){
        auto& old=*active_;
        auto& next=*standby_;
        std::scoped_lock both(old.mutex_,next.mutex_);
        auto now=mono_ms();
        if(!next.online()||next.subscribed_!=symbols_.size()||!next.last_print_||
           now-next.last_print_>5000) return {};
        const bool continuous=old.online();
        merge(old,next,continuous);
        overlap_=continuous?std::max(0.,now-std::max(old.opened_,next.opened_)):0.;
        messages_+=old.messages_;reconnects_+=old.reconnects_;
        ++rolls_;last_roll_=now_ms();
        active_.swap(standby_);
        return std::move(standby_);
    }
    void run(){
        std::unique_lock<std::mutex> lock(mutex_);
        while(!stop_){
            int wait=500;
            Stream retired;
            try{
                if(!standby_){
                    bool due;
                    {
                        Lock current(active_->mutex_);
                        due=active_->opened_>0&&mono_ms()-active_->opened_>=rotate_after_;
                    }
                    if(due){
                        auto next=make_stream();
                        next->start();
                        standby_=std::move(next);
                    }
                }
                if(standby_){retired=handover();wait=25;}
            }catch(...){++failures_;wait=1000;}
            if(retired){
                lock.unlock();
                retired->close();
                lock.lock();
            }
            wake_.wait_for(lock,std::chrono::milliseconds(wait),[this]{return stop_;});
        }
    }
public:
    // Production starts the replacement 30 minutes before expiry. The second
    // argument allows accelerated handover tests without changing server URLs.
    explicit RollingMarket(std::vector<std::string> symbols,long long rotateAfterMs=84600000):
        symbols_(std::move(symbols)),rotate_after_(rotateAfterMs),active_(make_stream()){
        check(rotate_after_>=1000&&rotate_after_<=84600000,"STREAM_ROTATE");
    }
    ~RollingMarket(){close();}
    void start(){
        Lock life(life_);Lock lock(mutex_);
        check(!stop_,"STREAM_CLOSED");
        active_->start();
        if(!coordinator_.joinable()) coordinator_=std::thread(&RollingMarket::run,this);
    }
    void close(){
        Lock life(life_);
        {
            Lock lock(mutex_);
            if(stop_) return;
            stop_=true;wake_.notify_all();
        }
        if(coordinator_.joinable()) coordinator_.join();
        active_->close();
        if(standby_) standby_->close();
    }
    J stats(){
        Lock lock(mutex_);
        auto out=active_->stats();
        out["messages"]=out["messages"].i()+messages_;
        out["reconnects"]=out["reconnects"].i()+reconnects_;
        out["rollovers"]=rolls_;out["warming"]=bool(standby_)&&!stop_;
        out["standby"]=standby_&&!stop_?standby_->stats():J();
        out["lastOverlapMs"]=rolls_?J(overlap_):J();
        out["lastRolloverMs"]=rolls_?J(last_roll_):J();
        out["rolloverErrors"]=failures_;
        return out;
    }
    J snapshot(long long now){
        Lock lock(mutex_);
        return stop_?J::object():active_->snapshot(now);
    }
    J quote(std::string symbol,long long t){
        Lock lock(mutex_);
        return stop_?J():active_->quote(std::move(symbol),t);
    }
};
