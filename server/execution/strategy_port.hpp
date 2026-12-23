#pragma once
#include "common.hpp"
#include "parameters.hpp"
#include <sys/socket.h>
#include <sys/wait.h>
#include <sys/syscall.h>
#include <poll.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/stat.h>

// A fixed route is an authorization boundary. Neither a signal nor a manifest
// can request more capital, change venues, pass an order, or bind a new book.
class StrategyPort {
    using T=long long;
    using Names=std::vector<std::string>;
    int fd=-1;
    pid_t child=-1;
    T seq=0,launches=0,errors=0;
    J approved;
    std::string folder,release;
    void stop()noexcept{
        if(fd>=0){::close(fd);fd=-1;}
        if(child>0){
            int status;
            if(waitpid(child,&status,WNOHANG)==0)kill(child,SIGKILL);
            while(waitpid(child,&status,0)<0&&errno==EINTR){}
            child=-1;
        }
    }
    static void trusted(const std::string& path,bool dir=false){
        struct stat st{};
        check(!lstat(path.c_str(),&st)&&(dir?S_ISDIR(st.st_mode):S_ISREG(st.st_mode))
#ifdef QP_FIXTURE
            &&st.st_uid==geteuid()
#else
            &&st.st_uid==0
#endif
            &&!(st.st_mode&0022),"STRATEGY_INSTALL");
    }
    J rpc(const char* op,T slot,int ms=4000){
        const auto id=++seq;
        J req=J::object({{"abi",1},{"id",id},{"engine",STRATEGY_ID},{"venue",VENUE},
                         {"slot",slot},{"op",op}});
        if(std::string(op)=="configure")req["params"]=approved;
        auto bytes=req.dump();
        check(bytes.size()<8192 && send(fd,bytes.data(),bytes.size(),MSG_NOSIGNAL|MSG_DONTWAIT)==(ssize_t)bytes.size(),"STRATEGY_SEND");
        pollfd p{fd,POLLIN,0};
        check(poll(&p,1,ms)==1&&(p.revents&POLLIN),"STRATEGY_TIMEOUT");
        char buf[65536];auto n=recv(fd,buf,sizeof(buf),MSG_TRUNC|MSG_DONTWAIT);
        check(n>0&&size_t(n)<sizeof(buf),"STRATEGY_FRAME");
        const J response=J::parse(std::string(buf,n));
        auto exact=[&](const char* k,T value){return response[k].is_integer()&&response[k].i()==value;};
        check(response.is_object()&&response.size()==8&&exact("id",id)&&exact("slot",slot)&&exact("abi",1)
              &&response["engine"].str()==STRATEGY_ID&&response["venue"].str()==VENUE
              &&response["version"].str()==release&&response["ok"].flag()&&response.contains("result"),
              "STRATEGY_RESPONSE");
        return response["result"];
    }
    void start(){
        const auto exe=folder+"/worker-"+VENUE;
        trusted(folder,true);trusted(exe);trusted(folder+"/manifest.json");
        int pair[2];
        check(!socketpair(AF_UNIX,SOCK_SEQPACKET|SOCK_CLOEXEC,0,pair),"STRATEGY_CHANNEL");
        const char *dir=folder.c_str(),*file=exe.c_str();
        char* args[]={const_cast<char*>(file),nullptr};
        char* env[]={nullptr};
        // Only async-signal-safe operations before exec, including on restart.
        child=fork();
        if(!child){
            if(chdir(dir)||dup2(pair[1],0)<0||dup2(pair[1],1)<0)_exit(125);
            if(syscall(SYS_close_range,2u,~0u,0u))_exit(126);
            execve(file,args,env);
            _exit(127);
        }
        ::close(pair[1]); fd=pair[0];
        check(child>0,"STRATEGY_PROCESS");++launches;
        auto names=rpc("hello",0);
        const auto expected=universe();
        check(names.is_array()&&names.size()==expected.size(),"STRATEGY_UNIVERSE");
        for(size_t i=0;i<expected.size();++i)check(names[i].str()==expected[i],"STRATEGY_UNIVERSE");
        if(!approved.is_null())check(rpc("configure",0).flag(),"STRATEGY_CONFIG");
    }
    J request(const char* op,T slot,int ms=4000){
        try{
            if(child<0)start();
            return rpc(op,slot,ms);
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
    explicit StrategyPort(const std::string& path):folder(path){
#else
    StrategyPort():folder(std::filesystem::canonical(std::string("/opt/quantpulse6/current/strategy/")+SLOT).string()){
#endif
        trusted(folder,true);trusted(folder+"/manifest.json");
        const J m=readjson(folder+"/manifest.json");
        check(m["abi"].is_integer()&&m["abi"].i()==1&&m["engine_id"].str()==STRATEGY_ID&&
              m["version"].is_string()&&m["version"].size()>0&&m["version"].size()<96,"STRATEGY_ABI");
        release=m["version"].str();
        try{start();}catch(...){stop();throw;}
    }
    StrategyPort(const StrategyPort&)=delete;
    StrategyPort& operator=(const StrategyPort&)=delete;
    ~StrategyPort(){stop();}
    const std::string& version()const{return release;}
    T worker()const{return child;}
    T restarts()const{return std::max(0LL,launches-1);}
    T faults()const{return errors;}
    void configure(const hh_control::Params& p){
        approved=p.json();
        check(request("configure",0).flag(),"STRATEGY_CONFIG");
    }
    bool active(T t){return request("active",t).flag();}
    J choose(T t){
        check(t>=0&&t%BAR==0,"STRATEGY_SLOT");
        auto chosen=request("choose",t);
        try{signalCheck(chosen);}catch(...){++errors;stop();throw;}
        return chosen;
    }
    J day(T t){return request("day",t,45000);}
};
