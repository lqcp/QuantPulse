"""Read-only snapshots for the two independent, potentially concurrent live projections.

Runs next to collect.py. The exchange key file is a presence gate only.
Ledger reads supply only per-strategy amounts to the owner-only snapshot.
No raw order IDs, secret keys, account-level trades or paper snapshots are forwarded.
"""

import hashlib
import http.client
import math
from decimal import Decimal
import json
import re
import sqlite3
import ssl
import stat
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import strategy_registry as registry
from collect import BAR, NUMBERS, blank, encode, holding, number, readonly


LIVE = Path("/var/lib/half-hour-live")
MARKET = Path("/var/lib/half-hour-demo")
BOUND = Path("/etc/half-hour-live/credentials")
HOST = Path("/etc/half-hour-mobile/host")
TOKEN = Path("/etc/half-hour-control/report-token")
SYMBOL = registry.SINGLE.engine_id
RUN = registry.SINGLE.run
ROTATE = registry.POOL.engine_id
ROTATION = registry.POOL.run
ROTATION_MARKET = Path("/var/lib/half-hour-market/rotation")
UNIVERSE = registry.UNIVERSE
UNIVERSE_HASH = registry.UNIVERSE_HASH
SUMMARY = NUMBERS + ("wins", "losses")
TRADE_FIELDS = ("closed", "entry", "exit", "qty", "exitQty", "notional", "exitNotional",
                "entryFee", "exitFee", "net", "gross", "returnPct", "navBefore", "navAfter",
                "holds", "firstHold", "lastHold")
REASONS = {"HANDOVER", "CAP", "STOP", "STOP_UNAVAILABLE", "PAUSE", "GAP", "CALENDAR",
           "SIGNAL_UNAVAILABLE", "LATE", "FLAT", "NO_PRINT", "LIVE_UNLISTED", "REVERSE",
           "SWITCH"}
STATES = {"LIVE_OK", "BLOCKED", "OFF_SESSION", "LATE_SKIP", "PAUSED", "NO_DATA",
          "STALE", "UNKNOWN", "INACTIVE"}
READ_ERRORS = (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, RecursionError)


def bound():
    try:
        return stat.S_ISREG(BOUND.lstat().st_mode)
    except FileNotFoundError:
        return False


def rotation_present():
    try:
        (LIVE / registry.POOL.subdir).lstat()
        return True
    except FileNotFoundError:
        return False


def _folder(run):
    if run not in (RUN, ROTATION):
        raise ValueError("unexpected projection")
    root = LIVE / registry.BY_RUN[run].subdir
    if LIVE.is_symlink() or root.is_symlink() or not root.is_dir():
        raise ValueError("unsafe live directory")
    return root


def _symbols(run):
    if run == RUN:
        return {SYMBOL: "HK"}
    if run != ROTATION or not stat.S_ISREG(UNIVERSE.lstat().st_mode) or UNIVERSE.stat().st_size > 65536:
        raise ValueError("invalid universe")
    raw = UNIVERSE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != UNIVERSE_HASH:
        raise ValueError("unverified universe")
    groups = json.loads(raw)["groups"]
    index = {symbol: region for region, symbols in groups.items() for symbol in symbols}
    if len(index) != registry.POOL.expected:
        raise ValueError("bad rotation count")
    return index


def active(unit=registry.SINGLE.unit):
    if unit not in {s.unit for s in registry.SLOTS}:
        raise ValueError("invalid service")
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", "is-active", unit], timeout=3,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, check=False)
        state = result.stdout.strip()
        if result.returncode == 0 and state == "active":
            return True
        if state in ("inactive", "failed", "deactivating"):
            return False
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _object(raw, limit):
    if not isinstance(raw, str) or len(raw) > limit:
        raise ValueError("bad projection")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("bad object")
    return value


def _view(db, run=RUN):
    row = db.execute("SELECT data FROM public_view WHERE id=1").fetchone()
    doc = _object(row[0] if row else None, 262144)
    if doc.get("run") != run or not isinstance(doc.get("account"), dict):
        raise ValueError("wrong live projection")
    if doc.get("status") not in STATES or type(doc.get("statusAt")) is not int:
        raise ValueError("invalid live state")
    return doc


