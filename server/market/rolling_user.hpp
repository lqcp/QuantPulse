#pragma once
#include "userstream.hpp"

// One logical account subscription. The second transport is started before
// the 24h limit. Duplicate messages during overlap deliberately invalidate
// cached risk twice. This is NOT an exactly-once trade accounting feed.
class RollingUser final {
    using Notify=std::function<void(uint64_t)>;
    using Event=std::function<void(uint64_t,const J&)>;
    using Guard=std::lock_guard<std::recursive_mutex>;
    struct Link {
        std::unique_ptr<UserStream> stream;
        uint64_t child=0;
        double began=0;
        std::vector<J> waiting;
        size_t bytes=0;
        bool covered() const {return child&&stream->healthyGeneration()==child;}
    };
    const std::string path_;
    const Event event_;
    const Notify down_,up_;
    const double rotate_;
    mutable std::recursive_mutex mu_;
    std::mutex lifecycle_;
    std::condition_variable_any wake_;
    std::thread manager_;
    std::unique_ptr<Link> main_,spare_;
    bool stopped_=false;
    uint64_t serial_=0,logical_=0,rotations_=0,messages_=0;
    long long pastFailures_=0,pastConnections_=0,pastRenewals_=0;

    bool covered() const {
        return !stopped_&&((main_&&main_->covered())||(spare_&&spare_->covered()));
    }
    void revoke(){
        auto old=std::exchange(logical_,0);
        if(old&&down_) try{down_(old);}catch(...){}
    }
    void drain(Link* p){
        if(!p||p->waiting.empty()||!p->covered())return;
        std::vector<J> pending;
        pending.swap(p->waiting);p->bytes=0;
        for(const auto& j:pending){
            if(!logical_)return;
            event_(logical_,j);++messages_;
        }
    }
    // No callbacks are made while a physical transport lock is held.
    // Serialize both inputs so a late callback cannot restore an old stamp.
    void sync(){
        if(!covered()){revoke();return;}
        if(!logical_){
            auto next=++serial_;
            if(up_) up_(next);
            if(covered()) logical_=next;
            else if(down_) down_(next);
        }
        try{drain(main_.get());drain(spare_.get());}
        catch(...){revoke();throw;}
    }
    std::unique_ptr<Link> make(){
        auto p=std::make_unique<Link>();
        auto* source=p.get();
        p->stream=std::make_unique<UserStream>(path_,
            [this,source](uint64_t g,const J& j){
                Guard lock(mu_);
                if(stopped_||(main_.get()!=source&&spare_.get()!=source)||source->child!=g)return;
                sync();
                if(logical_){event_(logical_,j);++messages_;}
                else {
                    // Preserve early events between HTTP upgrade and Pong.
                    source->bytes+=j.dump().size();
                    check(source->bytes<=hh_user::message_limit&&source->waiting.size()<256,"USER_BACKLOG");
                    source->waiting.push_back(j);
                }
            },
            [this,source](uint64_t g){
                Guard lock(mu_);
                if(source->child==g){source->child=0;source->waiting.clear();source->bytes=0;}
                if(main_.get()==source||spare_.get()==source){sync();wake_.notify_all();}
            },
            [this,source](uint64_t g){
                Guard lock(mu_);
                source->child=g;source->began=mono_ms();wake_.notify_all();
            });
        return p;
    }
    void collect(const Link& p){
        auto s=p.stream->stats();
        pastConnections_+=s["connections"].i();
        pastRenewals_+=s["renewals"].i();
        pastFailures_+=s["failures"].i();
    }
    void manage(){
        std::unique_lock<std::recursive_mutex> lock(mu_);
        while(!stopped_){
            std::unique_ptr<Link> old;
            try{
                sync();
                if(spare_&&spare_->covered()){
                    // Never switch on an HTTP upgrade alone. An echoed ping
                    // on this exact child generation proves bidirectional I/O.
                    collect(*main_);
                    old=std::move(main_);main_=std::move(spare_);++rotations_;
                }else if(!spare_&&main_->covered()&&mono_ms()-main_->began>=rotate_){
                    auto candidate=make();
                    candidate->stream->start();
                    spare_=std::move(candidate);
                }
            }catch(...){/* Retry during the next tick. Keep existing coverage. */}
            if(old){
                lock.unlock();old->stream->stop();old.reset();lock.lock();
            }
            if(!stopped_)wake_.wait_for(lock,std::chrono::milliseconds(50));
        }
    }
public:
    static constexpr double rotateAfterMs=(23*3600+30*60)*1000.;
    // The optional shorter interval is for an accelerated handover test.
    RollingUser(std::string path,Event event,Notify down,Notify up={},double rotate=rotateAfterMs)
        :path_(std::move(path)),event_(std::move(event)),down_(std::move(down)),
         up_(std::move(up)),rotate_(rotate){
        check(event_&&rotate_>=1000&&rotate_<=rotateAfterMs,"ROLLING_USER_ARGUMENTS");
        main_=make();
    }
    ~RollingUser(){stop();}
    void start(){
        std::lock_guard<std::mutex> owner(lifecycle_);Guard lock(mu_);
        check(!stopped_,"USER_CLOSED");
        if(manager_.joinable())return;
        main_->stream->start();
        manager_=std::thread([this]{manage();});
    }
    void reconnect(){
        Guard lock(mu_);
        if(stopped_)return;
        main_->stream->reconnect();
        if(spare_)spare_->stream->reconnect();
        revoke();wake_.notify_all();
    }
    void stop(){
        std::lock_guard<std::mutex> owner(lifecycle_);
        {Guard lock(mu_);if(stopped_)return;stopped_=true;revoke();wake_.notify_all();}
        if(manager_.joinable())manager_.join();
        main_->stream->stop();
        if(spare_)spare_->stream->stop();
    }
    uint64_t generation()const{Guard lock(mu_);return covered()?logical_:0;}
    bool online()const{return generation()!=0;}
    J stats()const{
        Guard lock(mu_);
        auto s=main_->stream->stats();
        auto extra=spare_?spare_->stream->stats():J::object();
        const auto g=generation();
        s["generation"]=g;s["connected"]=bool(g);s["messages"]=messages_;
        s["connections"]=pastConnections_+s["connections"].i()+extra["connections"].i(0);
        s["renewals"]=pastRenewals_+s["renewals"].i()+extra["renewals"].i(0);
        s["failures"]=pastFailures_+s["failures"].i()+extra["failures"].i(0);
        s["rotations"]=rotations_;s["overlap"]=bool(spare_);
        s["standbyError"]=extra["error"];s["rotateAfterMs"]=rotate_;
        return s;
    }
};
