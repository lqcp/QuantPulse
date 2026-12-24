#pragma once
#include "common.hpp"
#include "candle_tap.hpp"
#include <openssl/ssl.h>
#include <openssl/evp.h>
#include <openssl/rand.h>
#include <netdb.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <poll.h>
#include <signal.h>
#include <unistd.h>

// Only public USD-M candlesticks are requested. No account stream or fallback.
namespace hhws {
inline constexpr const char *host="fstream.binance.com";
inline constexpr long long slot_ms=BAR*1000;
inline constexpr size_t cap=65536, batch=64;
inline constexpr double silence_ms=45000, rotate_ms=(23*3600+45*60)*1000.0;
struct Failure {const char *code;};
inline void require(bool b,const char *code){if(!b) throw Failure{code};}
inline std::string lower(std::string x){
    for(auto &c:x) if(c>='A'&&c<='Z') c+=32;
    return x;
}
inline std::string trim(const std::string& x){
    auto a=x.find_first_not_of(" \t\r\n");
    return a==std::string::npos?"":x.substr(a,x.find_last_not_of(" \t\r\n")-a+1);
}
inline std::string b64(const unsigned char* p,int n){
    std::string s(4*((n+2)/3)+1,0);
    int len=EVP_EncodeBlock(reinterpret_cast<unsigned char*>(s.data()),p,n);
    require(len>0,"BASE64");s.resize(len);return s;
}
inline std::string accept_key(const std::string& key){
    std::string x=key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    unsigned char d[EVP_MAX_MD_SIZE];unsigned n=0;
    require(EVP_Digest(x.data(),x.size(),d,&n,EVP_sha1(),nullptr)==1,"WS_ACCEPT");
    return b64(d,n);
}
inline void validate_upgrade(const std::string& header,const std::string& key){
    std::istringstream in(header);std::string line,protocol;
    int status=0;
    std::getline(in,line);
    std::istringstream(line)>>protocol>>status;
    require(protocol=="HTTP/1.1"&&status==101,"WS_UPGRADE");
    std::map<std::string,std::string> fields;
    while(std::getline(in,line)){
        auto cut=line.find(':');
        if(cut==std::string::npos) continue;
        fields[lower(trim(line.substr(0,cut)))]=trim(line.substr(cut+1));
    }
    bool upgraded=false;
    std::istringstream connection(lower(fields["connection"]));
    while(std::getline(connection,line,',')) if(trim(line)=="upgrade") upgraded=true;
    require(upgraded&&lower(fields["upgrade"])=="websocket"&&
        fields["sec-websocket-accept"]==accept_key(key)&&
        !fields.count("sec-websocket-extensions")&&!fields.count("sec-websocket-protocol"),"WS_HEADERS");
}
inline std::string masked(int op,const std::string& data){
    size_t n=data.size();
    require(n<=65535&&(op<8||n<=125),"WS_SIZE");
    std::string out(1,static_cast<char>(128|op));
    if(n<126) out+=static_cast<char>(128|n);
    else {out+=char(254);out+=char(n>>8);out+=char(n&255);}
    unsigned char key[4];
    require(RAND_bytes(key,4)==1,"WS_MASK");
    out.append(reinterpret_cast<char*>(key),4);
    for(size_t i=0;i<n;i++) out+=char(data[i]^key[i%4]);
    return out;
}
struct Wire {
    SSL* tls;
    std::string buf;
    size_t pos=0;
    explicit Wire(SSL* p): tls(p){}
    void fill(){
        char block[16384];
        int n=SSL_read(tls,block,sizeof block);
        require(n>0,"WS_READ");
        if(pos){buf.erase(0,pos);pos=0;}
        buf.append(block,n);
    }
    std::string take(size_t n){
        while(buf.size()-pos<n) fill();
        auto r=buf.substr(pos,n);pos+=n;return r;
    }
    void send(const std::string& bytes){
        size_t i=0;
        while(i<bytes.size()){
            int n=SSL_write(tls,bytes.data()+i,static_cast<int>(bytes.size()-i));
            require(n>0,"WS_WRITE");i+=n;
        }
    }
    void upgrade(){
        unsigned char nonce[16];require(RAND_bytes(nonce,16)==1,"WS_NONCE");
        auto key=b64(nonce,16);
        send(std::string("GET /market/ws HTTP/1.1\r\nHost: ")+host+
            "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "+key+
            "\r\nSec-WebSocket-Version: 13\r\n\r\n");
        size_t end;
        while((end=buf.find("\r\n\r\n"))==std::string::npos){
            require(buf.size()<16384,"WS_HEADER_LIMIT");fill();
        }
        require(end<=16384,"WS_HEADER_LIMIT");
        validate_upgrade(buf.substr(0,end),key);
        pos=end+4; // Keep any frame already read with the HTTP response.
    }
    struct Frame {bool fin;int op;std::string bytes;};
    Frame read(){
        auto head=take(2);
        unsigned char a=head[0],b=head[1];
        int op=a&15;bool fin=a&128;
        require(!(a&112)&&!(b&128)&&(op==0||op==1||op==8||op==9||op==10),"WS_FRAME");
        require(op<8||(fin&&b<=125),"WS_CONTROL");
        uint64_t n=b;
        if(b>=126){
            n=0;
            for(unsigned char c:take(b==126?2:8)) n=(n<<8)|c;
            require(b==126?(n>=126&&n<65536):n>=65536,"WS_LENGTH");
        }
        require(n<=cap,"WS_LIMIT");return {fin,op,take(n)};
    }
};
inline bool integer(const J& v){
    return v.is_number()&&v.num()>=0&&v.num()<1e16L&&std::floor(v.num())==v.num();
}
inline bool price(const J& j,long double& value){
    if(!j.is_string()) return false;
    auto x=j.str();
    if(x.empty()||x.size()>48||x.front()=='.'||x.back()=='.'||
       x.find_first_not_of("0123456789.")!=std::string::npos||std::count(x.begin(),x.end(),'.')>1) return false;
    char *end=nullptr;
    value=std::strtold(x.c_str(),&end);
    return end==x.data()+x.size()&&std::isfinite(value)&&value>0;
}
} // namespace hhws

