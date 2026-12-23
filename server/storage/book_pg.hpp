#pragma once
#include "ledger_pg.hpp"

class Book {
    pg::Db db{pg::owner()};
    const std::string tables=qp_ledger::prefix(db);
    // Compare against the exact persisted text, including any formatting
    // retained by migration. A stale process cannot overwrite a newer intent.
    std::string persisted;
public:
    J state;
    Book(const Book&)=delete;
    explicit Book(const std::string&,bool fresh=false){
        db.exec("SET synchronous_commit=on");
        auto row=db.query("SELECT data FROM "+tables+"state WHERE id=1");
        if(fresh){
            check(row.size()==0,"ledger exists");
            state=J::object({{"wallet","0"},{"done",0},{"pos",J()},{"reason","INIT"}});
            return;
        }
        check(row.size()==1 && !row.null(0,0),"ledger missing");
        persisted=row.text(0,0);
        state=J::parse(persisted);
        check(state.is_object() && state.contains("pos") && state["done"].is_integer(),"invalid ledger");
#ifdef HH_LIVE
        check(state["venue"].str()==VENUE && state["symbol"].str()==STRATEGY_ID,"PG_LEDGER_IDENTITY");
#else
        check(state["venue"].str(VENUE)==VENUE,"PG_LEDGER_IDENTITY");
#endif
    }
#ifdef HH_LIVE
    J cashFills(const std::string& symbol,long long order){
        check(rotation::allows(symbol),"CASH_SYMBOL");
        auto rows=db.query("SELECT data FROM "+tables+"fills WHERE symbol=$1 AND oid=$2 ORDER BY tid LIMIT 1001",
                           {symbol,std::to_string(order)});
        check(rows.size()<=1000,"CASH_LEDGER");
        J result=J::array();
        for(int i=0;i<rows.size();++i)result.push_back(qp_ledger::document(rows,i));
        return result;
    }
#endif
    void save(const std::string& kind="",J data=J::object()){
        try{
            auto next=state.dump();
            qp_ledger::Transaction tx(db);
            if(persisted.empty())db.exec("INSERT INTO "+tables+"state(id,data) VALUES(1,$1)",{next});
            else {
                auto row=db.query("UPDATE "+tables+"state SET data=$1 WHERE id=1 AND data=$2 RETURNING id",
                                  {next,persisted});
                check(row.size()==1,"PG_STALE_LEDGER");
            }
            if(!kind.empty())db.exec("INSERT INTO "+tables+"journal(utc,kind,data) VALUES($1,$2,$3)",
                                     {std::to_string(now_s()),kind,data.dump()});
            tx.commit();
            persisted.swap(next);
        }catch(...){qp_ledger::stop("PG_LEDGER_WRITE_FAILED");}
    }
    FillTotals fills(const J& rows,const std::string& sym,long long oid,long double qty){
        long double total=0;FillTotals totals;
        std::set<long long> seen;
        qp_ledger::Transaction tx(db);
        for(const auto& r:rows.arr()){
            if(r["symbol"].str()!=sym || r["orderId"].i()!=oid)continue;
            const auto tid=r["id"].i();
            check(seen.insert(tid).second,"duplicate fill");
            total+=r["qty"].num();totals.record(r);
            const std::vector<std::string> params{sym,std::to_string(oid),std::to_string(tid),r.dump()};
            auto inserted=db.query("INSERT INTO "+tables+"fills(symbol,oid,tid,data) VALUES($1,$2,$3,$4) "
                                   "ON CONFLICT(symbol,oid,tid) DO NOTHING RETURNING tid",params);
            if(!inserted.size()){
                auto same=db.query("SELECT tid FROM "+tables+"fills WHERE symbol=$1 AND oid=$2 AND tid=$3 "
                                   "AND data::jsonb=$4::jsonb",params);
                check(same.size()==1,"PG_CONFLICTING_FILL");
            }
        }
        check(total>0 && fabsl(total-qty)<1e-11L,"waiting for fills");
        tx.commit();
        return totals;
    }
};
