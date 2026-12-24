#pragma once
#ifdef HH_LIVE
#include "shared_paths.hpp"
#include "control.hpp"
#include "sizing.hpp"
#include <sys/file.h>
#ifdef QP_PG
#include "ledger_pg.hpp"
#endif

namespace hh_share {
using std::string;
using hh_funds::Units;
using hh_funds::units;
using hh_funds::add;
using D=sizing_detail::Decimal;

// Reentrant on one thread only. A second worker (even in this process) must
// acquire the same kernel lock. A user stop can interrupt a waiting thread.
class Lock {
    inline static thread_local int descriptor=-1;
    inline static thread_local unsigned depth=0;
public:
    static bool held(){return descriptor>=0 && depth>0;}
    Lock(){
        if(held()){++depth;return;}
        const auto path=sharedRoot()+"/positions.lock";
        const int fd=open(path.c_str(),O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
        check(fd>=0,"SHARED_LOCK_MISSING");
        try{
            struct stat before{},after{};
            check(fstat(fd,&before)==0 && S_ISREG(before.st_mode) && (before.st_mode&07777)==0600 &&
                before.st_uid==geteuid() && before.st_nlink==1,"SHARED_LOCK_UNSAFE");
            const auto deadline=mono_ms()+3500;
            while(flock(fd,LOCK_EX|LOCK_NB)!=0){
                check((errno==EWOULDBLOCK||errno==EINTR) && !hh_control::stopping && mono_ms()<deadline,"SHARED_BUSY");
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            }
            check(lstat(path.c_str(),&after)==0 && before.st_dev==after.st_dev && before.st_ino==after.st_ino,
                  "SHARED_LOCK_REPLACED");
            descriptor=fd;depth=1;
        }catch(...){::close(fd);throw;}
    }
    Lock(const Lock&)=delete;
    Lock& operator=(const Lock&)=delete;
    ~Lock(){if(--depth==0){::close(descriptor);descriptor=-1;}}
};
inline bool target(const J& row,const string& symbol){
    check(row.is_object() && row["symbol"].is_string(),"SHARED_UNKNOWN_SYMBOL");
    const auto s=row["symbol"].str();
    check(!s.empty() && s.size()<=96 &&
          s.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")==string::npos,"SHARED_UNKNOWN_SYMBOL");
    return s==symbol;
}
#ifdef QP_PG
struct PeerDB : qp_ledger::Peer {
    void checkEntry(const J& p){
        auto rows=db.query("SELECT data,tid FROM "+tables+
            "fills WHERE symbol=$1 AND oid=$2 ORDER BY tid LIMIT 1001",{p["symbol"].str(),p["oid"].str()});
#else
struct PeerDB {
    sqlite3* db=nullptr;
    PeerDB()=default;
    PeerDB(const PeerDB&)=delete;
    ~PeerDB(){if(db)sqlite3_close(db);}
    void open(){
        const string path=peerRoot()+"/ledger.db";
        struct stat st{};
        check(!std::filesystem::is_symlink(peerRoot()) && lstat(path.c_str(),&st)==0 && S_ISREG(st.st_mode) &&
              st.st_nlink==1 && st.st_uid==geteuid() && !(st.st_mode&0022),"SIBLING_LEDGER_UNSAFE");
        check(sqlite3_open_v2(path.c_str(),&db,SQLITE_OPEN_READONLY,nullptr)==SQLITE_OK &&
              sqlite3_busy_timeout(db,500)==SQLITE_OK &&
              sqlite3_exec(db,"PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; BEGIN;",nullptr,nullptr,nullptr)==SQLITE_OK,
              "SIBLING_LEDGER_OPEN");
    }
    struct Query {
        sqlite3_stmt* q=nullptr;
        explicit Query(sqlite3* db,const char* sql){check(sqlite3_prepare_v2(db,sql,-1,&q,nullptr)==SQLITE_OK,"SIBLING_QUERY");}
        Query(const Query&)=delete;
        ~Query(){sqlite3_finalize(q);}
        bool next(){int rc=sqlite3_step(q);check(rc==SQLITE_ROW||rc==SQLITE_DONE,"SIBLING_ROWS");return rc==SQLITE_ROW;}
        J doc(){
            auto raw=sqlite3_column_text(q,0);
            check(raw && sqlite3_column_bytes(q,0)>0 && sqlite3_column_bytes(q,0)<=1048576,"SIBLING_ROW");
            return J::parse(string(reinterpret_cast<const char*>(raw),sqlite3_column_bytes(q,0)));
        }
    };
    void checkEntry(const J& p){
        Query rows(db,"SELECT data,tid FROM fills WHERE symbol=? AND oid=? ORDER BY tid");
        check(sqlite3_bind_text(rows.q,1,p["symbol"].str().c_str(),-1,SQLITE_TRANSIENT)==SQLITE_OK &&
              sqlite3_bind_int64(rows.q,2,p["oid"].i())==SQLITE_OK,"SIBLING_FILLS_BIND");
#endif
        Units total=0;
        long double quote=0;
        int count=0;
#ifdef QP_PG
        for(int i=0;i<rows.size();++i){
            const J r=qp_ledger::document(rows,i);
            const auto tid=rows.integer(i,1);
#else
        while(rows.next()){
            const J r=rows.doc();
            const auto tid=sqlite3_column_int64(rows.q,1);
#endif
            check(++count<=1000 && r["id"].is_integer() && r["id"].i()>0 && r["id"].i()==tid &&
                  r["symbol"].str()==p["symbol"].str() && r["orderId"].i()==p["oid"].i() &&
                  r["positionSide"].str()==p["positionSide"].str() && r["side"].str()==(p["side"].i()==1?"BUY":"SELL") &&
                  r["price"].num()>0 && r["time"].is_integer() && r["time"].i()>0 && r["qty"].is_string(),
                  "SIBLING_FILL_IDENTITY");
            auto q=units(r["qty"].str());check(q>0,"SIBLING_FILL_QTY");
            total=add(total,q);quote+=r["price"].num()*q;
        }
        check(total>0 && total==units(p["qty"].str()) && fabsl(quote/total-p["entry"].num())<=1.1e-8L,
              "SIBLING_FILLS_MISMATCH");
    }
};

// No attribution by symbol or client prefix alone. Pending fills, stopped runs,
// partial exits, manual handovers and unknown stops forbid concurrent action.
inline J sibling(const string& symbol){
    check(Lock::held(),"SHARED_LOCK_REQUIRED");
    if(!sharedInstrument(symbol))return J();
#ifdef QP_PG
    PeerDB db;
    const J s=db.state();
#else
    PeerDB db;db.open();
    PeerDB::Query q(db.db,"SELECT data FROM state WHERE id=1");
    check(q.next(),"SIBLING_STATE");
    const J s=q.doc();
    check(!q.next(),"SIBLING_IDENTITY");
#endif
    const J& p=s["pos"];
    check(s.is_object() && s.contains("pos") && s["venue"].str()==VENUE &&
          s["symbol"].str()==peerSymbol(),"SIBLING_IDENTITY");
    const auto& pending=s["pending"];
    check(pending.is_null() || !target(pending,symbol),"SIBLING_PENDING");
    if(!s["cleanup"].is_null() && !s["cleanup"].str("").empty())
        check(!target(s["last_trade"],symbol),"SIBLING_CLEANUP");
    if(p.is_null() || !target(p,symbol))return J();
    const auto run=hh_control::readRun(true,peerRoot(),peerSymbol());
    const J& activation=s["activation"];
    check(run.bound(activation) && run.id==activation["id"].str() && run.issuedAt==activation["issuedAt"].i() &&
          run.params==hh_control::Params::from(activation["params"],peerSymbol()) &&
          run.params==hh_control::Params::from(p["params"],peerSymbol()) && run.id==p["activationId"].str() &&
          p["target"].str()==symbol && p["side"].is_integer() && run.params.permits(p["side"].i()) &&
          p["positionSide"].str()==hh_funds::hedgeLeg(p["side"].i()) && p["oid"].is_integer() && p["oid"].i()>0 &&
          p["id"].is_string() && p["id"].str().rfind(peerPrefix()+"e",0)==0 && p["entry"].num()>0 &&
          p["qty"].is_string() && units(p["qty"].str())>0 && !p["entryFee"].is_null() &&
          p["stop"].is_string() && p["stop"].str().rfind(peerPrefix()+"s",0)==0 &&
          p["stopAlgoId"].is_integer() && p["stopAlgoId"].i()>0 && p["trigger"].num()>0 &&
          units(p["stopQty"].str())==units(p["qty"].str()) && p["forceExit"].is_null() &&
          p["partials"].is_null() && !p["quarantined"].flag(false) && !p["replacing"].flag(false),
          "SIBLING_UNVERIFIED");
    db.checkEntry(p);
    return p;
}
inline bool matchesStop(const J& p,const J& order){
    if(!p.is_object() || !order.is_object() || !order["algoId"].is_integer() ||
       !p["stopAlgoId"].is_integer() || order["algoId"].i()!=p["stopAlgoId"].i())return false;
    return order["symbol"].str()==p["symbol"].str() && order["clientAlgoId"].str()==p["stop"].str() &&
        order["side"].str()==(p["side"].i()==1?"SELL":"BUY") &&
        order["positionSide"].str()==p["positionSide"].str() &&
        order["orderType"].str()=="STOP_MARKET" && order["algoType"].str()=="CONDITIONAL" &&
        order["algoStatus"].str()=="NEW" && order["workingType"].str()=="CONTRACT_PRICE" &&
        ((order["closePosition"].is_bool()&&!order["closePosition"].flag()) ||
         (order["closePosition"].is_string()&&order["closePosition"].str()=="false")) &&
        D::field(order["quantity"]).str()==D::field(p["qty"]).str() &&
        D::field(order["triggerPrice"]).str()==D::field(p["trigger"]).str();
}
inline string identity(const J& p){
    return p["activationId"].str()+"|"+p["id"].str()+"|"+p["oid"].str();
}
// The venue keeps a blended entry after one owner exits. Persist its observed
// basis by immutable entry IDs while both legs are open, never by size alone.
inline string markPath(const string& symbol,int side){
    check(sharedInstrument(symbol),"UNSHARED_BASIS");
    return sharedRoot()+"/"+symbol+"-"+hh_funds::hedgeLeg(side)+".json";
}
inline J basis(const string& symbol,int side){
    const string path=markPath(symbol,side);
    struct stat st{};
    if(lstat(path.c_str(),&st)!=0){check(errno==ENOENT,"SHARED_BASIS_MISSING");return J();}
    check(S_ISREG(st.st_mode)&&st.st_uid==geteuid()&&st.st_nlink==1&&!(st.st_mode&0022)&&
        st.st_size>0&&st.st_size<=2048,"SHARED_BASIS_UNSAFE");
    return readjson(path);
}
inline void saveBasis(const string& symbol,int side,const J& record){
    const string path=markPath(symbol,side),tmp=path+".next";
    const string raw=record.dump();
    check(::unlink(tmp.c_str())==0 || errno==ENOENT,"SHARED_BASIS_TEMP");
    int fd=open(tmp.c_str(),O_CREAT|O_EXCL|O_WRONLY|O_NOFOLLOW|O_CLOEXEC,0600);
    check(fd>=0,"SHARED_BASIS_CREATE");
    struct stat st{};
    bool ok=fstat(fd,&st)==0 && S_ISREG(st.st_mode) && st.st_nlink==1 && st.st_uid==geteuid() &&
            ::write(fd,raw.data(),raw.size())==ssize_t(raw.size()) && fsync(fd)==0;
    ::close(fd);
    check(ok && rename(tmp.c_str(),path.c_str())==0,"SHARED_BASIS_WRITE");
    fd=open(sharedRoot().c_str(),O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    check(fd>=0,"SHARED_BASIS_DIRECTORY");
    ok=fsync(fd)==0;::close(fd);check(ok,"SHARED_BASIS_SYNC");
}
inline bool positions(const J& rows,const string& symbol,const J& own,const J& peer,bool opening=false){
    check(Lock::held() && rows.is_array(),"SHARED_POSITIONS");
    std::array<J,2> observed{};
    for(const auto& row:rows.arr())if(target(row,symbol)){
        const auto leg=row["positionSide"].str();
        if(leg!="LONG"&&leg!="SHORT")return false;
        auto& found=observed[leg=="LONG"?0:1];
        if(!found.is_null() || !row["positionAmt"].is_string())return false;
        found=row;
    }
    for(int side:{1,-1}){
        const J& found=observed[side==1?0:1];
        const auto actual=found.is_null()?0:units(found["positionAmt"].str());
        bool mine=own.is_object() && own["side"].i()==side;
        bool theirs=peer.is_object() && peer["side"].i()==side;
        const auto a=mine?units(own["qty"].str()):0,b=theirs?units(peer["qty"].str()):0;
        if(actual!=side*add(a,b))return false;
        if(!actual)continue;
        if(found["marginAsset"].str()!="USDT" || !found["entryPrice"].is_string() || found["entryPrice"].num()<=0)return false;
        const J merged=sharedInstrument(symbol)?basis(symbol,side):J();
        const char* self=rotationService()?"rotation":"zhipu";
        const char* other=rotationService()?"zhipu":"rotation";
        const bool knownMine=mine && merged.is_object() && merged[self].str()==identity(own);
        const bool knownPeer=theirs && merged.is_object() && merged[other].str()==identity(peer);
        const auto actualPrice=D::field(found["entryPrice"]).str();
        if(a && b){
            if(knownMine && knownPeer){
                if(D::field(merged["basis"]).str()!=actualPrice)return false;
            }else{
                if(!opening || knownMine)return false;
                const auto prior=knownPeer?merged["basis"].num():peer["entry"].num();
                auto average=(a*own["entry"].num()+b*prior)/(a+b);
                if(fabsl(average-found["entryPrice"].num())>2.1e-8L)return false;
                saveBasis(symbol,side,J::object({{self,identity(own)},{other,identity(peer)},{"basis",actualPrice}}));
            }
        }else{
            const auto& expected=(knownMine||knownPeer)?merged["basis"]:(mine?own["entry"]:peer["entry"]);
            if(D::field(expected).str()!=actualPrice)return false;
        }
    }
    return true;
}
inline void preflight(const string& symbol,const J& positionRows,const J& orders,const J& algos){
    Lock lock;
    const auto p=sibling(symbol);
    check(orders.is_array() && algos.is_array() && positions(positionRows,symbol,J(),p),"FOREIGN_POSITION");
    for(const auto& row:orders.arr())check(!target(row,symbol),"FOREIGN_ORDER");
    int allowed=0;
    for(const auto& row:algos.arr())if(target(row,symbol)){
        check(matchesStop(p,row) && ++allowed==1,"FOREIGN_STOP");
    }
    check(allowed==int(p.is_object()),"SIBLING_STOP_MISSING");
}
}
#endif
