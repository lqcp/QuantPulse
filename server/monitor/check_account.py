"""Read-only Binance preflight for binding, starting and reallocating live strategies.

This is a point-in-time check. It neither grants an entry permit nor replaces
the engine's local ledger, quote, exposure and sizing checks before trading.
"""

import hashlib
import hmac
import os
import stat
import http.client
import json
import re
import ssl
import time
from contextlib import ExitStack
from decimal import Decimal

import strategy_registry as registry


_TIME = "/fapi/v1/time"
_EXCHANGE = "/fapi/v1/exchangeInfo"
_PERMISSIONS = "/sapi/v1/account/apiRestrictions"
_CONFIG = "/fapi/v1/accountConfig"
_SYMBOL = registry.SINGLE.engine_id
_UNIVERSE_FILE = str(registry.UNIVERSE)
_UNIVERSE_DIGEST = registry.UNIVERSE_HASH
_SYMBOL_CONFIG = "/fapi/v1/symbolConfig"
_POSITIONS = "/fapi/v3/positionRisk"
_ORDERS = "/fapi/v1/openOrders"
_ALGOS = "/fapi/v1/openAlgoOrders"
_BALANCE = "/fapi/v3/balance"
_PUBLIC = (_TIME, _EXCHANGE)
_SCOPED = (_SYMBOL_CONFIG, _POSITIONS, _ORDERS, _ALGOS)
_SIGNED = (_PERMISSIONS, _CONFIG, *_SCOPED, _BALANCE)
_CREDENTIAL = re.compile(r"[A-Za-z0-9]{16,80}")


class _Rejected(Exception):
    """Only local result codes may cross the validation boundary."""


def _require(condition, result="validation_failed"):
    if not condition:
        raise _Rejected(result)


def _unique_object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _bad_constant(_):
    raise _Rejected("validation_failed")


def _decode(status, raw):
    if status >= 500 or status in (408, 418, 429):
        raise _Rejected("network")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=_bad_constant)
    except ValueError:
        _require(status == 200, "network")
        raise _Rejected("validation_failed") from None
    if isinstance(data, dict) and "code" in data:
        code = data["code"]
        _require(type(code) is int)
        if code == -1021:
            raise _Rejected("clock")
        if code == -1011:
            raise _Rejected("ip_denied")
        # -2015 can mean an incorrect key, disallowed IP, or permissions.
        if code in (-1002, -1022, -2014, -2015):
            raise _Rejected("invalid_key")
        if code in (-1001, -1003, -1006, -1007, -1008):
            raise _Rejected("network")
        raise _Rejected("validation_failed")
    _require(status == 200, "network")
    return data


def _requester(stack, key, secret, *, scoped):
    # Use direct HTTPS only. No proxies, redirects, caller-selected hosts,
    # arbitrary parameters, or replay after an uncertain transport failure.
    deadline = time.monotonic() + 12
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    connections = {}
    offset = None

    def get(path):
        nonlocal offset
        _require(path in _PUBLIC or path in _SIGNED)
        host = "api.binance.com" if path == _PERMISSIONS else "fapi.binance.com"
        remaining = deadline - time.monotonic()
        _require(remaining > 0, "network")
        if host not in connections:
            conn = http.client.HTTPSConnection(host, timeout=min(3, remaining), context=context)
            conn.set_debuglevel(0)
            stack.callback(conn.close)
            connections[host] = conn
        conn = connections[host]
        headers = {"Accept": "application/json"}
        target = path
        start = time.time_ns() // 1_000_000
        if path in _SIGNED:
            _require(offset is not None, "clock")
            query = f"recvWindow=5000&timestamp={start + offset}"
            if scoped and path in _SCOPED:
                query = f"symbol={_SYMBOL}&" + query
            signature = hmac.digest(secret.encode("ascii"), query.encode("ascii"), "sha256")
            target += "?" + query + "&signature=" + signature.hex()
            headers["X-MBX-APIKEY"] = key
        conn.request("GET", target, headers=headers)
        with conn.getresponse() as response:
            limit = 8 * 1024 * 1024 if path == _EXCHANGE else 2 * 1024 * 1024
            raw = response.read(limit + 1)
            _require(len(raw) <= limit)
            _require(response.length in (None, 0), "network")
            end = time.time_ns() // 1_000_000
            data = _decode(response.status, raw)
        _require(time.monotonic() <= deadline, "network")
        if path == _TIME:
            stamp = data["serverTime"]
            _require(type(stamp) is int and stamp > 0)
            offset = stamp - (start + end) // 2
            _require(end >= start and abs(offset) < 5000, "clock")
        return data

    return get


