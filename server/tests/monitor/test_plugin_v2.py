"""Offline end-to-end phone, package, approval and service-state checks for ABI 2."""
from contextlib import closing
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import unittest
from unittest.mock import patch

import control
import strategy_registry as registry
import test_control as fixtures


# Regression discovery also contains a frozen collect.py used by old clients.
spec = importlib.util.spec_from_file_location("current_collect", Path(control.__file__).with_name("collect.py"))
collector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collector)


class Plugin(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.Offline.setUpClass()

    def setUp(self):
        f = self.f = fixtures.Offline()
        self.addCleanup(f.doCleanups)
        f.mock(control.pgstore, "PG", new=False)
        f.setUp()
        root = f.root / "strategy"
        for slot in registry.SLOTS:
            folder = root / slot.plugin
            folder.mkdir(parents=True)
            shutil.copyfile(Path(control.__file__).resolve().parent.parent / "strategy" / slot.plugin /
                            "manifest.json", folder / "manifest.json")
        f.mock(registry, "ROOT", new=root)
        self.manifest = root / registry.POOL.plugin / "manifest.json"
        self.doc = dict(abi=2, strategy_id="alpha-next_2", engine_id=registry.POOL.engine_id,
                        version="2.0.3", name="离线计算", cadence_sec=37)
        self.manifest.write_bytes(control.encode(self.doc))
        self.binary = self.manifest.parent / "worker-live"
        self.demo = self.manifest.parent / "worker-demo"
        for worker in (self.binary, self.demo):
            worker.write_text("offline " + worker.name)
            worker.chmod(0o700)
        self.flags = dict(strategyState="READY", entryAuthorized=True)
        self.package = registry.load(registry.POOL)
        self.pin = dict(strategy=self.package.strategy_id, route=registry.POOL.strategy_id,
                        plugin=self.package.digest)
        self.start = dict(self.pin, risk=dict(stop=22, usage=75), params=None)
        f.manager.side_effect = self.service

    def service(self, *args, **kwargs):
        f = self.f
        result = f.systemd(*args, **kwargs)
        if args[0] == "enable":
            env = next(name for name, unit in control.UNITS.items() if args[-1] == unit)
            folder = f.worker.dirs[env]
            run = json.loads((folder / "RUN.json").read_bytes())
            if "plugin" in run:
                path = folder / "health.json"
                health = json.loads(path.read_bytes())
                health["plugin"] = run["plugin"]
                health.update(self.flags)
                path.write_bytes(control.encode(health))
                if env != "paper":
                    f.ledger(run, env=env, activation={k:run[k] for k in ("id", "issuedAt", "plugin", "params")})
        return result

    def test_identity_and_risk_have_closed_schemas(self):
        raw = self.manifest.read_bytes()
        digest = hashlib.sha256(raw + b"\0" + self.binary.read_bytes()).hexdigest()
        self.assertEqual(self.package.binding, dict(id=self.doc["strategy_id"], cadence=37,
                                                   version=self.doc["version"], digest=digest))
        self.assertNotEqual(registry.load(registry.POOL, "demo").digest, digest)
        self.assertIsNone(registry.registration(registry.SINGLE, "demo"))
        self.assertIsNone(registry.registration(registry.POOL, "../worker-live"))
        self.manifest.write_bytes(raw + b"\n")
        self.assertNotEqual(registry.load(registry.POOL).digest, digest)
        for change in (dict(strategy_id="a"*49), dict(strategy_id="3x"), dict(strategy_id="a/b"),
                       dict(strategy_id="X"), dict(strategy_id=None), dict(cadence_sec=True),
                       dict(cadence_sec=1.0), dict(cadence_sec=0), dict(cadence_sec=86401),
                       dict(name="<html>"), dict(version="版本"), dict(engine_id="ZHIPUUSDT"),
                       dict(unit="other.service"), dict(command="worker-live"), dict(limits={}),
                       dict(schedule=None), dict(abi=2.0)):
            with self.subTest(change=change):
                self.manifest.write_bytes(control.encode(dict(self.doc, **change)))
                self.assertIsNone(registry.registration(registry.POOL))
        self.manifest.write_bytes(b'{"abi":2,' + raw[1:])
        self.assertIsNone(registry.registration(registry.POOL))
        self.manifest.write_bytes(control.encode(dict(self.doc, strategy_id="a"*48, cadence_sec=86400)))
        self.assertEqual(registry.load(registry.POOL).cadence, 86400)

    def test_broken_binary_blocks_only_its_own_route(self):
        for mode in (0o644, 0o777, 0o775, 0o4755, 0o2755):
            with self.subTest(mode=oct(mode)):
                self.binary.chmod(mode)
                self.assertIsNone(registry.registration(registry.POOL))
        self.binary.chmod(0o755)
        for length in (0, 64 * 1024 * 1024 + 1):
            with self.binary.open("wb") as out:
                out.truncate(length)
            self.assertIsNone(registry.registration(registry.POOL))
        self.binary.unlink()
        self.binary.symlink_to(self.demo)
        status = self.f.worker.status()
        self.assertEqual(status["blockedRoutes"], ["live/rotate236"])
        self.assertEqual([x["env"] for x in status["plugins"]], ["paper"])
        self.assertTrue(registry.registration(registry.SINGLE))

    def test_atomic_replacement_same_size_version_and_mtime_changes_approval(self):
        original = self.binary.stat()
        before = self.package.digest
        replacement = self.manifest.parent / "replacement"
        replacement.write_bytes(b"x" * original.st_size)
        replacement.chmod(0o700)
        os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
        replacement.replace(self.binary)
        self.assertNotEqual(registry.load(registry.POOL).digest, before)

    def test_maximum_ids_and_precision_fit_the_existing_phone_envelope(self):
        self.manifest.write_bytes(control.encode(dict(self.doc, strategy_id="a"*48, version="v"*64)))
        package = registry.load(registry.POOL)
        job = self.f.job("start", strategy=package.strategy_id, route="rotate236", plugin=package.digest,
                         cap="99999999.99999999", risk=dict(stop=100, usage=100), params=None)
        cmd = control.unseal(self.f.private, job)
        self.assertLessEqual(len(control.encode(cmd)), 446)
        self.assertEqual(cmd["strategy"], package.strategy_id)

    def test_start_budget_and_stop_use_the_route(self):
        f = self.f
        f.send(f.job("bind"))
        job = f.job("start", **self.start)
        status = f.send(job)
        self.assertTrue(status["liveRunning"] and status["ready"])
        f.check.assert_called_with(fixtures.API, fixtures.SECRET, binding=False, strategy="rotate236")
        self.assertEqual(f.actions, [("rotation", "enable")])
        item = next(x for x in status["plugins"] if x["env"] == "live")
        self.assertEqual(item["strategyId"], self.package.strategy_id)
        self.assertEqual(item["strategyRoute"], "rotate236")
        self.assertEqual(item["pluginDigest"], self.package.digest)
        self.assertEqual(item["strategyState"], "READY")
        self.assertTrue(item["running"] and item["entryAuthorized"])
        self.assertNotIn("parameterLimits", item)
        self.assertNotIn("activationId", item)
        path = f.rotation / "RUN.json"
        run = json.loads(path.read_bytes())
        self.assertEqual(run["plugin"], self.package.binding)
        self.assertEqual(run["params"], dict(fixtures.BASE_PARAMS, **self.start["risk"]))
        self.assertEqual(run["symbol"], registry.POOL.engine_id)
        f.send(f.job("budget", cap="21", **self.pin))
        self.assertEqual(json.loads(path.read_bytes()), dict(run, notional="21"))
        f.send(job)  # Redelivery never resets the budget or starts a second unit.
        self.assertEqual(f.actions, [("rotation", "enable")])
        self.binary.unlink()
        self.assertFalse(f.worker.status()["ready"])
        stopped = f.send(f.job("stop", route="rotate236"))
        self.assertFalse(stopped["liveRunning"] or path.exists())
        self.assertEqual(stopped["blockedRoutes"], ["live/rotate236"])

    def test_route_cannot_be_selected_by_plugin_id_or_legacy_confirmation(self):
        f = self.f
        f.send(f.job("bind"))
        f.send(f.job("start", strategy="rotate236"), "invalid_request")
        f.send(f.job("start", **self.start, proof="f"*64), "wrong_device")
        for change in (dict(route="zhipu"), dict(route="../rotation"), dict(plugin="0"*64),
                       dict(strategy="rotate236"), dict(isolated=False), dict(hedge=1),
                       dict(risk=None), dict(risk={"stop":10}), dict(risk=dict(stop=True,usage=30)),
                       dict(risk=dict(stop=25,usage=0)), dict(risk=dict(stop=101,usage=100)),
                       dict(risk=dict(stop=25,usage=10,days=60)), dict(params={}), dict(schedule="x")):
            with self.subTest(change=change):
                f.send(f.job("start", **dict(self.start, **change)), "invalid_request")
        self.manifest.write_bytes(control.encode(dict(self.doc, strategy_id="rotate236")))
        f.send(f.job("start", strategy="rotate236"), "invalid_request")
        self.assertFalse((f.rotation / "RUN.json").exists())
        self.assertFalse(f.actions)

    def test_deployment_during_preflight_cannot_be_approved(self):
        f = self.f
        f.send(f.job("bind"))
        def replace_worker(*args, **kwargs):
            self.binary.write_bytes(b"new release with identical metadata")
            return "ok", "21.2"
        f.check.side_effect = replace_worker
        f.send(f.job("start", **self.start), "not_ready")
        self.assertFalse((f.rotation / "RUN.json").exists())
        self.assertFalse(f.actions)

    def test_same_plugin_id_on_distinct_routes_does_not_merge_accounts(self):
        f = self.f
        single = registry.ROOT / registry.SINGLE.plugin
        (single / "manifest.json").write_bytes(control.encode(dict(self.doc, engine_id=registry.SINGLE.engine_id)))
        shutil.copy(self.binary, single / "worker-live")
        peer = registry.load(registry.SINGLE)
        self.assertEqual(peer.strategy_id, self.package.strategy_id)
        self.assertNotEqual(peer.digest, self.package.digest)
        f.send(f.job("bind"))
        f.send(f.job("start", **dict(self.start, route="zhipu")), "invalid_request")
        f.send(f.job("start", **dict(self.start, cap="10")))
        args = dict(self.start, cap="11", route="zhipu", plugin=peer.digest)
        status = f.send(f.job("start", **args))
        self.assertTrue(status["ready"])
        self.assertEqual(status["cap"], "21")
        self.assertEqual(f.actions, [("rotation", "enable"), ("live", "enable")])
        self.assertEqual(f.worker.live_run()["plugin"], peer.binding)
        self.assertEqual(f.worker.live_run("rotation")["plugin"], self.package.binding)
        status = f.send(f.job("stop", route="rotate236"))
        self.assertEqual(status["cap"], "11")
        self.assertTrue((f.live / "RUN.json").is_file())
        self.assertFalse((f.rotation / "RUN.json").exists())
        f.send(f.job("stop"))
        self.assertFalse((f.live / "RUN.json").exists())

    def test_changed_ledger_or_package_cannot_inherit_budget(self):
        f = self.f
        f.send(f.job("bind"))
        f.send(f.job("start", **self.start))
        path = f.rotation / "RUN.json"
        original = path.read_bytes()
        f.ledger(env="rotation")  # Same activation ID and params but no plugin.
        invalid = f.send(f.job("budget", **self.pin), "not_ready")
        self.assertFalse(invalid["ready"])
        self.assertFalse(next(x for x in invalid["plugins"] if x["env"] == "live")["entryAuthorized"])
        self.binary.write_bytes(b"a replacement at the same version")
        new = registry.load(registry.POOL)
        self.assertNotEqual(new.digest, self.package.digest)
        f.send(f.job("budget", **self.pin), "invalid_request")
        status = f.send(f.job("budget", **dict(self.pin, plugin=new.digest)), "not_ready")
        item = next(x for x in status["plugins"] if x["env"] == "live")
        self.assertFalse(item["entryAuthorized"] or status["ready"])
        self.assertTrue(item["running"])
        self.assertEqual(item["strategyState"], "UNKNOWN")
        self.assertEqual(path.read_bytes(), original)
        f.send(f.job("stop", strategy="rotate236"))
        self.assertFalse(path.exists())

    def test_failed_handshake_rolls_back_approval(self):
        f = self.f
        f.send(f.job("bind"))
        self.flags["plugin"] = dict(self.package.binding, digest="0"*64)
        f.send(f.job("start", **self.start), "service_failed")
        self.assertFalse((f.rotation / "RUN.json").exists())
        self.assertEqual(f.actions, [("rotation","enable"), ("rotation","disable")])

    def test_read_only_observer_without_an_activation(self):
        f = self.f
        data = dict(strategyState="OBSERVING", state="READ_ONLY", venue="demo", controlVersion=6,
                    entryAuthorized=False, at=f.now*1000, observation=dict(private="never publish me"))
        path = f.demo / "health.json"
        path.write_bytes(control.encode(data))
        status = f.worker.status()
        self.assertNotIn("never publish me", json.dumps(status))
        paper = next(x for x in status["plugins"] if x["env"] == "paper")
        self.assertEqual(paper["strategyState"], "OBSERVING")
        self.assertFalse(paper["entryAuthorized"])
        with patch.object(collector, "timer", return_value=True):
            snapshot = dict(strategies=[], asOf=f.now)
            collector.show_demo(snapshot, f.demo)
            item = snapshot["strategies"][0]
            self.assertEqual(item["strategyState"], "OBSERVING")
            self.assertFalse(item["entryAuthorized"] or item["enabled"])
            self.assertNotIn("never publish me", json.dumps(item))
        f.advance(21)
        self.assertFalse(registry.observer_status(f.demo, "demo", f.now))
        self.assertFalse(f.send(f.job("stop", "paper"))["paperRunning"])

    def test_stuck_exit_reports_only_its_route_for_the_current_session(self):
        f = self.f
        f.send(f.job("bind"))
        f.send(f.job("start", **self.start))
        path = f.rotation / "health.json"
        record = dict(json.loads(path.read_bytes()), exitReview=True, position=True,
                      exitAlert={"order": "local-only"}, entryAuthorized=False)
        path.write_bytes(control.encode(record))
        status = f.worker.status()
        self.assertEqual(status["exitReviewRoutes"], ["live/rotate236"])
        self.assertFalse(status["ready"])
        self.assertNotIn("local-only", json.dumps(status))
        path.write_bytes(control.encode(dict(record, activationId="not-this-session")))
        self.assertNotIn("exitReviewRoutes", f.worker.status())

    def test_fault_or_observation_never_looks_authorized(self):
        f = self.f
        f.send(f.job("bind"))
        f.send(f.job("start", **self.start))
        health = f.rotation / "health.json"
        original = json.loads(health.read_bytes())
        for state in ("FAULT", "OBSERVING", "DETACHED", "REVOKED", "STARTING", ["READY"]):
            with self.subTest(state=state):
                health.write_bytes(control.encode(dict(original, strategyState=state)))
                status = f.worker.status()
                item = next(x for x in status["plugins"] if x["env"] == "live")
                self.assertFalse(item["entryAuthorized"] or status["ready"])
        health.write_bytes(control.encode(dict(original, entryAuthorized=1)))
        self.assertFalse(next(x for x in f.worker.status()["plugins"] if x["env"] == "live")["entryAuthorized"])
        health.write_bytes(control.encode(original))
        f.advance(21)
        f.send(f.job("budget", **self.pin), "not_ready")
        f.send(f.job("stop", route="rotate236"))

    def test_demo_uses_demo_hash_and_hides_stale_projection(self):
        f = self.f
        f.send(f.job("stop", "paper"))
        demo = registry.load(registry.POOL, "demo")
        f.send(f.job("start", "paper"), "invalid_request")
        f.send(f.job("start", "paper", strategy=demo.strategy_id, plugin=self.package.digest), "invalid_request")
        status = f.send(f.job("start", "paper", strategy=demo.strategy_id, plugin=demo.digest))
        self.assertTrue(next(x for x in status["plugins"] if x["env"] == "paper")["entryAuthorized"])
        run = json.loads((f.demo / "RUN.json").read_bytes())
        self.assertEqual(run["plugin"], demo.binding)
        self.assertNotIn("params", run)
        with closing(sqlite3.connect(f.demo / "view.db")) as db, db:
            db.execute("CREATE TABLE public_view(id INTEGER PRIMARY KEY, data TEXT)")
            db.execute("CREATE TABLE trades(opened INTEGER, data TEXT)")
            view = dict(run=collector.DEMO_RUN, account={}, status="OFF_SESSION", statusAt=f.now)
            db.execute("INSERT INTO public_view VALUES (1,?)", (json.dumps(view),))
        snapshot = dict(strategies=[], asOf=f.now)
        with patch.object(collector, "timer", return_value=True):
            collector.show_demo(snapshot, f.demo)
            item = snapshot["strategies"][0]
            self.assertEqual(item["pluginDigest"], demo.digest)
            self.assertTrue(item["entryAuthorized"])
            self.demo.write_bytes(b"a replacement demo worker")
            collector.show_demo(snapshot, f.demo)
            item = snapshot["strategies"][0]
            self.assertFalse(item["entryAuthorized"] or item["enabled"])
        self.manifest.unlink()
        self.assertFalse(f.send(f.job("stop", "paper"))["paperRunning"])
