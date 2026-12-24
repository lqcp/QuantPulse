"""One explicit, non-restartable systemd session per wallet. No order APIs here."""
from decimal import Decimal, ROUND_DOWN
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time

import strategy_registry as registry

UNITS = {m: 'qp-bnb-'+m+'.service' for m in registry.BNB.session_modes}

def installed(mode):
    return (Path('/etc/systemd/system') / UNITS[mode]).is_file()

def enabled():
    return all(installed(mode) for mode in UNITS)

def can_stop(directory, mode):
    # A partially installed release can leave a running unit or durable
    # request behind. Never depend on the other wallet or the strategy files.
    return installed(mode) or os.path.lexists(request(directory, mode))

def write(path, obj):
    raw = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(raw) > 2000000:
        raise ValueError('ledger size')
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.writing-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)

def read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2000000 or info.st_nlink != 1:
            raise ValueError('invalid ledger')
        data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError('invalid document')
        return data

def unit(mode, action):
    args = ['show', '--property=ActiveState', '--value'] if action == 'state' else [action]
    return subprocess.run(['/usr/bin/systemctl', *args, UNITS[mode]], check=True,
                          timeout=25, capture_output=True, text=True).stdout.strip()

def running(mode):
    return unit(mode, 'state') not in ('inactive', 'failed')

def request(directory, mode):
    return directory / ('bnb-' + mode + '.json')

def ledger(directory, mode):
    return directory.parent / ('qp-bnb-' + mode) / 'ledger.json'

def reserved(directory):
    cmd = read(request(directory,'live'))
    return Decimal(cmd['budget']) if cmd.get('active') else Decimal(0)

def start(directory, mode, command):
    if mode not in UNITS or command.get('env') != mode or command.get('dedicated') is not True:
        raise ValueError('invalid session')
    path = request(directory, mode)
    if running(mode) or read(path).get('active'):
        raise RuntimeError('already active')
    old = read(ledger(directory, mode))
    if old.get('session') == command['id']:
        raise RuntimeError('replayed session')
    if mode == 'live' and old.get('_ledger', {}).get('pending'):
        raise RuntimeError('unreconciled transaction')
    state = dict(session=command['id'], mode=mode, state='pending', active=True,
                 strategy=command['strategy'], strategyDigest=command['strategyDigest'],
                 budget=command['cap'], rounds=command['rounds'], dedicated=True,
                 expires=min(int(time.time())+60, command['ts']+90, command['until']))
    registered = registry.bnb_registration()
    if not registered or not registered.matches(state):
        raise ValueError('strategy changed')
    if time.time() >= state['expires']:
        raise ValueError('expired session')
    write(path, state)
    # A start timeout is ambiguous. Keep the reservation until explicit stop.
    unit(mode,'start')

def stop(directory, mode):
    path = request(directory, mode)
    cmd = read(path)
    if not cmd and not running(mode):
        return
    unit(mode, 'stop')
    if running(mode):
        raise RuntimeError('stop pending')
    write(path, dict(cmd, active=False, state='stopped'))

def number(v):
    x = Decimal(str(v)).quantize(Decimal('0.00000001'), rounding=ROUND_DOWN)
    if not 0 <= x < 10**16:
        raise ValueError('amount')
    return format(x, 'f').rstrip('0').rstrip('.') or '0'

def status(directory, mode, ready):
    out = dict(mode=mode, state='stopped', active=False, ready=ready, reason='',
               budget='0', rounds=0, remaining='0', quantity='0')
    try:
        cmd = read(request(directory, mode))
        if cmd.get('active'):
            # Keep the stop action available even if the worker ledger or
            # service state is unreadable. Only stop() releases this budget.
            out.update(budget=cmd['budget'], rounds=cmd['rounds'])
            book = read(ledger(directory, mode))
            if book.get('session') != cmd['session']:
                book = cmd
            alive = running(mode)
            active = alive and book['active'] is True
            phase = book['state'] if active else 'paused'
            if phase not in ('paused','running','pending','blocked'):
                raise ValueError('phase')
            reason = book.get('reason','') or ('' if active else '运行已中断，请核对账户后停止本次任务。')
            out.update(state=phase, active=active,
                       remaining=number(book.get('remaining',cmd['budget'])),
                       quantity=number(book.get('quantity','0')),
                       reason=''.join(c for c in reason if c.isprintable())[:70])
    except Exception:
        out.update(state='blocked', ready=False, reason='账本不可用，请检查服务。')
    return json.dumps(out, ensure_ascii=False, separators=(',',':'))
