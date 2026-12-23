#pragma once

#include "common.hpp"
#include "control.hpp"
#include <curl/curl.h>
#include <openssl/hmac.h>
#include <algorithm>
#include <chrono>
#include <cctype>
#include <fstream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <stdexcept>
#include <string>
#include <utility>

struct DemoError : std::runtime_error {
    int code;
    bool uncertain;
    int status;
    std::string kind;
    DemoError(std::string k, int http=0, int c=0, bool unknown=false)
        : std::runtime_error(std::string(VENUE) + " " + k + " HTTP=" + std::to_string(http) +
              " code=" + std::to_string(c) + " uncertain=" + (unknown ? "1" : "0")),
          code(c), uncertain(unknown), status(http), kind(std::move(k)) {}
};

namespace hh_api {
using Clock = std::chrono::steady_clock;

struct Timer {
    double &elapsed;
    Clock::time_point start = Clock::now();
    ~Timer() {
        elapsed = std::chrono::duration<double,std::milli>(Clock::now()-start).count();
    }
};

enum class Method { Get, Post, Del, Validate };

// Return whether to sign. No caller-provided URL, host, suffix or query is accepted.
inline bool authorize(bool execution, Method method, const std::string& path, const Params& p) {
    for (const auto& kv : p) {
        std::string key = kv.first;
        for (char& ch : key) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
        if (key=="signature" || key=="timestamp" || key=="apikey" ||
            key=="secretkey" || key=="x-mbx-apikey")
            throw DemoError("policy");
    }
#ifdef HH_LIVE
    if (p.count("symbol") && !rotation::allows(p.at("symbol")))throw DemoError("symbol");
#endif
    if (method==Method::Get) {
        if (path=="/fapi/v1/time" || path=="/fapi/v1/exchangeInfo") return false;
#ifdef HH_LIVE
        if(execution&&(path=="/fapi/v1/fundingRate"||path=="/fapi/v1/income")){
            const bool income=path=="/fapi/v1/income";
            if(p.size()!=(income?5:4)||!p.count("symbol")||!p.count("startTime")||!p.count("endTime")||
               !p.count("limit")||p.at("limit")!="1000"||
               (income&&(!p.count("incomeType")||p.at("incomeType")!="FUNDING_FEE")))throw DemoError("policy");
            for(auto name:{"startTime","endTime"}){
                const auto& t=p.at(name);
                if(t.size()!=13||t.find_first_not_of("0123456789")!=std::string::npos)throw DemoError("policy");
            }
            if(p.at("startTime")>p.at("endTime"))throw DemoError("policy");
            return income;
        }
#endif
        if (!execution && path=="/fapi/v1/klines") return false;
        if (execution) {
#ifdef HH_LIVE
            if(path=="/fapi/v1/symbolConfig" && p.size()==1 && p.count("symbol") &&
               rotation::allows(p.at("symbol")))return true;
#endif
            if (path=="/fapi/v1/premiumIndex" || path=="/fapi/v1/ticker/bookTicker")
                return false;
            if (path=="/fapi/v1/accountConfig" || path=="/fapi/v1/positionSide/dual" ||
                path=="/fapi/v1/openOrders" || path=="/fapi/v1/order" ||
                path=="/fapi/v1/userTrades" || path=="/fapi/v1/openAlgoOrders" ||
                path=="/fapi/v1/algoOrder" || path=="/fapi/v3/account" ||
                path=="/fapi/v3/balance" || path=="/fapi/v3/positionRisk") return true;
        }
    } else if (execution) {
        const auto is = [&](const char* key, const char* value) {
            const auto it=p.find(key);
            return it!=p.end() && it->second==value;
        };
#ifdef HH_LIVE
        auto own=[&](const char* name,const char* suffix) {
            auto id=p.find(name);
            if(id==p.end())return false;
            const auto prefix=std::string(CLIENT_PREFIX)+suffix;
            return id->second.size()>prefix.size() && id->second.size()<=36 &&
                id->second.rfind(prefix,0)==0 &&
                id->second.find_first_not_of("0123456789_",prefix.size())==std::string::npos;
        };
        if(method==Method::Del && path=="/fapi/v1/algoOrder" && p.size()==1 && own("clientAlgoId","s"))
            return true;
        if(method!=Method::Post || !p.count("symbol") || !rotation::allows(p.at("symbol")) || p.count("reduceOnly") ||
           p.count("closePosition") || !p.count("quantity") || !hh_control::decimal(p.at("quantity")))
            throw DemoError("policy");
        const bool opens=(is("positionSide","LONG")&&is("side","BUY")) ||
                         (is("positionSide","SHORT")&&is("side","SELL"));
        const bool closes=(is("positionSide","LONG")&&is("side","SELL")) ||
                          (is("positionSide","SHORT")&&is("side","BUY"));
        if(path=="/fapi/v1/order" && p.size()==7 && is("type","MARKET") && is("newOrderRespType","RESULT") &&
           ((opens&&own("newClientOrderId","e")) || (closes&&own("newClientOrderId","x"))))
            return true;
        if(path=="/fapi/v1/algoOrder" && p.size()==9 && own("clientAlgoId","s") && closes &&
           is("type","STOP_MARKET") && is("algoType","CONDITIONAL") &&
           is("workingType","CONTRACT_PRICE") && p.count("triggerPrice") &&
           hh_control::decimal(p.at("triggerPrice")))return true;
#else
        if (method==Method::Del && (path=="/fapi/v1/order" || path=="/fapi/v1/algoOrder"))
            return true;
        if (((method==Method::Post && path=="/fapi/v1/order") ||
             (method==Method::Validate && path=="/fapi/v1/order/test")) &&
            (is("type","MARKET") || is("type","LIMIT"))) return true;
        if (method==Method::Post && path=="/fapi/v1/algoOrder" &&
            is("type","STOP_MARKET") && is("closePosition","true") &&
            (!p.count("algoType") || is("algoType","CONDITIONAL")) &&
            !p.count("quantity") && !p.count("reduceOnly")) return true;
#endif
    }
    throw DemoError("policy");
}

inline std::string escape(const std::string& str) {
    constexpr char hex[]="0123456789ABCDEF";
    std::string out;
    for (unsigned char c : str) {
        if ((c>='0' && c<='9') || (c>='a' && c<='z') || (c>='A' && c<='Z') ||
            c=='-' || c=='_' || c=='.' || c=='~') out+=static_cast<char>(c);
        else if (c==' ') out+='+';
        else { out+='%'; out+=hex[c>>4]; out+=hex[c&15]; }
    }
    return out;
}

inline std::string encode(const Params& params) {
    std::string result;
    for (const auto& kv : params) {
        if (!result.empty()) result+='&';
        result+=escape(kv.first)+'='+escape(kv.second);
    }
    return result;
}

inline std::string sign(const std::string& secret, const std::string& query) {
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int n=0;
    if (!HMAC(EVP_sha256(),secret.data(),static_cast<int>(secret.size()),
              reinterpret_cast<const unsigned char*>(query.data()),query.size(),digest,&n)
            || n!=32) throw DemoError("signing");
    constexpr char hex[]="0123456789abcdef";
    std::string result;
    result.reserve(2*n);
    for (unsigned i=0; i<n; ++i) {
        result+=hex[digest[i]>>4]; result+=hex[digest[i]&15];
    }
    return result;
}

inline DemoError classify(int status, int code, bool write) {
    if (code==-1006 || code==-1007 || status==408 || status==504)
        return DemoError(code==-1006 ? "network" : "timeout",status,code,write);
    if (status>=500) return DemoError("server",status,code,write);
    if (status>=300 && status<400) return DemoError("protocol",status,code,write);
    if (status==418 || status==429 || code==-1003 || code==-1015)
        return DemoError("rate_limit",status,code);
    if (code==-1021) return DemoError("clock",status,code);
    if (status==401 || status==403 || code==-1002 || code==-1022 ||
        code==-2014 || code==-2015) return DemoError("permission",status,code);
    return DemoError("rejected",status,code);
}

inline std::pair<std::string,std::string> credentials(const std::string& path) {
    try {
        std::ifstream file(path,std::ios::binary);
        char raw[16385];
        file.read(raw,sizeof(raw));
        if (file.eof() && !file.bad() && file.gcount()>0 && file.gcount()<16385) {
            const J obj=J::parse(std::string(raw,static_cast<size_t>(file.gcount())));
            auto extract=[&](const char* name) {
                const J& field=obj[name];
                if (!field.is_string()) throw DemoError("credentials");
                auto value=field.str();
                if (value.empty() || value.size()>1024 ||
                    !std::all_of(value.begin(),value.end(),
                        [](unsigned char c) {return c>=33 && c<=126;}))
                    throw DemoError("credentials");
                return value;
            };
            return {extract("apiKey"),extract("secretKey")};
        }
    } catch (...) { /* Never propagate parser text or credential contents. */ }
    throw DemoError("credentials");
}

struct Transfer {
    std::string body;
    bool limited=false;
    int attempts=0, max_attempts=1;
    std::function<bool()> permit;
    bool denied=false;
    static size_t receive(char* ptr,size_t size,size_t count,void* ctx) noexcept {
        auto& out=static_cast<Transfer*>(ctx)->body;
        constexpr size_t limit=16u*1024u*1024u;
        if (!size || count>(limit-out.size())/size) return 0;
        try { out.append(ptr,size*count); } catch (...) { return 0; }
        return size*count;
    }
    static size_t header(char* ptr,size_t size,size_t count,void* ctx) noexcept {
        const size_t n=size*count;
        constexpr std::string_view key="x-mbx-used-weight-1m:";
        if (n<=key.size() || !std::equal(key.begin(),key.end(),ptr,
                [](char a,unsigned char b){return a==std::tolower(b);})) return n;
        auto& limited=static_cast<Transfer*>(ctx)->limited;
        size_t pos=key.size();
        while (pos<n && (ptr[pos]==' ' || ptr[pos]=='\t')) ++pos;
        const auto start=pos;
        int weight=0;
        while (pos<n && ptr[pos]>='0' && ptr[pos]<='9') {
            weight=weight*10+(ptr[pos++]-'0');
            if (weight>=1800) {limited=true;return n;}
        }
        if (pos==start) limited=true;
        while (pos<n && std::isspace(static_cast<unsigned char>(ptr[pos]))) ++pos;
        if (pos!=n) limited=true;
        return n;
    }
#if LIBCURL_VERSION_NUM >= 0x075000
    // libcurl may try to replay a transfer after a stale persistent connection.
    // Gate each send, including its internal reconnect, before any HTTP bytes.
    static int before(void* ctx,char*,char*,int,int) noexcept {
        auto& t=*static_cast<Transfer*>(ctx);
        if (t.attempts>=t.max_attempts) return CURL_PREREQFUNC_ABORT;
        if(t.permit){
            bool ok=false;
            try{ok=t.permit();}catch(...){}
            if(!ok){t.denied=true;return CURL_PREREQFUNC_ABORT;}
        }
        ++t.attempts;
        return CURL_PREREQFUNC_OK;
    }
#endif
};

class Client {
    const bool execution_;
    const std::string path_;
    std::mutex mutex_;
    std::unique_ptr<CURL,decltype(&curl_easy_cleanup)> handle_{nullptr,&curl_easy_cleanup};
    Clock::time_point synced_{};

