#ifndef HH_OFFLINE_TEST
#error Offline market fixture only
#endif
#include "rolling_market.hpp"

// No start(), sockets, credentials or wall-clock sleeps. Inject kline events
// into the real receiver and perform the same handover as the coordinator.
struct MarketSnapshotTest {
    using T=long long;
    static constexpr T slot=1800000000000LL, time=slot+10000;
    static constexpr auto sym="ZHIPUUSDT";
    static J candle(T event,const char* close="101.5",int trades=3,const char* symbol=sym){
        const auto begin=event/hhws::slot_ms*hhws::slot_ms;
        return J::object({{"e","kline"},{"E",event},{"s",symbol},
            {"k",J::object({{"s",symbol},{"i","30m"},{"t",begin},{"T",begin+hhws::slot_ms-1},
                          {"o","100"},{"l","90"},{"h","110"},{"c",close},{"n",trades},{"x",false}})}});
    }
    static void online(MarketStream& m){
        m.connected_=true;
        m.subscribed_=m.names_.size();
        m.opened_=m.last_data_=mono_ms();
    }
    static void expect(const J& out,const char* price,T event,T recv){
        const auto& quote=out[sym];
        check(out.is_object() && out.size()==1 && quote.is_array() && quote.size()==3 &&
              quote[0].is_string() && quote[0].str()==price && quote[1].i()==event && quote[2].i()==recv,
              "bad quote "+out.dump());
    }
    static void empty(const J& data){
        check(data.is_object() && !data.size(),"unexpected quote "+data.dump());
    }
    static void frames(){
        MarketStream m({sym,"BTCUSDT","AAPLUSDT"});
        online(m);
        for(const auto& price:{"0","-1","1e2",".10","99.","1.2.3","nan","89","111"}){
            m.candle(candle(time,price),time);
            empty(m.snapshot(time));
        }
        m.candle(candle(time,"101",0),time);
        m.candle(candle(time,"101",-1),time);
        m.candle(candle(time,"101",1,"BTCUSDT"),time);
        m.candle(candle(time,"101",1,"AMZNUSDT"),time); // not subscribed
        for(auto field:{"i","x","n","s","T","t"}){
            auto ev=candle(time);
            ev["k"][field]=std::string(field)=="x"?J(true):J("bad");
            m.candle(ev,time);
        }
        m.candle(candle(time+251),time);
        empty(m.snapshot(time));
        m.candle(candle(time+250),time);
        expect(m.snapshot(time),"101.5",time+250,time);
        empty(m.snapshot(time+5001)); // reception time expired
        m.candle(candle(time+500,"103",5),time+800);
        expect(m.snapshot(time+5500),"103",time+500,time+800);
        empty(m.snapshot(time+5501)); // event time expired
        empty(m.snapshot(time+549)); // receive time too far ahead
        m.candle(candle(time+400,"102",4),time+900);
        m.candle(candle(time+600,"104",2),time+900);
        expect(m.snapshot(time+900),"103",time+500,time+800);
        m.candle(candle(time+500,"105",5),time+900);
        empty(m.snapshot(time+900)); // identical event and count, different price
        m.candle(candle(time+1000,"106",6),time+1000);
        expect(m.snapshot(time+1000),"106",time+1000,time+1000);
        auto bad=candle(time+1100);
        bad["k"]["o"]="102";
        m.candle(bad,time+1100);
        m.candle(candle(time+1200),time+1200);
        empty(m.snapshot(time+1200)); // disputed opening invalidates this entire candle
        m.candle(candle(time,"100",2,"AAPLUSDT"),time);
#ifdef QP_SINGLE
        empty(m.snapshot(time));
#else
        check(m.snapshot(time).size()==1&&m.snapshot(time).contains("AAPLUSDT"),"rotation scope");
#endif
    }
    static void boundary(){
        MarketStream m({sym});
        online(m);
        m.candle(candle(slot-1),slot-1);
        expect(m.snapshot(slot-1),"101.5",slot-1,slot-1);
        empty(m.snapshot(slot));
        m.candle(candle(slot+251,"109",1),slot);
        empty(m.snapshot(slot)); // a new opening must not revive the prior slot's price
        m.candle(candle(slot+300,"109",1),slot+300);
        expect(m.snapshot(slot+300),"109",slot+300,slot+300);
        m.last_data_=mono_ms()-hhws::silence_ms-1;
        empty(m.snapshot(slot+300));
        m.disconnected();
        online(m);
        m.candle(candle(slot+400,"100",0),slot+400);
        empty(m.snapshot(slot+400));
        m.candle(candle(slot+600,"104",2),slot+610);
        expect(m.snapshot(slot+610),"104",slot+600,slot+610);
        m.close();
        empty(m.snapshot(slot+610));
    }
    static void rollover(bool gap,bool conflict){
        RollingMarket feed({sym});
        auto& active=*feed.active_;
        online(active);
        active.candle(candle(time,"103",6),time);
        feed.standby_=feed.make_stream();
        auto& next=*feed.standby_;
        online(next);
        check(!feed.handover(),"empty standby took over");
        auto ev=candle(time-50,"101",4);
        if(conflict)ev["k"]["o"]="99";
        next.candle(ev,time-30);
        if(gap)active.disconnected();
        auto retired=feed.handover();
        check(bool(retired),"healthy standby did not take over");
        if(conflict)empty(feed.snapshot(time));
        else if(gap)expect(feed.snapshot(time),"101",time-50,time-30);
        else expect(feed.snapshot(time),"103",time,time);
        feed.close();
        empty(feed.snapshot(time));
    }
    static void run(){
        frames();
        boundary();
        rollover(false,false);
        rollover(true,false);
        rollover(false,true);
    }
};

int main(){
    try{
        MarketSnapshotTest::run();
        std::cout<<"PASS offline market snapshot "<<STRATEGY_ID
                 <<" event times, scope, conflicts, freshness, reconnect and rollover\n";
    }catch(const std::exception& e){std::cerr<<"FAIL "<<e.what()<<'\n';return 1;}
}
