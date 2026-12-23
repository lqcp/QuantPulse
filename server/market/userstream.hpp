#pragma once
#include "api.hpp"
#include "stream.hpp"

// Compiled USD-M venue only. No configurable URL, redirect, proxy, fallback,
// order operation, or account-wide DELETE. Never log headers, frames or keys.
namespace hh_user {
using hhws::require;
#ifdef HH_LIVE
inline constexpr char listen_url[]="https://fapi.binance.com/fapi/v1/listenKey";
inline constexpr char socket_url[]="https://fstream.binance.com";
inline constexpr char socket_host[]="fstream.binance.com";
#else
inline constexpr char listen_url[]="https://demo-fapi.binance.com/fapi/v1/listenKey";
inline constexpr char socket_url[]="https://demo-fstream.binance.com";
inline constexpr char socket_host[]="demo-fstream.binance.com";
#endif
inline constexpr size_t message_limit=1024*1024;
inline constexpr double renew_ms=30*60*1000, ping_ms=15000, pong_ms=10000;
struct Ticket {
    const std::atomic<uint64_t>& epoch;
    uint64_t id;
    std::atomic<bool> ended{false};
    bool cancelled() const {return ended || epoch.load()!=id;}
    void check() const {require(!cancelled(),"CANCELLED");}
    static int progress(void* self,curl_off_t,curl_off_t,curl_off_t,curl_off_t) noexcept {
        return static_cast<const Ticket*>(self)->cancelled();
    }
};

struct Connection {
    std::unique_ptr<CURL,decltype(&curl_easy_cleanup)> h{nullptr,curl_easy_cleanup};
    const Ticket& ticket;
    template<class T> void set(CURLoption opt,T value) {
        require(curl_easy_setopt(h.get(),opt,value)==CURLE_OK,"CURL_OPTION");
    }
    explicit Connection(const Ticket& t,bool socket):ticket(t) {
        ticket.check();
        static const auto init=curl_global_init(CURL_GLOBAL_DEFAULT);
        require(init==CURLE_OK,"CURL_INIT");
        h.reset(curl_easy_init());
        require(h!=nullptr,"CURL_HANDLE");
        set(CURLOPT_URL,socket?socket_url:listen_url);
        set(CURLOPT_PROXY,"");set(CURLOPT_FOLLOWLOCATION,0L);set(CURLOPT_MAXREDIRS,0L);
        set(CURLOPT_NOSIGNAL,1L);set(CURLOPT_VERBOSE,0L);
        set(CURLOPT_SSL_VERIFYPEER,1L);set(CURLOPT_SSL_VERIFYHOST,2L);
        set(CURLOPT_SSLVERSION,long(CURL_SSLVERSION_TLSv1_2));
        set(CURLOPT_HTTP_VERSION,long(CURL_HTTP_VERSION_1_1));
        set(CURLOPT_CONNECTTIMEOUT_MS,5000L);set(CURLOPT_TIMEOUT_MS,8000L);
        set(CURLOPT_XFERINFOFUNCTION,&Ticket::progress);
        set(CURLOPT_XFERINFODATA,&ticket);set(CURLOPT_NOPROGRESS,0L);
        if(socket) set(CURLOPT_CONNECT_ONLY,1L); // TLS first, then HTTP upgrade by hand.
    }
    void perform(){
        ticket.check();
        require(curl_easy_perform(h.get())==CURLE_OK,"CURL_TRANSFER");
        ticket.check();
    }
};
inline void validate_token(const std::string& s){
    require(!s.empty()&&s.size()<=512&&
        s.find_first_not_of("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_-")==s.npos,"KEY_FORMAT");
}
inline std::string token(const J& reply){
    require(reply.is_object() && !reply.contains("code") && reply["listenKey"].is_string(),"KEY_REPLY");
    auto s=reply["listenKey"].str();
    validate_token(s);
    return s;
}
inline size_t receive_key(char* bytes,size_t unit,size_t count,void* ctx) noexcept {
    auto& body=*static_cast<std::string*>(ctx);
    if(!unit||count>(4096-body.size())/unit) return 0;
    try{body.append(bytes,unit*count);return unit*count;}catch(...){return 0;}
}
inline std::string lease(const Ticket& ticket,const std::string& path,bool renew){
    ticket.check();
    const auto header="X-MBX-APIKEY: "+hh_api::credentials(path).first;
    std::unique_ptr<curl_slist,decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr,header.c_str()),curl_slist_free_all);
    require(headers!=nullptr,"KEY_HEADER");
    std::string response;
    Connection c(ticket,false);
    c.set(CURLOPT_HTTPHEADER,headers.get());
    c.set(CURLOPT_WRITEFUNCTION,&receive_key);
    c.set(CURLOPT_WRITEDATA,&response);
    c.set(CURLOPT_POSTFIELDS,"");c.set(CURLOPT_POSTFIELDSIZE,0L);
    c.set(CURLOPT_CUSTOMREQUEST,renew?"PUT":"POST");
    c.perform();
    long status=0;
    require(curl_easy_getinfo(c.h.get(),CURLINFO_RESPONSE_CODE,&status)==CURLE_OK&&
            status==200,"KEY_HTTP");
    return token(J::parse(response));
}

