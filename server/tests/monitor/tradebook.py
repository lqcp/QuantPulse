"""Read a single HalfHourLab ledger in reverse order. No market or order access."""
import json
import math
import re

_TRADE = ('ENTER', 'EXIT', 'STOP')
_VALID = _TRADE + ('HOLD', 'FLAT', 'NO_PRINT')


def _dict(v):
    return v if isinstance(v, dict) else {}


def _num(*values):
    for n in values:
        if type(n) in (int, float) and -1e100 < n < 1e100:
            return n


def _time(*values):
    return next((v for v in values if type(v) is int and 0 <= v < 253402300800), None)


def _text(pattern, *values):
    return next((v for v in values if isinstance(v, str) and re.fullmatch(pattern, v)), None)


def _identity(fill, h=None):
    h = h or {}
    side = _num(fill.get('side'), h.get('side'))
    return (_text(r'[A-Za-z0-9_.:-]{1,128}', fill.get('tradeId'), h.get('tradeId')),
            _text(r'[A-Z0-9_]{1,48}', fill.get('symbol'), h.get('symbol')),
            int(side) if side in (-1, 1) else None)


def _combine(a, b):
    # Don't attribute an older trade to a newer close after malformed rows.
    if any(x is not None and y is not None and x != y for x,y in zip(a,b)):
        raise ValueError('trade mismatch')
    return tuple(x if x is not None else y for x,y in zip(a,b))


def _parse(raw):
    e = _dict(json.loads(raw))
    fills = e.get('fills', [])
    if not isinstance(fills, list) or len(fills) > 2:
        raise ValueError('invalid fills')
    by_action = {}
    for f in fills:
        action = _dict(f).get('action')
        if action not in _TRADE or action in by_action:
            raise ValueError('invalid fill')
        by_action[action] = f
    actions = e.get('actions') or list(by_action)
    if (not isinstance(actions, list) or not actions or any(a not in _VALID for a in actions)
            or len(set(actions)) != len(actions) or not by_action.keys() <= set(actions)
            or ('STOP' in actions and 'EXIT' in actions)
            or (len(actions) > 1 and ('HOLD' in actions or 'FLAT' in actions))):
        raise ValueError('inconsistent ledger row')
    ac = _dict(e.get('account'))
    return actions, by_action, ac, _dict(ac.get('holding'))


def _trade(t, f, h, identity, close, holds, first, last):
    tid, symbol, side = _combine(_identity(f, h), identity)
    opened = _time(f.get('t'), f.get('time'), h.get('entryT'), t)
    if not symbol or not side or opened is None:
        return None
    # The old 1x ledger stored pre-entry NAV as the new holding's notional.
    before = _num(f.get('navBefore'), h.get('entryNav'), h.get('notional'))
    ef = _num(f.get('fee'), h.get('entryFee'))
    after = close.get('navAfter')
    if close and (close['closed'] is None or close['closed'] < opened):
        return None
    xf = close.get('exitFee')
    net = after - before if before is not None and after is not None else None
    gross = math.fsum((net, ef, xf)) if None not in (net, ef, xf) else None
    pct = net / before * 100 if net is not None and before > 0 else None
    if pct is not None and not math.isfinite(pct):
        pct = None
    return dict(id=tid or f'legacy-{symbol}-{opened}', symbol=symbol, side=side,
                opened=opened, closed=close.get('closed'),
                entry=_num(f.get('price'), h.get('entryPrice'), h.get('opening')),
                exit=close.get('exit'), notional=_num(f.get('notional'),h.get('notional')),
                qty=_num(f.get('qty')), exitQty=close.get('exitQty'),
                exitNotional=close.get('exitNotional'), entryFee=ef, exitFee=xf,
                net=net, gross=gross, returnPct=pct, reason=close.get('reason'),
                navBefore=before, navAfter=after, holds=holds, firstHold=first, lastHold=last)


def iter_trades(db, run):
    """Yield newest first. Scope each id to run. Timestamps are UTC seconds.

    Net and gross are in NAV units. A HOLD resets the size for the next bar,
    so entry quantity times price change is not a valid round-trip P&L.
    Unreported legacy fills stay null. STOP time is the confirmation time.
    """
    if not isinstance(run, str) or not run:
        return
    missing = (None, None, None)
    identity = missing
    newest = True
    close = {}
    holds = 0
    first = last = None
    cursor = db.execute('SELECT t,event FROM ledger WHERE run=? ORDER BY t DESC', (run,))
    try:
        for t, raw in cursor:
            try:
                actions, fills, account, h = _parse(raw)
                if 'HOLD' in actions:
                    identity = _combine(identity, _identity(h))
                    first = t
                    if not holds:
                        last = t
                    holds += 1
                    continue
                # In reverse, consume the new entry before pairing the outgoing
                # trade in the same row (switch, reversal or stop + re-entry).
                entry = fills.get('ENTER', {})
                if 'ENTER' in actions and (newest or close):
                    trade = _trade(t, entry, h, identity, close, holds, first, last)
                    if trade:
                        yield trade
                newest = False
                close = {}
                holds = 0
                first = last = None
                identity = missing
                action = next((a for a in actions if a in ('EXIT','STOP')), None)
                if action:
                    f = fills.get(action, {})
                    identity = _identity(f)
                    # Round-trip NAV ends before the next entry fee is charged.
                    final = (_num(entry.get('navBefore'), h.get('entryNav'), h.get('notional'))
                             if 'ENTER' in actions else _num(account.get('nav')))
                    close = dict(closed=_time(f.get('t'), f.get('time'), t),
                                 exit=_num(f.get('price')), exitFee=_num(f.get('fee')),
                                 exitQty=_num(f.get('qty')), exitNotional=_num(f.get('notional')),
                                 navAfter=_num(f.get('navAfter'), final),
                                 reason=_text(r'[A-Za-z0-9_-]{1,48}', f.get('reason')) or action)
            except (TypeError, ValueError, OverflowError, RecursionError):
                # A broken boundary cannot safely link two otherwise valid rows.
                newest, close, holds, first, last, identity = False, {}, 0, None, None, missing
    finally:
        cursor.close()
