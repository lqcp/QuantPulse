#pragma once
#include "common.hpp"
#include "parameters.hpp"
#include <algorithm>
#include <charconv>
#include <cmath>
#include <limits>
#include <map>
#include <set>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <utility>

// Public metadata and quotes only. Account mode and post-fill exposure are
// checked separately by the caller. A trigger price does not guarantee a fill.
namespace sizing_detail {

// Nonnegative decimals. Exact base-10 arithmetic avoids a one-tick rounding
// error at a boundary and avoids rounding a quantity up through the budget.
// The input bounds limit work even for malformed metadata with huge exponents.
class Decimal {
    std::string digits;
    int scale;
    static void trim(std::string& s) {
        const auto p = s.find_first_not_of('0');
        if (p == std::string::npos) s = "0";
        else if (p) s.erase(0, p);
    }
    Decimal(std::string n, int places) : digits(std::move(n)), scale(places) {
        trim(digits);
        if (digits == "0") scale = 0;
        while (scale && digits.back() == '0') {
            digits.pop_back();
            --scale;
        }
    }
    std::string units(int places) const {
        if (zero()) return "0";
        return digits + std::string(places - scale, '0');
    }
    static bool less(const std::string& a, const std::string& b) {
        return a.size() == b.size() ? a < b : a.size() < b.size();
    }
    static std::string add(std::string a, const std::string& b, int sign) {
        if (a.size() < b.size()) a.insert(0, b.size() - a.size(), '0');
        int carry = 0;
        for (std::size_t k = 0; k < a.size(); ++k) {
            char& x = a[a.size() - 1 - k];
            int v = x - '0' + carry;
            if (k < b.size()) v += sign * (b[b.size() - 1 - k] - '0');
            carry = v < 0 ? -1 : v / 10;
            x = char('0' + v - carry * 10);
        }
        check(carry >= 0, "negative decimal result");
        if (carry) a.insert(a.begin(), '1');
        trim(a);
        return a;
    }
public:
    static Decimal parse(const std::string& s, bool allow_zero = false) {
        check(!s.empty() && s.size() <= 160, "invalid numeric input");
        std::size_t p = 0;
        bool negative = s[p] == '-';
        if (negative || s[p] == '+') ++p;
        std::string n;
        bool point = false;
        int places = 0;
        for (; p < s.size() && s[p] != 'e' && s[p] != 'E'; ++p) {
            if (!point && s[p] == '.') { point = true; continue; }
            check(s[p] >= '0' && s[p] <= '9', "invalid numeric input");
            n.push_back(s[p]);
            if (point) ++places;
        }
        check(!n.empty(), "invalid numeric input");
        if (p < s.size()) {
            ++p;
            bool minus = p < s.size() && s[p] == '-';
            if (minus || (p < s.size() && s[p] == '+')) ++p;
            check(p < s.size(), "invalid numeric input");
            int exponent = 0;
            for (; p < s.size(); ++p) {
                check(s[p] >= '0' && s[p] <= '9', "invalid numeric input");
                exponent = exponent * 10 + s[p] - '0';
                check(exponent <= 128, "invalid numeric range");
            }
            places += minus ? exponent : -exponent;
        }
        if (places < 0) n.append(-places, '0');
        Decimal result(std::move(n), std::max(places, 0));
        check(result.zero() ? allow_zero : !negative, "invalid numeric range");
        return result;
    }
    static Decimal number(long double x, bool allow_zero = false) {
        check(std::isfinite(x) && (allow_zero ? x >= 0 : x > 0), "invalid numeric range");
        // Use the shortest round-trip spelling. Inputs originating as doubles
        // (e.g. JSON numeric literals) should not acquire long-double tails.
        char buf[256];
        auto end = buf + sizeof(buf);
        auto r = x <= std::numeric_limits<double>::max() && static_cast<double>(x) == x
            ? std::to_chars(buf, end, static_cast<double>(x))
            : std::to_chars(buf, end, x);
        check(r.ec == std::errc{}, "invalid numeric input");
        return parse(std::string(buf, r.ptr), allow_zero);
    }
    static Decimal field(const J& value, bool allow_zero = false) {
        if (value.is_number()) return number(value.num(), allow_zero);
        check(value.is_string(), "invalid numeric input");
        return parse(value.str(), allow_zero);
    }
    bool zero() const { return digits == "0"; }
    std::string str() const {
        if (!scale) return digits;
        std::string s = digits;
        if (int(s.size()) <= scale) s.insert(0, scale + 1 - s.size(), '0');
        s.insert(s.size() - scale, 1, '.');
        return s;
    }
    bool operator<(const Decimal& b) const {
        const int places = std::max(scale, b.scale);
        return less(units(places), b.units(places));
    }
    Decimal operator+(const Decimal& b) const {
        const int places = std::max(scale, b.scale);
        return Decimal(add(units(places), b.units(places), 1), places);
    }
    Decimal operator-(const Decimal& b) const {
        const int places = std::max(scale, b.scale);
        return Decimal(add(units(places), b.units(places), -1), places);
    }
    Decimal operator*(const Decimal& b) const {
        std::string product(digits.size() + b.digits.size(), '0');
        for (std::size_t i = digits.size(); i-- > 0;) {
            int carry = 0;
            for (std::size_t j = b.digits.size(); j-- > 0;) {
                char& here = product[i + j + 1];
                int v = (digits[i]-'0') * (b.digits[j]-'0') + here-'0' + carry;
                here = char('0' + v % 10);
                carry = v / 10;
            }
            product[i] = char('0' + carry);
        }
        return Decimal(std::move(product), scale + b.scale);
    }
    // Integer quotient, with a flag for an off-grid remainder.
    std::pair<Decimal, bool> divmod(const Decimal& b) const {
        check(!b.zero(), "zero decimal divisor");
        const int places = std::max(scale, b.scale);
        std::string divisor = b.units(places), q, r;
        for (char digit : units(places)) {
            r += digit;
            trim(r);
            char d = '0';
            while (!less(r, divisor)) {
                r = add(std::move(r), divisor, -1);
                ++d;
            }
            q += d;
        }
        return {Decimal(std::move(q), 0), r != "0"};
    }
};

inline void direction(int side) {
    check(side == 1 || side == -1, "invalid direction");
}
// Guard against implicit narrowing of true, 1.1 or oversized integers to +1.
template<typename T>
inline int checked_side(T side) {
    const long double n = static_cast<long double>(side);
    check(!std::is_same_v<T, bool> && (n == -1 || n == 1), "invalid direction");
    return static_cast<int>(n);
}
inline Decimal protective(const Decimal& opening, int side, const Decimal& tick, int stop) {
    direction(side);
    check(stop>=1 && stop<=100,"stop range");
    const auto multiplier = Decimal::parse(std::to_string(1000-side*stop)) * Decimal::parse("0.001");
    const auto raw = opening * multiplier;
    auto [count, remainder] = raw.divmod(tick);
    if (side == 1 && remainder) count = count + Decimal::parse("1");
    auto trigger = count * tick;
    check(!trigger.zero() && (side == 1 ? trigger < opening : opening < trigger),
          "no protective price on this tick grid");
    return trigger;
}
inline const J& one(const J& doc, const std::string& symbol) {
    auto match = [&](const J& v) {
        return v.is_object() && v["symbol"].is_string() && v["symbol"].str() == symbol;
    };
    if (doc.is_array()) {
        const J* result = nullptr;
        for (const auto& item : doc.arr()) if (match(item)) {
            check(!result, "symbol not uniquely available");
            result = &item;
        }
        check(result != nullptr, "symbol not uniquely available");
        return *result;
    }
    check(match(doc), "unexpected symbol");
    return doc;
}
}  // namespace sizing_detail