// Incremental parsing keeps partial TLS reads from blocking the watchdog.
// Control frames can interrupt a fragmented text message.
struct Decoder {
    std::string data,partial;
    bool fragment=false;
    struct Frame {int op;std::string text;};
    std::optional<Frame> next(){
        while(data.size()>=2){
            unsigned char a=data[0],b=data[1];
            bool fin=a&128;int op=a&15;
            require(!(a&112)&&!(b&128)&&(op==0||op==1||op==8||op==9||op==10),"FRAME");
            require(op<8||(fin&&b<=125),"CONTROL");
            size_t header=b<126?2:b==126?4:10;
            if(data.size()<header) return {};
            uint64_t n=b;
            if(header>2){
                n=0;
                for(size_t i=2;i<header;++i) n=(n<<8)|static_cast<unsigned char>(data[i]);
                require(b==126?n>=126:n>=65536,"LENGTH");
            }
            require(n<=message_limit,"FRAME_LIMIT");
            if(data.size()<header+n) return {};
            auto text=data.substr(header,n);data.erase(0,header+n);
            if(op>=8) return Frame{op,std::move(text)};
            require((op==0)==fragment&&partial.size()+n<=message_limit,"FRAGMENT");
            partial+=text;fragment=!fin;
            if(fin){Frame out{1,{}};out.text.swap(partial);return out;}
        }
        return {};
    }
};
inline J event(const std::string& text){
    const J j=J::parse(text);
    require(j.is_object()&&!j.contains("code")&&!j.contains("error")&&j["e"].is_string()&&
            j["e"].size()&&!j.contains("listenKey")&&j["e"].str()!="listenKeyExpired"&&
            j["e"].str()!="serverShutdown","USER_EVENT");
    return j;
}