class MarketStream {
    friend class RollingMarket;
#ifdef HH_OFFLINE_TEST
    friend struct MarketSnapshotTest;
#endif
    using Lock=std::lock_guard<std::mutex>;
    struct Print {
        long long slot=0, event=0, recv=0, trades=0;
        long double value=0;
        std::string opening;
    };
    // Closed-bar history and the original first print are kept separately.
    struct Latest {
        long long event=0,recv=0,trades=0;
        std::string price;
        void update(const Latest& other){
            if(other.event>event && (other.event/hhws::slot_ms!=event/hhws::slot_ms || other.trades>=trades))
                *this=other;
            else if(other.event==event && other.trades==trades && other.price!=price)
                price.clear(); // conflicting prints, wait for a newer event
        }
    };
    std::map<std::string,Latest> latest_;
    std::mutex mutex_,lifecycle_;
    std::condition_variable wake_;
    std::thread worker_;
    std::atomic<bool> stop_{false};
    std::set<std::string> names_,seen_,fresh_;
    std::map<std::string,Print> prints_;
    int fd_=-1;
    bool connected_=false;
    bool managed_=false;
    double opened_=0,last_print_=0;
    size_t subscribed_=0;
    long long messages_=0,reconnects_=0,latest_e_=0,latest_ms_=0;
    double last_data_=0;
    std::string error_;

