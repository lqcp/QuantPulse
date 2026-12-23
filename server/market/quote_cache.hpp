#pragma once
#include "stream.hpp"
#include "sizing.hpp"

// Read-only prices from the compiled execution venue. A missing pair must go through a separate
// verification path. This module has no credentials or configurable endpoint.
namespace demo_quote {
#ifdef HH_LIVE
inline constexpr char host[]="fstream.binance.com";
#else
inline constexpr char host[]="demo-fstream.binance.com";
#endif
enum Feed { Mark=0, Book=1 };
inline constexpr long long max_age_ms[]={1500,1000};
inline constexpr long long future_ms=250;
inline bool valid_symbol(const std::string& s){
    return s.size()>4 && s.size()<=34 && s.compare(s.size()-4,4,"USDT")==0 &&
        s.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")==std::string::npos;
}
inline std::string route(Feed feed,const std::string& symbol){
    check(valid_symbol(symbol),"QUOTE_SYMBOL");
    auto name=hhws::lower(symbol);
    return feed==Mark?"/market/ws/"+name+"@markPrice@1s":"/public/ws/"+name+"@bookTicker";
}

struct Sample {
    long long event=0,stamp=0,sequence=0,received=0,nextFunding=0;
    double steady=0;
    std::string price,ask;
    long long age(long long wall,double now) const {
        if(!stamp||wall<received||now<steady) return -1;
        // Include transport delay even if the wall clock adjusts backwards.
        auto elapsed=static_cast<long long>(now-steady);
        return std::max(wall-stamp,elapsed+std::max(0LL,received-stamp));
    }
};
inline bool decode(Feed feed,const std::string& symbol,const J& e,Sample& out,
                   long long wall,double now){
    if(!e.is_object()||!e["s"].is_string()||e["s"].str()!=symbol||
       !e["e"].is_string()||e["e"].str()!=(feed==Mark?"markPriceUpdate":"bookTicker")||
       (e.contains("st")&&(!e["st"].is_integer()||e["st"].i()!=1))||
       !e["E"].is_integer()) return false;
    auto valid_time=[&](long long t){
        return t>0&&t>=wall-max_age_ms[feed]&&t<=wall+future_ms;
    };
    out.event=e["E"].i();
    if(!valid_time(out.event)) return false;
    out.received=wall;out.steady=now;
    long double tmp=0;
    if(feed==Mark){
        if(!hhws::price(e["p"],tmp)) return false;
        out.stamp=out.sequence=out.event;
        out.price=e["p"].str();
#ifdef HH_LIVE
        if(!e["T"].is_integer()||e["T"].i()<=out.stamp)return false;
        out.nextFunding=e["T"].i();
#endif
    }else{
        using sizing_detail::Decimal;
        if(!e["u"].is_integer()||e["u"].i()<=0||!e["T"].is_integer()||
           !valid_time(e["T"].i())||e["T"].i()>out.event||
           !hhws::price(e["b"],tmp)||!hhws::price(e["a"],tmp)||
           !hhws::price(e["B"],tmp)||!hhws::price(e["A"],tmp)||
           !(Decimal::field(e["b"])<Decimal::field(e["a"]))) return false;
        out.stamp=e["T"].i();out.sequence=e["u"].i();
        out.price=e["b"].str();out.ask=e["a"].str();
    }
    return true;
}

// The owner serializes state changes. Generation checks also reject delayed
// callbacks when a symbol has been switched away and then selected again.
struct Pair {
    struct Channel {
        bool up=false;
        long long messages=0,reconnects=0,rejected=0,last_seq=0,last_event=0,last_stamp=0;
        const char* error=nullptr;
        Sample value;
    } ch[2];
    std::string symbol;
    uint64_t generation=0;
    long long version=0;
    double joined=0;
    void reset(const std::string& s){
        symbol=s;++generation;++version;
        for(auto& c:ch) c=Channel{};
    }
    bool online() const {return ch[Mark].up&&ch[Book].up;}
    void link(Feed feed,bool up,double now,const char* error=nullptr){
        ++version;
        auto& c=ch[feed];
        c.up=up;c.error=error;
        if(!up) ++c.reconnects;
        // Keep high water marks across reconnects so replayed events cannot
        // repopulate either half of the pair.
        for(auto& x:ch) x.value=Sample{};
        joined=now;
    }
    bool ingest(uint64_t g,Feed feed,const J& e,long long wall,double now){
        if(g!=generation||!online()||now<joined) return false;
        auto& c=ch[feed];
        Sample tick;
        if(!decode(feed,symbol,e,tick,wall,now)||tick.sequence<=c.last_seq||
           tick.event<c.last_event||tick.stamp<c.last_stamp){
            c.value=Sample{};++c.rejected;return false;
        }
        c.last_seq=tick.sequence;c.last_event=tick.event;c.last_stamp=tick.stamp;
        c.value=std::move(tick);++c.messages;
        return true;
    }
    J snapshot(const std::string& s,long long wall,double now) const {
        if(!online()||s.empty()||s!=symbol) return J();
        const auto& m=ch[Mark].value;
        const auto& b=ch[Book].value;
        auto ma=m.age(wall,now),ba=b.age(wall,now);
        if(ma<0||ba<0||ma>max_age_ms[Mark]||ba>max_age_ms[Book]) return J();
        return J::object({
            {"mark",J::object({{"symbol",s},{"markPrice",m.price},{"time",m.stamp},{"nextFundingTime",m.nextFunding}})},
            {"book",J::object({{"symbol",s},{"bidPrice",b.price},{"askPrice",b.ask},{"time",b.stamp}})},
            {"markAgeMs",ma},{"bookAgeMs",ba},{"version",version},{"recvMonoMs",now}});
    }
    J stats(long long wall,double now) const {
        auto status=[&](Feed f){
            const auto& c=ch[f];auto age=c.value.age(wall,now);
            return J::object({{"connected",c.up},{"messages",c.messages},{"reconnects",c.reconnects},
                {"rejected",c.rejected},{"ageMs",age<0?J():J(age)},{"error",c.error?J(c.error):J()}});
        };
        return J::object({{"symbol",symbol.empty()?J():J(symbol)},{"connected",online()},{"version",version},
            {"ready",!snapshot(symbol,wall,now).is_null()},{"mark",status(Mark)},{"book",status(Book)}});
    }
};

inline void upgrade(hhws::Wire& ws,Feed feed,const std::string& symbol){
    unsigned char nonce[16];
    hhws::require(RAND_bytes(nonce,sizeof nonce)==1,"WS_NONCE");
    auto key=hhws::b64(nonce,sizeof nonce);
    ws.send("GET "+route(feed,symbol)+" HTTP/1.1\r\nHost: "+host+
        "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "+key+
        "\r\nSec-WebSocket-Version: 13\r\n\r\n");
    size_t end;
    while((end=ws.buf.find("\r\n\r\n"))==std::string::npos){
        hhws::require(ws.buf.size()<16384,"WS_HEADER_LIMIT");ws.fill();
    }
    hhws::require(end<=16384,"WS_HEADER_LIMIT");
    hhws::validate_upgrade(ws.buf.substr(0,end),key);
    ws.pos=end+4;
}
} // namespace demo_quote