    CURL* handle() {
        static const auto init=curl_global_init(CURL_GLOBAL_DEFAULT);
        if (init!=CURLE_OK) throw DemoError("transport");
        if (!handle_) handle_.reset(curl_easy_init());
        if (!handle_) throw DemoError("transport");
        return handle_.get();
    }

    J send(Method method,const std::string& path,const std::string& query,
           const std::string& key,const std::function<bool()>& permit={}) {
        const bool write=method!=Method::Get;
        const bool post=method==Method::Post || method==Method::Validate;
#ifdef HH_LIVE
        std::string url="https://fapi.binance.com";
#else
        std::string url=execution_ ? "https://demo-fapi.binance.com" : "https://fapi.binance.com";
#endif
        url+=path;
        if (!post && !query.empty()) url+='?'+query;
        Transfer t;
        t.max_attempts=write ? 1 : 2;t.permit=permit;
#ifdef HH_CONTROL
#if LIBCURL_VERSION_NUM < 0x075000
#error A controlled build requires libcurl 7.80+ for pre-send revocation
#endif
        // Guard every exchange mutation, including exits and stop cancellation.
        // No shutdown cleanup order is allowed after a manual handover.
        if(write)t.permit=[&]{
            return hh_control::running() && (!permit || permit()) && hh_control::running();
        };
#endif
#if LIBCURL_VERSION_NUM < 0x075000
        if(permit)throw DemoError("not_sent");
#endif
        std::unique_ptr<curl_slist,decltype(&curl_slist_free_all)> headers(nullptr,&curl_slist_free_all);
        auto add=[&](const std::string& line) {
            auto* next=curl_slist_append(headers.get(),line.c_str());
            if (!next) throw DemoError("transport");
            headers.release();
            headers.reset(next);
        };
        add("Accept: application/json");
        if (!key.empty()) add("X-MBX-APIKEY: "+key);
        if (post) {
            add("Content-Type: application/x-www-form-urlencoded");
            add("Expect:");
        }
        CURL* h=handle();
        // Reset per-request pointers, authentication and verbs, retain TLS connections.
        struct Reset {CURL* h; ~Reset(){curl_easy_reset(h);}} reset{h};
        auto set=[&](CURLoption opt,auto value) {
            if (curl_easy_setopt(h,opt,value)!=CURLE_OK) throw DemoError("transport");
        };
        set(CURLOPT_URL,url.c_str());
        set(CURLOPT_PROXY,"");
        set(CURLOPT_FOLLOWLOCATION,0L);
        set(CURLOPT_MAXREDIRS,0L);
        set(CURLOPT_NOSIGNAL,1L);
        set(CURLOPT_VERBOSE,0L);
        set(CURLOPT_SSL_VERIFYPEER,1L);
        set(CURLOPT_SSL_VERIFYHOST,2L);
        set(CURLOPT_HTTP_VERSION,static_cast<long>(CURL_HTTP_VERSION_1_1));
        set(CURLOPT_TCP_KEEPALIVE,1L);
        set(CURLOPT_TIMEOUT_MS,execution_ ? 8000L : 5000L);
        set(CURLOPT_HTTPHEADER,headers.get());
        set(CURLOPT_WRITEFUNCTION,&Transfer::receive);
        set(CURLOPT_WRITEDATA,&t);
        if (!execution_) {
            set(CURLOPT_HEADERFUNCTION,&Transfer::header);
            set(CURLOPT_HEADERDATA,&t);
        }
#if LIBCURL_VERSION_NUM >= 0x075000
        set(CURLOPT_PREREQFUNCTION,&Transfer::before);
        set(CURLOPT_PREREQDATA,&t);
#else
        // Older libcurl has no pre-request hook. Avoid stale-socket write replays.
        if (write) set(CURLOPT_FRESH_CONNECT,1L);
#endif
        if (post) {
            set(CURLOPT_POST,1L);
            set(CURLOPT_POSTFIELDSIZE_LARGE,static_cast<curl_off_t>(query.size()));
            set(CURLOPT_POSTFIELDS,query.c_str());
        } else if (method==Method::Del) {
            set(CURLOPT_CUSTOMREQUEST,"DELETE");
        } else set(CURLOPT_HTTPGET,1L);
        const auto result=curl_easy_perform(h);
        long http=0,opened=0;
        curl_easy_getinfo(h,CURLINFO_RESPONSE_CODE,&http);
        curl_easy_getinfo(h,CURLINFO_NUM_CONNECTS,&opened);
        connections+=opened;
        requests+=std::max(1,t.attempts);
        const int status=static_cast<int>(http);
        if(t.denied&&!t.attempts)throw DemoError("not_sent");
        if (result!=CURLE_OK)
            throw DemoError(result==CURLE_OPERATION_TIMEDOUT ? "timeout" : "network",status,0,write);
        if (t.limited) throw DemoError("rate_limit",status);
        J obj;
        int code=0;
        try {
            obj=J::parse(t.body);
            if (obj.is_object() && obj.contains("code") && obj["code"].is_number()) {
                const auto c=obj["code"].i();
                if (c>=std::numeric_limits<int>::min() && c<=std::numeric_limits<int>::max())
                    code=static_cast<int>(c);
            }
        } catch (...) {
            if (status<200 || status>=300) throw classify(status,0,write);
            throw DemoError("protocol",status,0,write);
        }
        if (status<200 || status>=300 || code<0) throw classify(status,code,write);
        if (!obj.is_object() && (write || !obj.is_array())) throw DemoError("protocol",status,0,write);
        return obj;
    }

