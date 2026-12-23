// Offline fixture only. No order client, control operations, credentials or network.
#ifndef HH_OFFLINE_TEST
#error Offline rank fixture required
#endif
#include "rank.hpp"

int main(int argc,char** argv) {
    try {
        check(argc==2 || argc==6 || argc==7,"expected slot and optional ranking parameters");
        MARKET_ROOT=std::filesystem::current_path().string();
        const auto slot=std::stoll(argv[1]);
        Rank rank;
        if(argc>=6){
#ifdef HH_LIVE
            hh_control::Params p;
            p.days=std::stoi(argv[2]);
            p.samples=std::stoi(argv[3]);
            p.score=std::stoi(argv[4]);
            p.side=argv[5];
            if(argc==7) p.tune=argv[6];
            rank.configure(p);
#else
            throw std::runtime_error("demo fixture does not configure live parameters");
#endif
        }
        check(rank.symbols.size()==236 && std::is_sorted(rank.symbols.begin(),rank.symbols.end()),
              "expected 236 contracts");
        J output=J::object({{"active",rank.active(slot)},{"choice",rank.choose(slot)}});
        if(argc>=6){
            const J day=rank.day(slot);
            check(day[std::to_string(slot)].dump()==output["choice"].dump(),"daily and individual winners differ");
        }
        std::cout<<output.dump()<<'\n';
        return 0;
    } catch(const std::exception& e){
        std::cerr<<e.what()<<'\n';
        return 1;
    }
}