def _permissions(flags):
    _require(isinstance(flags, dict))
    _require(flags.get("ipRestrict") is True, "unsafe_key")
    for field in ("enableWithdrawals", "enableInternalTransfer", "permitsUniversalTransfer"):
        _require(flags.get(field) is False, "unsafe_key")
    # Reject other enabled write scopes, including newly introduced ones.
    # Account-level canWithdraw is unrelated to an API key's permissions.
    for name, value in flags.items():
        if name in ("ipRestrict", "enableReading", "enableFutures", "enableFixReadOnly"):
            continue
        if (name.startswith(("enable", "permit")) or
                "transfer" in name.lower() or "withdraw" in name.lower()):
            _require(value is False, "unsafe_key")
    _require(flags.get("enableReading") is True, "invalid_key")
    _require(flags.get("enableFutures") is True, "no_futures")


def _rotation_universe():
    # Both the path and the complete list are pinned. No order symbols from the phone.
    fd = os.open(_UNIVERSE_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and not info.st_mode & 0o022 and 0 < info.st_size < 65536)
        raw = src.read(65536)
    _require(hashlib.sha256(raw).hexdigest() == _UNIVERSE_DIGEST)
    groups = json.loads(raw, object_pairs_hook=_unique_object)["groups"]
    _require(set(groups) == {"US","HK","KR","CN"})
    symbols = [s for rows in groups.values() for s in rows]
    _require(len(symbols) == len(set(symbols)) == registry.POOL.expected
             and all(re.fullmatch(r"[A-Z0-9]{1,24}USDT", s) for s in symbols))
    return frozenset(symbols)


def symbols_for(slot):
    _require(slot in registry.SLOTS)
    return {slot.engine_id} if slot.single else _rotation_universe()


def _market(info, symbols):
    tradable = set()
    checked = set()
    kinds = ("TRADIFI_PERPETUAL", "TRADFI_PERPETUAL", "PERPETUAL")
    equities = ("EQUITY", "US_EQUITY", "HK_EQUITY", "KR_EQUITY", "CN_EQUITY", "TW_EQUITY")
    for item in _target_rows(info["symbols"], symbols):
        symbol = item["symbol"]
        _require(symbol not in checked)
        checked.add(symbol)
        orders = item.get("orderTypes")
        if (item.get("status") == "TRADING" and
                item.get("contractType") in kinds and item.get("underlyingType") in equities and
                item.get("quoteAsset") == item.get("marginAsset") == "USDT" and
                isinstance(orders, list) and "MARKET" in orders and "STOP_MARKET" in orders):
            tradable.add(symbol)
    _require(tradable, "market_closed")
    return tradable


def _amount(text):
    _require(type(text) is str and re.fullmatch(r"-?[0-9]{1,32}(?:\.[0-9]{1,32})?", text))
    return Decimal(text)


def _target_rows(rows, symbols):
    """Accept only unambiguous symbols, even if the endpoint returns all markets."""
    _require(isinstance(rows, list))
    for row in rows:
        _require(isinstance(row, dict) and type(row.get("symbol")) is str
                 and row["symbol"] and row["symbol"] == row["symbol"].strip()
                 and row["symbol"].isprintable() and len(row["symbol"]) <= 96)
        _require(row["symbol"].upper() not in symbols or row["symbol"] in symbols)
    return [r for r in rows if r["symbol"] in symbols]


def _verify_sibling(sibling, positions, orders, algos):
    """Only a verified sibling position and its own quantity stop may coexist."""
    sym = sibling["symbol"]
    same = [r for r in positions if r["symbol"] == sym and _amount(r["positionAmt"]) != 0]
    _require(len(same) == 1 and not any(o["symbol"] == sym for o in orders), "not_flat")
    pos = same[0]
    leg = sibling["positionSide"]
    qty = _amount(sibling["qty"])
    _require(leg in ("SHORT", "LONG") and qty > 0 and pos.get("positionSide") == leg and
             pos.get("marginAsset") == "USDT" and
             _amount(pos["positionAmt"]) == (qty if leg == "LONG" else -qty), "not_flat")
    stops = [a for a in algos if a["symbol"] == sym]
    _require(len(stops) == 1, "not_flat")
    a = stops[0]
    close_all = a.get("closePosition")
    _require(a.get("clientAlgoId") == sibling["stop"] and type(a.get("algoId")) is int
             and a["algoId"] == sibling["stopAlgoId"] and a.get("algoStatus") == "NEW"
             and a.get("positionSide") == leg and a.get("side") == ("SELL" if leg=="LONG" else "BUY")
             and a.get("orderType") == "STOP_MARKET" and a.get("algoType") == "CONDITIONAL"
             and a.get("workingType") == "CONTRACT_PRICE"
             and (close_all is False or close_all == "false")
             and _amount(a["quantity"]) == qty
             and _amount(a["triggerPrice"]) == _amount(sibling["trigger"]) > 0, "not_flat")