    J sync(const std::string& query={}) {
        const auto start=now_ms();
        J response=send(Method::Get,"/fapi/v1/time",query,"");
        const auto end=now_ms();
        long long stamp=0;
        try {
            if (response.is_object() && response.contains("serverTime") && response["serverTime"].is_integer())
                stamp=response["serverTime"].i();
        } catch (...) {throw DemoError("protocol",200);}
        if (stamp<=0) throw DemoError("protocol",200);
        offset_ms=stamp-(start+(end-start)/2);
        synced_=Clock::now();
        return response;
    }

protected:
    Client(bool execution, std::string path) : execution_(execution), path_(std::move(path)) {}
    J call(Method method,const std::string& path,Params p,const std::function<bool()>& permit={}) {
        const std::lock_guard<std::mutex> lock(mutex_);
        Timer timer{last_ms};
        const bool signed_call=authorize(execution_,method,path,p);
#ifdef HH_CONTROL
        if(method!=Method::Get && !hh_control::running())throw DemoError("not_sent");
#ifdef HH_LIVE
        // Only the validated exit prefix can bypass the opening permit.
        if(method==Method::Post && path=="/fapi/v1/order" && !permit &&
           p.at("newClientOrderId").rfind(std::string(CLIENT_PREFIX)+"x",0)!=0)throw DemoError("not_sent");
#else
        if(method==Method::Post && path=="/fapi/v1/order" &&
           !p.count("reduceOnly") && !permit)throw DemoError("not_sent");
#endif
#endif
        if (path=="/fapi/v1/time") return sync(encode(p));
        if (method==Method::Post && path=="/fapi/v1/algoOrder") p["algoType"]="CONDITIONAL";
        if (!signed_call) return send(method,path,encode(p),"");
        auto keys=credentials(path_);
        if (synced_==Clock::time_point{} || Clock::now()-synced_>=std::chrono::seconds(300)) sync();
        p.emplace("recvWindow","5000");
        p["timestamp"]=std::to_string(now_ms()+offset_ms);
        auto query=encode(p);
        query+="&signature="+sign(keys.second,query);
        try {
            return send(method,path,query,keys.first,permit);
        } catch (const DemoError& e) {
            if (e.kind=="clock") synced_=Clock::time_point{};
            throw;
        }
    }
public:
    long long offset_ms=0,requests=0,connections=0;
    double last_ms=0;
    void close() {
        const std::lock_guard<std::mutex> lock(mutex_);
        handle_.reset();
    }
};
} // namespace hh_api

class Demo final : public hh_api::Client {
public:
    explicit Demo(std::string credentialPath):Client(true,std::move(credentialPath)) {}
    J get(std::string path,Params p={}) {return call(hh_api::Method::Get,path,std::move(p));}
    J guardedOrder(Params p,const std::function<bool()>& permit){
        check(bool(permit),"missing entry permit");
        return call(hh_api::Method::Post,"/fapi/v1/order",std::move(p),permit);
    }
    J post(std::string path,Params p) {return call(hh_api::Method::Post,path,std::move(p));}
    J del(std::string path,Params p) {return call(hh_api::Method::Del,path,std::move(p));}
    J validate(Params p) {return call(hh_api::Method::Validate,"/fapi/v1/order/test",std::move(p));}
};

class Public final : public hh_api::Client {
public:
    Public():Client(false,"") {}
    J get(std::string path,Params p={}) {return call(hh_api::Method::Get,path,std::move(p));}
};
