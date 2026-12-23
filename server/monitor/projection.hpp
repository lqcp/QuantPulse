#pragma once

#include "common.hpp"
#include <sys/stat.h>
#ifdef QP_PG
#include "ledger_pg.hpp"
#endif

// The phone reader only receives fields explicitly projected below. No raw
// exchange response, internal order state or unscaled wallet is serialized.
namespace phone_projection {

inline bool identifier(const std::string& s, size_t limit, const char* extra) {
    if (s.empty() || s.size() > limit) return false;
    for (unsigned char c : s) {
        if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9'))
            continue;
        if (!c || !std::strchr(extra, c)) return false;
    }
    return true;
}

inline J scaled(const J& value, long double scale = 1) {
    if (value.is_null()) return {};
    check(value.is_number() || value.is_string(), "VIEW_AMOUNT_TYPE");
    const double n = static_cast<double>(value.num() / scale);
    check(std::isfinite(n), "VIEW_AMOUNT_RANGE");
    return n;
}

inline J trade(const J& src, long double initial) {
    if (src.is_null() || (src.is_object() && src.size() == 0)) return {};
    check(src.is_object(), "VIEW_TRADE_DATA");
    const long long opened = src["opened"].i();
    const long long side = src["side"].i();
    const auto symbol = src["symbol"].str();
    check(opened > 0 && (side == 1 || side == -1) && symbol.size() >= 5 &&
          symbol.size() <= 34 && symbol.compare(symbol.size() - 4, 4, "USDT") == 0 &&
          symbol.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") == std::string::npos,
          "VIEW_TRADE_IDENTITY");
    std::string id;
    if (src["id"].is_number() || src["id"].is_string()) id = src["id"].str();
    if (!identifier(id, 128, "_.:-")) id = std::to_string(opened);
    const auto reason = src["reason"].is_string() ? src["reason"].str() : std::string();
    J out = J::object({{"id", id}, {"opened", opened}, {"symbol", symbol}, {"side", side},
                       {"reason", identifier(reason, 48, "_-") ? J(reason) : J()}});
    for (const auto* k : {"closed", "firstHold", "lastHold", "holds"})
        out[k] = src[k].is_null() ? J() : J(src[k].i());
    for (const auto* k : {"qty", "exitQty", "notional", "exitNotional", "entryFee",
                          "exitFee", "net", "gross", "navBefore", "navAfter"})
        out[k] = scaled(src[k], initial);
    for (const auto* k : {"entry", "exit", "returnPct"}) out[k] = scaled(src[k]);
    return out;
}

inline J holding(const J& src, const J& t) {
    if (t.is_null()) return {};
    const J opening = scaled(src["opening"]);
    return J::object({{"symbol", t["symbol"]}, {"side", t["side"]}, {"entryT", t["opened"]},
                      {"entryPrice", t["entry"]}, {"entryNav", t["navBefore"]},
                      {"entryFee", t["entryFee"]}, {"notional", t["notional"]},
                      {"t", t["lastHold"].i(0) ? t["lastHold"] : t["opened"]},
                      {"opening", opening.num(0) ? opening : t["entry"]}});
}

#ifdef QP_PG
struct Database {
    pg::Db db{pg::owner()};
    const std::string tables=qp_ledger::prefix(db);
    qp_ledger::Transaction tx{db};
    Database(){
        db.exec("SET LOCAL synchronous_commit=on");
        // Serialize projections even if the singleton view is not yet present.
        db.exec("LOCK TABLE "+tables+"public_view IN SHARE ROW EXCLUSIVE MODE");
    }
    void commit(){tx.commit();}
};
struct Query {
    pg::Rows rows;
    int row=-1;
    Query(Database& db,const std::string& sql):rows(db.db.query(sql)){}
    bool next(){return ++row<rows.size();}
    J read(){return qp_ledger::document(rows,row);}
};
inline void write(Database& db,bool history,long long key,const J& value){
    const std::string table=history?"trades":"public_view";
    const std::string column=history?"opened":"id";
    db.db.exec("INSERT INTO "+db.tables+table+"("+column+",data) VALUES($1,$2) "
               "ON CONFLICT("+column+") DO UPDATE SET data=excluded.data",
               {std::to_string(key),value.dump()});
}
#else
struct Database {
    const std::string tables;
    void commit(){exec("COMMIT");}
    sqlite3* p = nullptr;
    Database() = default;
    Database(const Database&) = delete;
    Database& operator=(const Database&) = delete;
    // Closing without COMMIT rolls back the whole projection on any error.
    ~Database() { if (p) sqlite3_close(p); }
    void exec(const char* sql) {
        check(sqlite3_exec(p, sql, nullptr, nullptr, nullptr) == SQLITE_OK, "VIEW_SQL");
    }
};

struct Query {
    sqlite3_stmt* p = nullptr;
    Query(Database& db, const std::string& sql) {
        check(sqlite3_prepare_v2(db.p, sql.c_str(), -1, &p, nullptr) == SQLITE_OK, "VIEW_PREPARE");
    }
    Query(const Query&) = delete;
    Query& operator=(const Query&) = delete;
    ~Query() { sqlite3_finalize(p); }
    bool next() {
        const int rc = sqlite3_step(p);
        check(rc == SQLITE_ROW || rc == SQLITE_DONE, "VIEW_STEP");
        return rc == SQLITE_ROW;
    }
    J read() {
        auto* text = sqlite3_column_text(p, 0);
        check(text != nullptr, "VIEW_MISSING_ROW");
        return J::parse(reinterpret_cast<const char*>(text));
    }
};

inline void write(Database& db, bool history, long long key, const J& value) {
    const char* sql=history?"INSERT OR REPLACE INTO trades(opened,data) VALUES(?,?)":
                            "INSERT OR REPLACE INTO public_view(id,data) VALUES(?,?)";
    const auto data = value.dump(); // SQLite borrows this until q is finalized.
    Query q(db, sql);
    check(sqlite3_bind_int64(q.p, 1, key) == SQLITE_OK &&
          sqlite3_bind_text(q.p, 2, data.c_str(), static_cast<int>(data.size()), SQLITE_STATIC) == SQLITE_OK,
          "VIEW_BIND");
    check(!q.next(), "VIEW_WRITE");
}

#endif

inline J curve(const J& old, long long now, const J& nav) {
    std::map<long long, J> points;
    if (old.is_object() && old["equity"].is_array()) {
        for (const auto& row : old["equity"].arr()) {
            check(row.is_array() && row.size() == 2, "VIEW_EQUITY");
            points[row.arr()[0].i()] = scaled(row.arr()[1]);
        }
    }
    if (!nav.is_null()) points[now / 1800 * 1800] = nav;
    while (points.size() > 96) points.erase(points.begin());
    J out = J::array();
    for (const auto& point : points) out.push_back(J::array({point.first, point.second}));
    return out;
}

inline J totals(Database& db) {
    long long entries = 0, exits = 0, wins = 0, losses = 0, stops = 0;
    double fees = 0;
    Query rows(db, "SELECT data FROM "+db.tables+"trades ORDER BY opened");
    while (rows.next()) {
        const J tr = rows.read();
        ++entries;
        fees += static_cast<double>(tr["entryFee"].num(0)) +
                static_cast<double>(tr["exitFee"].num(0));
        if (tr["closed"].is_null()) continue;
        ++exits;
        auto why = tr["reason"].str("");
        for (auto& c : why) if (c >= 'a' && c <= 'z') c -= 'a' - 'A';
        stops += (why == "STOP" || why == "STOP_LOSS" || why == "STOP_MARKET" || why == "SL");
        const auto net = tr["net"].num(0);
        wins += net > 0;
        losses += net < 0;
    }
    check(std::isfinite(fees), "VIEW_FEE_RANGE");
    return J::object({{"entries", entries}, {"exits", exits}, {"wins", wins}, {"losses", losses},
                      {"stops", stops}, {"fees", fees}});
}

inline void project(const J& state, const std::string& status, long long now) {
    static const std::set<std::string> allowed = {
        SUCCESS, "BLOCKED", "OFF_SESSION", "LATE_SKIP", "PAUSED",
        "NO_DATA", "STALE", "UNKNOWN", "INACTIVE"
    };
    const long double initial = state["initial"].num(0);
    const auto absent = [](const J& x) { return x.is_null() || (x.is_object() && !x.size()); };
    const bool empty = status == "BLOCKED" && initial == 0 && absent(state["pos"]) &&
                       absent(state["last_trade"]) && !state["wallet"].is_null() &&
                       state["wallet"].num() == 0;
    check(empty || (std::isfinite(initial) && initial > 0), "VIEW_STARTING_BALANCE");
    const J nav = empty ? J() : scaled(state["wallet"], initial);
    const J pos = trade(state["pos"], initial);
    const J last = trade(state["last_trade"], initial);
#ifdef HH_CONTROL
    const J handover = trade(state["handedOver"], initial);
#endif
    check((empty || !nav.is_null()) && (pos.is_null() || pos["closed"].is_null()) &&
          (last.is_null() || last["closed"].i(0) > 0), "VIEW_INCOMPLETE_ACCOUNT");
    const J position = holding(state["pos"], pos);

#ifdef QP_PG
    Database db;
#else
    const std::string path = ROOT + "/view.db";
    struct stat st {};
    if (::lstat(path.c_str(), &st) == 0) check(S_ISREG(st.st_mode), "VIEW_DB_TYPE");
    else check(errno == ENOENT, "VIEW_DB_PATH");
    Database db;
    // Keep DELETE journal mode for the read-only phone service.
    check(sqlite3_open_v2(path.c_str(), &db.p, SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE,
                          nullptr) == SQLITE_OK, "VIEW_OPEN");
    check(sqlite3_busy_timeout(db.p, 5000) == SQLITE_OK, "VIEW_TIMEOUT");
    db.exec("PRAGMA trusted_schema=OFF; PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL;"
            "BEGIN IMMEDIATE;"
            "CREATE TABLE IF NOT EXISTS public_view(id INTEGER PRIMARY KEY,data TEXT);"
            "CREATE TABLE IF NOT EXISTS trades(opened INTEGER PRIMARY KEY,data TEXT);");
#endif
    J previous = J::object();
    {
        Query old(db, "SELECT data FROM "+db.tables+"public_view WHERE id=1");
        if (old.next()) previous = old.read();
    }
    if (previous["statusAt"].i(-1) > now) return;
    const J& account = previous["account"];
    // An unauthenticated or empty status must never erase an established account.
    if (empty && ((account.is_object() && !account["nav"].is_null()) ||
                  Query(db, "SELECT 1 FROM "+db.tables+"trades LIMIT 1").next())) return;
#ifdef HH_CONTROL
    for (const auto* t : {&handover, &last, &pos}) {
#else
    for (const auto* t : {&last, &pos}) {
#endif
        if (!t->is_null()) write(db, true,
                                 (*t)["opened"].i(), *t);
    }
    J current = totals(db);
    current["nav"] = nav;
    current["position"] = position;
    current["equity"] = curve(account, now, nav);
    const J view = J::object({{"run", RUN_NAME},
                              {"status", allowed.count(status) ? status : "UNKNOWN"},
                              {"statusAt", now}, {"account", current}});
    write(db, false, 1, view);
    db.commit();
}

} // namespace phone_projection

inline void publish(const J& state, const std::string& status, long long now) {
    phone_projection::project(state, status, now);
}
