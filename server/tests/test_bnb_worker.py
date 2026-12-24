"""Installed-layout checks. Only synthetic credentials, clocks, market and exchange."""
import fcntl
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE / 'monitor'), str(HERE)]
import bnb_worker as worker
import bnb_paper
from test_bnb_session import M, T, SimBroker, command
from bnb_control import write, read


class WorkerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.state = base / 'state'
        self.credentials = base / 'credentials'
        self.state.mkdir()
        self.credentials.mkdir()
        self.target = self.state / 'ledger.json'
        self.request = self.credentials / 'request'
        registry = worker.registry
        root = base / 'strategy'
        self.path = root / registry.BNB.strategy_id
        if 'QP_TEST_BNB_ZIP' in os.environ:
            with ZipFile(os.environ['QP_TEST_BNB_ZIP']) as archive:
                self.assertFalse({'exchange.py', 'bnb_session.py', 'bnb_exchange.py'} & set(archive.namelist()))
                archive.extractall(self.path)
        else:
            shutil.copytree(HERE / 'strategy' / registry.BNB.strategy_id, self.path)
        def start(p):
            self.addCleanup(p.stop)
            return p.start()
        start(patch.dict(os.environ, STATE_DIRECTORY=str(self.state),
                         CREDENTIALS_DIRECTORY=str(self.credentials)))
        start(patch.object(worker, 'SERVER', base))
        start(patch.object(registry, 'ROOT', root))
        start(patch.object(worker.time, 'time', return_value=T))
        start(patch('http.client.HTTPSConnection', side_effect=AssertionError('network')))
        start(patch('market.bnb_public.urlopen', side_effect=AssertionError('network')))
        self.market = start(patch.object(worker, 'public_market', return_value=M))
        class DiskBroker(SimBroker):
            def _post(broker, kind):
                broker.marks.append(read(self.target))
                super()._post(kind)
        self.broker = DiskBroker()
        self.account = start(patch.object(worker.bnb_exchange, 'Binance', return_value=self.broker))
        self.events = start(patch.object(bnb_paper, 'events', return_value=[]))
        self.signal = start(patch.object(worker.signal, 'signal'))
        self.sleep = start(patch.object(worker.time, 'sleep', side_effect=lambda _: self.stop()))
        self.package = registry.bnb_registration()
        self.assertIsNotNone(self.package)
        self.job = dict(command('paper'), expires=T+60, dedicated=True,
                        strategy=self.package.strategy_id, strategyDigest=self.package.digest)
        write(self.request, self.job)

    def stop(self):
        self.signal.call_args.args[1]()

    def test_paper_no_private_access_or_cached_code(self):
        (self.path / '__init__.py').write_text('raise RuntimeError()')
        worker.serve('paper')
        self.account.assert_not_called()
        self.events.assert_called_once()
        book = read(self.target)
        self.assertEqual(book['strategyDigest'], self.package.digest)
        self.assertEqual(book['state'], 'running')
        self.assertGreater(float(book['quantity']), 0)
        self.assertFalse(any(k.startswith('_qp_account_') for k in sys.modules))
        with self.assertRaises(ValueError):
            worker.serve('paper')
        self.assertEqual(book, read(self.target))

    def test_live_offline_only(self):
        write(self.request, dict(self.job, mode='live'))
        write(self.credentials / 'binance', dict(apiKey='offline', secretKey='offline'))
        worker.serve('live')
        self.account.assert_called_once()
        self.events.assert_not_called()
        self.assertEqual(self.broker.posts[:2], ['buy','short'])
        self.assertEqual(read(self.target)['state'], 'running')
        with self.assertRaises(InterruptedError):
            self.account.call_args.kwargs['before_post']()

    def test_reject_before_key_or_book(self):
        for diff in (dict(strategyDigest='f'*64), dict(strategyDigest=None),
                     dict(strategy='rotation'), dict(expires=T), dict(expires=T+65),
                     dict(active=False), dict(dedicated=False), dict(mode='paper')):
            write(self.request, dict(dict(self.job, mode='live'), **diff))
            with self.assertRaises(ValueError):
                worker.serve('live')
            self.assertFalse(self.target.exists())
        self.account.assert_not_called()

    def test_unresolved_live_does_not_reset(self):
        old = dict(session='old', _ledger={'pending':{'kind':'short'}})
        write(self.target, old)
        write(self.request, dict(self.job, mode='live'))
        with self.assertRaises(ValueError):
            worker.serve('live')
        self.assertEqual(read(self.target), old)

    def test_lock(self):
        with (self.state/'lock').open('a') as guard:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                worker.serve('paper')
        self.assertFalse(self.target.exists())

    def test_changed_before_activation(self):
        (self.path / 'runner.py').write_text('raise AssertionError()')
        with self.assertRaises(ValueError):
            worker.serve('paper')
        self.assertFalse(self.target.exists())

    def test_changed_after_market_read(self):
        def change(_):
            (self.path / 'hedge.py').write_text('raise AssertionError()')
            return M
        self.market.side_effect = change
        write(self.request, dict(self.job, mode='live'))
        write(self.credentials / 'binance', dict(apiKey='offline', secretKey='offline'))
        with self.assertRaises(worker.bnb_session.CheckpointError):
            worker.serve('live')
        self.assertEqual(self.broker.posts, [])
        self.assertEqual(read(self.target)['state'], 'pending')

    def test_stop_during_data_read(self):
        self.events.side_effect = lambda _: self.stop()
        worker.serve('paper')
        self.market.assert_not_called()
        self.assertEqual(read(self.target), self.job)


if __name__ == '__main__':
    unittest.main()
