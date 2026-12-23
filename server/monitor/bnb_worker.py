"""Invoked only by the two disabled-by-default BNB units after phone authorization."""
import fcntl
import os
from pathlib import Path
import signal
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bnb_control import read, write

def serve(mode):
    if mode not in ('live', 'paper'):
        raise ValueError('mode')
    folder = Path(os.environ['STATE_DIRECTORY'])
    creds = Path(os.environ['CREDENTIALS_DIRECTORY'])
    guard = (folder/'lock').open('a')
    fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    account = None
    job = read(creds/'request')
    target = folder/'ledger.json'
    old = read(target)
    if (job['mode'] != mode or job['active'] is not True or job['state']!='pending'
            or job['dedicated'] is not True or job['session'] == old.get('session')
            or not time.time() < job['expires'] <= time.time()+61
            or (mode=='live' and old.get('_ledger',{}).get('pending'))):
        raise ValueError('session')
    write(target, job)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'strategy'))
    from bnb_fee_hedge import runner, exchange
    if mode == 'live':
        key = read(creds/'binance')
        account = exchange.Binance(key['apiKey'], key['secretKey'], dedicated=True)
    else:
        from bnb_paper import events, PaperDataError
    stopping = False
    def stop(*args):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGTERM,stop)
    def checkpoint(book):
        if stopping:
            raise InterruptedError()
        write(target,book)
    while job['active'] and not stopping:
        delta = ()
        if mode=='paper':
            try:
                delta = events(job)
            except PaperDataError:
                # A partial read must never move the cursor or create a phantom fee.
                time.sleep(5)
                continue
        if stopping:
            break
        job = runner.tick(job, account, checkpoint, events=delta)
        if not job['active']:
            break
        for _ in range(15):
            if stopping:
                break
            time.sleep(1)

if __name__ == '__main__':
    try:
        os.umask(0o077)
        if os.geteuid()==0 or len(sys.argv)!=2:
            raise ValueError()
        serve(sys.argv[1])
    except Exception:
        # Do not put private account information or transport errors in journald.
        print('BNB session halted. Reconciliation required.', file=sys.stderr)
        sys.exit(1)
