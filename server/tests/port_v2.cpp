#if !defined(QP_FIXTURE) || !defined(HH_OFFLINE_TEST)
#error Offline worker test only
#endif
#include "strategy_port.hpp"

int main(int argc,char** argv){
    try{
        check(argc==3,"test arguments");
        const std::string path=argv[1],op=argv[2];
        check(!prctl(PR_SET_CHILD_SUBREAPER,1),"fixture subreaper");
        auto id=StrategyPort::inspect(path);
        check(StrategyPort::current(id,path),"fixture initial installation");
        if(op=="stale")id.digest.clear();
        if(op=="inspect"){std::cout<<id.digest<<std::endl;return 0;}
        double end=0;
        StrategyPort port(path,[&]{return end>0 && mono_ms()>=end;},&id);
        check(port.current() && port.healthy() && port.identity()==id && port.abi()==2 &&
              port.digest()==id.digest && port.version()==id.version &&
              port.cadence()==1 && port.pluginId()=="outside-1","fixture identity");
        port.configure(hh_control::Params{});  // ABI 2 does not receive the legacy run document
        if(op=="reload"){
            std::cout<<"ready"<<std::endl;
            std::string line;std::getline(std::cin,line);
            check(!port.current() && !StrategyPort::current(id,path),"fixture did not notice replacement");
        }
        const J snapshot=J::object({{"op",op},{"market",J::object({{"bid","123.25"}})}});
        if(op=="idle"){
            const auto pid=port.worker();
            check(kill(pid,SIGKILL)==0,"kill worker");
            const auto deadline=mono_ms()+2000;
            while(port.healthy() && mono_ms()<deadline)usleep(1000);
            check(!port.healthy() && port.current(),"idle worker exit not visible");
            try{port.decide(12,snapshot);return 3;}catch(const std::exception&){}
            check(port.worker()<0 && !port.healthy() && port.faults()==1,"idle worker not reaped");
            errno=0;
            check(waitpid(pid,nullptr,WNOHANG)<0 && errno==ECHILD,"zombie worker");
            check(port.decide(13,J::object({{"op","hold"}}))["action"].str()=="hold" &&
                  port.healthy() && port.restarts()==1,"idle recovery failed");
            std::cout<<"recovered"<<std::endl;
            return 0;
        }
        if(op=="cancel"){
            end=mono_ms()+300;
            try{port.decide(12,snapshot);return 3;}
            catch(const std::exception& e){
                check(std::string(e.what())=="STRATEGY_CANCELLED" && port.worker()<0 &&
                      port.faults()==1,"bad cancellation");
            }
            // The blocked worker forked a sleeping process in its own group.
            // With this test process as a subreaper, the descendant must also die.
            int status=0;
            check(waitpid(-1,&status,0)>0 && WIFSIGNALED(status) &&
                  WTERMSIG(status)==SIGKILL,"worker descendant survived");
            end=0;
            check(port.decide(13,J::object({{"op","hold"}}))["action"].str()=="hold" &&
                  port.restarts()==1,"restart failed");
            std::cout<<"cancelled"<<std::endl;
            return 0;
        }
        if(op=="overflow")port.decide(12,J::object({{"extra",std::string(65536,'a')}}));
        if(op=="alignment")port.decide(-5,snapshot);
        if(op=="zero")port.decide(0,snapshot);
        const auto result=port.decide(12,snapshot);
        std::cout<<result.dump()<<std::endl;
    }catch(const std::exception& e){
        std::cerr<<e.what()<<std::endl;
        return 2;
    }
}