def _page(db, before, limit, run=RUN):
    allowed = _symbols(run)
    rows = db.execute("SELECT opened,data FROM trades WHERE opened<? "
                      "ORDER BY opened DESC LIMIT ?", (before or 10**12, limit + 1)).fetchall()
    trades = []
    for opened, raw in rows[:limit]:
        trade = _object(raw, 16384)
        if (type(opened) is not int or not 0 < opened < 10**12 or trade.get("opened") != opened
                or trade.get("symbol") not in allowed or number(trade.get("side")) not in (1, -1)):
            raise ValueError("invalid live trade")
        # The opening second is the projection's unique primary key. Never
        # forward exchange order identifiers or additional upstream fields.
        reason = trade.get("reason")
        item = dict(id=str(opened), opened=opened, symbol=trade["symbol"], side=trade["side"],
                    reason=reason if reason in REASONS else None)
        for key in TRADE_FIELDS:
            if key in trade:
                item[key] = number(trade[key])
                if trade[key] is not None and item[key] is None:
                    raise ValueError("invalid live amount")
        trades.append(item)
    return dict(run=run, trades=trades, more=len(rows) > limit)


def history(run, before, limit=25):
    if run not in (RUN, ROTATION) or not re.fullmatch(r"[0-9]{1,12}", str(before)):
        raise ValueError("invalid history request")
    if type(limit) is not int or not 1 <= limit <= 25:
        raise ValueError("invalid page size")
    with readonly(_folder(run), False, "view.db") as db:
        _view(db, run)
        return _page(db, int(before), limit, run)


def _settled(db, run):
    # The raw wallet NAV belongs to the entire futures account. The public
    # trade projection scales each net by that engine's fixed initial basis.
    # Sum only finalized trades from this run. Preserve that original unit.
    allowed = _symbols(run)
    total = Decimal(0)
    count = 0
    curve = {}
    last = 0
    for opened, raw in db.execute("SELECT opened,data FROM trades ORDER BY opened"):
        t = _object(raw, 16384)
        if (t.get("symbol") not in allowed or t.get("opened") != opened
                or type(opened) is not int or not 0 < opened < 10**12):
            raise ValueError("unattributed trade")
        when = t.get("closed")
        if when is None or t.get("reason") == "HANDOVER":
            continue
        net = number(t.get("net"))
        if type(when) is not int or not max(opened, last) <= when < 10**12 or net is None:
            raise ValueError("invalid settlement")
        if not count:
            curve[opened] = 1.0
        total += Decimal(str(net))
        nav = float(1 + total)
        if not math.isfinite(nav):
            raise ValueError("invalid total")
        last = when
        curve[when] = nav
        count += 1
        if len(curve) > 96:
            del curve[next(iter(curve))]
    return (float(1 + total) if count else None), list(map(list, curve.items())), count


def _account(run=RUN, separated=True):
    # The summary, current position and newest trades share one read transaction.
    with readonly(_folder(run), False, "view.db") as db:
        doc = _view(db, run)
        page = _page(db, 0, 6, run)
        if separated:
            nav, points, exits = _settled(db, run)
    src = doc["account"]
    account = blank()
    account.update({key: number(src.get(key)) for key in SUMMARY})
    account.update(trades=page["trades"], more=page["more"])
    if src.get("position") is not None:
        pos = holding({"holding": src["position"]})
        if not pos or pos["symbol"] not in _symbols(run):
            raise ValueError("invalid live holding")
        account["position"] = pos
    curve = src.get("equity")
    if isinstance(curve, list):
        account["equity"] = [point for point in curve[-96:] if isinstance(point, list)
                             and len(point) == 2 and all(number(n) is not None for n in point)]
    if separated:
        if account["exits"] is not None and exits != account["exits"]:
            raise ValueError("inconsistent trade count")
        account.update(nav=nav, equity=points)
    return doc["status"], doc["statusAt"], account


