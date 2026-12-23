#pragma once
#include "common.hpp"
#include "pg.hpp"

namespace hh_history {
using HistoryDb=pg::Db*;

// The composite primary key orders a bounded scan of at most 100 days.
// Return the first missing timestamp, not the entire history over libpq.
inline Time firstGap(HistoryDb db,const std::string& symbol,Time start,Time slot) {
    auto rows=db->query(R"SQL(
        SELECT COALESCE(min(expected) FILTER (WHERE t<>expected),
                        $2::bigint + count(*) * $4::bigint)
        FROM (
            SELECT t, $2::bigint + (row_number() OVER (ORDER BY t)-1)*$4::bigint AS expected
            FROM qp_market.bars WHERE symbol=$1::text AND t>=$2::bigint AND t<$3::bigint
        ) AS series
    )SQL",{symbol,std::to_string(start),std::to_string(slot),std::to_string(BAR)});
    check(rows.size()==1 && !rows.null(0,0),"history gap query failed");
    return rows.integer(0,0);
}

// One bound JSON array per REST page (<=499) or WS handoff (<=236).
// J::dump preserves double precision. Each statement commits atomically,
// so a later failed REST page does not discard previously validated data.
class BarBatch {
    J rows=J::array();
public:
    void append(const std::string& symbol,const BarRow& k) {
        rows.push_back(J::object({{"symbol",symbol},{"t",k.t},{"o",k.o},{"h",k.h},
                                  {"l",k.l},{"c",k.c},{"n",k.n}}));
    }
    void save(HistoryDb db,bool replace) const {
        if (rows.size()==0) return;
        std::string sql=R"SQL(
            INSERT INTO qp_market.bars(symbol,t,o,h,l,c,n)
            SELECT symbol,t,o,h,l,c,n FROM json_to_recordset($1::json)
                AS batch(symbol text,t bigint,o double precision,h double precision,
                         l double precision,c double precision,n bigint)
            WHERE true ON CONFLICT (symbol,t) DO
        )SQL";
        sql+=replace ? "UPDATE SET o=excluded.o,h=excluded.h,l=excluded.l,c=excluded.c,n=excluded.n"
                     : "NOTHING";
        db->exec(sql,{rows.dump()});
    }
};

inline void storePage(HistoryDb db,const std::string& symbol,const std::vector<BarRow>& page) {
    BarBatch batch;
    for(const auto& bar:page) batch.append(symbol,bar);
    batch.save(db,true);
}

inline void markReady(HistoryDb db,const std::map<std::string,Time>& active,Time slot) {
    J names=J::array(),ranges=J::array();
    check(!active.empty(),"empty refresh");
    for(const auto& [symbol,start]:active) {
        names.push_back(symbol);
        ranges.push_back(J::object({{"symbol",symbol},{"start_t",start}}));
    }
    db->exec("BEGIN ISOLATION LEVEL REPEATABLE READ");
    try {
        // A single query checks every active range using indexed per-symbol
        // aggregates. Alignment + uniqueness + count rule out internal gaps.
        auto invalid=db->query(R"SQL(
            SELECT wanted.symbol
            FROM json_to_recordset($1::json) AS wanted(symbol text,start_t bigint)
            CROSS JOIN LATERAL (
                SELECT count(*) AS total,max(t) AS last_t,
                       bool_and((t-wanted.start_t) % $3::bigint = 0) AS aligned
                FROM qp_market.bars b
                WHERE b.symbol=wanted.symbol AND t>=wanted.start_t AND t<$2::bigint
            ) AS observed
            WHERE observed.total=0 OR observed.total<>($2::bigint-wanted.start_t)/$3::bigint
               OR observed.last_t<>$2::bigint-$3::bigint OR NOT observed.aligned
            LIMIT 1
        )SQL",{ranges.dump(),std::to_string(slot),std::to_string(BAR)});
        if (invalid.size()) throw std::runtime_error("not up to date "+invalid.text(0,0));
        const Time completed=now_s();
        check(completed>=slot && completed<slot+BAR,"expired refresh");
        db->exec("INSERT INTO qp_market.ready(slot,symbols,completed) VALUES($1::bigint,$2::text,$3::bigint) "
                 "ON CONFLICT(slot) DO UPDATE SET symbols=excluded.symbols,completed=excluded.completed",
                 {std::to_string(slot),names.dump(),std::to_string(completed)});
        db->exec("DELETE FROM qp_market.ready WHERE slot<$1::bigint",{std::to_string(slot-4*BAR)});
        db->exec("COMMIT");
    } catch (...) {
        try { db->exec("ROLLBACK"); } catch (...) {}
        throw;
    }
}
} // namespace hh_history
