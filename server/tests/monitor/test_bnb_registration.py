"""Account package registration and one-shot authorization, entirely offline."""
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bnb_control as bridge
import strategy_registry as registry


class AccountPackage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.state = root / "half-hour-control"
        self.state.mkdir()
        self.tree = root / "strategy"
        self.folder = self.tree / registry.BNB.strategy_id
        self.folder.mkdir(parents=True)
        self.paths = [self.folder / name for name in ("manifest.json", "runner.py", "hedge.py")]
        source = Path(registry.__file__).resolve().parents[1] / "strategy" / self.folder.name
        for path in self.paths:
            shutil.copyfile(source / path.name, path)
        override = patch.object(registry, "ROOT", self.tree)
        override.start()
        self.addCleanup(override.stop)
        unit = patch.object(bridge, "unit", return_value="inactive")
        self.unit = unit.start()
        self.addCleanup(unit.stop)

    def test_production_ownership_is_independent_of_reader_uid(self):
        info = SimpleNamespace(st_uid=0, st_mode=0o40755, st_dev=1, st_ino=1,
                               st_size=4096, st_ctime_ns=1, st_mtime_ns=1)
        with patch.object(registry, "ROOT", registry._INSTALLED_ROOT), \
                patch.object(registry.os, "geteuid", return_value=9001), \
                patch.object(Path, "lstat", return_value=info):
            for plugin in ("zhipu", "rotation", "bnb_fee_hedge"):
                folder = registry.ROOT / plugin
                info.st_uid = 0
                self.assertEqual(registry._trusted_tree(folder)[0], 0)
                info.st_uid = 9001
                with self.assertRaises(ValueError):
                    registry._trusted_tree(folder)

    def test_catalog_reserves_account_identity(self):
        self.assertIs(registry.CATALOG["bnb_fee_hedge"], registry.BNB)
        self.assertEqual(set(registry.BY_ID), {"zhipu", "rotate236"})
        self.assertEqual(registry.BNB.modes, ("preview", "paper", "live"))
        self.assertEqual(set(bridge.UNITS), {"paper", "live"})
        self.assertIsNone(registry.registration(registry.BNB, "demo"))
        for mode in registry.BNB.modes:
            self.assertEqual(registry.registration(registry.BNB, mode), registry.bnb_registration())
        for slot in registry.SLOTS:
            folder = self.tree / slot.plugin
            folder.mkdir()
            doc = dict(abi=2, engine_id=slot.engine_id, version="v1", name="Fixture",
                       strategy_id="bnb_fee_hedge", cadence_sec=60)
            manifest = folder / "manifest.json"
            worker = folder / "worker-live"
            worker.write_bytes(b"offline")
            worker.chmod(0o700)
            manifest.write_text(json.dumps(doc))
            self.assertIsNone(registry.registration(slot))
            manifest.write_text(json.dumps(dict(doc, strategy_id="other")))
            self.assertIsNotNone(registry.registration(slot))

    def test_manifest_and_both_sources_are_pinned_byte_for_byte(self):
        package = registry.bnb_registration()
        raw = [path.read_bytes() for path in self.paths]
        self.assertEqual(package.digest, hashlib.sha256(b"\0".join(raw)).hexdigest())
        self.assertEqual(package.folder, self.folder.resolve())
        self.assertEqual((package.runner_bytes, package.hedge_bytes), tuple(raw[1:]))
        self.assertNotIn("runner_bytes", repr(package))
        request = dict(strategy=package.strategy_id, strategyDigest=package.digest, mode="live")
        self.assertTrue(package.matches(request))
        self.assertFalse(package.matches(dict(request, mode="preview")))
        self.assertFalse(package.matches(dict(request, strategy="zhipu")))
        for path, original in zip(self.paths, raw):
            path.write_bytes(original + b"\n")
            self.assertFalse(registry.bnb_registration().matches(request))
            path.write_bytes(original)

    def test_no_expanded_scope_or_old_execution_entrypoint(self):
        manifest = self.paths[0]
        raw = manifest.read_bytes()
        doc = json.loads(raw)
        for change in (dict(strategy_id="rotate236"), dict(scope="symbol"), dict(symbol="ETHUSDT"),
                       dict(kind="other"), dict(entrypoint="../runner.py"), dict(version="2.0.0"),
                       dict(modes=["live"]), dict(autoStart=0), dict(autoStart=True), dict(live=1),
                       dict(params={}), dict(rules=dict(doc["rules"], leverage=True)), dict(unit="x")):
            with self.subTest(change=change):
                manifest.write_text(json.dumps(dict(doc, **change)))
                self.assertIsNone(registry.bnb_registration())
        for damaged in (b'{"live":true,' + raw[1:], b"x"*4097, b"\xff", b"[[]]"):
            manifest.write_bytes(damaged)
            self.assertIsNone(registry.bnb_registration())

    def test_untrusted_tree_and_linked_sources_fail_closed(self):
        for path in [self.tree, self.folder] + self.paths:
            mode = path.stat().st_mode
            path.chmod(mode | 0o020)
            self.assertIsNone(registry.bnb_registration())
            path.chmod(mode)
            saved = path.with_suffix(".saved")
            path.rename(saved)
            path.symlink_to(saved)
            self.assertIsNone(registry.bnb_registration())
            path.unlink()
            saved.rename(path)
        for path in self.paths[1:]:
            original = path.read_bytes()
            for damaged in (b"", b"\0", b"x" * 262145):
                path.write_bytes(damaged)
                self.assertIsNone(registry.bnb_registration())
            path.write_bytes(original)
        self.assertIsNotNone(registry.bnb_registration())

    def command(self, mode):
        package = registry.bnb_registration()
        now = int(time.time())
        return dict(id="0" * 32, ts=now, until=now + 30, env=mode, strategy=package.strategy_id,
                    strategyDigest=package.digest, dedicated=True, rounds=5, cap="15.00",
                    proof="never-persist-this")

    def test_request_is_scoped_and_stop_survives_package_removal(self):
        for mode in ("live", "paper"):
            command = self.command(mode)
            bridge.start(self.state, mode, command)
            self.unit.assert_called_with(mode, "start")
            request = bridge.read(self.state / ("bnb-" + mode + ".json"))
            self.assertTrue(registry.bnb_registration().matches(request))
            self.assertEqual(request["expires"], command["until"])
            self.assertNotIn("proof", request)
            self.assertEqual(bridge.ledger(self.state, mode),
                             self.state.parent / ("qp-bnb-" + mode) / "ledger.json")
            self.assertEqual(bridge.reserved(self.state), 15)
            with self.assertRaisesRegex(RuntimeError, "already active"):
                bridge.start(self.state, mode, dict(command, id="1" * 32))
        self.paths[1].unlink()
        for mode in ("paper", "live"):
            bridge.stop(self.state, mode)
            self.assertFalse(bridge.read(bridge.request(self.state, mode))["active"])
        self.assertEqual(bridge.reserved(self.state), 0)

    def test_expiry_and_stop_failure_cannot_leak_or_release_an_allocation(self):
        command = self.command("live")
        with self.assertRaisesRegex(ValueError, "expired"):
            bridge.start(self.state, "live", dict(command, until=command["ts"]))
        self.assertFalse(bridge.request(self.state, "live").exists())
        bridge.start(self.state, "live", command)
        self.unit.side_effect = OSError("unavailable")
        with self.assertRaises(OSError):
            bridge.stop(self.state, "live")
        self.assertEqual(bridge.reserved(self.state), 15)

    def test_stale_authorization_replay_and_pending_ledger_are_rejected(self):
        command = self.command("live")
        ledger = bridge.ledger(self.state, "live")
        ledger.parent.mkdir()
        bridge.write(ledger, dict(_ledger=dict(pending={"side": "test"})))
        with self.assertRaisesRegex(RuntimeError, "unreconciled"):
            bridge.start(self.state, "live", command)
        bridge.write(ledger, dict(session=command["id"]))
        with self.assertRaisesRegex(RuntimeError, "replayed"):
            bridge.start(self.state, "live", command)
        ledger.unlink()
        self.paths[2].write_bytes(self.paths[2].read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "strategy changed"):
            bridge.start(self.state, "live", command)
        self.assertFalse(bridge.request(self.state, "live").exists())
        self.assertNotIn(("live", "start"), [call.args for call in self.unit.call_args_list])
