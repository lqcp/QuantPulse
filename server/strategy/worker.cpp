// ABI 1. One SOCK_SEQPACKET request on stdin, one response on stdout.
// Do not link any REST client, signing library, book or order code here.
#include "rank.hpp"
#include <sys/socket.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <sys/syscall.h>
#include <unistd.h>

static void restrict_worker(){
    const rlimit memory={192ULL<<20,192ULL<<20}, zero={0,0};
    check(setrlimit(RLIMIT_AS,&memory)==0 && setrlimit(RLIMIT_CORE,&zero)==0,"rlimit");
    // Standard workers only need an inherited channel and local market reads.
    sock_filter rules[]={
        BPF_STMT(BPF_LD|BPF_W|BPF_ABS,offsetof(seccomp_data,nr)),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_socket,0,1),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
        BPF_JUMP(BPF_JMP|BPF_JEQ|BPF_K,__NR_connect,0,1),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ERRNO|EPERM),
        BPF_STMT(BPF_RET|BPF_K,SECCOMP_RET_ALLOW)
    };
    sock_fprog policy={static_cast<unsigned short>(std::size(rules)),rules};
    check(!prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0)&&
          !prctl(PR_SET_SECCOMP,SECCOMP_MODE_FILTER,&policy),"socket restrictions");
}
int main(){
    try{
#ifdef QP_PG
        (void)hh_storage::readerSocket();
#endif
        restrict_worker();
        const auto manifest=readjson("manifest.json");
        const auto baseline=readjson("strategies/baseline.json");
        check(manifest["abi"].i()==1&&manifest["engine_id"].str()==STRATEGY_ID&&
              manifest["version"].str()==baseline["version"].str(),"wrong package");
        Rank model;
        char in[8192];
        for(;;){
            const auto n=recv(0,in,sizeof(in),MSG_TRUNC);
            if(n<=0)return n==0?0:1;
            check(size_t(n)<sizeof(in),"packet size");
            const auto req=J::parse(std::string(in,n));
            const auto op=req["op"].str();
            const auto slot=req["slot"].i();
            check(req["abi"].i()==1&&req["engine"].str()==STRATEGY_ID&&req["venue"].str()==VENUE,"route");
            J out=J::object({{"id",req["id"]},{"slot",slot},{"abi",1},{"ok",true},
               {"engine",STRATEGY_ID},{"venue",VENUE},{"version",manifest["version"]}});
            try{
                if(op=="hello"){
                    J names=J::array();for(auto& symbol:model.symbols)names.push_back(symbol);
                    out["result"]=names;
                }
#ifdef HH_LIVE
                else if(op=="configure"){
                    model.configure(hh_control::Params::from(req["params"]));out["result"]=true;
                }
#endif
                else if(op=="active")out["result"]=model.active(slot);
                else if(op=="choose")out["result"]=model.choose(slot);
                else if(op=="day")out["result"]=model.day(slot);
                else return 2;
            }catch(const std::exception&){
                // No arbitrary logs or exception strings cross the RPC boundary.
                out["ok"]=false;out["result"]=J();
            }
            auto packet=out.dump();
            if(packet.size()>65535||send(1,packet.data(),packet.size(),MSG_NOSIGNAL)!=(ssize_t)packet.size())return 3;
        }
    }catch(...){return 4;}
}
