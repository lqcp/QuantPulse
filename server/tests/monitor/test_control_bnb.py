"""Offline BNB bridge. Real envelopes and receipts, no services, network or exchange."""
from decimal import Decimal
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import control
import test_control as fixtures


STRATEGY = "bnb_fee_hedge"


class BnbSessionStatus(unittest.TestCase):
    def test_unreadable_worker_keeps_stop_available(self):
        b = control.bnb_control
        cmd = dict(active=True, session="a1"*16, budget="15.00", rounds=48)
        for mode in ("live", "paper"):
            for ledger in (ValueError("invalid ledger"), {}):
                with self.subTest(mode=mode, ledger=ledger), \
                        patch.object(b, "read", side_effect=[cmd, ledger]), \
                        patch.object(b, "running", side_effect=OSError("unreachable")):
                    status = json.loads(b.status(Path("fixture"), mode, True))
                    self.assertEqual(status["state"], "blocked")
                    self.assertFalse(status["ready"])
                    self.assertFalse(status["active"])
                    self.assertEqual(status["budget"], cmd["budget"])
                    self.assertEqual(status["rounds"], cmd["rounds"])
                    self.assertEqual(status["remaining"], "0")


class BnbController(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.Offline.setUpClass()

    def setUp(self):
        # Compose the existing fixture without discovering all its tests twice.
        f = self.f = fixtures.Offline()
        self.addCleanup(f.doCleanups)
        f.mock(control.pgstore, "PG", new=False)
        f.mock(control.registry, "ROOT", new=Path(control.__file__).resolve().parent.parent / "strategy")
        f.setUp()
        self.active = {}
        self.enabled = f.mock(control.bnb_control, "enabled", return_value=True)
        self.start = f.mock(control.bnb_control, "start", side_effect=self._start)
        self.stop = f.mock(control.bnb_control, "stop", side_effect=self._stop)
        self.status = f.mock(control.bnb_control, "status", side_effect=self._status)
        self.reserved = f.mock(control.bnb_control, "reserved", return_value=Decimal("0"))

    def _start(self, directory, env, cmd):
        self.active[env] = dict(cmd)
        if env == "live":
            self.reserved.return_value = Decimal(cmd["cap"])

    def _stop(self, directory, env):
        self.active.pop(env, None)
        if env == "live":
            self.reserved.return_value = Decimal("0")

    def _status(self, directory, env, ready):
        cmd = self.active.get(env, {})
        data = dict(mode=env, state="running" if cmd else "stopped", active=bool(cmd),
                    ready=bool(ready), reason="", budget=cmd.get("cap", "0"),
                    rounds=cmd.get("rounds", 0), remaining="0", quantity="0")
        return json.dumps(data, separators=(",", ":"))

    def command(self, op="start", env="live", **overrides):
        fields = {"strategy": STRATEGY}
        if op == "start":
            fields.update(cap="15.00", rounds=48, dedicated=True)
        fields.update(overrides)
        return self.f.job("bnb_" + op, env, **fields)

    def no_side_effects(self):
        self.start.assert_not_called()
        self.stop.assert_not_called()
        self.assertEqual(self.f.actions, [])
        self.assertEqual(self.active, {})

    def test_live_requires_bound_owner_for_both_operations(self):
        for op in ("start", "stop"):
            self.f.send(self.command(op), "not_bound")
        self.f.send(self.f.job("bind"))
        self.f.check.reset_mock()
        for op in ("start", "stop"):
            self.f.send(self.command(op, proof="b" * 64), "wrong_device")
            self.f.send(self.command(op, proof="bad"), "invalid_request")
        self.f.check.assert_not_called()
        self.no_side_effects()

    def test_strict_command_fields(self):
        self.f.send(self.f.job("bind"))
        self.f.check.reset_mock()
        for env in ("paper", "live"):
            for cap in ("0", "-1", "0.00", "01", "1.", "15.001", "1e2", "100000000",
                        "", " 15", 15, True, None):
                with self.subTest(env=env, cap=cap):
                    self.f.send(self.command(env=env, cap=cap), "invalid_cap")
            for key, values in (
                    ("rounds", (0, 49, -1, True, "1", 1.0, None)),
                    ("dedicated", (False, 1, "true", None)),
                    ("strategy", (None, "rotate236", "", "zhipu")),
                    ("strategyDigest", ("0" * 64,)), ("extra", (True,))):
                for value in values:
                    with self.subTest(env=env, key=key, value=value):
                        self.f.send(self.command(env=env, **{key: value}), "invalid_request")
            for missing in ("cap", "rounds", "dedicated"):
                fields = dict(strategy=STRATEGY, cap="15.00", rounds=1, dedicated=True)
                del fields[missing]
                self.f.send(self.f.job("bnb_start", env, **fields),
                            "invalid_cap" if missing == "cap" else "invalid_request")
            for bad in (dict(cap="15"), dict(rounds=1), dict(dedicated=True),
                        dict(strategy="zhipu"), dict(strategy=None)):
                self.f.send(self.command("stop", env, **bad), "invalid_request")
        self.f.check.assert_not_called()
        self.no_side_effects()

    def test_paper_does_not_require_a_live_binding_or_change_baseline(self):
        job = self.command(env="paper", proof="c" * 64, rounds=1)
        status = self.f.send(job)
        self.assertFalse(status["liveBound"])
        self.assertTrue(status["paperRunning"])
        self.assertEqual(status["cap"], "0")
        self.assertFalse(self.f.worker.credentials.exists())
        self.assertEqual(self.active["paper"]["id"], job["id"])
        self.assertEqual(self.active["paper"]["rounds"], 1)
        self.f.send(self.command("stop", "paper"))
        self.f.check.assert_not_called()
        self.assertEqual(self.active, {})
        self.assertEqual(self.f.actions, [])

    def test_invalid_ip_and_expiry_never_reach_runner(self):
        self.f.send(self.f.job("bind"))
        self.f.check.reset_mock()
        for env in ("paper", "live"):
            self.f.send(self.command(env=env, ip="203.0.113.8"), "invalid_request")
            self.f.send(self.command(env=env, ts=self.f.now - 91), "expired")
            self.f.send(dict(self.command(env=env), until=self.f.now), "expired")
        self.f.ip = "203.0.113.8"
        self.f.advance(301)
        for env in ("paper", "live"):
            self.f.send(self.command(env=env), "ip_changed")
        self.f.check.assert_not_called()
        self.no_side_effects()

    def test_live_balance_and_expiry_after_preflight(self):
        self.f.send(self.f.job("bind"))
        self.f.check.reset_mock()
        self.f.send(self.command(cap="21.21"), "invalid_cap")
        self.f.check.assert_called_once()
        self.f.check.return_value = ("network", "0")
        self.f.send(self.command(), "network")
        self.f.check.side_effect = lambda *a, **k: self.f.advance(10) or ("ok", "35")
        self.f.send(dict(self.command(), until=self.f.now + 5), "expired")
        self.no_side_effects()

    def test_redelivery_survives_restart_and_stop_is_mode_scoped(self):
        f = self.f
        f.send(f.job("bind"))
        f.check.reset_mock()
        jobs = {env: self.command(env=env) for env in ("live", "paper")}
        for env, job in jobs.items():
            f.send(job)
            f.send(job)
            self.assertEqual(self.active[env]["id"], job["id"])
            self.assertIs(self.active[env]["dedicated"], True)
            self.assertEqual(self.active[env]["strategy"], STRATEGY)
            self.assertEqual(self.active[env]["strategyDigest"], control.registry.bnb_registration().digest)
            self.assertEqual(self.active[env]["cap"], "15.00")
            self.assertEqual(self.active[env]["rounds"], 48)
        f.worker.close()
        f.worker = control.Controller(f.root)
        f.worker.open()
        for job in jobs.values():
            f.send(job)
        f.check.assert_called_once()
        self.assertEqual(self.start.call_count, 2)
        f.worker.poll()
        status = f.reports[-1]
        for key, env in (("bnbPaper", "paper"), ("bnbLive", "live")):
            doc = json.loads(status[key])
            self.assertEqual(doc["mode"], env)
            self.assertTrue(doc["active"])
        self.assertTrue(status["liveRunning"])
        self.assertEqual(status["cap"], "0")
        for secret in (fixtures.DEVICE, fixtures.SECRET, fixtures.API, fixtures.TOKEN):
            self.assertNotIn(secret, json.dumps(status))
        stop = self.command("stop", "paper")
        f.send(stop)
        f.send(stop)
        self.assertEqual(set(self.active), {"live"})
        # Redelivery of an already processed start cannot reopen a stopped hedge.
        f.send(jobs["paper"])
        self.assertEqual(set(self.active), {"live"})
        f.ip = None
        f.advance(301)
        self.assertFalse(f.send(self.command("stop", "live"))["liveRunning"])
        self.assertEqual(self.active, {})
        self.assertEqual([call.args[1] for call in self.stop.call_args_list], ["paper", "live"])
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(f.actions, [])
        f.check.assert_called_once()

    def test_already_reserved_or_disabled_fails_closed(self):
        self.f.send(self.f.job("bind"))
        self.f.check.reset_mock()
        self.reserved.return_value = Decimal("15")
        self.f.send(self.command(), "already_running")
        self.enabled.return_value = False
        for env in ("paper", "live"):
            self.f.send(self.command(env=env), "not_ready")
        self.f.check.assert_not_called()
        self.no_side_effects()

    def test_live_budget_must_leave_room_for_both_existing_strategies(self):
        self.f.send(self.f.job("bind"))
        self.f.send(self.f.job("start", strategy="zhipu", cap="3.00"))
        self.f.send(self.f.job("start", strategy="rotate236", cap="3.20"))
        original = list(self.f.actions)
        self.f.send(self.command(cap="15.01"), "invalid_cap")
        self.start.assert_not_called()
        status = self.f.send(self.command(cap="15.00"))
        self.start.assert_called_once()
        self.assertEqual(Decimal(status["cap"]), Decimal("6.20"))
        self.assertEqual(self.f.actions, original)

    def test_failed_request_is_never_retried_by_receipt_id(self):
        job = self.command(env="paper")
        self.start.side_effect = OSError("synthetic unavailable runner")
        self.f.send(job, "service_failed")
        self.start.side_effect = self._start
        self.f.send(job, "service_failed")
        self.start.assert_called_once()
        self.assertEqual(self.active, {})
        self.assertEqual(self.f.actions, [])

    def test_missing_package_blocks_start_but_not_stop_or_existing_reservation(self):
        self.f.send(self.f.job("bind"))
        for env in ("paper", "live"):
            self.f.send(self.command(env=env))
        self.f.check.reset_mock()
        with patch.object(control.registry, "bnb_registration", return_value=None):
            for env, key in (("paper", "bnbPaper"), ("live", "bnbLive")):
                status = self.f.send(self.command(env=env), "not_ready")
                bnb = json.loads(status[key])
                self.assertTrue(bnb["active"])
                self.assertFalse(bnb["ready"])
                self.assertEqual(self.reserved.return_value, 15)
                self.f.send(self.command("stop", env))
        self.f.check.assert_not_called()
        self.assertFalse(self.active)
        self.assertEqual(self.reserved.return_value, 0)

    def test_release_change_during_account_check_revokes_authorization(self):
        self.f.send(self.f.job("bind"))
        registered = control.registry.bnb_registration()
        with patch.object(control.registry, "bnb_registration", return_value=registered) as lookup:
            def release_changed(*args, **kwargs):
                lookup.return_value = None
                return "ok", "21.2"
            self.f.check.side_effect = release_changed
            self.f.send(self.command(), "not_ready")
            self.no_side_effects()

    def test_partial_install_keeps_status_and_live_stop_all(self):
        self.f.send(self.f.job("bind"))
        self.f.send(self.command())
        self.enabled.return_value = False
        with patch.object(control.bnb_control, "installed", return_value=False):
            # The state file survives the release, even with both units absent.
            control.bnb_control.write(control.bnb_control.request(self.f.worker.state, "live"),
                                      dict(active=True, budget="15.00"))
            status = self.f.worker.status()
            self.assertNotIn("bnbPaper", status)
            self.assertFalse(json.loads(status["bnbLive"])["ready"])
            self.assertTrue(json.loads(status["bnbLive"])["active"])
            self.f.send(self.f.job("stop"))
        self.stop.assert_called_once_with(self.f.worker.state, "live")
        self.assertFalse(self.active)

    def test_absent_positions_lock_blocks_live_start_and_preserves_stop(self):
        self.f.send(self.f.job("bind"))
        self.f.guard.unlink()
        self.f.send(self.command(), "not_ready")
        self.no_side_effects()
        self.f.send(self.command("stop"))
        self.stop.assert_called_once()

    def test_other_live_strategy_cannot_spend_bnb_reserve(self):
        self.f.send(self.f.job("bind"))
        self.reserved.return_value = Decimal("15.00")
        self.f.send(self.f.job("start", cap="6.21"), "invalid_cap")
        self.reserved.assert_called()
        self.no_side_effects()


if __name__ == "__main__":
    unittest.main()