def _flat_isolated(get, tradable, sibling=None):
    # Rotation checks that at least one eligible contract is free. This does not
    # choose a contract or authorize fallback. The engine rechecks the winner.
    configured = set()
    eligible = set()
    for item in _target_rows(get(_SYMBOL_CONFIG), tradable):
        sym = item["symbol"]
        _require(sym not in configured, "account_mode")
        configured.add(sym)
        auto = item.get("isAutoAddMargin")
        if item.get("marginType") == "ISOLATED" and (auto is False or auto == "false"):
            eligible.add(sym)
    _require(eligible, "account_mode")
    occupied = set()
    legs = set()
    positions = _target_rows(get(_POSITIONS), eligible)
    for position in positions:
        sym = position["symbol"]
        if _amount(position["positionAmt"]) != 0:
            occupied.add(sym)
        else:
            # v3 may omit inactive legs. Never net two legs against each other.
            leg = position.get("positionSide")
            _require(leg in ("LONG", "SHORT") and (sym, leg) not in legs, "account_mode")
            legs.add((sym,leg))
    orders = _target_rows(get(_ORDERS), eligible)
    algos = _target_rows(get(_ALGOS), eligible)
    occupied.update(row["symbol"] for row in orders + algos)
    if sibling is not None and sibling["symbol"] in eligible:
        _verify_sibling(sibling, positions, orders, algos)
        occupied.discard(sibling["symbol"])
    _require(eligible - occupied, "not_flat")


def _account(get, tradable, sibling=None):
    config = get(_CONFIG)
    _require(config.get("canTrade") is True and
             config.get("multiAssetsMargin") is False and
             config.get("dualSidePosition") is True, "account_mode")
    if tradable is not None:
        _flat_isolated(get, tradable, sibling)
    rows = get(_BALANCE)
    _require(isinstance(rows, list))
    _require(all(isinstance(row.get("asset"), str) for row in rows))
    balances = [row for row in rows if row["asset"] == "USDT"]
    _require(balances, "no_balance")
    _require(len(balances) == 1)
    wallet = _amount(balances[0]["balance"])
    # Never count positive floating P/L as additional settled capital.
    available = min(_amount(balances[0]["availableBalance"]), wallet)
    if "crossWalletBalance" in balances[0]:
        available = min(available, _amount(balances[0]["crossWalletBalance"]))
    _require(wallet > 0 and available > 0, "no_balance")
    whole, _, fraction = format(available, "f").partition(".")
    fraction = fraction.rstrip("0")
    _require(len(whole) <= 8 and len(fraction) <= 8)
    return whole + ("." + fraction if fraction else "")


def validate(key: str, secret: str, *, binding=False, strategy=None, sibling=None) -> tuple[str, str]:
    """Return (result, available USDT). Errors never expose raw replies or credentials."""
    try:
        _require(all(type(v) is str and _CREDENTIAL.fullmatch(v) for v in (key, secret)),
                 "invalid_key")
        if binding:
            _require(strategy is None)
            symbols = slot = None
        else:
            slot = registry.BY_ID.get(strategy)
            _require(slot is not None and registry.registration(slot) is not None)
            symbols = symbols_for(slot)
        with ExitStack() as stack:
            get = _requester(stack, key, secret, scoped=(slot is not None and slot.single))
            get(_TIME)
            _permissions(get(_PERMISSIONS))
            tradable = None if binding else _market(get(_EXCHANGE), symbols)
            return "ok", _account(get, tradable, sibling)
    except _Rejected as exc:
        return exc.args[0], "0"
    except (OSError, http.client.HTTPException):
        return "network", "0"
    except Exception:
        return "validation_failed", "0"
