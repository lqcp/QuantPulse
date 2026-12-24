#pragma once
#include "api.hpp"
#include "sizing.hpp"
#include "shared.hpp"
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <future>
#include <memory>
#include <mutex>

// Read-only exchange checks. The caller owns the ledger and must also reject
// a local pending intent or position, and check its pause flag before entry.
class Risk {
    using Clock = std::chrono::steady_clock;
#ifdef HH_LIVE
    static constexpr size_t count=8;
#else
    static constexpr size_t count=7;
#endif
    struct Slot {
        Demo api;
        std::atomic<long long> requests{0}, connections{0};
        explicit Slot(const std::string& path):api(path) {}
        J fetch(const std::string& path,Params params) {
            struct Record {
                Slot& slot;
                ~Record() {
                    slot.requests.store(slot.api.requests);
                    slot.connections.store(slot.api.connections);
                }
            } record{*this};
            return api.get(path,std::move(params));
        }
    };
    std::array<std::shared_ptr<Slot>,count> pool_;
    std::mutex lock_;
    // Keep futures alive on timeout: destroying an async future can block until
    // the slower socket timeout. Never reuse a slot with an outstanding read.
    std::array<std::future<J>,count> jobs_;
public:
    using Batch=std::array<J,count>;
private:
    Batch read(bool warmup,const std::string& symbol,Clock::time_point deadline,size_t n=count) {
        const std::unique_lock<std::mutex> guard(lock_,std::try_to_lock);
        check(guard.owns_lock(),"RISK_BUSY");
        for (auto& f:jobs_) if (f.valid())
            check(f.wait_for(std::chrono::milliseconds(0))==std::future_status::ready,"RISK_BUSY");
        static constexpr const char* paths[count]={
            "/fapi/v1/accountConfig","/fapi/v3/positionRisk","/fapi/v1/openOrders",
            "/fapi/v1/openAlgoOrders","/fapi/v3/balance","/fapi/v1/premiumIndex",
            "/fapi/v1/ticker/bookTicker"
#ifdef HH_LIVE
            ,"/fapi/v1/symbolConfig"
#endif
        };
        for (size_t i=0;i<n;++i) {
            Params params;
            if (!warmup && i>=5) params.emplace("symbol",symbol);
#ifdef HH_LIVE
            if (!warmup && !symbol.empty() && i>=1 && i<=3)
                params.emplace("symbol",symbol);
#endif
            jobs_[i]=std::async(std::launch::async,&Slot::fetch,pool_[i],
                                std::string(warmup ? "/fapi/v1/time" : paths[i]),
                                std::move(params));
        }
        Batch result;
        for (size_t i=0;i<n;++i) {
            auto& job=jobs_[i];
            if (!warmup) check(job.wait_until(deadline)==std::future_status::ready,"RISK_TIMEOUT");
            result[i]=job.get();
            const auto ms=pool_[i]->api.offset_ms;
            check(ms>-5000 && ms<5000,"CLOCK");
        }
        return result;
    }
public:
    explicit Risk(std::string credentialPath) {
        for (auto& slot:pool_) slot=std::make_shared<Slot>(credentialPath);
    }
    void warm() {read(true,"",Clock::time_point::max());}
    // Fetch account state on a separate connection pool. Quotes come from
    // the two execution-venue market streams and are never taken from another venue.
    Batch account(){
        return read(false,"",Clock::now()+std::chrono::milliseconds(1500),5);
    }
    J prepare(const J& symbol_info,const std::string& symbol,int side,const J& state=J()) {
        const auto start=Clock::now();
        const auto deadline=start+std::chrono::milliseconds(1500);
        check(side==1 || side==-1,"TARGET");
#ifdef HH_LIVE
        check(rotation::allows(symbol),"TARGET");
#endif
        check(symbol.size()>4 && symbol.compare(symbol.size()-4,4,"USDT")==0,"TARGET");
        const auto data=read(false,symbol,deadline);
        check(Clock::now()<=deadline,"RISK_TIMEOUT");
        auto result=evaluate(symbol_info,symbol,side,data,state);
        auto age=ages(data,symbol,now_ms());
        result["markAgeMs"]=age.first;result["bookAgeMs"]=age.second;
        check(Clock::now()<=deadline,"RISK_TIMEOUT");
        result["elapsedMs"]=std::chrono::duration<double,std::milli>(Clock::now()-start).count();
        return result;
    }
    static std::pair<long long,long long> ages(const Batch& data,const std::string& symbol,long long now){
        const auto& mark=sizing_detail::one(data[5],symbol);
        const auto& book=sizing_detail::one(data[6],symbol);
        check(mark["time"].is_integer()&&book["time"].is_integer(),"QUOTE_TIME");
        auto mt=mark["time"].i(),bt=book["time"].i();
        check(mt>0&&bt>0&&mt<=now+250&&bt<=now+250&&mt>now-1500&&bt>now-1000,"STALE_REST_QUOTE");
        check(book["bidPrice"].num()<book["askPrice"].num(),"CROSSED_REST_BOOK");
        return {std::max(0LL,now-mt),std::max(0LL,now-bt)};
    }
#ifdef HH_LIVE
    // An observed conflict consumes this entire signal. No later retry is
    // allowed merely because an external order disappeared mid-slot.
    struct Skip : std::runtime_error { using std::runtime_error::runtime_error; };
    static bool target(const J& row,const std::string& selected){
        if (!row.is_object() || !row["symbol"].is_string())throw Skip("UNKNOWN_SYMBOL");
        const auto symbol=row["symbol"].str();
        if (symbol.empty() || symbol.size()>96 ||
            symbol.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")!=std::string::npos)
            throw Skip("UNKNOWN_SYMBOL");
        return !selected.empty() && symbol==selected;
    }
    static void isolated(const J& cfg,const std::string& selected){
        if(!cfg.is_array() || cfg.size()!=1 || !rotation::allows(selected) || !target(cfg[0],selected))throw Skip("UNVERIFIED_CONFIG");
        const auto& item=cfg[0];
        const auto& margin=item["marginType"];
        const auto& add=item["isAutoAddMargin"];
        if(!margin.is_string() || margin.str()!="ISOLATED")throw Skip("ISOLATED_REQUIRED");
        if(!((add.is_bool() && !add.flag()) || (add.is_string() && add.str()=="false")))
            throw Skip("AUTO_MARGIN_NOT_OFF");
    }
#endif
    static std::pair<long double,long double> funds(const Batch& data,const std::string& selected={}){
        const J& cfg=data[0];
#ifdef HH_LIVE
        constexpr bool hedgeMode=true;
#else
        constexpr bool hedgeMode=false;
#endif
        check(cfg.is_object() && cfg["dualSidePosition"].is_bool() && cfg["dualSidePosition"].flag()==hedgeMode
              && cfg["multiAssetsMargin"].is_bool() && !cfg["multiAssetsMargin"].flag()
              && cfg["canTrade"].is_bool() && cfg["canTrade"].flag(),"ACCOUNT_MODE");
#ifdef HH_LIVE
        if(!selected.empty() && !rotation::allows(selected))throw Skip("UNKNOWN_TARGET");
        // Activation has no selected symbol yet. Account-wide observations
        // still validate the mode and wallet. Entry always supplies a symbol.
        if(!selected.empty()){
            try{hh_share::preflight(selected,data[1],data[2],data[3]);}
            catch(const std::exception&){throw Skip("SHARED_EXPOSURE");}
        }else{
            for(size_t i=1;i<=3;++i){
                if(!data[i].is_array())throw Skip("UNKNOWN_EXPOSURE");
                for(const J& row:data[i].arr())(void)target(row,"");
            }
        }
#else
        check(data[1].is_array(),"POSITION_DATA");
        for (const J& pos:data[1].arr())
            check(pos.is_object() && pos["positionAmt"].num()==0,"FOREIGN_EXPOSURE");
        check(data[2].is_array() && !data[2].size() && data[3].is_array() && !data[3].size(),
              "FOREIGN_EXPOSURE");
#endif
        check(data[4].is_array(),"WALLET");
        const J* balance=nullptr;
        for (const J& row:data[4].arr()) {
            check(row.is_object() && row["asset"].is_string(),"WALLET");
            if (row["asset"].str()=="USDT") {
                check(!balance,"WALLET");
                balance=&row;
            }
        }
        check(balance,"USDT");
        const auto wallet=(*balance)["balance"].num();
        const auto available=(*balance)["availableBalance"].num();
        check(std::isfinite(wallet) && std::isfinite(available) && wallet>0 && available>0,"USDT");
        return {wallet,available};
    }
    static J evaluate(const J& symbol_info,const std::string& symbol,int side,const Batch& data,const J& state=J()){
        const auto start=Clock::now();
        check(side==1||side==-1,"TARGET");
        auto [wallet,available]=funds(data,symbol);
#ifdef HH_LIVE
        check(rotation::allows(symbol),"TARGET");
        isolated(data[7],symbol);
        const auto run=hh_control::current();
        const auto& allocation=run.allocation;
        const auto capital=hh_control::capital(run,state);
        const auto& mark=sizing_detail::one(data[5],symbol);
        check(mark["nextFundingTime"].is_integer()&&mark["nextFundingTime"].i()>mark["time"].i(),
              "FUNDING_SCHEDULE");
        check(run.params.permits(side),"PARAMS_SIDE");
        available=std::min(available,J(hh_control::usable(capital,run.params)).num());
        const int stop=run.params.stop;
#else
        constexpr int stop=hh_control::baselineStop;
#endif
        const auto size=size_order(symbol_info,data[5],data[6],symbol,side,wallet,available,stop);
        const auto finish=Clock::now();

        return J::object({{"qty",size.first},{"tick",size.second},{"wallet",fmt(wallet)},
#ifdef HH_LIVE
                         {"symbol",symbol},{"target",symbol},{"activationId",run.id},
                         {"positionSide",hh_funds::hedgeLeg(side)},{"side",side},{"params",run.params.json()},
                         {"allocation",allocation},{"strategyCapital",capital},
                         {"nextFundingTime",mark["nextFundingTime"]},
#endif
                         {"budget",fmt(std::min(wallet,available))},
                         {"localRiskMs",std::chrono::duration<double,std::milli>(finish-start).count()}});
    }
    long long requests() {
        long long n=0;
        for (const auto& s:pool_) n+=s->requests.load();
        return n;
    }
    long long connections() {
        long long n=0;
        for (const auto& s:pool_) n+=s->connections.load();
        return n;
    }
};