    bool online() const {return connected_&&!stop_&&mono_ms()-last_data_<hhws::silence_ms;}
    bool wait_ms(int ms){
        std::unique_lock<std::mutex> lock(mutex_);
        return wake_.wait_for(lock,std::chrono::milliseconds(ms),[this]{return stop_.load();});
    }
    void release(){
        Lock lock(mutex_);
        if(fd_>=0){::close(fd_);fd_=-1;}
    }
    void timeout(int sec){
        timeval tv{sec,0};
        hhws::require(::setsockopt(fd_,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof tv)==0,"SOCKET_TIMEOUT");
    }
    void connect_socket(){
        addrinfo hints{},*raw=nullptr;
        hints.ai_family=AF_UNSPEC;hints.ai_socktype=SOCK_STREAM;
        hhws::require(::getaddrinfo(hhws::host,"443",&hints,&raw)==0,"DNS");
        std::unique_ptr<addrinfo,decltype(&freeaddrinfo)> info(raw,freeaddrinfo);
        for(auto ai=raw;ai&&!stop_;ai=ai->ai_next){
            int s=::socket(ai->ai_family,ai->ai_socktype|SOCK_CLOEXEC|SOCK_NONBLOCK,ai->ai_protocol);
            if(s<0) continue;
            {Lock lock(mutex_);fd_=s;}
            int rc=::connect(s,ai->ai_addr,ai->ai_addrlen);
            if(rc<0&&errno==EINPROGRESS){
                pollfd p{s,POLLOUT,0};
                int err=0;socklen_t len=sizeof err;
                if(::poll(&p,1,6000)>0&&::getsockopt(s,SOL_SOCKET,SO_ERROR,&err,&len)==0&&!err) rc=0;
            }
            if(rc==0&&::fcntl(s,F_SETFL,0)==0){
                timeval tv{10,0};timeout(10);
                hhws::require(::setsockopt(s,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof tv)==0,"SOCKET_TIMEOUT");
                return;
            }
            release();
        }
        throw hhws::Failure{"TCP_CONNECT"};
    }
    void candle(const J& ev,long long recv){
        hh_candles::capture(ev,recv);
        const auto& k=ev["k"];
        if(!k.is_object()||ev["e"].str("")!="kline"||k["i"].str("")!="30m") return;
        auto s=ev["s"].str("");
        if(!names_.count(s)||k["s"].str("")!=s||!k["x"].is_bool()||k["x"].flag()) return;
        if(!hhws::integer(k["t"])||!hhws::integer(k["T"])||!hhws::integer(k["n"])||!hhws::integer(ev["E"])) return;
        long long t=k["t"].i(),e=ev["E"].i(),n=k["n"].i();
        if(t!=recv/hhws::slot_ms*hhws::slot_ms||k["T"].i()!=t+hhws::slot_ms-1||
           e<t||e>=t+hhws::slot_ms||e>recv+5000) return;
        long double o=0,h=0,l=0,c=0;
        if(n&&(!hhws::price(k["o"],o)||!hhws::price(k["h"],h)||!hhws::price(k["l"],l)||
               !hhws::price(k["c"],c)||o<l||o>h||c<l||c>h)) return;
        Lock lock(mutex_);
        ++messages_;seen_.insert(s);last_data_=mono_ms();
        latest_ms_=recv;latest_e_=std::max(latest_e_,e);
        if(!n) return;
        if(connected_&&e>=recv-5000) last_print_=last_data_;
        auto& p=prints_[s];
        if(p.slot!=t/1000||!p.event) p={t/1000,e,recv,n,o,k["o"].str()};
        else if(p.value!=o) p.opening.clear(); // Disagreeing opens invalidate the entire slot.
        else p.trades=std::max(p.trades,n);
        auto& last=latest_[s];
        if(e<=recv+250)last.update({e,recv,n,k["c"].str()});
        fresh_.insert(s);
    }
    void serve(hhws::Wire& ws){
        const auto began=mono_ms();
        std::map<long long,size_t> pending;
        J params=J::array();
        int seq=0;size_t count=0;
        for(const auto& s:names_){
            params.push_back(hhws::lower(s)+"@kline_30m");
            if(++count==names_.size()||params.size()==hhws::batch){
                if(stop_||(seq&&seq%5==0&&wait_ms(1050))) return;
                pending[++seq]=params.size();
                ws.send(hhws::masked(1,J::object({{"method","SUBSCRIBE"},{"params",params},{"id",seq}}).dump()));
                params=J::array();
            }
        }
        std::string message;bool partial=false;
        while(!stop_){
            auto now=mono_ms();
            if(!managed_&&now-began>=hhws::rotate_ms){ws.send(hhws::masked(8,std::string("\x03\xe8",2)));return;}
            hhws::require(pending.empty()? now-last_data_<hhws::silence_ms : now-began<15000,"WS_STALE");
            auto f=ws.read();auto received=now_ms();
            if(f.op==8){ws.send(hhws::masked(8,f.bytes));throw hhws::Failure{"WS_CLOSE"};}
            if(f.op==9){ws.send(hhws::masked(10,f.bytes));continue;}
            if(f.op==10) continue;
            hhws::require((partial==(f.op==0))&&message.size()+f.bytes.size()<=hhws::cap,"WS_FRAGMENT");
            message+=f.bytes;partial=!f.fin;
            if(partial) continue;
            const auto ev=J::parse(message);
            message.clear();
            hhws::require(ev.is_object()&&!ev.contains("code")&&!ev.contains("error"),"WS_REJECTED");
            if(ev.contains("id")){
                hhws::require(hhws::integer(ev["id"])&&ev.contains("result")&&ev["result"].is_null(),"WS_ACK");
                auto it=pending.find(ev["id"].i());
                hhws::require(it!=pending.end(),"WS_ACK_ID");
                Lock lock(mutex_);
                subscribed_+=it->second;pending.erase(it);
                if(pending.empty()){
                    timeout(45);connected_=true;error_.clear();last_data_=mono_ms();
                    opened_=began;last_print_=0;
                }
            }else candle(ev,received);
        }
    }
    void session(){
        auto ctx=std::unique_ptr<SSL_CTX,decltype(&SSL_CTX_free)>(SSL_CTX_new(TLS_client_method()),SSL_CTX_free);
        hhws::require(ctx&&SSL_CTX_set_min_proto_version(ctx.get(),TLS1_2_VERSION)==1&&
                      SSL_CTX_set_default_verify_paths(ctx.get())==1,"TLS_CA");
        SSL_CTX_set_verify(ctx.get(),SSL_VERIFY_PEER,nullptr);
        connect_socket();
        auto ssl=std::unique_ptr<SSL,decltype(&SSL_free)>(SSL_new(ctx.get()),SSL_free);
        hhws::require(!stop_&&ssl&&SSL_set_tlsext_host_name(ssl.get(),hhws::host)==1&&
            SSL_set1_host(ssl.get(),hhws::host)==1&&SSL_set_fd(ssl.get(),fd_)==1&&
            SSL_connect(ssl.get())==1&&SSL_get_verify_result(ssl.get())==X509_V_OK,"TLS_VERIFY");
        hhws::Wire ws(ssl.get());
        ws.upgrade();serve(ws);
    }
    // Caller holds mutex_. Preserve a disputed opening across reconnects,
    // but a fresh event is required to restore each symbol's latest price.
    void disconnected(){
        connected_=false;subscribed_=0;fresh_.clear();latest_.clear();seen_.clear();
        opened_=last_print_=0;
    }
    void run(){
        sigset_t blocked;sigemptyset(&blocked);sigaddset(&blocked,SIGPIPE);
        pthread_sigmask(SIG_BLOCK,&blocked,nullptr);
        int backoff=1000;
        while(!stop_){
            const auto begin=mono_ms();
            const char *error=nullptr;
            try{session();}
            catch(const hhws::Failure& e){error=e.code;}
            catch(...){error="WS_PROTOCOL";}
            {
                Lock lock(mutex_);
                if(connected_&&mono_ms()-begin>=60000&&!seen_.empty()) backoff=1000;
                disconnected();
                error_=(error&&!stop_)?error:"";
            }
            release();
            if(stop_) return;
            if(error){
                if(wait_ms(backoff+int(now_ms()%719))) return;
                backoff=std::min(60000,backoff*2);
            }
            Lock lock(mutex_);++reconnects_;
        }
    }
public:
    explicit MarketStream(std::vector<std::string> symbols){
        check(!symbols.empty()&&symbols.size()<=1024,"STREAM_SIZE");
        for(const auto& s:symbols)
            check(s.size()>4&&s.size()<=34&&s.substr(s.size()-4)=="USDT"&&
                s.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")==std::string::npos&&
                names_.insert(s).second,"STREAM_SYMBOL");
    }
    ~MarketStream(){close();}
    void start(){
        Lock guard(lifecycle_);
        check(!stop_,"STREAM_CLOSED");
        if(!worker_.joinable()) worker_=std::thread([this]{run();});
    }
    void close(){
        Lock guard(lifecycle_);
        stop_=true;
        {Lock lock(mutex_);if(fd_>=0) ::shutdown(fd_,SHUT_RDWR);}
        wake_.notify_all();
        if(worker_.joinable()) worker_.join();
    }
    J stats(){
        Lock lock(mutex_);
        bool up=online();size_t n=0;
        long long slot=now_ms()/hhws::slot_ms*BAR;
        if(up) for(const auto& s:fresh_){
            const auto& p=prints_.at(s);
            if(p.slot==slot&&!p.opening.empty()) ++n;
        }
        return J::object({{"connected",up},{"requested",names_.size()},{"subscribed",subscribed_},
            {"messages",messages_},{"symbols",seen_.size()},{"current",n},{"latestE",latest_e_?J(latest_e_):J()},
            {"latestMs",latest_ms_?J(latest_ms_):J()},{"reconnects",reconnects_},{"error",error_.empty()?J():J(error_)}});
    }
    // [last traded price, exchange event ms, receive ms]. Never expose a
    // pre-disconnect, stale, conflicting or out-of-scope quote to a worker.
    J snapshot(long long now){
        Lock lock(mutex_);
        J prices=J::object();
        if(online())for(const auto& [symbol,tick]:latest_){
            const auto p=prints_.find(symbol);
            if(!fresh_.count(symbol)||!rotation::allows(symbol)||p==prints_.end()||
               p->second.opening.empty()||p->second.slot!=now/hhws::slot_ms*BAR||
               tick.price.empty()||tick.event/hhws::slot_ms!=now/hhws::slot_ms||
               tick.event<now-5000||tick.event>now+250||tick.recv>now+250||tick.recv<now-5000)continue;
            prices[symbol]=J::array({tick.price,tick.event,tick.recv});
        }
        return prices;
    }
    J quote(std::string symbol,long long t){
        Lock lock(mutex_);
        if(!online()||t!=now_ms()/hhws::slot_ms*BAR||!fresh_.count(symbol)) return J();
        const auto& p=prints_.at(symbol);
        if(p.slot!=t||p.opening.empty()) return J();
        return J::object({{"opening",p.opening},{"eventMs",p.event},{"recvMs",p.recv},{"trades",p.trades}});
    }
};
