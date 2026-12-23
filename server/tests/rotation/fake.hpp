#pragma once

// Test-only venue. The API header supplies the same error and parameter types
// as the engine. No client, socket, file or key is needed by this class.
#include "api.hpp"

class Fake {
public:
    long double wallet = 10000, qty = 0;
    bool payBNB=false;
#ifdef HH_LIVE
    J rates=J::array(),income=J::array();
    long long fundingIn=3600000;
#endif
    int orders = 0;
#ifdef HH_LIVE
    long double peerQty=0,peerEntry=55;
    bool triggerOnCancel=false;
    std::vector<Params> sentOrders;
    std::string overrideLeg;
    std::string symbol="AAPLUSDT";
    void choose(const std::string& selected){
        check(qty==0 && rotation::allows(selected),"fake symbol");
        symbol=selected;isolated[0]["symbol"]=selected;
    }
    J isolated=J::array({J::object({{"symbol",symbol},{"marginType","ISOLATED"},
                                   {"isAutoAddMargin",false}})});
    J externalOrders=J::array(), externalAlgos=J::array();
    void intervene(long double quantity,long double px){ qty=quantity; entry=px; }
#endif
    double last_ms = 0;
    long long offset_ms = 0;
    bool stopFail = false, ambiguous = false;
    long double price = 50;
    long long clock_ms = 0;  // Optional explicit time for deterministic multi-slot tests.

private:
#ifndef HH_LIVE
    static constexpr const char* symbol = "SOXLUSDT";
#endif
    static constexpr long double tick = 0.01L, feeRate = 0.0004L;
    long double entry = 0;
    std::vector<J> receipts, fills, algos;

    long long stamp() const { return clock_ms ? clock_ms : now_ms(); }
    [[noreturn]] static void reject(int code) { throw DemoError("rejected", 400, code); }
    void validate(const Params& p) const {
        if (p.count("symbol") && p.at("symbol") != symbol) reject(-1121);
    }
    static long double positive(const std::string& s) {
        try {
            const auto n = J(s).num();
            if (n > 0) return n;
        } catch (const std::exception&) {}
        reject(-1102);
    }
    static J& lookup(std::vector<J>& store, const Params& p, bool algo) {
        const auto* id = algo ? "algoId" : "orderId";
        const auto* cid = algo ? "clientAlgoId" : "origClientOrderId";
        for (auto& row : store) {
            if ((p.count(id) && p.at(id) == row[id].str()) ||
                (p.count(cid) && p.at(cid) == row[algo ? cid : "clientOrderId"].str()))
                return row;
        }
        reject(-2013);
    }
    J info() const {
        const auto lot = [](const char* type) {
            return J::object({{"filterType", type}, {"minQty", "0.001"}, {"maxQty", "1000000"},
                              {"stepSize", "0.001"}});
        };
        auto filters = J::array({
            J::object({{"filterType", "PRICE_FILTER"}, {"minPrice", "0.01"},
                       {"maxPrice", "1000000"}, {"tickSize", "0.01"}}),
            lot("LOT_SIZE"), lot("MARKET_LOT_SIZE"),
            J::object({{"filterType", "MIN_NOTIONAL"}, {"notional", "5"}})
        });
        return J::object({{"symbol", symbol}, {"pair", symbol}, {"status", "TRADING"},
                          {"contractType", "TRADIFI_PERPETUAL"}, {"underlyingType", "EQUITY"},
                          {"baseAsset", "SOXL"}, {"quoteAsset", "USDT"}, {"marginAsset", "USDT"},
                          {"onboardDate", 0}, {"deliveryDate", 4133404800000LL},
                          {"quantityPrecision", 3}, {"pricePrecision", 2},
                          {"orderTypes", J::array({"MARKET", "STOP_MARKET"})}, {"filters", filters}});
    }
    long double available() const {
        return std::max(0.L, wallet + qty * (price - entry) - std::abs(qty) * price);
    }
    J balance() const {
        const auto pnl = qty * (price - entry);
        return J::object({{"asset", "USDT"}, {"walletBalance", fmt(wallet)}, {"balance", fmt(wallet)},
                          {"crossWalletBalance", fmt(wallet)}, {"crossUnPnl", fmt(pnl)},
                          {"unrealizedProfit", fmt(pnl)}, {"marginBalance", fmt(wallet + pnl)},
                          {"positionInitialMargin", fmt(std::abs(qty) * price)}, {"openOrderInitialMargin", "0"},
                          {"availableBalance", fmt(available())}, {"maxWithdrawAmount", fmt(available())},
                          {"updateTime", stamp()}});
    }
    J positions() const {
        if (!qty) return J::array();
#ifdef HH_LIVE
        const std::string leg=overrideLeg.empty()?(qty>0?"LONG":"SHORT"):overrideLeg;
#else
        const std::string leg="BOTH";
#endif
        return J::array({J::object({{"symbol", symbol}, {"positionSide", leg}, {"positionAmt", fmt(qty)},
                         {"entryPrice", fmt(entry)}, {"markPrice", fmt(price)}, {"notional", fmt(qty * price)},
                         {"marginAsset", "USDT"}, {"leverage", "1"}, {"unRealizedProfit", fmt(qty * (price - entry))},
                         {"updateTime", stamp()}})});
    }