struct Socket:Connection {
    curl_socket_t fd=CURL_SOCKET_BAD;
    Decoder decoder;
    void wait(short what){
        ticket.check();
        pollfd p{fd,what,0};
        int rc=::poll(&p,1,100);
        require((rc>=0||errno==EINTR)&&!(p.revents&(POLLERR|POLLNVAL|POLLHUP)),"SOCKET");
    }
    void send(const std::string& data){
        auto end=mono_ms()+3000;
        size_t pos=0;
        while(pos<data.size()){
            ticket.check();
            require(mono_ms()<end,"SEND_TIMEOUT");
            size_t n=0;
            auto rc=curl_easy_send(h.get(),data.data()+pos,data.size()-pos,&n);
            if(rc==CURLE_AGAIN){wait(POLLOUT);continue;}
            require(rc==CURLE_OK&&n,"SEND");pos+=n;
        }
    }
    void receive(){
        char block[16384];size_t n=0;
        auto rc=curl_easy_recv(h.get(),block,sizeof block,&n);
        if(rc==CURLE_AGAIN){wait(POLLIN);return;}
        require(rc==CURLE_OK&&n,"RECV");
        decoder.data.append(block,n);
    }
    Socket(const Ticket& t,const std::string& key):Connection(t,true){
        validate_token(key);
        perform();
        require(curl_easy_getinfo(h.get(),CURLINFO_ACTIVESOCKET,&fd)==CURLE_OK&&fd!=CURL_SOCKET_BAD,"SOCKET");
        unsigned char nonce[16];require(RAND_bytes(nonce,16)==1,"NONCE");
        auto challenge=hhws::b64(nonce,16);
        send("GET /private/ws/"+key+" HTTP/1.1\r\nHost: "+socket_host+"\r\n"
             "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: "+challenge+
             "\r\nSec-WebSocket-Version: 13\r\n\r\n");
        auto deadline=mono_ms()+8000;
        auto& data=decoder.data;
        size_t end;
        while((end=data.find("\r\n\r\n"))==data.npos){
            t.check();
            require(data.size()<16384&&mono_ms()<deadline,"UPGRADE_TIMEOUT");
            receive();
        }
        require(end<=16384,"UPGRADE_LIMIT");
        hhws::validate_upgrade(data.substr(0,end),challenge);
        data.erase(0,end+4); // Retain frames already received with the upgrade.
    }
};
} // namespace hh_user

// State transitions and events are serialized on one worker. Callbacks should
// enqueue work, never wait for REST. onConnect runs before publishing the
// generation. Always recheck generation() before committing a snapshot.
class UserStream final {
    using Notify=std::function<void(uint64_t)>;
    using Event=std::function<void(uint64_t,const J&)>;
    using Lock=std::lock_guard<std::mutex>;
    const std::string path_;
    const Event event_;
    const Notify down_,up_;
    std::thread worker_;
    std::mutex lifecycle_;
    mutable std::mutex mutex_;
    std::condition_variable wake_;
    std::atomic<uint64_t> epoch_{1};
    std::atomic<bool> stop_{false};
    uint64_t serial_=0,active_=0,verified_=0,messages_=0,renewals_=0,failures_=0;
    double validUntil_=0;
    const char *error_="";
    uint64_t current() const {return mono_ms()<validUntil_?active_:0;}

