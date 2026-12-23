// Offline only. The fixture links no order client, credentials or network.
#if !defined(HH_OFFLINE_TEST) || !defined(HH_LIVE)
#error Offline single-contract fixture required
#endif
#include "rank.hpp"

int main(int argc,char** argv) {
    try {
        check(argc==2 || argc==6 || argc==7,"expected slot and optional parameters");
        MARKET_ROOT=std::filesystem::current_path().string();
        const auto slot=std::stoll(argv[1]);
        Rank rank;
        if(argc>=6){
            hh_control::Params p;
            p.days=std::stoi(argv[2]);
            p.samples=std::stoi(argv[3]);
            p.score=std::stoi(argv[4]);
            p.side=argv[5];
            if(argc==7) p.tune=argv[6];
            rank.configure(p);
        }
        check(rank.symbols.size()==236 && std::is_sorted(rank.symbols.begin(),rank.symbols.end()),
              "expected 236 public instruments");
        const J day=rank.day(slot);
        const J choice=rank.choose(slot);
        check(day[std::to_string(slot)].dump()==choice.dump(),"day/slot mismatch");
        check(rank.active(slot)==!choice.is_null(),"active/slot mismatch");
        std::cout<<J::object({{"day",day},{"choice",choice}}).dump()<<'\n';
        return 0;
    } catch(const std::exception& e){
        std::cerr<<e.what()<<'\n';
        return 1;
    }
}
