#pragma once
#include "strategy_port.hpp"
#include "control.hpp"

// A single-slot mailbox. The strategy thread owns the child and RPC socket.
// Neither the child nor its supervisor can access a Book, venue or risk object.
namespace hh {
struct SignalJob {
    long long slot;
    std::string position; // immutable local ownership key, never sent to the child
    J snapshot;
    double started=mono_ms();
};
struct SignalResult {
    long long slot=0;
    std::string position;
    J intent;
    double elapsed=0;
    bool failed=false;
    long long generation=0;
    double deadline=0;
    bool quoted=false;
};

inline std::optional<SignalResult> takeDue(std::optional<SignalResult>& queued,long long slot){
    if(!queued||queued->slot>slot)return {};
    if(queued->slot<slot){queued.reset();return {};}
    return std::exchange(queued,std::nullopt);
}

class Signals {
    const StrategyPort::Identity id_;
#ifdef QP_FIXTURE
    const std::string folder_;
#endif
    const hh_control::Params params_;
    std::atomic<bool> stop_{false};
    std::atomic<long long> pid_{0},faults_{0},starts_{0};
    mutable std::mutex mutex_;
    std::condition_variable wake_;
    std::optional<SignalJob> request_;
    std::optional<SignalResult> response_;
    bool busy_=false,ready_=false,failed_=false;
    // Only published under mutex_ while the worker is idle. Never inspect its
    // socket while an RPC or teardown is in progress.
    const StrategyPort* idlePort_=nullptr;
    std::thread thread_;

    bool cancelled()const{return stop_||hh_control::stopping;}
    static J evaluate(StrategyPort& port,const SignalJob& job){
        if(port.abi()==2)return port.decide(job.slot,job.snapshot);
        // Only a successful legacy reply can express a flat target. A
        // failed request, including a calendar failure, has no intent.
        if(!port.active(job.slot))return J::object({{"action","flat"}});
        const J target=port.choose(job.slot);
        if(target.is_null())return J::object({{"action","flat"}});
        return J::object({{"action","target"},{"symbol",target["symbol"]},{"side",target["side"]}});
    }
    void run(){
        std::unique_ptr<StrategyPort> port;
        std::unique_lock<std::mutex> lock(mutex_);
        while(!cancelled()){
            if(!port){
                lock.unlock();
                try{
                    check(current(),"STRATEGY_CHANGED");
                    port=std::make_unique<StrategyPort>(
#ifdef QP_FIXTURE
                        folder_,
#endif
                        [this]{return cancelled();}, &id_);
                    check(port->identity()==id_,"STRATEGY_CHANGED");
#ifdef HH_LIVE
                    if(port->abi()==1)port->configure(params_);
#endif
                    pid_=port->worker();
                    ++starts_;
                }catch(...){
                    port.reset();pid_=0;
                    lock.lock();
                    failed_=true;ready_=false;++faults_;
                    wake_.wait_for(lock,std::chrono::seconds(5),[this]{return cancelled();});
                    continue;
                }
                lock.lock();
                ready_=true;failed_=false;idlePort_=port.get();
            }
            wake_.wait_for(lock,std::chrono::milliseconds(250),
                           [this]{return cancelled()||request_.has_value();});
            if(cancelled())break;
            if(!request_){
                if(port->healthy()&&current())continue;
                ready_=false;failed_=true;idlePort_=nullptr;++faults_;pid_=0;
                lock.unlock();
                port.reset();
                lock.lock();
                wake_.wait_for(lock,std::chrono::seconds(2),[this]{return cancelled();});
                continue;
            }
            idlePort_=nullptr;
            auto job=std::move(*request_);
            request_.reset();
            lock.unlock();
            SignalResult result;
            result.slot=job.slot;
            result.generation=starts_.load();
            if(id_.abi==2)result.deadline=job.started+5000;
            result.position=std::move(job.position);
            const auto begin=mono_ms();
            try{
                result.intent=evaluate(*port,job);
                if(id_.abi==2 && result.intent["action"].str()=="target")
                    result.quoted=job.snapshot["prices"].contains(result.intent["symbol"].str());
                check(port->current()&&port->healthy(),"STRATEGY_CHANGED");
            }catch(...){
                result.failed=true;
                port.reset();pid_=0;++faults_;
            }
            result.elapsed=mono_ms()-begin;
            lock.lock();
            ready_=bool(port);busy_=false;failed_=result.failed;idlePort_=port.get();
            response_=std::move(result);
            if(failed_)wake_.wait_for(lock,std::chrono::seconds(2),[this]{return cancelled();});
        }
        ready_=false;busy_=false;idlePort_=nullptr;
        lock.unlock();
        port.reset();pid_=0;
    }
public:
    explicit Signals(StrategyPort::Identity id,hh_control::Params params
#ifdef QP_FIXTURE
                     ,std::string path
#endif
                     ):id_(std::move(id)),
#ifdef QP_FIXTURE
                       folder_(std::move(path)),
#endif
                       params_(std::move(params)),thread_(&Signals::run,this){}
    Signals(const Signals&)=delete;
    ~Signals(){
        {std::lock_guard<std::mutex> lock(mutex_);stop_=true;}
        wake_.notify_all();
        thread_.join();
    }
    const auto& identity()const{return id_;}
    static J binding(const StrategyPort::Identity& id){
        if(id.abi==1)return {};
        return J::object({{"id",id.pluginId},{"version",id.version},{"cadence",id.cadence},{"digest",id.digest}});
    }
    bool current()const{
#ifdef QP_FIXTURE
        return StrategyPort::current(id_,folder_);
#else
        return StrategyPort::current(id_);
#endif
    }
    bool permits(const SignalResult& result)const{
        if(cancelled()||!current())return false;
        const std::lock_guard<std::mutex> lock(mutex_);
        return !busy_&&!failed_&&ready_&&idlePort_&&result.generation==starts_.load()&&idlePort_->healthy();
    }
    std::string status()const{
        if(cancelled())return "REVOKED";
        if(!current())return "DETACHED";
        const std::lock_guard<std::mutex> lock(mutex_);
        if(busy_)return "BUSY";
        if(failed_||(idlePort_&&!idlePort_->healthy()))return "FAULT";
        return ready_?"READY":"STARTING";
    }
    bool idle()const{
        const std::lock_guard<std::mutex> lock(mutex_);
        return !cancelled()&&ready_&&!busy_&&!response_;
    }
    bool submit(SignalJob job){
        const std::lock_guard<std::mutex> lock(mutex_);
        if(cancelled()||!ready_||busy_||response_)return false;
        busy_=true;request_=std::move(job);
        wake_.notify_one();
        return true;
    }
    std::optional<SignalResult> take(){
        const std::lock_guard<std::mutex> lock(mutex_);
        return std::exchange(response_,std::nullopt);
    }
    void health(J& out)const{
        out["strategyWorker"]=pid_.load();
        out["strategyFaults"]=faults_.load();
        out["strategyRestarts"]=std::max(0LL,starts_.load()-1);
        out["strategyVersion"]=id_.version;
        out["strategyState"]=status();
        if(id_.abi==2)out["plugin"]=binding(id_);
    }
};
} // namespace hh
