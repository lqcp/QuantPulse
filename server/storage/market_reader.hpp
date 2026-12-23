#pragma once
#ifdef QP_PG
#include "market_pg.hpp"
#else
#pragma once
#include "common.hpp"
#include "sql.h"
#include <algorithm>
#include <filesystem>
#include <memory>
#include <optional>
#include <stdexcept>
#include <string>
#include <vector>

namespace hh_storage {
// One read transaction for the publication marker, latest bars and history.
// Strategies can only check readiness and fetch observations, never submit SQL.
class MarketReader {
    using T = long long;

    static void require(bool ok, const char* error) {
        if (!ok) throw std::runtime_error(error);
    }

    struct Query {
        sqlite3_stmt* p=nullptr;
        Query(sqlite3* db,const char* sql) {
            require(sqlite3_prepare_v2(db,sql,-1,&p,nullptr)==SQLITE_OK,"market query unavailable");
        }
        Query(const Query&)=delete;
        Query& operator=(const Query&)=delete;
        ~Query() { sqlite3_finalize(p); }
        void reset() { require(sqlite3_reset(p)==SQLITE_OK,"market query reset failed"); }
        void symbol(const std::string& s) {
            require(sqlite3_bind_text(p,1,s.c_str(),-1,SQLITE_TRANSIENT)==SQLITE_OK,"contract binding failed");
        }
        void bind(int field,T t) {
            require(sqlite3_bind_int64(p,field,t)==SQLITE_OK,"time binding failed");
        }
        bool next() {
            const int code=sqlite3_step(p);
            require(code==SQLITE_ROW || code==SQLITE_DONE,"market cache read failed");
            return code==SQLITE_ROW;
        }
    };

    std::unique_ptr<sqlite3,decltype(&sqlite3_close)> db{nullptr,sqlite3_close};
    // Finalize the reusable lookup before closing the database.
    std::optional<Query> history;

    T latestBar(T t,T dayStart,const std::vector<std::string>& universe) const {
        Query marker(db.get(),"SELECT slot,symbols,completed,"
                              "typeof(slot)='integer' AND typeof(completed)='integer' "
                              "FROM ready ORDER BY slot DESC LIMIT 1");
        require(marker.next() && sqlite3_column_int(marker.p,3),"market cache not ready");
        const T slot=sqlite3_column_int64(marker.p,0), completed=sqlite3_column_int64(marker.p,2);
        require((slot==t || slot==t-BAR) && slot>=dayStart
                && slot<=completed && completed<slot+BAR,"stale or invalid market cache");
        const auto* raw=sqlite3_column_text(marker.p,1);
        const int bytes=sqlite3_column_bytes(marker.p,1);
        require(raw && bytes>0 && bytes<65536,"invalid market cache marker");
        const J names=J::parse(std::string(reinterpret_cast<const char*>(raw),bytes));
        require(names.is_array() && !universe.empty() && names.size()==universe.size(),
                "invalid active universe");
        std::vector<std::string> activeNames;
        for (const auto& n:names.arr()) {
            require(n.is_string(),"invalid market cache symbol");
            activeNames.emplace_back(n.str());
        }
        std::sort(activeNames.begin(),activeNames.end());
        require(activeNames==universe,"invalid active universe");
        return slot-BAR;
    }

public:
    MarketReader() {
        const auto path=std::filesystem::path(MARKET_ROOT)/"market.db";
        require(!std::filesystem::is_symlink(path) && std::filesystem::is_regular_file(path),
                "market cache unavailable");
        sqlite3* handle=nullptr;
        const int rc=sqlite3_open_v2(path.c_str(),&handle,SQLITE_OPEN_READONLY,nullptr);
        db.reset(handle);
        require(rc==SQLITE_OK,"market cache open failed");
        require(sqlite3_busy_timeout(handle,2000)==SQLITE_OK &&
                sqlite3_exec(handle,"PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; BEGIN;",
                             nullptr,nullptr,nullptr)==SQLITE_OK,"market cache snapshot failed");
    }

    void verifyAll(T t,T dayStart,const std::vector<std::string>& universe) const {
        const T barTime=latestBar(t,dayStart,universe);
        Query bars(db.get(),"SELECT typeof(t)='integer' AND typeof(o) IN ('integer','real') "
                            "AND o>0 AND typeof(n)='integer' AND n>=0 FROM bars WHERE symbol=?1 AND t=?2");
        bars.bind(2,barTime);
        for (const auto& s:universe) {
            bars.reset(); bars.symbol(s);
            require(bars.next() && sqlite3_column_int(bars.p,0) && !bars.next(),
                    "incomplete market cache");
        }
    }

    // A single-instrument projection still carries the full feed marker.
    void verifyInstrument(T t,T dayStart,const std::vector<std::string>& universe,
                          const std::string& symbol) const {
        const T barTime=latestBar(t,dayStart,universe);
        require(std::binary_search(universe.begin(),universe.end(),symbol),"invalid active universe");
        Query bars(db.get(),"SELECT 1 FROM bars WHERE symbol=?1 AND t=?2");
        bars.symbol(symbol); bars.bind(2,barTime);
        require(bars.next(),"incomplete market cache");
    }

    struct TradePair {
        double entryPrice;
        T exitTime;
        double exitPrice;
    };

    // The first bar must trade at 'entry'. The next traded bar has to precede
    // the exclusive cut-off. Missing observations never shift the entry.
    std::optional<TradePair> tradedPair(const std::string& symbol,T entry,T before) {
        if (!history) history.emplace(db.get(),
            "SELECT t,o FROM bars WHERE symbol=?1 AND t>=?2 AND t<?3 AND n>=1 ORDER BY t LIMIT 2");
        auto& q=*history;
        q.reset(); q.symbol(symbol); q.bind(2,entry); q.bind(3,before);
        if (!q.next() || sqlite3_column_int64(q.p,0)!=entry) return std::nullopt;
        const double price=sqlite3_column_double(q.p,1);
        if (!q.next()) return std::nullopt;
        return TradePair{price,sqlite3_column_int64(q.p,0),sqlite3_column_double(q.p,1)};
    }
};
} // namespace hh_storage

#endif