inline std::string stop_price(long double opening, int side, long double tick, int stop=hh_control::baselineStop) {
    using sizing_detail::Decimal;
    sizing_detail::direction(side);
    return sizing_detail::protective(Decimal::number(opening), side, Decimal::number(tick), stop).str();
}

inline std::pair<std::string, std::string> size_order(
        const J& symbol_info, const J& premium, const J& book, const std::string& symbol,
        int side, long double wallet, long double available, int stop=hh_control::baselineStop) {
    using sizing_detail::Decimal;
    using sizing_detail::one;
    sizing_detail::direction(side);
    const auto budget = std::min(Decimal::number(wallet), Decimal::number(available)) *
                         Decimal::parse("0.999");
    check(symbol.size() >= 4 && symbol.compare(symbol.size()-4, 4, "USDT") == 0,
          "requires a USDT symbol");
    const J& item = one(symbol_info, symbol);
    static const std::set<std::string> contracts{"TRADIFI_PERPETUAL","TRADFI_PERPETUAL","PERPETUAL"};
    static const std::set<std::string> equities{"EQUITY","US_EQUITY","HK_EQUITY","KR_EQUITY","CN_EQUITY","TW_EQUITY"};
    check(item["status"].str("") == "TRADING" && contracts.count(item["contractType"].str("")) &&
          equities.count(item["underlyingType"].str("")) && item["quoteAsset"].str("") == "USDT" &&
          item["marginAsset"].str("") == "USDT", "requires a trading USDT equity perpetual");
    bool market = false, supportsStop = false;
    if (item["orderTypes"].is_array()) for (const J& type : item["orderTypes"].arr()) {
        if (!type.is_string()) continue;
        market |= type.str() == "MARKET";
        supportsStop |= type.str() == "STOP_MARKET";
    }
    check(market && supportsStop, "missing MARKET or protective STOP_MARKET support");
    check(item["filters"].is_array(), "invalid exchange metadata");
    std::map<std::string, const J*> filters;
    for (const J& f : item["filters"].arr()) {
        check(f.is_object() && f["filterType"].is_string(), "invalid exchange metadata");
        check(filters.emplace(f["filterType"].str(), &f).second, "duplicate symbol filter");
    }
    auto filter = [&](const char* name) -> const J& {
        auto it = filters.find(name);
        check(it != filters.end(), "invalid exchange metadata");
        return *it->second;
    };
    if (filters.count("POSITION_RISK_CONTROL")) {
        const auto& f = filter("POSITION_RISK_CONTROL");
        const auto control = !f.contains("positionControlSide") ? "NONE" :
            (f["positionControlSide"].is_string() ? f["positionControlSide"].str() : "");
        check(control == "NONE" || control == "LONG" || control == "SHORT" || control == "BOTH",
              "unknown position risk control");
        check(control != "BOTH" && control != (side == 1 ? "LONG" : "SHORT"),
              "position risk control blocks this entry direction");
    }
    const auto& prices = filter("PRICE_FILTER");
    const auto minimum = Decimal::field(prices["minPrice"], true);
    const auto maximum = Decimal::field(prices["maxPrice"], true);
    const auto tick = Decimal::field(prices["tickSize"]);
    check(!minimum.divmod(tick).second, "unsupported price grid");
    const auto& lot = filter(filters.count("MARKET_LOT_SIZE") ? "MARKET_LOT_SIZE" : "LOT_SIZE");
    const auto lo = Decimal::field(lot["minQty"], true);
    const auto hi = Decimal::field(lot["maxQty"]);
    auto step = Decimal::field(lot["stepSize"], true);
    if (step.zero()) step = Decimal::field(filter("LOT_SIZE")["stepSize"]);
    const auto mark = Decimal::field(one(premium, symbol)["markPrice"]);
    const J& quote = one(book, symbol);
    const auto ask = Decimal::field(quote["askPrice"]);
    const auto bid = Decimal::field(quote["bidPrice"]);
    check(!(ask < bid), "crossed book");
    const Decimal& trade = side == 1 ? ask : bid;
    const auto trigger = sizing_detail::protective(trade, side, tick, stop);
    for (const auto* px : {&bid, &ask, &trigger}) {
        check(!(*px < minimum) && (maximum.zero() || !(maximum < *px)) &&
              !(*px - minimum).divmod(tick).second, "price filter");
    }
    check(side == 1 ? trigger < mark : mark < trigger, "protective stop would already be triggered");
    if (item.contains("marketTakeBound")) {
        const auto bound = Decimal::field(item["marketTakeBound"], true);
        if (!bound.zero()) {
            const auto delta = mark * bound;
            check(!(side == 1 ? mark + delta < trade : trade + delta < mark), "market take bound");
        }
    }
    if (filters.count("PERCENT_PRICE")) {
        const auto& band = filter("PERCENT_PRICE");
        const auto limit = mark * Decimal::field(band[side == 1 ? "multiplierUp" : "multiplierDown"]);
        check(!(side == 1 ? limit < trade : trade < limit), "directional price filter");
    }
    // Compute floor((cap-lo)/step) in quote currency, never rounding the
    // budget/reference quotient. The exchange grid is offset by minQty.
    const auto reference = std::max(ask, mark) * Decimal::parse("1.001");
    const auto cap = std::min(budget, hi * reference);
    const auto base = lo * reference;
    check(!(cap < base), "quantity below minimum");
    const auto count = (cap - base).divmod(step * reference).first;
    const auto qty = lo + count * step;
    check(!qty.zero() && !(hi < qty) && !(budget < qty * reference), "no valid quantity");
    check(!(qty * mark < Decimal::field(filter("MIN_NOTIONAL")["notional"], true)),
          "below mark-price notional minimum");
    return {qty.str(), tick.str()};
}

template<typename T, std::enable_if_t<std::is_arithmetic_v<T> && !std::is_same_v<T, int>, int> = 0>
inline std::string stop_price(long double opening, T side, long double tick, int stop=hh_control::baselineStop) {
    return stop_price(opening, sizing_detail::checked_side(side), tick, stop);
}
template<typename T, std::enable_if_t<std::is_arithmetic_v<T> && !std::is_same_v<T, int>, int> = 0>
inline std::pair<std::string, std::string> size_order(
        const J& info, const J& premium, const J& book, const std::string& symbol,
        T side, long double wallet, long double available, int stop=hh_control::baselineStop) {
    return size_order(info, premium, book, symbol, sizing_detail::checked_side(side), wallet, available, stop);
}
