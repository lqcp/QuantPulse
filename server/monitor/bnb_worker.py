"""One phone-authorized, locked session for a registered account strategy."""
from contextlib import contextmanager
import fcntl
import importlib.util
import os
from pathlib import Path
import signal
import sys
import time

SERVER = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SERVER / 'monitor'), str(SERVER)]
from bnb_control import read, write
import strategy_registry as registry
from execution import bnb_session, bnb_exchange
from market.bnb_public import public_market


@contextmanager
def load_policy(package):
    """Run precisely the registered bytes. No package init, bytecode or path lookup.

    Only trusted Python code belongs here. This is an in-process interface.
    """
    name = '_qp_account_' + package.digest
    if name in sys.modules:
        raise RuntimeError('package already loaded')
    modules = {}
    try:
        root = importlib.util.module_from_spec(
            importlib.util.spec_from_loader(name, loader=None, is_package=True))
        modules[name] = sys.modules[name] = root
        for part, source in (('hedge', package.hedge_bytes), ('runner', package.runner_bytes)):
            key = name + '.' + part
            path = str(package.folder / (part + '.py'))
            spec = importlib.util.spec_from_file_location(key, path)
            module = importlib.util.module_from_spec(spec)
            modules[key] = sys.modules[key] = module
            setattr(root, part, module)
            exec(compile(source, path, 'exec', dont_inherit=True), module.__dict__)
        yield root.runner, root.hedge.Market
    finally:
        for key, module in modules.items():
            if sys.modules.get(key) is module:
                del sys.modules[key]


def serve(mode):
    if mode not in registry.BNB.session_modes:
        raise ValueError('mode')
    folder = Path(os.environ['STATE_DIRECTORY'])
    creds = Path(os.environ['CREDENTIALS_DIRECTORY'])
    stopping = False

    def stop(*args):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    with (folder / 'lock').open('a') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        request = read(creds / 'request')
        target = folder / 'ledger.json'
        old = read(target)
        now = time.time()
        if (request.get('mode') != mode or request.get('active') is not True
                or request.get('state') != 'pending' or request.get('dedicated') is not True
                or not request.get('session') or request['session'] == old.get('session')
                or type(request.get('expires')) is not int or not now < request['expires'] <= now + 61
                or (mode == 'live' and old.get('_ledger', {}).get('pending'))):
            raise ValueError('session')

        def authorize():
            package = registry.bnb_registration()
            if (not package or not package.matches(request)
                    or package.folder != SERVER / 'strategy' / registry.BNB.strategy_id):
                raise ValueError('strategy changed')
            if stopping:
                raise InterruptedError()
            return package

        def checkpoint(book):
            authorize()
            write(target, book)

        with load_policy(authorize()) as (policy, market_type):
            account = None
            if mode == 'live':
                key = read(creds / 'binance')
                account = bnb_exchange.Binance(key['apiKey'], key['secretKey'],
                                               dedicated=True, before_post=authorize)
            else:
                from bnb_paper import events, PaperDataError
            if time.time() >= request['expires']:
                raise ValueError('expired session')
            checkpoint(request)
            job = request
            while job['active'] and not stopping:
                authorize()
                delta = ()
                if mode == 'paper':
                    try:
                        delta = events(job)
                    except PaperDataError:
                        # A partial read must never advance the fee cursor.
                        time.sleep(5)
                        continue
                if stopping:
                    break
                job = bnb_session.tick(job, account, checkpoint, policy=policy,
                                       market_provider=lambda: public_market(market_type), events=delta)
                if not job['active']:
                    break
                for _ in range(15):
                    if stopping:
                        break
                    time.sleep(1)


if __name__ == '__main__':
    try:
        os.umask(0o077)
        if os.geteuid() == 0 or len(sys.argv) != 2:
            raise ValueError()
        serve(sys.argv[1])
    except Exception:
        # Do not put private account information or transport errors in journald.
        print('BNB session halted. Reconciliation required.', file=sys.stderr)
        sys.exit(1)