class QuoteCache {
    using Feed=demo_quote::Feed;
    using Lock=std::lock_guard<std::mutex>;
    mutable std::mutex mutex_;
    std::mutex lifecycle_;
    std::condition_variable wake_;
    demo_quote::Pair pair_;
    bool closed_=false;
    std::thread workers_[2];
    int sockets_[2]={-1,-1};

    void reset(const std::string& symbol){
        pair_.reset(symbol);
        for(auto fd:sockets_) if(fd>=0) ::shutdown(fd,SHUT_RDWR);
        wake_.notify_all();
    }
    void release(Feed feed){
        auto& fd=sockets_[feed];
        if(fd>=0){::close(fd);fd=-1;}
    }
    static void timeout(int fd,int option,int sec){
        timeval tv{sec,0};
        hhws::require(::setsockopt(fd,SOL_SOCKET,option,&tv,sizeof tv)==0,"SOCKET_TIMEOUT");
    }
    int connect_socket(Feed feed,uint64_t g){
        addrinfo hints{},*raw=nullptr;
        hints.ai_socktype=SOCK_STREAM;hints.ai_family=AF_UNSPEC;
        hhws::require(::getaddrinfo(demo_quote::host,"443",&hints,&raw)==0,"DNS");
        std::unique_ptr<addrinfo,decltype(&freeaddrinfo)> info(raw,freeaddrinfo);
        for(auto ai=raw;ai;ai=ai->ai_next){
            int fd,rc;
            {
                Lock lock(mutex_);
                hhws::require(g==pair_.generation,"CANCELLED");
                fd=::socket(ai->ai_family,ai->ai_socktype|SOCK_NONBLOCK|SOCK_CLOEXEC,ai->ai_protocol);
                if(fd<0) continue;
                sockets_[feed]=fd;
                rc=::connect(fd,ai->ai_addr,ai->ai_addrlen);
                if(rc<0&&errno==EINPROGRESS) rc=1;
            }
            if(rc==1){
                pollfd p{fd,POLLOUT,0};
                int err=0;socklen_t len=sizeof err;
                if(::poll(&p,1,5000)>0&&::getsockopt(fd,SOL_SOCKET,SO_ERROR,&err,&len)==0&&!err) rc=0;
            }
            if(!rc&&::fcntl(fd,F_SETFL,0)==0){
                timeout(fd,SO_RCVTIMEO,8);timeout(fd,SO_SNDTIMEO,8);return fd;
            }
            Lock lock(mutex_);release(feed);
        }
        throw hhws::Failure{"TCP_CONNECT"};
    }
    void session(Feed feed,uint64_t g,const std::string& symbol){
        using hhws::require;
        auto ctx=std::unique_ptr<SSL_CTX,decltype(&SSL_CTX_free)>(SSL_CTX_new(TLS_client_method()),SSL_CTX_free);
        require(ctx&&SSL_CTX_set_min_proto_version(ctx.get(),TLS1_2_VERSION)==1&&
                SSL_CTX_set_default_verify_paths(ctx.get())==1,"TLS_CA");
        SSL_CTX_set_verify(ctx.get(),SSL_VERIFY_PEER,nullptr);
        int fd=connect_socket(feed,g);
        auto ssl=std::unique_ptr<SSL,decltype(&SSL_free)>(SSL_new(ctx.get()),SSL_free);
        require(ssl&&SSL_set_tlsext_host_name(ssl.get(),demo_quote::host)==1&&
            SSL_set1_host(ssl.get(),demo_quote::host)==1&&SSL_set_fd(ssl.get(),fd)==1&&
            SSL_connect(ssl.get())==1&&SSL_get_verify_result(ssl.get())==X509_V_OK,"TLS_VERIFY");
        hhws::Wire ws(ssl.get());
        demo_quote::upgrade(ws,feed,symbol);
        // A book ticker is event-driven. A quiet book expires in snapshot()
        // without repeatedly reopening the socket before the server ping.
        if(feed==demo_quote::Book) timeout(fd,SO_RCVTIMEO,210);
        const auto start=mono_ms();
        {
            Lock lock(mutex_);
            if(g!=pair_.generation) return;
            pair_.link(feed,true,mono_ms());
        }
        bool partial=false;std::string message;
        while(mono_ms()-start<hhws::rotate_ms){
            const auto f=ws.read();
            auto wall=now_ms();auto now=mono_ms();
            if(f.op==8) throw hhws::Failure{"WS_CLOSE"};
            if(f.op==9){ws.send(hhws::masked(10,f.bytes));continue;}
            if(f.op==10) continue;
            require((partial==(f.op==0))&&message.size()+f.bytes.size()<=hhws::cap,"WS_FRAGMENT");
            message+=f.bytes;partial=!f.fin;
            if(partial) continue;
            const auto event=J::parse(message);message.clear();
            require(event.is_object()&&!event.contains("error")&&!event.contains("code")&&
                    event["e"].str("")!="serverShutdown","WS_EVENT");
            Lock lock(mutex_);
            if(g!=pair_.generation) return;
            pair_.ingest(g,feed,event,wall,now);
        }
    }
    void run(Feed feed){
        sigset_t blocked;sigemptyset(&blocked);sigaddset(&blocked,SIGPIPE);
        pthread_sigmask(SIG_BLOCK,&blocked,nullptr);
        int backoff=1000;
        for(;;){
            std::unique_lock<std::mutex> lock(mutex_);
            wake_.wait(lock,[&]{return closed_||!pair_.symbol.empty();});
            if(closed_) return;
            auto g=pair_.generation;auto symbol=pair_.symbol;
            lock.unlock();
            auto began=mono_ms();
            const char* error=nullptr;
            try{session(feed,g,symbol);}
            catch(const hhws::Failure& e){error=e.code;}
            catch(...){error="WS_PROTOCOL";}
            lock.lock();
            release(feed);
            if(g!=pair_.generation){backoff=1000;continue;}
            pair_.link(feed,false,mono_ms(),error);
            if(mono_ms()-began>=60000) backoff=1000;
            if(error){
                bool changed=wake_.wait_for(lock,std::chrono::milliseconds(backoff+now_ms()%501),
                                            [&]{return g!=pair_.generation;});
                backoff=changed?1000:std::min(backoff*2,60000);
            }
        }
    }
public:
    ~QuoteCache(){close();}
    void select(const std::string& symbol){
        Lock life(lifecycle_);Lock lock(mutex_);
        check(!closed_,"QUOTE_CLOSED");
        if(!symbol.empty()){
            check(demo_quote::valid_symbol(symbol),"QUOTE_SYMBOL");
            for(auto feed:{demo_quote::Mark,demo_quote::Book})
                if(!workers_[feed].joinable()) workers_[feed]=std::thread(&QuoteCache::run,this,feed);
        }
        if(symbol!=pair_.symbol) reset(symbol);
    }
    J snapshot(const std::string& symbol) const {
        Lock lock(mutex_);return pair_.snapshot(symbol,now_ms(),mono_ms());
    }
    J stats() const {
        Lock lock(mutex_);return pair_.stats(now_ms(),mono_ms());
    }
    void close(){
        Lock life(lifecycle_);
        {
            Lock lock(mutex_);
            if(closed_) return;
            closed_=true;reset("");
        }
        for(auto& worker:workers_) if(worker.joinable()) worker.join();
    }
};
