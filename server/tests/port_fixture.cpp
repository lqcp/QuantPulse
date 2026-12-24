#ifndef QP_FIXTURE
#error offline only
#endif
#include "strategy_port.hpp"
int main(int argc,char** argv){
    try{
        check(argc==4,"test args");
        const J cfg=readjson(std::string(argv[1])+"/config-live.json");
        const bool rotation=std::string_view(STRATEGY_ID)=="ROTATE236";
        const int expected=rotation?25:30;
        check(cfg["symbol"].str()==STRATEGY_ID && cfg["stop"].num()==expected/1000.0 &&
              hh_control::Params{}.stop==expected && hh_control::validBaselineStop(cfg["stop"]),
              "wrong baseline stop");
        check(hh_control::validBaselineStop(0.03) && hh_control::validBaselineStop(0.025)==rotation &&
              !hh_control::validBaselineStop(0.035),"unexpected static configuration");
        if(rotation)for(const auto& bad:{J(),J(false),J("0.03"),J(0.0300000000001)})
            check(!hh_control::validBaselineStop(bad),"invalid rotation stop accepted");
        long long slot=std::stoll(argv[2]);
        std::string op=argv[3];
        StrategyPort port(argv[1]);
#ifdef HH_LIVE
        hh_control::Params p;
        if(op=="filter")p.samples=2;
        port.configure(p);
#endif
        if(op=="crash"){
            check(kill(port.worker(),SIGKILL)==0,"kill");
            usleep(30000);
            bool failed=false;
            try{port.active(slot);}catch(...){failed=true;}
            check(failed&&port.active(slot)&&port.restarts()==1&&port.faults()==1,"crash recovery");
        }
        auto active=port.active(slot);
        auto choice=op=="hello"?J():port.choose(slot);
        std::cout<<J::object({{"active",active},{"choice",choice},{"version",port.version()},
            {"subscriptions",port.subscriptions().size()},{"restarts",port.restarts()}}).dump()<<"\n";
        return 0;
    }catch(const std::exception& e){std::cerr<<e.what()<<"\n";return 2;}
}