def _market(start):
    # All SQL on the shared public database is restricted to this symbol.
    with readonly(MARKET, False, "market.db") as db:
        count, first, last = db.execute(
            "SELECT count(*),min(t),max(t) FROM bars WHERE symbol=? AND t<?",
            (SYMBOL, start)).fetchone()
        rows = db.execute("SELECT t,o,h,l,c,n FROM bars WHERE symbol=? AND t<? "
                          "ORDER BY t DESC LIMIT 48", (SYMBOL, start)).fetchall()
        previous = db.execute("SELECT c FROM bars WHERE symbol=? AND t=?",
                              (SYMBOL, last - 86400)).fetchone() if rows else None
    info = dict(expected=1, symbols=int(bool(count)), bars=count, firstOpen=first, lastOpen=last,
                latestCount=int(bool(count)), byMarket={"HK": int(bool(count))},
                symbolList=[SYMBOL] if count else [], quality="EMPTY", quotes=[], gapSymbols=0)
    if not rows:
        return info, []
    for t, o, h, low, c, n in rows:
        if (any(number(x) is None for x in (t, o, h, low, c, n)) or t % BAR or n < 0
                or not 0 < low <= min(o, c) <= max(o, c) <= h):
            raise ValueError("invalid candle")
    gaps = (last - first) != (count - 1) * BAR or first % BAR != 0
    price = rows[0][4]
    prior = number(previous[0]) if previous else None
    change = number(round(100 * (price / prior - 1), 3)) if prior and prior > 0 else None
    info.update(quality="GAPS" if gaps else "STALE" if last < start - BAR else "CURRENT",
                gapSymbols=int(gaps), quotes=[[SYMBOL, "HK", price, change, last]])
    return info, list(reversed(rows))


def _rotation_market(start):
    # The public rotation input only contains opening prices and trade counts.
    # Never synthesize OHLC candles or claim those prices are current quotes.
    allowed = _symbols(ROTATION)
    if ROTATION_MARKET.is_symlink():
        raise ValueError("unsafe market directory")
    with readonly(ROTATION_MARKET, False, "market.db") as db:
        result = db.execute("SELECT slot,symbols,completed FROM ready ORDER BY slot DESC LIMIT 1").fetchone()
        if not result:
            raise ValueError("missing market marker")
        slot, raw, completed = result
        if (type(slot) is not int or slot % BAR or not BAR < slot <= start
                or type(completed) is not int or not slot <= completed < slot + BAR
                or not isinstance(raw, str) or len(raw) > 65536):
            raise ValueError("unexpected marker")
        names = json.loads(raw)
        if not isinstance(names, list) or sorted(names) != sorted(allowed):
            raise ValueError("unexpected marker")
        counts = {}
        for name, region in allowed.items():
            # Indexed lookups avoid a full scan of the 130-day cache.
            row = db.execute("SELECT o,n FROM bars WHERE symbol=? AND t=?", (name, slot - BAR)).fetchone()
            if not row or number(row[0]) is None or row[0] <= 0 or type(row[1]) is not int or row[1] < 0:
                raise ValueError("market row not confirmed")
            counts[region] = counts.get(region, 0) + 1
    return dict(expected=len(allowed), symbols=len(allowed), bars=None, firstOpen=None, lastOpen=slot - BAR,
                latestCount=len(allowed), byMarket=counts, symbolList=sorted(allowed), quotes=[],
                quality="CURRENT" if slot == start else "STALE"), {}


def _money(raw, positive=False):
    if type(raw) is not str or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,15})(?:[.][0-9]{1,8})?", raw):
        raise ValueError("invalid USDT")
    n = Decimal(raw)
    if positive and n <= 0:
        raise ValueError("nonpositive USDT")
    return n


def _verified_permit(run, stamp, now):
    # Activation identity stays local. Never return an old session's budget
    # or label a stale projection as currently managed.
    try:
        folder = _folder(run)
        permit = registry.metadata(folder / "RUN.json", 2048)
        health = registry.metadata(folder / "health.json", 65536)
        slot = registry.BY_RUN[run]
        registered = registry.registration(slot)
        if not registered or not registered.matches(permit) or not registered.matches(health):
            return None
        # Pre-v14 snapshots can omit params on both sides. Never publish them
        # from only one side or accept bool/float coercion during comparison.
        if registered.digest or "params" in permit or "params" in health:
            if not (registered.accepts(permit.get("params")) and registered.accepts(health.get("params"))):
                return None
        target = slot.engine_id
        issued = permit.get("issuedAt")
        if (permit.get("run") is True and permit.get("symbol") == target
                and type(issued) is int and issued > 0 and stamp >= issued
                and isinstance(permit.get("id"), str) and re.fullmatch("[0-9a-f]{32}", permit["id"])
                and health.get("controlVersion") == 6 and health.get("venue") == "live"
                and health.get("activationId") == permit["id"] and health.get("issuedAt") == issued
                and health.get("params") == permit.get("params")
                and type(health.get("at")) is int and health["at"] >= issued * 1000
                and -5000 <= now * 1000 - health["at"] <= 30000):
            _money(permit.get("notional"), True)
            permit["_runtime"] = (registry.confirmed_runtime(registered, permit, health, "live", now)
                                  if registered.digest else registry.runtime(health))
            if registered.digest and not permit["_runtime"]:
                return None
            return permit
    except READ_ERRORS:
        pass
    return None


