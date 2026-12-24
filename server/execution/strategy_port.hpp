#pragma once
#include "common.hpp"
#include "parameters.hpp"
#include <sys/socket.h>
#include <sys/wait.h>
#include <sys/syscall.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <openssl/evp.h>
#include <poll.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>

// Trusted packages run in their own process. Routing and trading authority
// stay with the host. A child can return an intention, never an order.
class StrategyPort {
    using T=long long;
    using Names=std::vector<std::string>;
    using Stamp=std::array<unsigned long long,7>;
    using Cancel=std::function<bool()>;
public:
    struct Identity {
        int abi=1,cadence=BAR;
        std::string pluginId,version,digest;
        std::string folder;
        Stamp directory{},manifest{},worker{};
        bool operator==(const Identity& b)const{
            return abi==b.abi && cadence==b.cadence && pluginId==b.pluginId &&
                   version==b.version && digest==b.digest && folder==b.folder &&
                   directory==b.directory && manifest==b.manifest && worker==b.worker;
        }
        bool operator!=(const Identity& b)const{return !(*this==b);}
    };
private:
    std::string route;
    Cancel cancelled;
    Identity installed;
    int fd=-1;
    pid_t child=-1;
    T seq=0,launches=0,errors=0;
    J approved;

    // json-c overwrites a repeated key before returning the parsed tree.
    // A valid object contributes exactly one unquoted colon per retained key.
    // Counting those also catches duplicates written with Unicode escapes.
    static size_t keys(const J& j){
        size_t count=0;
        if(j.is_object())for(const auto& item:j.obj())count+=1+keys(item.second);
        if(j.is_array())for(const J& item:j.arr())count+=keys(item);
        if(j.is_number())(void)j.num();
        return count;
    }
    static J parsePacket(const std::string& bytes){
        J j=J::parse(bytes);
        size_t count=0;
        bool quoted=false;
        for(size_t i=0;i<bytes.size();++i){
            const auto c=bytes[i];
            if(quoted && c=='\\'){
                // Embedded NULs would truncate json-c property names.
                check(bytes.compare(i,6,"\\u0000")!=0,"STRATEGY_JSON");
                ++i;
            }else if(c=='"')quoted=!quoted;
            else if(!quoted && c==':')++count;
            else if(quoted)check((unsigned char)c>=32,"STRATEGY_JSON");
        }
        check(!quoted && count==keys(j),"STRATEGY_JSON");
        return j;
    }
    // Some strict json-c releases reject raw non-ASCII string bytes.
    // Escape only the parsing copy, never the bytes used for approval.
    // Manifest fields are restricted to BMP characters by the registry.
    static std::string manifestJson(const std::string& raw){
        std::string out;
        out.reserve(raw.size());
        constexpr char hex[]="0123456789abcdef";
        for(size_t i=0;i<raw.size();){
            const unsigned char c=raw[i++];
            if(c=='\\'){
                check(i<raw.size() && (unsigned char)raw[i]<128,"STRATEGY_JSON");
                out+=char(c);out+=raw[i++];continue;
            }
            if(c<128){out+=char(c);continue;}
            check(c>=0xc2 && c<=0xef,"STRATEGY_JSON");
            const int tails=c<0xe0?1:2;
            unsigned cp=c&(tails==1?31:15);
            for(int n=0;n<tails;n++){
                check(i<raw.size() && (raw[i]&0xc0)==0x80,"STRATEGY_JSON");
                cp=(cp<<6)|(raw[i++]&63);
            }
            check((tails==1 || cp>=0x800) && (cp<0xd800 || cp>0xdfff),"STRATEGY_JSON");
            out+="\\u";
            for(int shift:{12,8,4,0})out+=hex[(cp>>shift)&15];
        }
        return out;
    }
    static bool validName(const std::string& text){
        if(text.empty() || text.front()==' ' || text.back()==' ')return false;
        size_t count=0;
        for(size_t i=0;i<text.size();){
            if(++count>64)return false;
            const unsigned char c=text[i++];
            if(c<128){
                if(std::string_view("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 _+().-").find(c)==std::string_view::npos)return false;
            }else if(c==0xc2 && i<text.size() && (unsigned char)text[i]==0xb7){
                ++i;
            }else{
                if(c<0xe3 || c>0xef || i+1>=text.size())return false;
                const unsigned char a=text[i++],b=text[i++];
                if((a&192)!=128 || (b&192)!=128)return false;
                const unsigned cp=((c&15)<<12)|((a&63)<<6)|(b&63);
                if((cp<0x3400||cp>0x9fff)&&cp!=0xff08&&cp!=0xff09)return false;
            }
        }
        return true;
    }
    static Stamp stamp(const struct stat& st,bool directory=false){
        check((directory?S_ISDIR(st.st_mode):S_ISREG(st.st_mode)) &&
#ifdef QP_FIXTURE
              st.st_uid==geteuid() &&
#else
              st.st_uid==0 &&
#endif
              !(st.st_mode & 0022),"STRATEGY_INSTALL");
        // A legacy worker can create a local DB sidecar. Directory membership
        // may change, but the pinned directory and both files must not.
        if(directory)return {st.st_dev,st.st_ino};
        return {st.st_dev,st.st_ino,(uint64_t)st.st_size,(uint64_t)st.st_mtim.tv_sec,
                (uint64_t)st.st_mtim.tv_nsec,(uint64_t)st.st_ctim.tv_sec,(uint64_t)st.st_ctim.tv_nsec};
    }
    static Stamp metadata(const std::string& path,bool directory=false){
        struct stat st{};
        check(lstat(path.c_str(),&st)==0,"STRATEGY_INSTALL");
        return stamp(st,directory);
    }
    struct File {
        int f;
        explicit File(const std::string& path):f(open(path.c_str(),O_RDONLY|O_NOFOLLOW|O_NONBLOCK|O_CLOEXEC)){
            // Some service managers launch with stdin or stdout already closed.
            // Reserve low descriptors for the IPC socket in the child.
            if(f>=0 && f<3){
                const auto high=fcntl(f,F_DUPFD_CLOEXEC,3);
                ::close(f);f=high;
            }
            check(f>=0,"STRATEGY_INSTALL");
        }
        File(const File&)=delete;
        ~File(){::close(f);}
        struct stat info()const{
            struct stat st{};
            check(fstat(f,&st)==0,"STRATEGY_INSTALL");
            return st;
        }
        template<typename F> void consume(size_t bytes,F fn)const{
            char buf[16384];
            while(bytes){
                const auto n=read(f,buf,std::min(bytes,sizeof buf));
                if(n<0 && errno==EINTR)continue;
                check(n>0,"STRATEGY_READ");
                fn(buf,size_t(n));
                bytes-=size_t(n);
            }
        }
    };
    static std::string executable(const std::string& path){return path+"/worker-"+VENUE;}
    static Stamp packageDirectory(const std::string& path){
        // "current" may name a release symlink. Its strategy directory and
        // the slot below it must both be real, trusted directories.
        const auto parent=std::filesystem::path(path).parent_path();
        metadata(parent.empty()?".":parent.string(),true);
        return metadata(path,true);
    }
    static bool unchanged(const std::string& path,const Identity& id){
        return packageDirectory(path)==id.directory &&
               std::filesystem::canonical(path)==id.folder &&
               metadata(id.folder,true)==id.directory &&
               metadata(id.folder+"/manifest.json")==id.manifest &&
               metadata(executable(id.folder))==id.worker;
    }
    static std::string hash(const std::string& manifest,const File& worker,size_t size){
        std::unique_ptr<EVP_MD_CTX,decltype(&EVP_MD_CTX_free)> ctx(EVP_MD_CTX_new(),EVP_MD_CTX_free);
        check(ctx && EVP_DigestInit_ex(ctx.get(),EVP_sha256(),nullptr)==1,"STRATEGY_HASH");
        // Include exactly the string's terminating NUL as a field separator.
        auto feed=[&](const char* data,size_t n){
            check(EVP_DigestUpdate(ctx.get(),data,n)==1,"STRATEGY_HASH");
        };
        feed(manifest.c_str(),manifest.size()+1);
        worker.consume(size,feed);
        unsigned char bytes[EVP_MAX_MD_SIZE];
        unsigned n=0;
        check(EVP_DigestFinal_ex(ctx.get(),bytes,&n)==1 && n==32,"STRATEGY_HASH");
        constexpr char hex[]="0123456789abcdef";
        std::string result;result.reserve(64);
        for(unsigned i=0;i<n;++i){
            result+=hex[bytes[i]>>4];result+=hex[bytes[i]&15];
        }
        return result;
    }
    static Identity inspectPath(const std::string& path){
        Identity id;
        id.directory=packageDirectory(path);
        id.folder=std::filesystem::canonical(path).string();
        check(metadata(id.folder,true)==id.directory,"STRATEGY_CHANGED");
        File mf(id.folder+"/manifest.json"),worker(executable(id.folder));
        const auto st=worker.info();
        id.manifest=stamp(mf.info());id.worker=stamp(st);
        check(id.manifest[2]>0 && id.manifest[2]<=4096 && (st.st_mode&0111) &&
              !(st.st_mode&(S_ISUID|S_ISGID)),"STRATEGY_INSTALL");
        std::string raw;
        mf.consume(id.manifest[2],[&](const char* s,size_t n){raw.append(s,n);});
        const J m=parsePacket(manifestJson(raw));
        check(m.is_object() && m["abi"].is_integer() && (m["abi"].i()==1||m["abi"].i()==2) &&
              m["engine_id"].is_string() && m["engine_id"].str()==STRATEGY_ID &&
              m["version"].is_string() && m["version"].size()>0 && m["version"].size()<96,"STRATEGY_ABI");
        id.abi=(int)m["abi"].i();
        id.version=m["version"].str();
        id.pluginId=m["strategy_id"].is_string()?m["strategy_id"].str():std::string(SLOT);
        if(id.abi==2){
            const std::string letters="abcdefghijklmnopqrstuvwxyz",valid=letters+"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";
            check(m.size()==6 && m["strategy_id"].is_string() && !id.pluginId.empty() && id.pluginId.size()<=48 &&
                  letters.find(id.pluginId[0])!=std::string::npos &&
                  id.pluginId.find_first_not_of(letters+"0123456789_-")==std::string::npos &&
                  m["name"].is_string() && validName(m["name"].str()) &&
                  id.version.size()<=64 && valid.find(id.version[0])!=std::string::npos &&
                  id.version.find_first_not_of(valid+"._-")==std::string::npos &&
                  m["cadence_sec"].is_integer() && m["cadence_sec"].i()>=1 &&
                  m["cadence_sec"].i()<=DAY,"STRATEGY_MANIFEST");
            id.cadence=(int)m["cadence_sec"].i();
        }
        // Both protocols use a content identity, including at process restart.
        check(st.st_size>0 && st.st_size<=64*1024*1024,"STRATEGY_SIZE");
        id.digest=hash(raw,worker,st.st_size);
        check(unchanged(path,id),"STRATEGY_CHANGED");
        return id;
    }
    void stop()noexcept{
        if(fd>=0){::close(fd);fd=-1;}
        if(child>0){
            // Signal the process group before reaping its leader, including
            // descendants left behind by a worker which already exited.
            kill(child,SIGKILL);
            kill(-child,SIGKILL);
            while(waitpid(child,nullptr,0)<0&&errno==EINTR){}
            child=-1;
        }
    }
    // ABI 2 consumes snapshots over one inherited socket. The limits contain
    // accidental failures in trusted code. They are not a security sandbox.
    static bool limitWorker(){
        const rlimit core{0,0},memory{1ULL<<30,1ULL<<30};
        sock_filter rules[]={
            BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(seccomp_data,nr)),
            BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_socket,0,1),
            BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
            BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_connect,0,1),
            BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
            // A subprocess must remain in the supervised process group.
            BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_setpgid,0,1),
            BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
            BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_setsid,0,1),
            BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
            BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ALLOW)
        };
        sock_fprog filter{(unsigned short)std::size(rules),rules};
        return !setrlimit(RLIMIT_CORE,&core) && !setrlimit(RLIMIT_AS,&memory) &&
               !prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0) && !prctl(PR_SET_SECCOMP,SECCOMP_MODE_FILTER,&filter);
    }
    void checkCancel()const{check(!cancelled||!cancelled(),"STRATEGY_CANCELLED");}
    void ready()const{
        checkCancel();
        check(current(),"STRATEGY_CHANGED");
    }
    J rpc(const char* op,T slot,int ms=4000,const J* snapshot=nullptr){
        ready();
        const auto deadline=mono_ms()+ms;
        const auto id=++seq;
        J req=J::object({{"abi",abi()},{"id",id},{"engine",STRATEGY_ID},{"venue",VENUE},
                         {"slot",slot},{"op",op}});
        if(abi()==2){
            req["strategy_id"]=pluginId();req["version"]=version();
            if(snapshot)req["snapshot"]=*snapshot;
        }else if(std::string_view(op)=="configure")req["params"]=approved;
        const auto bytes=req.dump();
        pollfd p{fd,POLLIN,0};
        check(healthy(),"STRATEGY_UNSOLICITED");
        check(bytes.size()<(abi()==2?65536u:8192u) &&
              send(fd,bytes.data(),bytes.size(),MSG_NOSIGNAL|MSG_DONTWAIT)==(ssize_t)bytes.size(),"STRATEGY_SEND");
        for(;;){
            checkCancel();
            const auto left=deadline-mono_ms();
            check(left>0,"STRATEGY_TIMEOUT");
            const auto n=poll(&p,1,std::min(50,int(std::ceil(left))));
            if(n<0 && errno==EINTR)continue;
            if(!n)continue;
            check(n==1 && (p.revents&POLLIN),"STRATEGY_POLL");
            break;
        }
        char buf[65536];
        const auto n=recv(fd,buf,sizeof(buf),MSG_TRUNC|MSG_DONTWAIT);
        check(n>0&&size_t(n)<sizeof(buf),"STRATEGY_FRAME");
        const J response=parsePacket(std::string(buf,n));
        auto exact=[&](const char* k,T value){return response[k].is_integer()&&response[k].i()==value;};
        auto same=[&](const char* k,const std::string& s){return response[k].is_string()&&response[k].str()==s;};
        check(response.is_object() && response.size()==(abi()==2?9u:8u) &&
              exact("id",id) && exact("slot",slot) && exact("abi",abi()) &&
              same("engine",STRATEGY_ID) && same("venue",VENUE) && same("version",version()) &&
              (abi()==1 || same("strategy_id",pluginId())) &&
              response["ok"].is_bool() && response["ok"].flag() && response.contains("result"),"STRATEGY_RESPONSE");
        ready();
        check(healthy(),"STRATEGY_UNSOLICITED");
        check(mono_ms()<=deadline,"STRATEGY_TIMEOUT");
        return response["result"];
    }
    void start(){
        ready();
        const auto exe=executable(installed.folder);
        File file(exe);
        check(stamp(file.info())==installed.worker,"STRATEGY_CHANGED");
        int pair[2];
        check(!socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,pair),"STRATEGY_CHANNEL");
        const char* dir=installed.folder.c_str();
        char* args[]={const_cast<char*>(exe.c_str()),nullptr};
        char* env[]={nullptr};
        const auto parent=getpid();
        const bool snapshots=abi()==2;
        child=fork();
        if(!child){
            if(setpgid(0,0) || prctl(PR_SET_PDEATHSIG,SIGKILL) || getppid()!=parent ||
               chdir(dir) || dup2(pair[1],0)<0 || dup2(0,1)<0)_exit(125);
            // Execute the inspected inode, even if a new release was linked
            // between inspection and fork. Script interpreters need fd 3.
            if(dup2(file.f,3)<0 || fcntl(3,F_SETFD,0)<0)_exit(126);
            ::close(2);
            if(syscall(SYS_close_range,4u,~0u,0u) || (snapshots && !limitWorker()))_exit(126);
            syscall(SYS_execveat,3,"",args,env,AT_EMPTY_PATH);
            _exit(127);
        }
        ::close(pair[1]);fd=pair[0];
        check(child>0,"STRATEGY_PROCESS");++launches;
        const J hello=rpc("hello",0);
        if(abi()==2){
            check(hello.is_bool() && hello.flag(),"STRATEGY_HELLO");
            return;
        }
        const auto expected=universe();
        check(hello.is_array()&&hello.size()==expected.size(),"STRATEGY_UNIVERSE");
        for(size_t i=0;i<expected.size();++i)check(hello[i].str()==expected[i],"STRATEGY_UNIVERSE");
        if(!approved.is_null())check(rpc("configure",0).flag(),"STRATEGY_CONFIG");
    }
    J request(const char* op,T slot,int ms=4000,const J* snapshot=nullptr){
        try{
            if(child<0)start();
            return rpc(op,slot,ms,snapshot);
        }catch(...){++errors;stop();throw;}
    }
    static void signalCheck(const J& s){
        if(s.is_null())return;
        check(s.is_object()&&s["symbol"].is_string()&&rotation::allows(s["symbol"].str())&&
              s["market"].is_string()&&s["market"].str()==rotation::market(s["symbol"].str())&&
              s["side"].is_integer()&&(s["side"].i()==1||s["side"].i()==-1),"STRATEGY_TARGET");
        for(const auto& [key,val]:s.obj())
            check(key=="symbol"||key=="side"||key=="market"||
                  (key=="n"&&val.is_integer()&&val.i()>=0)||
                  (key=="score"&&val.is_number()&&std::isfinite(val.num()))||
                  (key=="schedule"&&val.is_string()&&val.size()<=128),"STRATEGY_FIELDS");
    }
