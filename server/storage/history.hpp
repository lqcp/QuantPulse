#pragma once
#include "common.hpp"
#include "api.hpp"

// Public 30-minute cache. The independent feed timer is the only writer.
// All stored times are UTC seconds. REST boundaries are milliseconds.
namespace hh_history {
using Time = long long;

struct BarRow {
    Time t,n;
    double o,h,l,c;
};

#ifdef QP_PG
} // namespace hh_history
#include "history_pg.hpp"
namespace hh_history {
#else
using HistoryDb=sqlite3*;
inline void execute(sqlite3* db, const char* sql) {
    check(sqlite3_exec(db,sql,nullptr,nullptr,nullptr)==SQLITE_OK, "history SQL failed");
}

class Statement {
    sqlite3_stmt* p=nullptr;
public:
    Statement(sqlite3* db,const char* sql) {
        check(sqlite3_prepare_v2(db,sql,-1,&p,nullptr)==SQLITE_OK,"history SQL prepare failed");
    }
    Statement(const Statement&)=delete;
    Statement& operator=(const Statement&)=delete;
    ~Statement() { sqlite3_finalize(p); }
    void text(int i,const std::string& s) {
        check(sqlite3_bind_text(p,i,s.data(),int(s.size()),SQLITE_TRANSIENT)==SQLITE_OK,"history text bind");
    }
    void integer(int i,Time v) {
        check(sqlite3_bind_int64(p,i,v)==SQLITE_OK,"history integer bind");
    }
    void real(int i,double v) {
        check(sqlite3_bind_double(p,i,v)==SQLITE_OK,"history price bind");
    }
    bool row() {
        const int rc=sqlite3_step(p);
        check(rc==SQLITE_DONE || rc==SQLITE_ROW,"history SQL step failed");
        return rc==SQLITE_ROW;
    }
    Time get(int i) const { return sqlite3_column_int64(p,i); }
    void write() {
        check(!row() && sqlite3_reset(p)==SQLITE_OK,"history SQL write failed");
    }
};

template<typename F> inline void transaction(sqlite3* db,F body) {
    execute(db,"BEGIN IMMEDIATE");
    try {
        body();
        execute(db,"COMMIT");
    } catch (...) {
        sqlite3_exec(db,"ROLLBACK",nullptr,nullptr,nullptr);
        throw;
    }
}

#endif

class Feed {
    using Clock = std::chrono::steady_clock;
    Clock::time_point next=Clock::now();
    Public api;
public:
    J get(const std::string& path,const Params& params={}) {
        // Retain one connection. Public also checks the exchange's minute weight.
        std::this_thread::sleep_until(next);
        next=Clock::now()+std::chrono::milliseconds(125);
        return api.get("/fapi/v1/"+path,params);
    }
};

inline bool eligible(const J& s) {
    if (s["status"].str()!="TRADING" || s["quoteAsset"].str()!="USDT"
        || (s.contains("marginAsset") && s["marginAsset"].str()!="USDT")) return false;
    const auto kind=s["contractType"].str(), u=s["underlyingType"].str("");
    if (u=="COIN" || u=="CRYPTO" || u=="CRYPTOCURRENCY") return false;
    if (kind=="TRADIFI_PERPETUAL" || kind=="TRADFI_PERPETUAL") return true;
    static const std::set<std::string> equity={
        "EQUITY","US_EQUITY","KR_EQUITY","CN_EQUITY","HK_EQUITY","TW_EQUITY"};
    return kind=="PERPETUAL" && equity.count(u);
}

inline std::map<std::string,Time> listings(const J& info,const std::set<std::string>& wanted,
                                            Time now,Time slot) {
    std::map<std::string,Time> active;
    std::set<std::string> seen;
    check(info["symbols"].is_array(),"invalid public exchange data");
    for (const auto& s:info["symbols"].arr()) {
        const auto sym=s["symbol"].str();
        if (!wanted.count(sym)) continue;
        check(seen.insert(sym).second,"duplicate listing "+sym);
        if (!eligible(s)) continue;
        check(s["onboardDate"].is_integer() && s["deliveryDate"].is_integer(),"invalid listing dates");
        const Time onboard=s["onboardDate"].i();
        if (onboard>now*1000 || now*1000>=s["deliveryDate"].i()) continue;
        Time first=onboard/1000/BAR*BAR;
        // ANT's first confirmed print was nine slots after its announced listing.
        // Restrict this exception to the original listing, never a relisting.
        if (sym=="ANTUSDT" && onboard==1794895200000LL) first=1794911400LL;
        active[sym]=std::max(slot-100*DAY,first);
    }
    check(!active.empty() && 5*active.size()>=4*wanted.size(),
          "universe incomplete "+std::to_string(active.size())+"/"+std::to_string(wanted.size()));
    return active;
}

#ifndef QP_PG
inline Time firstGap(sqlite3* db,const std::string& symbol,Time start,Time slot) {
    Statement q(db,"SELECT t FROM bars WHERE symbol=? AND t>=? AND t<? ORDER BY t");
    q.text(1,symbol); q.integer(2,start); q.integer(3,slot);
    Time cursor=start;
    while (q.row() && q.get(0)==cursor) cursor+=BAR;
    return cursor;
}

inline void storePage(sqlite3* db,const std::string& symbol,const std::vector<BarRow>& page) {
    if (page.empty()) return;
    transaction(db,[&] {
        Statement q(db,"INSERT OR REPLACE INTO bars(symbol,t,o,h,l,c,n) VALUES(?,?,?,?,?,?,?)");
        q.text(1,symbol);
        for (const auto& k:page) {
            q.integer(2,k.t); q.real(3,k.o); q.real(4,k.h);
            q.real(5,k.l); q.real(6,k.c); q.integer(7,k.n);
            q.write();
        }
    });
}

#endif

template<typename Source> inline bool syncSymbol(HistoryDb db,Source& src,const std::string& sym,
                                                 Time start,Time slot,bool historyOnly=false) {
    Time cursor=firstGap(db,sym,start,slot);
    const Time end=historyOnly ? slot : slot+BAR;
    bool hasPrint=false;
    while (cursor<end) {
        const auto count=std::min<Time>(499,(end-cursor)/BAR);
        const Time pageEnd=cursor+count*BAR;
        const auto data=src.get("klines",{{"symbol",sym},{"interval","30m"},
            {"startTime",std::to_string(cursor*1000)},{"endTime",std::to_string(pageEnd*1000-1)},
            {"limit",std::to_string(count)}});
        check(data.is_array(),"invalid bars "+sym);
        const bool missingCurrent=(pageEnd==slot+BAR && data.size()+1==size_t(count));
        check(data.size()==size_t(count) || missingCurrent,"missing bars "+sym+" "+std::to_string(cursor));
        std::vector<BarRow> page;
        page.reserve(data.size());
        for (const J& k:data.arr()) {
            check(k.is_array() && k.size()>=9 && k[0].is_integer() && k[6].is_integer()
                  && k[0].i()==cursor*1000 && k[6].i()==(cursor+BAR)*1000-1,
                  "gap "+sym+" "+std::to_string(cursor));
            check(k[8].is_integer() && k[8].i()>=0,"bad trade count "+sym);
            const Time n=k[8].i();
            if (cursor<slot || n>0) {
                const double o=double(k[1].num()),h=double(k[2].num()),
                             l=double(k[3].num()),c=double(k[4].num());
                check(0<l && l<=o && o<=h && l<=c && c<=h && std::isfinite(h),
                      "bad OHLC "+sym+" "+std::to_string(cursor));
                if (cursor==slot) hasPrint=true;
                else page.push_back({cursor,n,o,h,l,c});
            }
            cursor+=BAR;
        }
        // Validate a whole page first. Already committed pages survive later failures.
        storePage(db,sym,page);
        if (missingCurrent) break;
    }
    return hasPrint;
}

#ifndef QP_PG
// Only certify a contiguous range ending at the last fully closed candle.
// Keep the Python cache schema, including its JSON array of active symbols.
inline void markReady(sqlite3* db,const std::map<std::string,Time>& active,Time slot) {
    transaction(db,[&] {
        J names=J::array();
        for (const auto& [sym,start]:active) {
            Statement q(db,"SELECT count(*),max(t) FROM bars WHERE symbol=? AND t>=? AND t<?");
            q.text(1,sym); q.integer(2,start); q.integer(3,slot);
            check(q.row() && q.get(0)>0 && q.get(0)==(slot-start)/BAR && q.get(1)==slot-BAR,
                  "not up to date "+sym);
            names.push_back(sym);
        }
        const Time completed=now_s();
        check(completed>=slot && completed<slot+BAR,"expired refresh");
        Statement save(db,"INSERT OR REPLACE INTO ready(slot,symbols,completed) VALUES(?,?,?)");
        save.integer(1,slot); save.text(2,names.dump()); save.integer(3,completed); save.write();
        Statement prune(db,"DELETE FROM ready WHERE slot<?");
        prune.integer(1,slot-4*BAR); prune.write();
    });
}

#endif

// A stale, conflicting or partial handoff cannot mark history ready. Only
// unambiguous bars from the exact previous slot may fill absent rows. The
// existing contiguous-history certification is still required afterwards.
inline size_t fromStream(HistoryDb db,const std::map<std::string,Time>& active,Time slot) {
    J doc;
    try{
        doc=readjson(ROOT+"/closed30.json");
        if(!doc["slot"].is_integer()||doc["slot"].i()!=slot||!doc["bars"].is_object())return 0;
    }catch(...){return 0;}
    size_t n=0;
#ifdef QP_PG
    BarBatch batch;
#else
    transaction(db,[&]{
        Statement ins(db,"INSERT OR IGNORE INTO bars(symbol,t,o,h,l,c,n) VALUES(?,?,?,?,?,?,?)");
#endif
        for(const auto& [sym,row]:doc["bars"].obj()){
            if(!active.count(sym)||slot-BAR<active.at(sym))continue;
            BarRow r;
            try{
                if(!row.is_array()||row.size()!=6||!row[0].is_integer()||!row[1].is_integer())continue;
                r={row[0].i(),row[1].i(),double(row[2].num()),double(row[3].num()),double(row[4].num()),double(row[5].num())};
                if(r.t!=slot-BAR||r.n<0||!(r.l>0&&r.l<=r.o&&r.o<=r.h&&r.l<=r.c&&r.c<=r.h&&std::isfinite(r.h)))continue;
            }catch(...){continue;}
#ifdef QP_PG
            batch.append(sym,r);
#else
            ins.text(1,sym);ins.integer(2,r.t);ins.real(3,r.o);ins.real(4,r.h);
            ins.real(5,r.l);ins.real(6,r.c);ins.integer(7,r.n);ins.write();
#endif
            ++n;
        }
#ifdef QP_PG
    batch.save(db,false);
#else
    });
#endif
    return n;
}
inline size_t currentPrints(Time slot){
    try{
        const auto h=readjson(ROOT+"/health.json");
        const auto now=now_ms(),base=slot*1000;
        if(!h["connected"].flag()||h["subscribed"].i()!=236||h["build"].str()!="native-v3"||
           h["at"].i()<base||h["at"].i()>now+500||now-h["at"].i()>12500||
           h["latestE"].i()<base||h["latestE"].i()>now+2500)return 0;
        auto n=h["current"].i();return n>0&&n<=236?n:0;
    }catch(...){return 0;}
}

template<typename Source> inline void run(Source& src,const std::vector<std::string>& symbols) {
    const auto started=mono_ms();
    const Time now=now_s(),slot=now/BAR*BAR;
#ifdef QP_PG
    pg::Db db("qp_feed");
    HistoryDb raw=&db;
#else
    sqlite3* raw=nullptr;
    const int rc=sqlite3_open_v2((ROOT+"/market.db").c_str(),&raw,
                                 SQLITE_OPEN_READWRITE|SQLITE_OPEN_CREATE,nullptr);
    std::unique_ptr<sqlite3,decltype(&sqlite3_close)> db(raw,&sqlite3_close);
    check(rc==SQLITE_OK && sqlite3_busy_timeout(raw,10000)==SQLITE_OK,"history open failed");
    execute(raw,"PRAGMA trusted_schema=OFF; PRAGMA journal_mode=WAL;"
                "CREATE TABLE IF NOT EXISTS bars(symbol TEXT,t INTEGER,o REAL,h REAL,l REAL,c REAL,n INTEGER,"
                "PRIMARY KEY(symbol,t)) WITHOUT ROWID;"
                "CREATE TABLE IF NOT EXISTS ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);");
#endif
    auto checkClock=[&] {
        const auto data=src.get("time");
        check(data["serverTime"].is_integer(),"invalid server clock");
        const Time utc=data["serverTime"].i();
        const double local=now*1000.0+(mono_ms()-started);
        check(std::abs(utc-local)<=5000 && utc/1000/BAR*BAR==slot && local<(slot+BAR)*1000,
              "clock drift or crossed slot");
    };
    checkClock();
    const std::set<std::string> wanted(symbols.begin(),symbols.end());
    const auto active=listings(src.get("exchangeInfo"),wanted,now,slot);
    const auto received=fromStream(raw,active,slot);
    const auto live=currentPrints(slot);
    std::cout<<"closed via WS="<<received<<" current WS prints="<<live<<std::endl;
    size_t prints=live,i=0;
    for (const auto& [sym,start]:active) {
        prints+=syncSymbol(raw,src,sym,start,slot,live>0);
        ++i;
        if (i%20==0 || i==active.size())
            std::cout<<"feed "<<i<<"/"<<active.size()<<" active of "<<wanted.size()
                     <<", prints "<<prints<<std::endl;
    }
    checkClock();
    check(prints>0,"no current trades");
    markReady(raw,active,slot);
    std::cout<<"READY "<<slot<<" active "<<active.size()<<" prints "<<prints
             <<" seconds "<<(mono_ms()-started)/1000.0<<std::endl;
}
} // namespace hh_history

inline void refresh(const std::vector<std::string>& symbols) {
    hh_history::Feed feed;
    hh_history::run(feed,symbols);
}