def _owner_funds(run, account, permit, now, waiting_slot=None):
    # Only this run's own confirmed EXIT rows may contribute USDT. Never
    # estimate attribution by prorating an exchange position or wallet change.
    symbols = _symbols(run)
    slot = registry.BY_RUN[run]
    version, prefix = slot.engine_id, slot.order_prefix + "e"
    with readonly(_folder(run), False, "ledger.db") as db:
        row = db.execute("SELECT data FROM state WHERE id=1 AND length(data)<=262144").fetchone()
        state = _object(row[0] if row else None, 262144)
        if state.get("venue") != "live" or state.get("symbol") != version:
            raise ValueError("ledger identity")
        meta = state.get("activation")
        if not isinstance(meta, dict):
            meta = {}
        activation, issued = meta.get("id"), meta.get("issuedAt")
        settled, pos, pending = state.get("allocationPnl"), state.get("pos"), state.get("pending")
        params, cleanup = meta.get("params"), state.get("cleanup")
        if permit and "params" in permit:
            registered = registry.registration(slot)
            if (not registered or not registered.matches(permit) or not registered.matches(meta)
                    or not registered.accepts(params) or params != permit["params"]):
                raise ValueError("ledger parameter mismatch")
        if waiting_slot is not None:
            # First activation deliberately skips the partial slot. Only a
            # matching, flat live ledger may turn INACTIVE into a waiting state.
            reason, slot_status, status, done = (state.get(k) for k in ("reason", "slot_status", "status", "done"))
            if (reason != "WAIT_NEXT_SLOT" or slot_status != "INACTIVE" or status != "INACTIVE"
                    or type(done) is not int or done != waiting_slot or pos is not None
                    or cleanup is not None or not isinstance(permit.get("params"), dict)
                    or params != permit["params"]):
                raise ValueError("unverified initial slot")
        principal = pnl = position = None
        if permit:
            if activation != permit["id"] or issued != permit["issuedAt"]:
                raise ValueError("activation mismatch")
            principal = float(_money(permit["notional"], True))
            pnl = float(_money(settled))
            holding_row = account.get("position")
            if pending is not None or (pos is None) != (holding_row is None):
                raise ValueError("position not confirmed")
            if pos is not None:
                if not isinstance(pos, dict) or len(json.dumps(pos, separators=(",", ":"))) > 32768:
                    raise ValueError("bad position")
                p = pos
                leg = "LONG" if holding_row["side"] == 1 else "SHORT"
                if (p.get("symbol") not in symbols or p["symbol"] != holding_row["symbol"]
                        or p.get("opened") != holding_row.get("entryT")
                        or p.get("side") != holding_row["side"] or p.get("positionSide") != leg
                        or not str(p.get("id", "")).startswith(prefix) or p.get("quarantined")
                        or p.get("activationId", activation) != activation
                        or p.get("target", p["symbol"]) != p["symbol"]):
                    raise ValueError("position attribution")
                qty, entry = _money(p.get("qty"), True), _money(p.get("entry"), True)
                if float(entry) != holding_row.get("entryPrice"):
                    raise ValueError("position price")
                position = dict(symbol=p["symbol"], side=p["side"], qty=float(qty),
                                entryPrice=float(entry), entryT=p["opened"],
                                notionalUSDT=float(round(qty * entry, 8)))
        total = Decimal(0)
        points = []
        count = previous = 0
        for raw, in db.execute("SELECT data FROM journal WHERE kind='EXIT' ORDER BY id"):
            exit_row = _object(raw, 262144)
            symbol, identity, opened, closed, net = (
                exit_row.get(k) for k in ("symbol", "id", "opened", "closed", "net"))
            if (symbol not in symbols or not isinstance(identity, str) or not identity.startswith(prefix)
                    or type(opened) is not int or type(closed) is not int
                    or not previous < opened <= closed <= now + 5
                    or (points and closed < points[-1][0])):
                raise ValueError("invalid settlement")
            previous = opened
            total += _money(net)
            count += 1
            if points and points[-1][0] == closed:
                points[-1][1] = float(total)
            else:
                points.append([closed, float(total)])
        if count != account["exits"]:
            raise ValueError("report still catching up")
        if len(points) > 50:
            points = [points[k * (len(points) - 1) // 49] for k in range(50)]
        return dict(run=run, net=float(total), count=count, curve=points,
                    principalUSDT=principal, allocationPnlUSDT=pnl, position=position)


def _states():
    if not rotation_present():
        return {RUN: active()}
    rotation = active(registry.POOL.unit)
    current = active()
    return {RUN: current, ROTATION: rotation}


def collect():
    now = int(time.time())
    start = now // BAR * BAR
    states = _states()
    separated = ROTATION in states
    snapshots = {}
    for run in states:
        try:
            snapshots[run] = _account(run, separated)
        except READ_ERRORS:
            account = blank()
            account["error"] = "LIVE_UNAVAILABLE"
            snapshots[run] = ("UNKNOWN", None, account)
    # Each engine's status is checked on both sides of its projection read.
    # Losing one unit must not make the other impersonate the whole account.
    after = _states() if separated else states
    verified = {run: value if after.get(run) is value else None for run, value in states.items()}
    started = [run for run, value in verified.items() if value is True]
    uncertain = None in verified.values() or set(states) != set(after)
    selected = started[0] if len(started) == 1 and not uncertain else None
    current = selected if separated else RUN
    running = True if started else None if uncertain else False
    error = "SERVICE_UNKNOWN" if uncertain else None
    strategies, funds = [], {}
    for run in sorted(states, key=lambda name: name not in started):
        status, stamp, account = snapshots[run]
        slot = registry.BY_RUN[run]
        registered = registry.registration(slot)
        item_running = verified[run]
        selected_item = item_running is True if separated else True
        permit = None
        if item_running is False:
            status = "INACTIVE"
        elif registered is None or item_running is None or stamp is None:
            status = "UNKNOWN"
        elif not -60 <= now - stamp <= 120:
            status = "STALE"
        elif separated:
            permit = _verified_permit(run, stamp, now)
            if not permit or not registered.matches(permit):
                permit = None
                status = "UNKNOWN"
        elif registered.digest:
            # The earlier single-view format has no independently verified
            # route identity. Never attribute it to a new package.
            status = "UNKNOWN"
        observer = {}
        if item_running is True and not permit:
            try:
                observer = registry.observer_status(_folder(run), "live", now)
            except READ_ERRORS:
                pass
            if observer:
                status = "UNKNOWN"
        enabled = item_running is True and status not in ("PAUSED", "UNKNOWN", "STALE", "INACTIVE")
        if separated and "error" not in account:
            try:
                cadence = registered.cadence if registered and registered.cadence else BAR
                slot_start = now // cadence * cadence
                waiting = bool(permit and status == "INACTIVE" and slot_start <= stamp < slot_start + cadence)
                summary = _owner_funds(run, account, permit if enabled or waiting else None, now,
                                       slot_start if waiting else None)
                if enabled or waiting:
                    # A READY to BUSY transition can occur during a ledger read.
                    # Use the latest flags but require the exact same grant.
                    current_permit = _verified_permit(run, stamp, now)
                    if not current_permit or current_permit != dict(permit, _runtime=current_permit["_runtime"]):
                        raise ValueError("permit changed")
                    permit = current_permit
                if waiting:
                    enabled, status = True, "OFF_SESSION"
                funds[run] = summary
            except READ_ERRORS:
                if enabled:
                    enabled, status = False, "UNKNOWN"
                    error = error or "UNCONFIRMED_LEDGER"
        account["managed"] = enabled and status in ("LIVE_OK", "OFF_SESSION", "LATE_SKIP")
        account["lastPosition"] = None
        if not enabled:
            account["lastPosition"], account["position"] = account["position"], None
        if selected_item:
            error = account.get("error") or error
        item = dict(id="baseline", name=registered.name if registered else slot.engine_id,
                    version=slot.engine_id, run=run, archived=False, ready=registered is not None,
                    active=selected_item, enabled=enabled, sessions={}, account=account,
                    status=status, statusAt=stamp)
        if registered:
            params = permit.get("params") if enabled and permit and run in funds else None
            item.update(registered.projection(params))
            if registered.digest:
                # The historical series is keyed by the persistent route.
                item.update(historyScope="route", entryAuthorized=False, strategyState="UNKNOWN")
            if permit and permit["_runtime"]:
                item.update(permit["_runtime"])
                item["entryAuthorized"] = item["entryAuthorized"] and enabled and run in funds
                if not item["entryAuthorized"]:
                    account["managed"] = False
        item.update(observer)
        strategies.append(item)
    main = strategies[0] if current else None
    if main:
        account, status, stamp = main["account"], main["status"], main["statusAt"]
    else:
        # No combined NAV or synthesized aggregate position. Two same-side
        # positions are distinct records under different versioned run IDs.
        account, status, stamp = blank(), ("UNKNOWN" if uncertain else "INACTIVE"), None
        account.update(managed=False, lastPosition=None)
        if len(started) > 1:
            severity = ("UNKNOWN", "STALE", "BLOCKED", "PAUSED", "NO_DATA", "LATE_SKIP",
                        "LIVE_OK", "OFF_SESSION", "INACTIVE")
            status = next(name for name in severity if any(s["status"] == name for s in strategies))
            if all(type(s["statusAt"]) is int for s in strategies):
                stamp = min(s["statusAt"] for s in strategies)
    market, candles = dict(expected=0, quality="INACTIVE", symbolList=[], quotes=[], byMarket={},
                           symbols=None, bars=None, firstOpen=None, lastOpen=None), {}
    market_run = ROTATION if ROTATION in started else current
    if market_run:
        try:
            if market_run == ROTATION:
                market, candles = _rotation_market(start)
            else:
                market, points = _market(start)
                candles = {SYMBOL: points}
        except READ_ERRORS:
            market.update(expected=registry.BY_RUN[market_run].expected, quality="UNAVAILABLE")
            candles = {} if market_run == ROTATION else {SYMBOL: []}
            error = error or "MARKET_UNAVAILABLE"
    report = dict(asOf=now, timezone="Asia/Shanghai", slotStart=start, slotEnd=start + BAR,
                  mode="live", activeStrategy="baseline" if current else None, activeRun=selected,
                  activeRuns=started, strategyFunds=funds, strategies=strategies, timerActive=running,
                  enabled=any(item["enabled"] for item in strategies),
                  paused=running is False or (bool(started) and all(
                      item["status"] == "PAUSED" for item in strategies if item["active"])), pauseFile=None,
                  historyEnabled=any("error" not in item["account"] for item in strategies),
                  status=status, statusAt=stamp, error=error,
                  market=market, candles=candles, events=[], disk=None, legacy=None)
    for field in SUMMARY + ("position", "lastPosition", "equity", "managed"):
        report[field] = account[field]
    return report


def _put(host, token, query, body):
    if query not in ("", "&poll=1", "&answer=1") or not bound():
        raise ValueError("live report disabled")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    with closing(http.client.HTTPSConnection(host, timeout=8, context=context)) as conn:
        conn.set_debuglevel(0)
        conn.request("PUT", "/v1/view?env=live" + query, body, headers={
            "Content-Type": "application/json", "Authorization": "Bearer " + token})
        with conn.getresponse() as response:
            if response.status == 409 and query == "&answer=1":
                return {}
            if response.status != 200:
                raise RuntimeError("report rejected")
            raw = response.read(2049)
            if len(raw) > 2048 or response.length not in (0, None):
                raise ValueError("invalid reply")
            return _object(raw.decode("utf8"), 2048)


def _job(job):
    return (isinstance(job, dict) and job.get("run") in (RUN, ROTATION)
            and isinstance(job.get("id"), str) and re.fullmatch("[0-9a-f]{32}", job["id"])
            and type(job.get("before")) is int and 0 <= job["before"] < 10**12
            and type(job.get("until")) is int and time.time() < job["until"])


def push():
    if not bound():
        return
    host = HOST.read_text().strip()
    if not re.fullmatch(r"[a-z0-9-]{1,63}\.execute-api\.ap-southeast-2\.amazonaws\.com", host):
        raise ValueError("unexpected gateway")
    token = TOKEN.read_text().strip()
    if not re.fullmatch(r"[!-~]{13,93}", token):
        raise ValueError("invalid report token")
    end = time.monotonic() + 50
    report = collect()
    response = _put(host, token, "", encode(report))
    if not any(row["account"]["more"] for row in report["strategies"]):
        return
    while True:
        job = response.get("request")
        if _job(job) and any(row["run"] == job["run"] and row["account"]["more"]
                              for row in report["strategies"]):
            result = history(job["run"], job["before"])
            if _job(job):
                _put(host, token, "&answer=1", encode(dict(id=job["id"], result=result)))
        if time.monotonic() + 7 >= end or not bound():
            return
        time.sleep(7)
        response = _put(host, token, "&poll=1", b"{}")


if __name__ == "__main__":
    try:
        push()
    except Exception:
        print("Live report unavailable", file=sys.stderr)
        sys.exit(1)
