// Standalone acceptance test for migrated ledgers. Run once as hh-demo and
// once as hh-live. This program never authenticates with an exchange.
// From the project root:
// g++ -std=c++17 -O0 -DQP_PG -Istorage -Iexecution -Irisk tests/test_pg_ledger.cpp -lpq -ljson-c -o test_pg_ledger
#include "ledger_pg.hpp"
#include <pwd.h>
#include <unistd.h>

namespace {
using std::string;
struct Slot { string schema,venue,strategy,symbol; };
const Slot slots[]={
    {"qp_demo","demo","","SOXLUSDT"},
    {"qp_zhipu","live","ZHIPUUSDT","ZHIPUUSDT"},
    {"qp_rotation","live","ROTATE236","AAPLUSDT"}
};

// No commit operation. ROLLBACK also runs when an assertion throws.
struct Rollback {
    pg::Db& db;
    explicit Rollback(pg::Db& db,bool readOnly=true):db(db){
        db.exec(readOnly?"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY":"BEGIN");
    }
    Rollback(const Rollback&)=delete;
    ~Rollback() noexcept {
        try{db.exec("ROLLBACK");}
        catch(...){qp_ledger::stop("LEDGER_TEST_ROLLBACK_FAILED");}
    }
};

void identity(pg::Db& db,const Slot& slot){
    auto row=db.query("SELECT current_user,session_user,current_database(),"
                      "current_setting('transaction_read_only') FROM pg_catalog.pg_roles "
                      "WHERE rolname=current_user AND NOT rolsuper AND NOT rolcreaterole "
                      "AND NOT rolcreatedb AND NOT rolbypassrls");
    check(row.size()==1 && row.text(0,0)==slot.schema && row.text(0,1)==slot.schema &&
          row.text(0,2)=="quantpulse" && row.text(0,3)=="on","unexpected service identity");
}

void permissions(pg::Db& db,const Slot& slot){
    for(const auto& target:slots){
        const bool mine=slot.schema==target.schema;
        const bool sibling=!mine && slot.venue==target.venue;
        const string& ns=target.schema;
        auto names=db.query(
            "SELECT has_schema_privilege(current_user,n.oid,'USAGE')::int,"
            "has_schema_privilege(current_user,n.oid,'CREATE')::int,"
            "pg_has_role(current_user,$1::name,'MEMBER')::int "
            "FROM pg_catalog.pg_namespace n WHERE n.nspname=$1::name",{ns});
        check(names.size()==1,"missing schema "+ns);
        if(mine || sibling)check(names.integer(0,0)==1,"schema usage missing "+ns);
        if(!mine)check(names.integer(0,1)==0 && names.integer(0,2)==0,"foreign role or CREATE "+ns);
        auto relations=db.query(
            "SELECT c.relname,has_any_column_privilege(current_user,c.oid,'SELECT')::int,"
            "(has_table_privilege(current_user,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
            " OR has_any_column_privilege(current_user,c.oid,'INSERT,UPDATE,REFERENCES'))::int,"
            "has_table_privilege(current_user,c.oid,'INSERT')::int,"
            "has_table_privilege(current_user,c.oid,'UPDATE')::int "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname=$1 AND c.relkind IN ('r','p','v','m','f')",{ns});
        std::set<string> required={"state","fills","journal","trades","public_view"};
        for(int i=0;i<relations.size();++i){
            const auto name=relations.text(i,0);
            const bool ledgerTable=required.erase(name)>0;
            const bool allowed=mine || (sibling && (name=="state" || name=="fills"));
            const auto resource=ns+"."+name;
            if(!mine)check(relations.integer(i,2)==0,"foreign write grant "+resource);
            if(!allowed)check(relations.integer(i,1)==0,"unexpected read grant "+resource);
            if(ledgerTable && allowed){
                // Check full column access even if only some columns were granted.
                db.query("SELECT * FROM "+resource+" LIMIT 0");
                if(mine){
                    check(relations.integer(i,3)==1,"missing INSERT "+resource);
                    if(name!="fills" && name!="journal")
                        check(relations.integer(i,4)==1,"missing UPDATE "+resource);
                }
            }
        }
        check(required.empty(),"ledger tables missing "+ns);
        auto sequences=db.query(
            "SELECT count(*),count(*) FILTER (WHERE has_sequence_privilege(current_user,c.oid,'USAGE,UPDATE')) "
            "FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
            "WHERE c.relkind='S' AND n.nspname=$1",{ns});
        check(mine?sequences.integer(0,1)>0:sequences.integer(0,1)==0,"sequence grants "+ns);
        if(mine){
            auto seq=db.query("SELECT has_sequence_privilege(current_user,"
                              "pg_get_serial_sequence($1,'id'),'USAGE,UPDATE')::int",{ns+".journal"});
            check(seq.integer(0,0)==1,"journal sequence missing");
        }
    }
}

void audit(pg::Db& db,const Slot& slot){
    const auto t=slot.schema+".";
    auto rows=db.query("SELECT id,data FROM "+t+"state LIMIT 2");
    check(rows.size()==1 && rows.integer(0,0)==1,"ledger singleton");
    const J state=J::parse(rows.text(0,1));
    check(state.is_object() && state.contains("pos") && state["done"].is_integer() &&
          (state["pos"].is_null() || state["pos"].is_object()) &&
          (state["pending"].is_null() || state["pending"].is_object()),"invalid ledger");
    if(slot.venue=="live"){
        check(state["venue"].str()==slot.venue && state["symbol"].str()==slot.strategy,"wrong live ledger");
    }else check(state["venue"].str("demo")=="demo","wrong demo ledger");
    if(state["pending"].is_object()){
        const auto kind=state["pending"]["kind"].str();
        check((kind=="ENTER" && state["pos"].is_null()) ||
              (kind=="EXIT" && state["pos"].is_object() &&
               state["pending"]["symbol"].str()==state["pos"]["symbol"].str()),"inconsistent intent");
    }
    auto fills=db.query("SELECT count(*),count(*) FILTER (WHERE (symbol=data::jsonb->>'symbol' "
                        "AND oid=(data::jsonb->>'orderId')::bigint AND tid=(data::jsonb->>'id')::bigint "
                        "AND (data::jsonb->>'qty')::numeric>0) IS NOT TRUE) FROM "+t+"fills");
    check(fills.integer(0,1)==0,"inconsistent fill key or quantity");
    auto journal=db.query("SELECT count(*),count(*) FILTER (WHERE (id>0 AND utc>0 AND length(kind)>0 "
                          "AND data::jsonb IS NOT NULL) IS NOT TRUE) FROM "+t+"journal");
    check(journal.integer(0,1)==0,"invalid journal record");
    auto trades=db.query("SELECT count(*),count(*) FILTER (WHERE "
                         "(opened=(data::jsonb->>'opened')::bigint) IS NOT TRUE) FROM "+t+"trades");
    check(trades.integer(0,1)==0,"invalid projected trade");
    auto view=db.query("SELECT id,data FROM "+t+"public_view LIMIT 2");
    check(view.size()==1 && view.integer(0,0)==1,"projection singleton");
    const J doc=J::parse(view.text(0,1));
    check(doc["statusAt"].is_integer() && doc["account"].is_object() && doc["status"].is_string(),
          "invalid public projection");
    std::cout<<slot.schema<<" audit fills="<<fills.integer(0,0)<<" journal="<<journal.integer(0,0)
             <<" trades="<<trades.integer(0,0)<<"\n";
}

void rollbackProbe(pg::Db& db,const Slot& slot){
    const auto t=slot.schema+".";
    const long long testId=8000000000000000000LL+getpid();
    const auto id=std::to_string(testId);
    const auto mark=J::object({{"symbol",slot.symbol},{"orderId",testId},{"id",testId},{"qty","1"}}).dump();
    const auto select="SELECT data FROM "+t+"fills WHERE symbol=$1 AND oid=$2 AND tid=$3";
    {
        Rollback undo(db,false);
        db.exec("SET LOCAL lock_timeout='750ms'");
        // Non-internal triggers could have side effects outside a transaction.
        auto triggers=db.query("SELECT count(*) FROM pg_catalog.pg_trigger WHERE NOT tgisinternal "
                               "AND tgrelid IN ($1::regclass,$2::regclass)",{t+"state",t+"fills"});
        check(triggers.integer(0,0)==0,"unexpected write trigger");
        auto touched=db.query("UPDATE "+t+"state SET data=data WHERE id=1 RETURNING id");
        check(touched.size()==1 && touched.integer(0,0)==1,"state write probe");
        auto inserted=db.query("INSERT INTO "+t+"fills(symbol,oid,tid,data) VALUES($1,$2,$3,$4) "
                               "ON CONFLICT(symbol,oid,tid) DO NOTHING RETURNING tid",{slot.symbol,id,id,mark});
        check(inserted.size()==1 && inserted.integer(0,0)==testId,"temporary fill collision");
        auto own=db.query(select,{slot.symbol,id,id});
        check(own.size()==1 && own.text(0,0)==mark,"unreadable temporary fill");
    }
    pg::Db verify(slot.schema);
    Rollback readOnly(verify);
    identity(verify,slot);
    check(verify.query(select,{slot.symbol,id,id}).size()==0,"rollback did not remove temporary fill");
}
} // namespace

int main(){
    try{
        const auto* user=getpwuid(geteuid());
        check(user && user->pw_name,"service account missing");
        const string osUser=user->pw_name;
        check(osUser=="hh-demo" || osUser=="hh-live","run as hh-demo or hh-live");
        for(const auto& slot:slots){
            if((osUser=="hh-demo")!=(slot.venue=="demo"))continue;
            std::cerr<<"Checking "<<slot.schema<<" as "<<osUser<<"\n";
            pg::Db db(slot.schema);
            {
                Rollback readOnly(db);
                identity(db,slot);
                permissions(db,slot);
                audit(db,slot);
            }
            rollbackProbe(db,slot);
            std::cout<<"PASS "<<slot.schema<<" ledger, isolation and rollback\n";
        }
    }catch(const std::exception& e){
        std::cerr<<"FAIL PostgreSQL ledger check: "<<e.what()<<"\n";
        return 1;
    }
}
