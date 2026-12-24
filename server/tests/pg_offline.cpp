#if !defined(QP_PG) || !defined(HH_OFFLINE_TEST) || !defined(QP_TEMP_PG)
#error Build only with tests/pg_offline.py and its isolated storage headers
#endif
#include "activation.hpp"

namespace {
using std::string;
constexpr auto symbol="AAPLUSDT";
constexpr auto oid=41LL;

template<class F>
void rejects(F fn,const string& reason){
    try{fn();}
    catch(const std::runtime_error& e){check(reason==e.what(),e.what());return;}
    throw std::runtime_error("expected "+reason);
}

hh_control::Run grant(){
    const J pin=J::object({{"id","offline"},{"version","v1"},{"cadence",37},{"digest",string(64,'a')}});
    return hh_control::parse(J::object({{"id",string(32,'b')},{"run",true},{"issuedAt",1700000000},
        {"symbol",STRATEGY_ID},{"notional","25"},{"params",hh_control::Params{}.json()},{"plugin",pin}}).dump());
}

J fill(int id){
    return J::object({{"symbol",symbol},{"orderId",oid},{"id",id},{"qty","1"},
        {"commissionAsset","USDT"},{"commission","0.01"},{"realizedPnl","0"}});
}

void seed(){
    Book book("",true);
    const auto run=grant();
    auto& s=book.state;
    s["symbol"]=STRATEGY_ID;s["venue"]=VENUE;s["allocationPnl"]="0";
    s["activation"]=J::object({{"id",run.id},{"issuedAt",run.issuedAt},
                              {"params",run.params.json()},{"plugin",run.plugin}});
    book.save("ACTIVATE",s["activation"]);
    s["pending"]=J::object({{"kind","ENTER"},{"cid","hhR11e123"},{"activationId",run.id},
        {"params",run.params.json()},{"symbol",symbol},{"target",symbol},{"side",1}});
    book.save("PENDING",s["pending"]);
    book.fills(J::array({fill(1)}),symbol,oid,1);
}

void verify(pg::Db& db){
    Book book("");
    auto run=grant();
    const J& s=book.state;
    check(hh_control::resuming(s,run) && s["pending"]["cid"].str()=="hhR11e123","recovery");
    run.plugin["digest"]=string(64,'c');
    rejects([&]{hh_control::resuming(s,run);},"RUN_PLUGIN_CHANGED");
    check(s["done"].i()==1234,"stale or uncommitted state survived");
    const auto rows=db.query("SELECT kind,data FROM qp_rotation.journal ORDER BY id");
    check(rows.size()==3 && rows.text(0,0)=="ACTIVATE" && rows.text(1,0)=="PENDING" &&
          rows.text(2,0)=="ADVANCE" && rows.text(0,1)==s["activation"].dump() &&
          rows.text(1,1)==s["pending"].dump(),"replayed or missing journal event");

    // Replay the original fill after restart. All rejected batches must roll
    // back even if an earlier row in the batch had already been inserted.
    book.fills(J::array({fill(1)}),symbol,oid,1);
    auto conflict=fill(1);conflict["commission"]="0.02";
    rejects([&]{book.fills(J::array({fill(2),conflict}),symbol,oid,2);},"PG_CONFLICTING_FILL");
    rejects([&]{book.fills(J::array({fill(3),fill(3)}),symbol,oid,2);},"duplicate fill");
    rejects([&]{book.fills(J::array({fill(4)}),symbol,oid,2);},"waiting for fills");
    check(book.cashFills(symbol,oid).dump()==J::array({fill(1)}).dump(),"fill replay or partial batch");
    rejects([&]{qp_ledger::prefix(db,true);},"PG_SCHEMA_IDENTITY");
    rejects([&]{db.query("SELECT data FROM qp_zhipu.state");},"PG_QUERY_42501");
}
}

int main(int argc,char** argv)try{
    check(argc==2,"missing phase");
    const string phase=argv[1];
    pg::Db db(pg::owner());
    check(db.query("SELECT inet_server_addr() IS NULL").text(0,0)=="t","not a Unix socket");
    if(phase=="seed")seed();
    else if(phase=="stale"){
        Book stale(""),writer("");
        writer.state["done"]=1234;writer.save("ADVANCE");
        stale.state["done"]=99;stale.save("STALE");
        throw std::runtime_error("stale write accepted");
    }else if(phase=="rollback"){
        Book book("");
        book.state["done"]=5678;
        book.save("FAIL_JOURNAL");  // CHECK fails after the state UPDATE.
        throw std::runtime_error("failed journal committed");
    }else if(phase=="verify")verify(db);
    else throw std::runtime_error("unknown phase");
    return 0;
}catch(const std::exception& e){
    std::cerr<<e.what()<<'\n';return 1;
}