    J fill(const std::string& side, long double amount, long double px, bool reduce, std::string client) {
        const int dir = side == "BUY" ? 1 : -1;
        if (reduce) {
            if (qty * dir >= 0 || amount > std::abs(qty)) reject(-2022);
        } else {
            if (qty != 0 || amount * price > available()) reject(-2019);
            if (amount * price < 5) reject(-4164);
        }
        const int oid = 10001 + orders;
        if (client.empty()) client = "fake-" + std::to_string(oid);
        for (const auto& order : receipts)
            if (order["clientOrderId"].str() == client) reject(-4116);
        const auto when = stamp();
        const auto gross = reduce ? amount * (px - entry) * (qty > 0 ? 1 : -1) : 0.L;
#ifdef HH_LIVE
        const auto commission=std::round(amount*px*feeRate*100000000.L)/100000000.L;
#else
        const auto commission = amount * px * feeRate;
#endif
#ifdef HH_LIVE
        if(reduce && peerQty*qty>0)peerEntry=(entry*qty+peerEntry*peerQty)/(qty+peerQty);
#endif
        qty += dir * amount;
        if (std::abs(qty) < 1e-12L) qty = 0;
        if (!reduce) entry = px;
        if (!qty) entry = 0;
        wallet += gross - (payBNB ? 0 : commission);
        ++orders;
        receipts.push_back(J::object({
            {"orderId", oid}, {"clientOrderId", client}, {"symbol", symbol}, {"side", side},
            {"type", "MARKET"}, {"origType", "MARKET"}, {"positionSide", "BOTH"}, {"reduceOnly", reduce},
            {"origQty", fmt(amount)}, {"executedQty", fmt(amount)}, {"avgPrice", fmt(px)},
            {"cumQuote", fmt(amount * px)}, {"price", "0"}, {"status", "FILLED"},
            {"time", when}, {"updateTime", when}
        }));
        fills.push_back(J::object({
            {"id", 20000 + orders}, {"orderId", oid}, {"symbol", symbol}, {"time", when},
            {"side", side}, {"positionSide", "BOTH"}, {"buyer", dir > 0}, {"maker", false},
            {"price", fmt(px)}, {"qty", fmt(amount)}, {"quoteQty", fmt(amount * px)},
            {"realizedPnl", fmt(gross)}, {"commission", fmt(commission)}, {"commissionAsset", "USDT"}
        }));
#ifdef HH_LIVE
        const auto leg=hh_funds::hedgeLeg((reduce?-1:1)*dir);
        if(reduce && peerQty!=0)fills.back()["realizedPnl"]="123.456";
        receipts.back()["positionSide"]=leg;
        fills.back()["positionSide"]=leg;
        if(payBNB){
            fills.back()["commissionAsset"]="BNB";
            fills.back()["commission"]=reduce?"0.000021":"0.000019";
        }
#endif
        return receipts.back();
    }

public:
    J get(std::string path, Params p = {}) {
        validate(p);
#ifdef HH_LIVE
        if(path=="/fapi/v1/symbolConfig" && p.at("symbol")==symbol)return isolated;
        if(path=="/fapi/v1/openOrders")return externalOrders;
        if(path=="/fapi/v1/income")return income;
        if(path=="/fapi/v1/fundingRate")return rates;
#endif
        if (path == "/fapi/v1/time") return J::object({{"serverTime", stamp()}});
        if (path == "/fapi/v1/exchangeInfo")
            return J::object({{"timezone", "UTC"}, {"serverTime", stamp()}, {"symbols", J::array({info()})}});
#ifdef HH_LIVE
        if (path == "/fapi/v1/accountConfig")
            return J::object({{"canTrade", true}, {"dualSidePosition", true}, {"multiAssetsMargin", false}});
        if (path == "/fapi/v1/positionSide/dual") return J::object({{"dualSidePosition", true}});
#else
        if (path == "/fapi/v1/accountConfig")
            return J::object({{"canTrade", true}, {"dualSidePosition", false}, {"multiAssetsMargin", false}});
        if (path == "/fapi/v1/positionSide/dual") return J::object({{"dualSidePosition", false}});
#endif
        if (path == "/fapi/v1/premiumIndex" || path == "/fapi/v1/ticker/bookTicker") {
            J quote = path == "/fapi/v1/premiumIndex"
                ? J::object({{"markPrice", fmt(price)}, {"indexPrice", fmt(price)}, {"lastFundingRate", "0"}})
                : J::object({{"askPrice", fmt(price + tick)}, {"bidPrice", fmt(price - tick)},
                             {"bidQty", "10000"}, {"askQty", "10000"}});
#ifdef HH_LIVE
            quote["nextFundingTime"]=stamp()+fundingIn;
#endif
            quote["symbol"] = symbol;
            quote["time"] = stamp();
            return p.count("symbol") ? quote : J::array({quote});
        }
        if (path == "/fapi/v3/positionRisk") {
            J rows=positions();
#ifdef HH_LIVE
            if(peerQty){
                if(peerQty*qty>0){
                    rows[0]["entryPrice"]=fmt((qty*entry+peerQty*peerEntry)/(qty+peerQty));
                    rows[0]["positionAmt"]=fmt(qty+peerQty);
                }else rows.push_back(J::object({{"symbol",symbol},{"positionSide",peerQty>0?"LONG":"SHORT"},
                     {"positionAmt",fmt(peerQty)},{"entryPrice",fmt(peerEntry)},{"marginAsset","USDT"}}));
            }
#endif
            return rows;
        }
        if (path == "/fapi/v3/balance") return J::array({balance()});
        if (path == "/fapi/v3/account")
            return J::object({{"assets", J::array({balance()})}, {"positions", positions()},
                              {"totalWalletBalance", fmt(wallet)}, {"availableBalance", fmt(available())},
                              {"totalMarginBalance", fmt(wallet + qty * (price - entry))},
                              {"totalUnrealizedProfit", fmt(qty * (price - entry))},
                              {"canTrade", true}, {"canWithdraw", false}, {"canDeposit", false},
                              {"multiAssetsMargin", false}});
        if (path == "/fapi/v1/openOrders") return J::array();
        if (path == "/fapi/v1/order") return lookup(receipts, p, false);
        if (path == "/fapi/v1/algoOrder") return lookup(algos, p, true);
        if (path == "/fapi/v1/openAlgoOrders") {
            J out = J::array();
            for (const auto& a : algos) if (a["algoStatus"].str() == "NEW") out.push_back(a);
#ifdef HH_LIVE
            for(const auto& a:externalAlgos.arr())out.push_back(a);
#endif
            return out;
        }
        if (path == "/fapi/v1/userTrades") {
            J out = J::array();
            for (const auto& f : fills) {
                if (p.count("orderId") && p.at("orderId") != f["orderId"].str()) continue;
                if (p.count("fromId") && f["id"].i() < std::stoll(p.at("fromId"))) continue;
                if (p.count("startTime") && f["time"].i() < std::stoll(p.at("startTime"))) continue;
                if (p.count("endTime") && f["time"].i() > std::stoll(p.at("endTime"))) continue;
                out.push_back(f);
            }
            const auto limit = p.count("limit") ? std::stoul(p.at("limit")) : 500UL;
            if (out.size() > limit) out.arr().erase(out.arr().begin(), out.arr().end() - limit);
            return out;
        }
        throw DemoError("policy");
    }

