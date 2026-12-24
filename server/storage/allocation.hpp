#pragma once
#include "common.hpp"
#include "shared_paths.hpp"
#ifdef QP_PG
#include "ledger_pg.hpp"
#endif
#include <sys/file.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <unistd.h>

#ifdef HH_LIVE
namespace hh_funds {
using Units=long long;
using std::string;
// Direction of the owned leg, independent of the side of the closing order.
inline const char* hedgeLeg(long long direction){
    check(direction==1||direction==-1,"HEDGE_DIRECTION");
    return direction==1?"LONG":"SHORT";
}
// Decimal cash values are stored and added in 10^-8 USDT increments. No
// balances, external transfers or floating account equity become strategy PnL.
inline Units units(const string& text) {
    check(!text.empty()&&text.size()<=32,"CASH_FORMAT");
    bool neg=text.front()=='-';
    auto first=static_cast<size_t>(neg);
    auto dot=text.find('.');
    auto end=dot==string::npos?text.size():dot;
    check(first<end && end-first<=11,"CASH_RANGE");
    __int128 n=0;
    auto digit=[&](char c){check(c>='0'&&c<='9',"CASH_FORMAT");n=n*10+c-'0';};
    for(auto i=first;i<end;++i)digit(text[i]);
    auto digits=dot==string::npos?0:text.size()-dot-1;
    check(dot==string::npos||digits>0,"CASH_FORMAT");
    for(size_t i=0;i<8;++i)digit(i<digits?text[dot+1+i]:'0');
    for(size_t i=8;i<digits;++i)check(text[dot+1+i]=='0',"CASH_PRECISION");
    check(n<=LLONG_MAX,"CASH_RANGE");
    return neg?-Units(n):Units(n);
}
inline Units add(Units a,Units b) {
    __int128 out=(__int128)a+b;
    check(out>=-LLONG_MAX&&out<=LLONG_MAX,"CASH_RANGE");
    return Units(out);
}
inline string cash(Units n) {
    check(n!=LLONG_MIN,"CASH_RANGE");
    auto x=std::abs(n);
    auto fraction=std::to_string(100000000+x%100000000).substr(1);
    while(!fraction.empty() && fraction.back()=='0')fraction.pop_back();
    return (n<0?"-":"")+std::to_string(x/100000000)+(fraction.empty()?"":"."+fraction);
}

// A fill settles in exactly one asset. Keep matched BNB fees in 10^-8
// BNB units for reconciliation. Only USDT fees reduce allocationPnl. The
// account's BNB book independently consumes confirmed COMMISSION records.
struct Commission {
    Units usdt=0,bnb=0;
    static Commission read(const J& r) {
        check(r["commission"].is_string(),"CASH_COMMISSION");
        const auto amount=units(r["commission"].str());
        if(!amount)return {};
        const auto asset=r["commissionAsset"].str();
        if(asset=="USDT")return {amount,0};
        check(asset=="BNB"&&amount>0,"CASH_ATTRIBUTION");
        return {0,amount};
    }
};

class AllocationLock {
    int fd=-1;
public:
    explicit AllocationLock(bool opening) {
        if(!opening)return; // An edit must never prevent a risk-reducing exit.
        const string path=ROOT+"/allocation.lock";
        int f=::open(path.c_str(),O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
        check(f>=0,"ALLOCATION_LOCK");
#ifdef HH_OFFLINE_TEST
        auto owner=geteuid();
#else
        uid_t owner=0;
#endif
        struct stat st{},after{};
        if(::fstat(f,&st)!=0 || !S_ISREG(st.st_mode) || (st.st_mode&07777)!=0640 ||
           st.st_uid!=owner || st.st_nlink!=1 || flock(f,LOCK_SH|LOCK_NB)!=0 ||
           ::lstat(path.c_str(),&after)!=0 || after.st_ino!=st.st_ino || after.st_dev!=st.st_dev) {
            ::close(f); throw std::runtime_error("ALLOCATION_LOCK");
        }
        fd=f;
    }
    ~AllocationLock(){if(fd>=0)::close(fd);}
    AllocationLock(const AllocationLock&)=delete;
    AllocationLock& operator=(const AllocationLock&)=delete;
};

// A per-symbol history, in execution order. A fill's timestamp must put
// it unambiguously before or after each funding event.
struct Flow {
    std::map<std::pair<long long,long long>,std::pair<int,Units>> rows;
    void record(const J& r){
        const auto leg=r["positionSide"].str(),dir=r["side"].str();
        const int side=leg=="LONG"?1:-1;
        const auto size=units(r["qty"].str());
        check((leg=="LONG"||leg=="SHORT")&&(dir=="BUY"||dir=="SELL")&&
              r["time"].is_integer()&&r["time"].i()>0&&size>0,"FUNDING_FILL");
        const bool entering=(dir=="BUY")== (side==1);
        check(rows.emplace(std::make_pair(r["time"].i(),r["id"].i()),
                           std::make_pair(side,entering?size:-size)).second,"FUNDING_DUPLICATE");
    }
    std::map<int,Units> before(long long moment)const{
        std::map<int,Units> result={{1,0},{-1,0}};
        for(const auto& [key,fill]:rows){
            if(key.first>moment)break;
            check(key.first!=moment,"FUNDING_SIMULTANEOUS");
            auto& n=result.at(fill.first);
            n=add(n,fill.second);check(n>=0,"FUNDING_REPLAY");
        }
        return result;
    }
};

// Realized PnL from the venue can refer to a merged position. Attribute
// cash from the actual consideration on our orders, including partial exits.
struct Settlement {
    const string symbol;
    explicit Settlement(const string& selected):symbol(selected){
        check(rotation::allows(symbol),"CASH_SYMBOL");
    }
    Units gross=0,fees=0,entryQuote=0,exitQuote=0,entryFees=0,exitFees=0,entryQty=0,exitQty=0;
    Units entryFeesBNB=0,exitFeesBNB=0;
    int direction=0;
    long long opened=LLONG_MAX,closed=0,lastEntry=0;
    std::set<long long> trades,orders;
    Flow own;
    void order(const J& rows,long long id,long double qty,int side,bool entering) {
        check(id>0&&orders.insert(id).second&&rows.is_array()&&rows.size()>0&&rows.size()<=1000&&
              (side==1||side==-1)&&qty>0&&std::isfinite(qty),"CASH_ORDER");
        if(entering){check(exitQty==0,"CASH_ORDER");if(!direction)direction=side;}
        check(direction==(entering?side:-side),"CASH_DIRECTION");
        Units total=0;
        for(const auto& r:rows.arr()){
            check(r["symbol"].str()==symbol&&r["orderId"].is_integer()&&r["orderId"].i()==id&&
                  r["id"].is_integer()&&r["id"].i()>0&&trades.insert(r["id"].i()).second&&
                  r["side"].str()==(side==1?"BUY":"SELL")&&r["positionSide"].str()==hedgeLeg(direction)&&
                  r["qty"].is_string()&&r["price"].is_string()&&r["quoteQty"].is_string()&&
                  r["commission"].is_string(),"CASH_FILL");
            auto n=units(r["qty"].str()),price=units(r["price"].str()),quote=units(r["quoteQty"].str());
            const auto fee=Commission::read(r);
            const __int128 error=(__int128)n*price-(__int128)quote*100000000;
            check(n>0&&price>0&&quote>0&&error>-100000000&&error<100000000,"CASH_CONSIDERATION");
            total=add(total,n);fees=add(fees,fee.usdt);
            own.record(r);
            if(entering){
                opened=std::min(opened,r["time"].i());lastEntry=std::max(lastEntry,r["time"].i());
                entryQuote=add(entryQuote,quote);entryFees=add(entryFees,fee.usdt);
                entryFeesBNB=add(entryFeesBNB,fee.bnb);
            }else{
                check(r["time"].i()>=lastEntry,"CASH_TIME");closed=std::max(closed,r["time"].i());
                exitQuote=add(exitQuote,quote);exitFees=add(exitFees,fee.usdt);
                exitFeesBNB=add(exitFeesBNB,fee.bnb);
            }
        }
        check(std::abs(total/100000000.L-qty)<1e-11L,"CASH_QTY");
        auto& size=entering?entryQty:exitQty;
        size=add(size,total);check(exitQty<=entryQty,"CASH_OVER_CLOSE");
        if(exitQty==entryQty)gross=direction*add(exitQuote,-entryQuote);
    }
    Flow peerHistory()const{
        Flow result;
        if(!hh_share::sharedInstrument(symbol))return result;
#ifdef QP_PG
        qp_ledger::Peer snapshot;
        const J peer=snapshot.state();
#else
        auto path=hh_share::peerRoot()+"/ledger.db";
        struct stat st{},after{};
        check(!std::filesystem::is_symlink(hh_share::peerRoot())&&::lstat(path.c_str(),&st)==0&&
              S_ISREG(st.st_mode)&&st.st_nlink==1&&st.st_uid==geteuid()&&!(st.st_mode&0022),"FUNDING_PEER_LEDGER");
        sqlite3* raw=nullptr;
        auto status=sqlite3_open_v2(path.c_str(),&raw,SQLITE_OPEN_READONLY,nullptr);
        std::unique_ptr<sqlite3,decltype(&sqlite3_close)> db(raw,sqlite3_close);
        check(status==SQLITE_OK&&raw&&::lstat(path.c_str(),&after)==0&&after.st_dev==st.st_dev&&
              after.st_ino==st.st_ino,"FUNDING_PEER_OPEN");
        check(sqlite3_busy_timeout(raw,1000)==SQLITE_OK&&
              sqlite3_exec(raw,"PRAGMA query_only=ON;PRAGMA trusted_schema=OFF;BEGIN",nullptr,nullptr,nullptr)==SQLITE_OK,
              "FUNDING_PEER_SNAPSHOT");
        auto query=[&](const char* sql){
            sqlite3_stmt* st=nullptr;
            auto rc=sqlite3_prepare_v2(raw,sql,-1,&st,nullptr);
            std::unique_ptr<sqlite3_stmt,decltype(&sqlite3_finalize)> q(st,sqlite3_finalize);
            check(rc==SQLITE_OK&&st,"FUNDING_PEER_SCHEMA");return q;
        };
        auto parse=[](sqlite3_stmt* q,int column){
            auto data=sqlite3_column_text(q,column);
            check(data&&sqlite3_column_bytes(q,column)>0&&sqlite3_column_bytes(q,column)<=1048576,"FUNDING_PEER_CORRUPT");
            return J::parse(string((const char*)data,sqlite3_column_bytes(q,column)));
        };
        auto state=query("SELECT data FROM state WHERE id=1");
        check(sqlite3_step(state.get())==SQLITE_ROW,"FUNDING_PEER_STATE");
        const J peer=parse(state.get(),0);
        check(sqlite3_step(state.get())==SQLITE_DONE,"FUNDING_PEER_ID");
#endif
        check(peer["symbol"].str()==hh_share::peerSymbol()&&peer["venue"].str()==VENUE&&
              peer["done"].is_integer()&&peer.contains("pos"),
              "FUNDING_PEER_ID");
        std::set<long long> ids;
#ifdef QP_PG
        auto rows=snapshot.db.query("SELECT oid,tid,data FROM "+snapshot.tables+"fills WHERE symbol=$1",{symbol});
        for(int i=0;i<rows.size();++i){
            const auto orderId=rows.integer(i,0),tid=rows.integer(i,1);
            const J r=qp_ledger::document(rows,i,2);
#else
        auto rows=query("SELECT oid,tid,data FROM fills WHERE symbol=?");
        check(sqlite3_bind_text(rows.get(),1,symbol.c_str(),-1,SQLITE_TRANSIENT)==SQLITE_OK,"FUNDING_SYMBOL");
        while((status=sqlite3_step(rows.get()))==SQLITE_ROW){
            const auto orderId=sqlite3_column_int64(rows.get(),0),tid=sqlite3_column_int64(rows.get(),1);
            const J r=parse(rows.get(),2);
#endif
            check(orderId>0&&tid>0&&ids.insert(tid).second&&!trades.count(tid)&&!orders.count(orderId)&&
                  r["symbol"].str()==symbol&&r["id"].is_integer()&&r["id"].i()==tid&&
                  r["orderId"].is_integer()&&r["orderId"].i()==orderId,"FUNDING_PEER_FILL");
            result.record(r);
        }
#ifndef QP_PG
        check(status==SQLITE_DONE,"FUNDING_PEER_REPLAY");
#endif
        return result;
    }

    // The Zhipu bucket gets the truncated share. Rotation gets the exact
    // complement so one event cannot introduce a duplicated rounding unit.
    static Units portion(Units amount,Units mine,Units other){
        const Units total=add(mine,other);
        check(mine>=0&&other>=0&&total>0,"FUNDING_VOLUME");
        const bool rotation=hh_share::rotationService();
        const Units zhipu=Units((__int128)amount*(rotation?other:mine)/total);
        return rotation?add(amount,-zhipu):zhipu;
    }
    static void verifyVolume(Units amount,Units size,Units price,Units rate){
        // Compare volume*price*|rate| with |income| to within one USDT
        // quantum, dividing the bounds first to avoid a 192-bit product.
        constexpr __int128 scale=10000000000000000LL;
        const __int128 volume=(__int128)size*price,cash=(__int128)std::abs(amount)*scale;
        const auto divisor=std::abs(rate);
        check(price>0&&size>0&&divisor&&volume>(cash-scale)/divisor&&volume<=(cash+scale-1)/divisor,
              "FUNDING_VOLUME");
    }

    template<class Venue>
    Units funding(Venue& api,long long next,int side)const {
        check(opened>0&&closed>=opened&&closed-opened<7*DAY*1000&&next>0&&
              direction==side&&entryQty>0&&entryQty==exitQty,"FUNDING_WINDOW");
        const auto sibling=peerHistory();
        ::Params p={{"symbol",symbol},{"startTime",std::to_string(opened)},
            {"endTime",std::to_string(closed)},{"limit","1000"}};
        auto rates=api.get("/fapi/v1/fundingRate",p);
        p["incomeType"]="FUNDING_FEE";
        auto history=api.get("/fapi/v1/income",p);
        check(rates.is_array()&&rates.size()<1000&&history.is_array()&&history.size()<1000,"FUNDING_PAGE");
        struct Event { Units rate,price;std::map<int,Units> income; };
        std::map<long long,Event> events;
        std::set<long long> seen;
        bool published=next<opened||next>closed;
        for(const auto& r:rates.arr()){
            auto time=r["fundingTime"].i();
            auto rate=units(r["fundingRate"].str());
            const auto price=units(r["markPrice"].str());
            check(price>0&&r["symbol"].str()==symbol&&time>=opened&&time<=closed&&
                  events.emplace(time,Event{rate,price,{}}).second,"FUNDING_CALENDAR");
            if(std::abs(time-next)<=10000)published=true;
        }
        check(published,"FUNDING_CALENDAR_PENDING");
        for(const auto& r:history.arr()){
            auto time=r["time"].i();
            check(r["symbol"].str()==symbol&&r["incomeType"].str()=="FUNDING_FEE"&&
                  r["asset"].str()=="USDT"&&r["income"].is_string()&&time>=opened&&time<=closed&&
                  r["tranId"].i()>0&&seen.insert(r["tranId"].i()).second,"FUNDING_ATTRIBUTION");
            const auto amount=units(r["income"].str());
            auto m=events.lower_bound(time-10000);
            check(m!=events.end()&&m->first-time<=10000&&
                  (std::next(m)==events.end()||std::next(m)->first-time>10000)&&
                  amount!=0&&m->second.rate!=0,"FUNDING_MATCH");
            const int leg=(amount>0)==(m->second.rate>0)?-1:1;
            check(m->second.income.emplace(leg,amount).second,"FUNDING_DUPLICATE_LEG");
        }
        Units sum=0;
        for(const auto& [time,event]:events){
            if(!event.rate)continue;
            auto mine=own.before(time),other=sibling.before(time);
            check(mine.at(side)>0&&mine.at(-side)==0,"FUNDING_OWN_VOLUME");
            for(int leg:{1,-1}){
                auto volume=add(mine.at(leg),other.at(leg));
                auto item=event.income.find(leg);
                check((volume>0)==(item!=event.income.end()),"FUNDING_FEE_PENDING");
                if(!volume)continue;
                verifyVolume(item->second,volume,event.price,event.rate);
                sum=add(sum,portion(item->second,mine.at(leg),other.at(leg)));
            }
        }
        return sum;
    }
};
}
#endif