public:
    static Names universe(){
        Names result;for(const auto& [symbol,_]:rotation::symbols())result.push_back(symbol);
        return result;
    }
    static Names subscriptions(){
        Names result;for(auto& s:universe())if(rotation::allows(s))result.push_back(s);
        return result;
    }
#ifdef QP_FIXTURE
    static Identity inspect(const std::string& path){return inspectPath(path);}
    static bool current(const Identity& id,const std::string& path)noexcept{
        try{return unchanged(path,id);}catch(...){return false;}
    }
    explicit StrategyPort(const std::string& path,Cancel cancel={},const Identity* expected=nullptr):route(path),
#else
    static std::string package(){return std::string("/opt/quantpulse6/current/strategy/")+SLOT;}
    static Identity inspect(){return inspectPath(package());}
    static bool current(const Identity& id)noexcept{
        try{return unchanged(package(),id);}catch(...){return false;}
    }
    explicit StrategyPort(Cancel cancel={},const Identity* expected=nullptr):route(package()),
#endif
        cancelled(std::move(cancel)),installed(inspectPath(route)){
        check(!expected || installed==*expected,"STRATEGY_CHANGED");
        try{start();}catch(...){stop();throw;}
    }
    StrategyPort(const StrategyPort&)=delete;
    StrategyPort& operator=(const StrategyPort&)=delete;
    ~StrategyPort(){stop();}
    const Identity& identity()const{return installed;}
    bool current()const noexcept{
        try{return unchanged(route,installed);}catch(...){return false;}
    }
    // Call only from the supervisor, between requests. A child can leave
    // its socket open in a descendant. Inspect the leader without reaping
    // it, so stop() can still signal its process group without PID reuse.
    bool healthy()const noexcept{
        if(fd<0 || child<=0)return false;
        siginfo_t info{};
        int n;
        do{n=waitid(P_PID,child,&info,WEXITED|WNOHANG|WNOWAIT);}while(n<0 && errno==EINTR);
        if(n || info.si_pid)return false;
        pollfd p{fd,POLLIN,0};
        do{n=poll(&p,1,0);}while(n<0 && errno==EINTR);
        return n==0;
    }
    int abi()const{return installed.abi;}
    int cadence()const{return installed.cadence;}
    const std::string& pluginId()const{return installed.pluginId;}
    const std::string& digest()const{return installed.digest;}
    const std::string& version()const{return installed.version;}
    T worker()const{return child;}
    T restarts()const{return std::max(0LL,launches-1);}
    T faults()const{return errors;}
    void configure(const hh_control::Params& p){
        if(abi()==2)return;
        approved=p.json();
        check(request("configure",0).flag(),"STRATEGY_CONFIG");
    }
    bool active(T t){
        check(abi()==1,"STRATEGY_ABI");
        return request("active",t).flag();
    }
    J choose(T t){
        check(abi()==1 && t>=0 && t%BAR==0,"STRATEGY_SLOT");
        auto chosen=request("choose",t);
        try{signalCheck(chosen);}catch(...){++errors;stop();throw;}
        return chosen;
    }
    J day(T t){check(abi()==1,"STRATEGY_ABI");return request("day",t,45000);}
    J decide(T slot,const J& snapshot){
        check(abi()==2 && slot>0 && slot%cadence()==0 && snapshot.is_object(),"STRATEGY_SLOT");
        const auto result=request("decide",slot,std::min(4000,cadence()*1000),&snapshot);
        try{
            check(result.is_object() && result["action"].is_string(),"STRATEGY_ACTION");
            const auto action=result["action"].str();
            if(action=="target"){
                check(result.size()==3 && result["symbol"].is_string() && rotation::allows(result["symbol"].str()) &&
                      result["side"].is_integer() && (result["side"].i()==1 || result["side"].i()==-1),"STRATEGY_TARGET");
            }else check((action=="hold"||action=="flat") && result.size()==1,"STRATEGY_ACTION");
            return result;
        }catch(...){++errors;stop();throw;}
    }
};