    void session(hh_user::Ticket& ticket,uint64_t& g,std::future<std::string>& pending,const char*& stage){
        using namespace hh_user;
        auto renewed=mono_ms();
        auto key=lease(ticket,path_,false);
        stage="UPGRADE";
        Socket ws(ticket,key);
        // Revoke the generation before unwinding ws. TLS shutdown can take
        // time even after the first failed read, close frame or parse error.
        struct Revoke {
            UserStream& owner;
            Ticket& ticket;
            ~Revoke(){
                ticket.ended=true;
                Lock lock(owner.mutex_);owner.active_=0;
            }
        } revoke{*this,ticket};
        ticket.check();
        stage="CALLBACK";
        {Lock lock(mutex_);g=++serial_;}
        if(up_) up_(g);
        const auto began=mono_ms();
        auto nextPing=began,deadline=nextPing+pong_ms;
        std::string expected;
        {
            Lock lock(mutex_);ticket.check();
            active_=g;validUntil_=deadline;error_="";
        }
        uint64_t seq=0;
        while(!ticket.cancelled()){
            const auto now=mono_ms();
            stage="HEARTBEAT";
            require(now<deadline,"HEARTBEAT");
            // The rolling owner prepares a successor earlier. If that fails,
            // keep this socket until the server actually closes it.
            if(expected.empty()&&now>=nextPing){
                expected=std::to_string(g)+"-"+std::to_string(++seq);
                ws.send(hhws::masked(9,expected));
            }
            stage="RENEW";
            if(pending.valid()){
                require(now-renewed<10000,"RENEW_TIMEOUT");
                if(pending.wait_for(std::chrono::milliseconds(0))==std::future_status::ready){
                    require(pending.get()==key,"KEY_CHANGED");
                    Lock lock(mutex_);++renewals_;
                }
            }else if(now-renewed>=renew_ms){
                renewed=now;
                pending=std::async(std::launch::async,[this,&ticket]{return lease(ticket,path_,true);});
            }
            stage="SOCKET";
            auto frame=ws.decoder.next();
            if(!frame){ws.receive();continue;}
            if(frame->op==8) return;
            if(frame->op==9){ws.send(hhws::masked(10,frame->text));continue;}
            if(frame->op==10){
                if(!expected.empty()&&frame->text==expected){
                    expected.clear();nextPing=now+ping_ms;deadline=nextPing+pong_ms;
                    Lock lock(mutex_);ticket.check();require(current()==g,"STALE");
                    validUntil_=deadline;verified_=g;
                }
                continue;
            }
            stage="EVENT";
            const auto j=event(frame->text);
            if(generation()!=g) return;
            stage="CALLBACK";
            event_(g,j);
            Lock lock(mutex_);++messages_;
        }
    }
    void run(){
        sigset_t blocked;sigemptyset(&blocked);sigaddset(&blocked,SIGPIPE);
        pthread_sigmask(SIG_BLOCK,&blocked,nullptr);
        int backoff=1000;
        while(!stop_){
            hh_user::Ticket ticket{epoch_,epoch_.load()};
            if(stop_) break;
            const auto start=mono_ms();
            uint64_t g=0;
            const char* stage="LISTEN_KEY";
            std::future<std::string> pending;
            try {session(ticket,g,pending,stage);stage="CLOSED";}
            catch(...) {} // No raw HTTP errors, parser input or callback text escapes.
            {
                Lock lock(mutex_);
                if(epoch_==ticket.id){error_=stage;++failures_;}
            }
            if(g&&down_) try{down_(g);}catch(...){}
            if(pending.valid()) pending.wait(); // Only after invalidation and notification.
            if(stop_) break;
            if(g&&mono_ms()-start>=60000) backoff=1000;
            std::unique_lock<std::mutex> lock(mutex_);
            if(!wake_.wait_for(lock,std::chrono::milliseconds(backoff+now_ms()%487),
                    [&]{return stop_||epoch_!=ticket.id;}))
                backoff=std::min(60000,backoff*2);
        }
    }
public:
    UserStream(std::string credentialPath,Event onEvent,Notify onDisconnect,Notify onConnect={})
      :path_(std::move(credentialPath)),event_(std::move(onEvent)),down_(std::move(onDisconnect)),
       up_(std::move(onConnect)){check(bool(event_),"USER_CALLBACK");}
    ~UserStream(){stop();}
    void start(){
        Lock lock(lifecycle_);
        check(!stop_,"USER_CLOSED");
        if(!worker_.joinable()) worker_=std::thread([this]{run();});
    }
    void reconnect(){
        {Lock lock(mutex_);active_=0;++epoch_;}
        wake_.notify_all();
    }
    // Owner thread only. reconnect(), online(), generation() and stats() are
    // safe from callbacks. No state lock is held across callbacks or network I/O.
    void stop(){
        Lock lock(lifecycle_);stop_=true;reconnect();
        if(worker_.joinable()) worker_.join();
    }
    uint64_t generation() const {Lock lock(mutex_);return current();}
    uint64_t healthyGeneration() const {
        Lock lock(mutex_);return current()==verified_?verified_:0;
    }
    bool online() const {return generation()!=0;}
    J stats() const {
        Lock lock(mutex_);auto g=current();
        return J::object({{"connected",bool(g)},{"generation",g},{"connections",serial_},
            {"messages",messages_},{"renewals",renewals_},{"failures",failures_},
            {"error",*error_?J(error_):J()}});
    }
};
