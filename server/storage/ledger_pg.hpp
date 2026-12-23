#pragma once
#include "common.hpp"
#include "pg.hpp"

// All identifiers originate in the build's fixed venue/slot mapping. Verify
// the connected role can use that exact schema before accessing any data.
namespace qp_ledger {
inline std::string prefix(pg::Db& db,bool peer=false){
#ifdef HH_LIVE
    const std::string name=peer?pg::peer():pg::schema();
#ifdef QP_SINGLE
    check(name==(peer?"qp_rotation":"qp_zhipu"),"PG_SLOT_IDENTITY");
#else
    check(name==(peer?"qp_zhipu":"qp_rotation"),"PG_SLOT_IDENTITY");
#endif
#else
    const auto name=pg::schema();
    check(!peer && name=="qp_demo","PG_DEMO_IDENTITY");
#endif
    auto ns=db.query("SELECT nspname FROM pg_catalog.pg_namespace WHERE nspname=$1 "
                     "AND current_database()='quantpulse' AND session_user=current_user AND current_user=$2 "
                     "AND pg_catalog.has_schema_privilege(current_user,oid,'USAGE')",{name,pg::owner()});
    check(ns.size()==1 && ns.text(0,0)==name,"PG_SCHEMA_IDENTITY");
    return name+".";
}
[[noreturn]] inline void stop(const char* why) noexcept {
    // Engine::update catches normal exceptions. Do not let it send another
    // order using unpersisted state, or guess whether COMMIT succeeded.
    std::fprintf(stderr,"%s: halting, reload ledger before reconciliation\n",why);
    std::fflush(stderr);
    std::_Exit(74);
}
class Transaction {
    pg::Db& db;
    bool active=true;
public:
    explicit Transaction(pg::Db& d,bool readOnly=false):db(d){
        try{db.exec(readOnly?"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY":"BEGIN");}
        catch(...){
            if(!readOnly)stop("PG_BEGIN_FAILED");
            throw;
        }
    }
    Transaction(const Transaction&)=delete;
    ~Transaction() noexcept {
        if(active)try{db.exec("ROLLBACK");}catch(...){stop("PG_ROLLBACK_FAILURE");}
    }
    void commit(){
        try{db.exec("COMMIT");}
        catch(...){stop("PG_COMMIT_UNKNOWN");}
        active=false;
    }
};
inline J document(const pg::Rows& rows,int row,int col=0){
    check(!rows.null(row,col),"PG_NULL_RECORD");
    const auto data=rows.text(row,col);
    check(!data.empty() && data.size()<=1048576,"PG_INVALID_RECORD");
    return J::parse(data);
}
#ifdef HH_LIVE
struct Peer {
    pg::Db db{pg::owner()};
    Transaction snapshot{db,true};
    const std::string tables=prefix(db,true);
    J state(){
        auto rows=db.query("SELECT data FROM "+tables+"state WHERE id=1");
        check(rows.size()==1,"SIBLING_STATE");
        return document(rows,0);
    }
};
#endif
} // namespace qp_ledger
