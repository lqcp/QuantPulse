#pragma once
#include "common.hpp"
#ifdef HH_LIVE
#include "allocation.hpp"
#endif

// Both persistence adapters keep the original exchange row. This summary is
// returned to the engine, never charged to the wallet again on replay.
struct FillTotals {
    long double usdt=0,realized=0;
    long long bnb=0; // 10^-8 BNB, never USDT
    void record(const J& r){
#ifdef HH_LIVE
        auto fee=hh_funds::Commission::read(r);
        usdt+=fee.usdt/100000000.L;
        bnb=hh_funds::add(bnb,fee.bnb);
#else
        // The demo venue debits its own USDT. Its separate paper hedge
        // models BNB consumption without changing those actual demo fills.
        check(r["commissionAsset"].str()=="USDT"||r["commission"].num()==0,"fee asset");
        usdt+=r["commission"].num();
#endif
        realized+=r["realizedPnl"].num();
    }
};

#ifdef QP_PG
#include "book_pg.hpp"
#else
// Transactions always persist the client ID before submitting to the venue.
class Book {
    sqlite3* db=nullptr;
    struct Stmt {
        sqlite3_stmt* p=nullptr;
        Stmt(sqlite3* d,const char* q){check(sqlite3_prepare_v2(d,q,-1,&p,nullptr)==SQLITE_OK,"prepare ledger");}
        ~Stmt(){sqlite3_finalize(p);}
        void bind(int i,const std::string& v){check(sqlite3_bind_text(p,i,v.c_str(),-1,SQLITE_TRANSIENT)==0,"bind text");}
        void bind(int i,long long n){check(sqlite3_bind_int64(p,i,n)==0,"bind integer");}
        void exec(){check(sqlite3_step(p)==SQLITE_DONE,"write ledger");}
    };
    void exec(const char*q){check(sqlite3_exec(db,q,nullptr,nullptr,nullptr)==0,"ledger transaction");}
public:
    J state;
    explicit Book(const std::string& path,bool fresh=false){
        check(!std::filesystem::is_symlink(path),"unsafe ledger");
        check(sqlite3_open_v2(path.c_str(),&db,SQLITE_OPEN_READWRITE|(fresh?SQLITE_OPEN_CREATE:0),nullptr)==0,"ledger open");
        sqlite3_busy_timeout(db,5000);
        exec("PRAGMA synchronous=FULL;PRAGMA trusted_schema=OFF;");
        if(fresh)exec("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY,data TEXT);"
            "CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY,utc INTEGER,kind TEXT,data TEXT);"
            "CREATE TABLE IF NOT EXISTS fills(symbol TEXT,oid INTEGER,tid INTEGER,data TEXT,PRIMARY KEY(symbol,oid,tid)) WITHOUT ROWID;");
        Stmt q(db,"SELECT data FROM state WHERE id=1");
        int res=sqlite3_step(q.p);
        if(res==SQLITE_ROW){auto raw=sqlite3_column_text(q.p,0);check(raw!=nullptr,"ledger corrupt");state=J::parse((const char*)raw);}
        else {check(fresh&&res==SQLITE_DONE,"ledger missing");state=J::object({{"wallet","0"},{"done",0},{"pos",J()},{"reason","INIT"}});}
        check(state.is_object()&&state.contains("pos")&&state["done"].is_integer(),"invalid ledger");
    }
    ~Book(){if(db)sqlite3_close(db);}
#ifdef HH_LIVE
    J cashFills(const std::string& symbol,long long order) {
        check(rotation::allows(symbol),"CASH_SYMBOL");
        Stmt q(db,"SELECT data FROM fills WHERE symbol=? AND oid=? ORDER BY tid");
        q.bind(1,symbol);q.bind(2,order);
        J rows=J::array();
        for(;;){
            auto status=sqlite3_step(q.p);
            if(status==SQLITE_DONE)return rows;
            check(status==SQLITE_ROW&&rows.size()<1000,"CASH_LEDGER");
            auto data=sqlite3_column_text(q.p,0);
            check(data!=nullptr,"CASH_LEDGER");
            rows.push_back(J::parse((const char*)data));
        }
    }
#endif
    Book(const Book&)=delete;
    void save(const std::string& kind="",J data=J::object()){
        exec("BEGIN IMMEDIATE");
        try{
            Stmt q(db,"INSERT OR REPLACE INTO state VALUES(1,?)");
            q.bind(1,state.dump());q.exec();
            if(!kind.empty()){
                Stmt log(db,"INSERT INTO journal(utc,kind,data) VALUES(?,?,?)");
                log.bind(1,now_s());log.bind(2,kind);log.bind(3,data.dump());log.exec();
            }
            exec("COMMIT");
        }catch(...){sqlite3_exec(db,"ROLLBACK",nullptr,nullptr,nullptr);throw;}
    }
    FillTotals fills(const J& rows,const std::string& sym,long long oid,long double qty){
        long double total=0;FillTotals totals;
        std::set<long long> seen;
        exec("BEGIN IMMEDIATE");
        try{
            for(auto& r:rows.arr()){
                if(r["symbol"].str()!=sym||r["orderId"].i()!=oid)continue;
                check(seen.insert(r["id"].i()).second,"duplicate fill");
                total+=r["qty"].num();totals.record(r);
                Stmt q(db,"INSERT OR IGNORE INTO fills VALUES(?,?,?,?)");
                q.bind(1,sym);q.bind(2,oid);q.bind(3,r["id"].i());q.bind(4,r.dump());q.exec();
            }
            check(total>0&&fabsl(total-qty)<1e-11L,"waiting for fills");
            exec("COMMIT");
        }catch(...){sqlite3_exec(db,"ROLLBACK",nullptr,nullptr,nullptr);throw;}
        return totals;
    }
};
#endif