    J guardedOrder(Params p,const std::function<bool()>& permit){
        if(!permit||!permit())throw DemoError("not_sent");
        return post("/fapi/v1/order",std::move(p));
    }
    J post(std::string path, Params p) {
        validate(p);
        const auto side = p["side"];
        if (!p.count("symbol") || (side != "BUY" && side != "SELL")) reject(-1102);
#ifdef HH_LIVE
        hh_api::authorize(true,hh_api::Method::Post,path,p);
        if (p.count("reduceOnly") || p.count("closePosition"))reject(-1102);
        const auto leg=p.at("positionSide");
        if(leg!="LONG" && leg!="SHORT")reject(-4061);
        const bool closing=(leg=="LONG"&&side=="SELL")||(leg=="SHORT"&&side=="BUY");
        if(closing && (!qty || leg!=(qty>0?"LONG":"SHORT")))reject(-2022);
        sentOrders.push_back(p);
#else
        if (p.count("positionSide") && p.at("positionSide") != "BOTH") reject(-4061);
        const bool closing=p.count("reduceOnly") && p.at("reduceOnly")=="true";
#endif
        if (path == "/fapi/v1/order" && p["type"] == "MARKET") {
            const auto amount = positive(p["quantity"]);
            if (std::abs(amount * 1000 - std::round(amount * 1000)) > 1e-8L) reject(-1111);
            J order = fill(side, amount, price + (side == "BUY" ? tick : -tick),
                           closing, p["newClientOrderId"]);
            // A timeout can arrive after execution. Keep every fill queryable.
            if (std::exchange(ambiguous, false)) throw DemoError("timeout", 0, 0, true);
            return order;
        }
        if (path != "/fapi/v1/algoOrder" || p["type"] != "STOP_MARKET" ||
#ifdef HH_LIVE
            !closing || positive(p.at("quantity"))!=std::abs(qty) ||
#else
            p["closePosition"] != "true" || p.count("quantity") || p.count("reduceOnly") ||
#endif
            (p.count("algoType") && p["algoType"] != "CONDITIONAL")) throw DemoError("policy");
        if (stopFail) reject(-2021);
        const auto trigger = positive(p["triggerPrice"]);
        if ((side == "SELL" && trigger >= price) || (side == "BUY" && trigger <= price)) reject(-2021);
        const auto id = 30001 + algos.size();
        auto client = p["clientAlgoId"];
        if (client.empty()) client = "fake-stop-" + std::to_string(id);
        for (const auto& a : algos) if (a["clientAlgoId"].str() == client) reject(-4116);
        algos.push_back(J::object({
            {"algoId", id}, {"clientAlgoId", client}, {"symbol", symbol}, {"side", side},
            {"positionSide", "BOTH"}, {"orderType", "STOP_MARKET"}, {"algoType", "CONDITIONAL"},
            {"algoStatus", "NEW"}, {"closePosition", true}, {"triggerPrice", fmt(trigger)},
            {"workingType", p.count("workingType") ? p.at("workingType") : "CONTRACT_PRICE"},
            {"quantity", "0"}, {"actualOrderId", ""}, {"actualPrice", "0"}, {"triggerTime", 0},
            {"createTime", stamp()}, {"updateTime", stamp()}
        }));
#ifdef HH_LIVE
        algos.back()["closePosition"]=false;
        algos.back()["positionSide"]=leg;
        algos.back()["reduceOnly"]=false;
        algos.back()["quantity"]=p.at("quantity");
#endif
        return algos.back();
    }

    J del(std::string path, Params p) {
        validate(p);
        if (path != "/fapi/v1/algoOrder") throw DemoError("policy");
#ifdef HH_LIVE
        if(triggerOnCancel){triggerOnCancel=false;hit();reject(-2011);}
#endif
        auto& stop = lookup(algos, p, true);
        if (stop["algoStatus"].str() != "NEW") reject(-2011);
        stop["algoStatus"] = "CANCELED";
        stop["updateTime"] = stamp();
        return stop;
    }

    void hit() {
        for (auto& stop : algos) {
            if (stop["algoStatus"].str() != "NEW") continue;
            const auto side = stop["side"].str();
            if (!qty || ((qty > 0) != (side == "SELL"))) continue;
            price = stop["triggerPrice"].num();
#ifdef HH_LIVE
            const J order = fill(side, std::min(std::abs(qty),stop["quantity"].num()),price,true,"");
#else
            const J order = fill(side, std::abs(qty), price, true, "");
#endif
            stop["algoStatus"] = "FINISHED";
            stop["actualOrderId"] = order["orderId"].str();
            stop["actualPrice"] = order["avgPrice"];
            stop["triggerTime"] = stop["updateTime"] = order["updateTime"];
            return;
        }
        reject(-2013);
    }
};
