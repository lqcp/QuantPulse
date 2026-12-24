"""Offline integration tests. Only ephemeral keys, fake endpoints and a fake service manager."""
import base64
import fcntl
import sqlite3
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

import control


NOW = 1_800_000_000
BASE_PARAMS = dict(days=60,stop=30,samples=1,score=0,usage=100,side="both")
ROTATION_PARAMS = dict(BASE_PARAMS, stop=25)
DEVICE = "abcd" * 16
API = "TestApiKey" * 6
SECRET = "SecretForOfflineTest" * 3
TOKEN = "unused-offline-uplink-token"
HOST = "offline.execute-api.ap-southeast-2.amazonaws.com"


class Offline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private = control.rsa.generate_private_key(public_exponent=65537, key_size=4096)
        cls.pem = cls.private.private_bytes(control.serialization.Encoding.PEM,
                                          control.serialization.PrivateFormat.PKCS8,
                                          control.serialization.NoEncryption())

    def mock(self, obj, field, **options):
        p = patch.object(obj, field, **options)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        self.mock(control.http.client, "HTTPSConnection", side_effect=AssertionError("no network"))
        self.mock(control.subprocess, "run", side_effect=AssertionError("no subprocess"))
        self.mock(control.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=os.getegid()))
        self.mock(control.pwd, "getpwnam", return_value=SimpleNamespace(pw_uid=os.geteuid()))
        self.mock(control.time, "sleep", side_effect=self.advance)
        self.now = NOW
        self.mock(control.time, "time", side_effect=lambda: self.now)
        self.mock(control.time, "monotonic", side_effect=lambda: self.now)
        self.check = self.mock(control.check_account, "validate", return_value=("ok", "21.2"))
        self.ip = control.IP
        self.jobs, self.reports = [], []
        self.requests = self.mock(control, "request", side_effect=self.endpoint)
        self.state = {"paper": ("active", "enabled"), "live": ("inactive", "disabled"),
                      "rotation": ("inactive", "disabled")}
        self.actions = []
        self.beat = True
        self.manager = self.mock(control, "systemctl", side_effect=self.systemd)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for directory in ("etc/half-hour-control", "etc/half-hour-live", "etc/half-hour-mobile",
                          "var/lib/half-hour-control", "var/lib/half-hour-live", "var/lib/half-hour-demo",
                          "var/lib/half-hour-live/rotation"):
            (self.root / directory).mkdir(mode=0o700, parents=True)
        for name, data in (("control/box.pem", self.pem), ("mobile/uplink", TOKEN.encode()),
                           ("mobile/host", HOST.encode())):
            path = self.root / ("etc/half-hour-" + name)
            path.write_bytes(data)
            path.chmod(0o600)
        # Exercise a real PKCS8 load once. Reuse the same in-memory key in other tests.
        if self._testMethodName != "test_poll_reports_legacy_demo_without_altering_it":
            self.mock(control.serialization, "load_pem_private_key", return_value=self.private)
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)
        self.worker = control.Controller(self.root)
        self.worker.open()
        self.addCleanup(lambda: self.worker.close())
        self.live = self.worker.dirs["live"]
        self.demo = self.worker.dirs["paper"]
        self.rotation = self.worker.dirs["rotation"]
        self.shared = self.live / "shared"
        self.shared.mkdir(mode=0o700)
        self.guard = self.shared / "positions.lock"
        self.guard.touch(mode=0o600)
        for env in control.LIVE_SYMBOLS:
            params = ROTATION_PARAMS if env == "rotation" else BASE_PARAMS
            self.ledger(run=dict(id="0"*32,issuedAt=NOW,params=params),env=env)

    def advance(self, seconds):
        self.now += seconds

    def endpoint(self, host, method, path, body=None, token=None, limit=4096):
        if host == "checkip.amazonaws.com":
            self.assertEqual((method, path, body, token), ("GET", "/", None, None))
            if self.ip is None:
                raise TimeoutError()
            return (self.ip + "\n").encode()
        self.assertEqual((host, method, path, token), (HOST, "PUT", "/v1/view?control=poll", TOKEN))
        self.reports.append(json.loads(body))
        return control.encode({"request": self.jobs.pop(0) if self.jobs else None})

    def systemd(self, *args, **kw):
        env = {value: key for key, value in control.UNITS.items()}[args[-1]]
        if args[0] == "show":
            a, b = self.state[env]
            return f"LoadState=loaded\nActiveState={a}\nUnitFileState={b}\n"
        self.assertIn(args[0], ("enable", "disable"))
        self.assertEqual(args[1], "--now")
        self.actions.append((env, args[0]))
        target = self.worker.dirs[env]
        permit = target / "RUN.json"
        if args[0] == "enable":
            self.assertFalse((target / "PAUSE_ENTRIES").exists())
            run = json.loads(permit.read_bytes())
            self.state[env] = ("active", "enabled")
            if env in control.LIVE_SYMBOLS:
                self.ledger(run,env=env)
            if self.beat:
                health = dict(controlVersion=6, venue="demo" if env == "paper" else "live", activationId=run["id"],
                              issuedAt=run["issuedAt"], at=self.now * 1000)
                if env != "paper":
                    health["params"] = run["params"]
                (target / "health.json").write_bytes(control.encode(health))
        else:
            self.assertFalse(permit.exists())
            if env == "paper":
                self.assertTrue((target / "PAUSE_ENTRIES").exists())
            self.state[env] = ("inactive", "disabled")

    def ledger(self, run=None, env="live", **fields):
        if run is None:
            run = self.worker.live_run(env)
        state = dict(activation=dict(id=run["id"], issuedAt=run["issuedAt"], params=run["params"]),
                     symbol=control.LIVE_SYMBOLS[env], venue="live", pos=None, allocationPnl="0")
        state.update(fields)
        with contextlib.closing(sqlite3.connect(self.worker.dirs[env] / "ledger.db")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS state(id INTEGER PRIMARY KEY,data TEXT)")
            db.execute("INSERT OR REPLACE INTO state VALUES (1,?)", (json.dumps(state),))
            db.commit()

    def job(self, op, env="live", **fields):
        ident = uuid.uuid4().hex
        cmd = dict(ip=control.IP, ts=self.now, proof=DEVICE, op=op, env=env, id=ident)
        if op == "bind":
            cmd.update(key=API, secret=SECRET)
        if op in ("start", "budget") and env == "live":
            cmd.update(cap="20.00", isolated=True, hedge=True, strategy="zhipu")
            if op == "start":
                cmd["params"] = dict(ROTATION_PARAMS if fields.get("strategy") == "rotate236" else BASE_PARAMS)
        cmd.update(fields)
        if env == 'live' and op == 'start' and cmd.get('strategy') == 'zhipu':
            cmd.setdefault("schedule", control.ZHIPU_SCHEDULE)
        for flag in ("isolated", "hedge", "strategy", "params", "schedule"):
            if fields.get(flag, True) is None:
                cmd.pop(flag,None)
        box = self.private.public_key().encrypt(
            control.encode(cmd), control.padding.OAEP(
                mgf=control.padding.MGF1(control.hashes.SHA1()), algorithm=control.hashes.SHA256(),
                label=None))
        return dict(id=ident, until=self.now + 90, box=base64.b64encode(box).decode("ascii"))

    def send(self, job, expected="ok"):
        self.worker.process(job)
        status = self.worker.status()
        self.assertEqual((status["lastId"], status["result"]), (job["id"], expected))
        return status

    def test_poll_reports_legacy_demo_without_altering_it(self):
        self.assertIsNone(self.worker.poll())
        self.assertEqual(self.reports, [dict(ip=control.IP, asOf=NOW, liveBound=False,
            liveRunning=False, paperRunning=True, ready=True, lastId="", result="idle",
            available="0", cap="0")])
        self.assertEqual(self.actions, [])
        self.assertFalse(list(self.demo.iterdir()))
        self.assertEqual(set(self.live.iterdir()), {self.rotation,self.shared,self.live/"ledger.db"})
        self.assertEqual(list(self.rotation.iterdir()), [self.rotation/"ledger.db"])
        self.check.assert_not_called()

    def test_bind_start_adjust_stop_and_idempotence(self):
        self.jobs.append(self.job("bind"))
        status = self.send(self.worker.poll())
        self.assertTrue(status["liveBound"])
        self.assertEqual(status["available"], "21.2")
        self.assertEqual(self.actions, [])
        cred = self.worker.credentials
        self.assertEqual(stat.S_IMODE(cred.stat().st_mode), 0o600)
        self.assertEqual(json.loads(cred.read_text()),
            dict(apiKey=API, secretKey=SECRET, proofHash=hashlib.sha256(DEVICE.encode()).hexdigest()))
        start = self.job("start")
        self.assertTrue(self.send(start)["liveRunning"])
        run_path = self.live / "RUN.json"
        self.assertEqual(stat.S_IMODE(run_path.stat().st_mode), 0o640)
        run = dict(run=True, id=start["id"], issuedAt=NOW, symbol="ZHIPUUSDT", notional="20.00", params=BASE_PARAMS)
        self.assertEqual(json.loads(run_path.read_bytes()), run)
        self.advance(10)
        self.assertEqual(self.send(self.job("budget", cap="21.000001"))["cap"], "21.000001")
        self.assertEqual(json.loads(run_path.read_bytes()), dict(run, notional="21.000001"))
        self.assertEqual(self.actions, [("live", "enable")])
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])
        self.assertFalse(run_path.exists())
        self.worker.close()
        self.worker = control.Controller(self.root)
        self.worker.open()
        self.send(start)
        self.assertEqual(self.actions, [("live", "enable"), ("live", "disable")])
        self.assertEqual(self.check.call_count, 3)
        self.worker.poll()
        for value in (API, SECRET, DEVICE, TOKEN, start["box"]):
            self.assertNotIn(value, json.dumps(self.reports))
            self.assertNotIn(value.encode(), (self.worker.state / "control.db").read_bytes())

    def test_explicitly_confirm_isolation_but_keep_legacy_stop(self):
        self.send(self.job("bind"))
        self.check.assert_called_with(API, SECRET, binding=True, strategy=None)
        for op in ("start", "budget"):
            for noway in (False, "true", None, 1):
                self.send(self.job(op, isolated=noway), "invalid_request")
                self.send(self.job(op, hedge=noway), "invalid_request")
            self.send(self.job(op, isolated=None, hedge=None), "invalid_request")
        self.send(self.job("start"))
        self.check.assert_called_with(API, SECRET, binding=False, strategy="zhipu")
        self.send(self.job("stop"))
        self.assertEqual(self.actions, [("live","enable"),("live","disable")])

    def test_live_parameters_no_defaults_coercion_or_extra_fields(self):
        for bad in (None, "", [], 1, {}, dict(BASE_PARAMS, extra=True)):
            self.send(self.job("start",params=bad),"invalid_request")
        for key in BASE_PARAMS:
            partial = dict(BASE_PARAMS)
            del partial[key]
            self.send(self.job("start",params=partial),"invalid_request")
        for field, low, high in (("days",30,90), ("stop",1,100), ("samples",1,90),
                                 ("score",0,50), ("usage",1,100)):
            for invalid in (low-1,high+1,True,False,str(low),float(low),None,[]):
                self.send(self.job("start",params=dict(BASE_PARAMS,**{field:invalid})),
                          "invalid_request")
        for side in ("LONG", "both ", "", None, 2, ["short"]):
            self.send(self.job("start",params=dict(BASE_PARAMS,side=side)), "invalid_request")
        for op,env in (("budget","live"),("stop","live"),("start","paper"),("stop","paper")):
            self.send(self.job(op,env,params=BASE_PARAMS),"invalid_request")
        with self.assertRaises(control.Rejected):
            control.decode(b'{"params":{"usage":1,"usage":99}}')
        self.check.assert_not_called()
        self.assertEqual(self.actions,[])

    def test_zhipu_schedule_requires_explicit_current_confirmation(self):
        for schedule in (None,"","zhipu-rolling","zhipu-fixed-20261222-v2",False):
            self.send(self.job("start",schedule=schedule),"invalid_request")
        for change in [dict(days=59),dict(samples=2),dict(score=1)]:
            self.send(self.job("start",params=dict(BASE_PARAMS,**change)),"invalid_request")
        self.send(self.job("start",strategy="rotate236",schedule=control.ZHIPU_SCHEDULE),"invalid_request")
        self.send(self.job("start","paper",schedule=control.ZHIPU_SCHEDULE),"invalid_request")
        self.assertEqual(self.actions,[])
        self.check.assert_not_called()

    def test_custom_parameters_roundtrip_unchanged_by_budget(self):
        self.send(self.job("bind"))
        for strategy,env in control.LIVE_TARGETS.items():
            for params in (dict(days=30,stop=1,samples=1,score=0,usage=1,side="both"),
                           dict(days=90,stop=100,samples=90,score=50,usage=100,side="both"),
                           dict(days=30,stop=22,samples=90,score=21,usage=36,side="both")):
                if strategy == "zhipu":
                    params.update(days=60,samples=1,score=0)
                self.send(self.job("start",strategy=strategy,params=params))
                run = self.worker.live_run(env)
                self.assertEqual(run["params"], params)
                self.send(self.job("budget",strategy=strategy,params=BASE_PARAMS), "invalid_request")
                self.send(self.job("budget",strategy=strategy,cap="16.5000"))
                self.assertEqual(self.worker.live_run(env), dict(run,notional="16.5000"))
                self.assertNotIn("params",self.worker.status())
                self.send(self.job("stop"))

    def test_no_legacy_rule_edits_or_extra_fields(self):
        for strategy, plan in (("zhipu", "Z1111111T" + "0LS"*16),
                               ("rotate236", "R11111111111A" + "B"*48)):
            for side in ("long", "short", "flat"):
                self.send(self.job("start", strategy=strategy, params=dict(BASE_PARAMS, side=side)),
                          "invalid_request")
            for extra in (dict(tune=plan), dict(tune=None), dict(calendar="HK"),
                          dict(market=1), dict(holiday=1), dict(weekdays=31),
                          dict(replaceWinner=True),dict(direction=-1),dict(allowSymbols=[])):
                self.send(self.job("start", strategy=strategy, params=dict(BASE_PARAMS, **extra),
                                   schedule=None), "invalid_request")
                if strategy == "zhipu":
                    self.send(self.job("start", strategy=strategy, params=dict(BASE_PARAMS, **extra)),
                              "invalid_request")
        self.assertEqual(self.actions,[])
        self.check.assert_not_called()

    def test_reject_legacy_side_despite_matching_ledger(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        permit = self.live/"RUN.json"
        original = self.worker.live_run()
        modified = dict(original,params=dict(original["params"],side="long"))
        control.publish(permit,modified,control.GROUPS["live"])
        self.ledger(modified)
        self.assertFalse(self.worker.status()["ready"])
        self.send(self.job("budget",cap="1"),"not_ready")
        self.assertEqual(json.loads(permit.read_bytes()),modified)
        self.send(self.job("stop"))

    def test_reject_foreign_ranking_params_on_zhipu(self):
        for changes in (dict(score=2),dict(days=90),dict(samples=4),dict(usage=True)):
            self.send(self.job("start",params=dict(BASE_PARAMS,**changes)),"invalid_request")
        self.assertEqual(self.actions,[])
        self.check.assert_not_called()

    def test_maximum_command_fits_android_cleartext_buffer(self):
        params = dict(days=90,stop=100,samples=90,score=50,usage=100,side="both")
        job = self.job("start", strategy="rotate236",params=params,cap="99999999.99999999")
        cmd = control.unseal(self.private, job)
        self.assertEqual(cmd["params"], params)
        self.assertLessEqual(len(control.encode(cmd)), 446)
        self.assertEqual(len(base64.b64decode(job["box"])),512)

    def test_live_control_fails_closed_with_missing_or_changed_params(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        permit = self.live/"RUN.json"
        run = self.worker.live_run()
        broken = dict(run)
        del broken["params"]
        for damaged in (broken,dict(run,params=dict(BASE_PARAMS,samples=True)),
                        dict(run,params=dict(BASE_PARAMS,usage=15))):
            control.publish(permit,damaged,control.GROUPS["live"])
            self.assertFalse(self.worker.status()["ready"])
            self.send(self.job("budget",cap="1"),"not_ready")
            self.assertEqual(json.loads(permit.read_bytes()),damaged)
        control.publish(permit,run,control.GROUPS["live"])
        self.ledger(activation=dict(id=run["id"],issuedAt=run["issuedAt"],
                                    params=dict(BASE_PARAMS,side="short")))
        self.send(self.job("budget",cap="1"),"not_ready")
        self.assertEqual(self.worker.live_run(),run)
        self.send(self.job("stop"))

    def test_no_implicit_strategy_and_no_extra_fields_on_legacy_operations(self):
        for op in ("start","budget"):
            for bad in (None,"ROTATE236","live","zhipu ",1,False,["zhipu"],{}):
                self.send(self.job(op,strategy=bad),"invalid_request")
        self.send(self.job("stop",strategy="other"),"invalid_request")
        self.send(self.job("bind",strategy="zhipu"),"invalid_request")
        for op in ("start","stop"):
            self.send(self.job(op,"paper",strategy="rotate236"),"invalid_request")
        self.assertEqual(self.actions,[])
        self.check.assert_not_called()

    def test_rotation_start_budget_stop_and_switch_to_zhipu(self):
        self.send(self.job("bind"))
        start = self.job("start", strategy="rotate236", cap="16.200001")
        s = self.send(start)
        self.assertTrue(s["liveRunning"] and s["paperRunning"] and s["ready"])
        self.assertEqual(s["cap"],"16.200001")
        self.assertNotIn("strategy",s)
        self.check.assert_called_with(API, SECRET, binding=False, strategy="rotate236")
        run = self.worker.live_run("rotation")
        self.assertEqual(run,dict(run=True,id=start["id"],issuedAt=NOW,symbol="ROTATE236",notional=s["cap"],params=ROTATION_PARAMS))
        self.assertFalse((self.live / "RUN.json").exists())
        self.assertTrue((self.rotation / "allocation.lock").is_file())
        self.assertFalse((self.live / "allocation.lock").exists())
        self.send(self.job("start",strategy="zhipu"),"invalid_cap")
        self.send(self.job("budget",strategy="zhipu",cap="1"),"not_ready")
        self.ledger(env="rotation",allocationPnl="-2")
        self.send(self.job("budget",strategy="rotate236",cap="2"),"invalid_cap")
        self.assertEqual(self.worker.live_run("rotation"),run)
        s = self.send(self.job("budget",strategy="rotate236",cap="11.001"))
        self.assertEqual(s["cap"],"11.001")
        self.check.assert_called_with(API, SECRET, binding=False, strategy="rotate236")
        self.assertEqual(self.worker.live_run("rotation"),dict(run,notional="11.001"))
        self.advance(22)
        self.assertFalse(self.worker.status()["ready"])
        self.send(self.job("budget",strategy="rotate236",cap="10"),"not_ready")
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])
        self.assertFalse((self.rotation/"RUN.json").exists())
        self.assertTrue(self.send(self.job("start",strategy="zhipu"))["liveRunning"])
        self.send(self.job("budget",strategy="rotate236"),"not_ready")
        self.send(self.job("start",strategy="rotate236"),"invalid_cap")
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])
        self.assertEqual(self.actions,[("rotation","enable"),("rotation","disable"),
                                       ("live","enable"),("live","disable")])

    def test_rotation_crossed_state_and_inflight_are_rejected(self):
        self.send(self.job("bind"))
        self.send(self.job("start",strategy="rotate236"))
        run = self.worker.live_run("rotation")
        for fields,code in ((dict(venue="demo"),"not_ready"),(dict(symbol="ZHIPUUSDT"),"not_ready"),
                            (dict(pos={}),"not_flat"),(dict(pending={}),"not_flat")):
            self.ledger(env="rotation",**fields)
            self.send(self.job("budget",strategy="rotate236",cap="2"),code)
        self.ledger(env="rotation")
        with (self.rotation/"allocation.lock").open("rb") as engine:
            fcntl.flock(engine, fcntl.LOCK_SH | fcntl.LOCK_NB)
            self.send(self.job("budget",strategy="rotate236",cap="2"),"not_ready")
        self.assertEqual(self.worker.live_run("rotation"),run)
        bad = dict(run,symbol="ZHIPUUSDT")
        control.publish(self.rotation/"RUN.json",bad,control.GROUPS["rotation"])
        self.send(self.job("budget",strategy="rotate236",cap="2"),"not_ready")
        self.assertFalse(self.worker.status()["ready"])
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])

    def test_cross_strategy_permits_never_overwritten_even_when_currently_idle(self):
        self.send(self.job("bind"))
        old = self.rotation / "RUN.json"
        old.write_bytes(b"stale approval")
        self.send(self.job("start",strategy="rotate236"),"already_running")
        self.send(self.job("start",strategy="zhipu"),"not_ready")
        self.assertEqual(old.read_bytes(),b"stale approval")
        self.assertFalse(self.worker.status()["ready"])
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])
        self.assertFalse(old.exists())

    def test_concurrent_live_isolation_aggregate_and_targeted_stop(self):
        self.send(self.job("bind"))
        first = self.send(self.job("start",cap="8.0"))
        self.assertEqual(first["cap"],"8.0")
        second = self.send(self.job("start",strategy="rotate236",cap="13.2"))
        self.assertEqual(second["cap"],"21.2")
        self.assertTrue(second["ready"] and second["liveRunning"])
        self.send(self.job("start",strategy="rotate236",cap="0.1"),"already_running")
        self.send(self.job("start",cap="0.1"),"already_running")
        peer = self.worker.live_run("rotation")
        self.send(self.job("budget",cap="8.00000001"),"invalid_cap")
        self.ledger(env="rotation",allocationPnl="1.2")
        self.send(self.job("budget",cap="7"),"invalid_cap")
        self.assertEqual(self.send(self.job("budget",cap="6.8"))["cap"],"20.0")
        self.assertEqual(self.worker.live_run("rotation"),peer)
        self.ledger(env="rotation",allocationPnl="-1.2")
        self.assertEqual(self.send(self.job("budget",cap="9.2"))["cap"],"22.4")
        self.send(self.job("budget",cap="9.20000001"),"invalid_cap")
        s = self.send(self.job("stop",strategy="zhipu"))
        self.assertTrue(s["ready"] and s["liveRunning"])
        self.assertEqual(s["cap"],"13.2")
        self.assertEqual(self.worker.live_run("rotation"),peer)
        self.assertFalse((self.live/"RUN.json").exists())
        self.assertFalse(self.send(self.job("stop",strategy="rotate236"))["liveRunning"])
        self.assertEqual(self.worker.status()["cap"],"0")

    def test_both_active_emergency_stop_and_stale_sibling(self):
        self.send(self.job("bind"))
        self.send(self.job("start",strategy="rotate236",cap="10"))
        self.send(self.job("start",cap="10"))
        self.ledger(env="rotation",pending={"symbol":"ZHIPUUSDT"})
        self.send(self.job("budget",cap="1"),"not_flat")
        self.ledger(env="rotation")
        (self.rotation/"health.json").unlink()
        self.assertFalse(self.worker.status()["ready"])
        self.send(self.job("budget",cap="2"),"not_ready")
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])
        self.assertEqual(self.actions[-2:],[("live","disable"),("rotation","disable")])
        self.assertTrue(self.worker.status()["paperRunning"])

    def test_stopped_account_not_readopted(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        self.ledger(pos={"symbol":"ZHIPUUSDT"})
        self.send(self.job("stop",strategy="zhipu"))
        self.send(self.job("start"),"not_flat")
        self.assertEqual(self.worker.ledger("live")["pos"],{"symbol":"ZHIPUUSDT"})
        self.assertEqual(self.actions,[("live","enable"),("live","disable")])

    def test_sibling_is_validated_under_shared_lock(self):
        self.send(self.job("bind"))
        self.send(self.job("start",cap="10"))
        run = self.worker.live_run()
        pos = dict(id="hhL6e1",oid=7,activationId=run["id"],symbol="ZHIPUUSDT",target="ZHIPUUSDT",
                   positionSide="LONG",side=1,qty="2",stopQty="2",stop="hhL6s1_2",stopAlgoId=12,
                   trigger="5")
        for bad in (dict(activationId="1"*32),dict(id="hhR11e1"),dict(stopQty="1"),dict(quarantined=True)):
            self.ledger(pos=dict(pos,**bad))
            self.send(self.job("start",strategy="rotate236",cap="4"),"not_ready")
        self.ledger(pos=pos)
        def check_locked(*args,**kw):
            self.assertEqual(kw["sibling"],pos)
            with self.guard.open("rb") as g:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(g,fcntl.LOCK_EX | fcntl.LOCK_NB)
            return ("ok","21.2")
        self.check.side_effect = check_locked
        self.send(self.job("start",strategy="rotate236",cap="4"))
        self.send(self.job("budget",strategy="rotate236",cap="7"))
        self.send(self.job("stop",strategy="rotate236"))
        self.assertEqual(self.worker.live_run(),run)
        self.assertEqual(self.worker.ledger("live")["pos"],pos)

    def test_shared_lock_busy_missing_or_broken_and_emergency_stop(self):
        self.send(self.job("bind"))
        with self.guard.open("rb") as g:
            fcntl.flock(g,fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.send(self.job("start",cap="10"),"not_ready")
        self.send(self.job("start",cap="10"))
        with self.guard.open("rb") as g:
            fcntl.flock(g,fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.send(self.job("budget",cap="10"),"not_ready")
            self.send(self.job("start",strategy="rotate236",cap="10"),"not_ready")
        self.guard.chmod(0o640)
        self.send(self.job("budget",cap="1"),"not_ready")
        self.guard.unlink()
        self.send(self.job("budget",cap="1"),"not_ready")
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])

    def test_failure_to_activate_second_does_not_restart_or_stop_existing(self):
        self.send(self.job("bind"))
        self.send(self.job("start",cap="10"))
        self.beat = False
        cmd = self.job("start",strategy="rotate236",cap="10")
        self.send(cmd,"service_failed")
        self.send(cmd,"service_failed")
        self.assertEqual(self.actions,[("live","enable"),("rotation","enable"),("rotation","disable")])
        self.assertTrue((self.live/"RUN.json").is_file())
        self.assertFalse((self.rotation/"RUN.json").exists())

    def test_dual_activation_fault_allows_only_emergency_stop(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        self.state["rotation"] = ("active","enabled")
        s = self.worker.status()
        self.assertTrue(s["liveRunning"])
        self.assertFalse(s["ready"])
        self.assertEqual(s["cap"],"0")
        for choice in ("zhipu","rotate236"):
            self.send(self.job("budget",strategy=choice),"not_ready")
            self.send(self.job("start",strategy=choice),"already_running")
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])
        self.assertEqual(self.actions[-2:], [("live","disable"),("rotation","disable")])

    def test_race_during_preflight_and_unrelated_pauses(self):
        self.send(self.job("bind"))
        (self.live/"PAUSE_ENTRIES").touch()
        self.send(self.job("start",strategy="rotate236"),"not_ready")
        (self.live/"PAUSE_ENTRIES").unlink()
        def race(*args,**kw):
            self.state["live"] = ("activating","enabled")
            return ("ok", "21.2")
        self.check.side_effect = race
        self.send(self.job("start",strategy="rotate236"),"not_ready")
        self.assertFalse((self.rotation/"RUN.json").exists())
        self.assertEqual(self.actions,[])

    def test_rotation_failed_heartbeat_rollback(self):
        self.send(self.job("bind"))
        self.beat = False
        self.send(self.job("start",strategy="rotate236"),"service_failed")
        self.assertEqual(self.actions,[("rotation","enable"),("rotation","disable")])
        self.assertFalse((self.rotation/"RUN.json").exists())
        self.assertFalse((self.live/"RUN.json").exists())

    def test_adjustment_rechecks_funds_and_realized_pnl_without_replenishment(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        self.send(self.job("budget", cap="21.20000001"), "invalid_cap")
        self.ledger(allocationPnl="3.2")
        self.send(self.job("budget", cap="18.00000001"), "invalid_cap")
        self.assertEqual("18", self.send(self.job("budget", cap="18"))["cap"])
        self.ledger(allocationPnl="-3.2")
        self.send(self.job("budget", cap="3.2"), "invalid_cap")
        self.send(self.job("budget", cap="0.01"), "invalid_cap")
        self.assertEqual("18", self.worker.live_run()["notional"])
        self.send(self.job("budget", cap="24.40000001"), "invalid_cap")
        self.send(self.job("budget", cap="24.4"))
        self.assertEqual("24.4", self.worker.live_run()["notional"])
        self.check.return_value = ("not_flat","0")
        self.send(self.job("budget",cap="9"), "not_flat")
        self.check.return_value = ("account_mode","0")
        self.send(self.job("budget",cap="9"), "account_mode")
        self.assertEqual("24.4", self.worker.live_run()["notional"])

    def test_budget_checks_pending_activation_and_local_ledger(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        for key in ("pos","pending","cleanup"):
            self.ledger(**{key: "order"})
            self.send(self.job("budget",cap="9"), "not_flat")
        for key, value in (("allocationPnl", "nan"), ("allocationPnl", 0),
                           ("allocationPnl", "-1.000000001"), ("symbol","OTHER"),
                           ("venue","demo"), ("activation",dict(id="1"*32,issuedAt=NOW))):
            self.ledger(**{key:value})
            self.send(self.job("budget",cap="9"),"not_ready")
        (self.live / "ledger.db").unlink()
        self.send(self.job("budget",cap="9"), "not_ready")
        self.assertEqual("20.00", self.worker.live_run()["notional"])
        self.send(self.job("stop"))

    def test_budget_guard_covers_verification_and_atomic_publish(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        lock = self.live / "allocation.lock"
        self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o640)
        self.assertEqual((lock.stat().st_gid, lock.stat().st_uid), (os.getegid(),os.geteuid()))
        def guarded():
            with lock.open("rb") as engine:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(engine, fcntl.LOCK_SH | fcntl.LOCK_NB)
        def preflight(*args,**kw):
            guarded()
            return ("ok","21.2")
        self.check.side_effect = preflight
        publish = control.publish
        def replace(*args,**kw):
            guarded()
            return publish(*args,**kw)
        with patch.object(control,"publish",side_effect=replace):
            self.send(self.job("budget",cap="10"))
        with lock.open("rb") as engine:
            fcntl.flock(engine, fcntl.LOCK_SH | fcntl.LOCK_NB)
            self.send(self.job("budget",cap="9"),"not_ready")
            self.assertEqual("10",self.worker.live_run()["notional"])
            self.send(self.job("stop"))
        self.assertEqual(self.actions, [("live","enable"),("live","disable")])

    def test_budget_guard_against_races_and_damaged_lock(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        def in_flight(*args,**kw):
            self.ledger(pending="order")
            return ("ok","21.2")
        self.check.side_effect = in_flight
        self.send(self.job("budget",cap="9"),"not_flat")
        self.ledger()
        self.check.side_effect = lambda *args,**kw: (self.advance(5) or ("ok","21.2"))
        self.send(dict(self.job("budget",cap="9"),until=NOW+4),"expired")
        self.check.side_effect = None
        lock = self.live / "allocation.lock"
        lock.chmod(0o660)
        self.send(self.job("budget",cap="9"),"not_ready")
        lock.unlink()
        self.send(self.job("budget",cap="9"),"not_ready")
        lock.symlink_to(self.worker.credentials)
        self.send(self.job("budget",cap="9"),"not_ready")
        self.assertEqual("20.00",self.worker.live_run()["notional"])
        self.send(self.job("stop"))
        self.send(self.job("start"), "not_ready")
        self.assertEqual(self.actions, [("live","enable"),("live","disable")])

    def test_lost_ack_and_crash_never_repeat_an_accepted_request(self):
        self.send(self.job("bind"))
        job = self.job("start")
        with patch.object(self.worker, "apply", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.worker.process(job)
        self.worker.close()
        self.worker = control.Controller(self.root)
        self.worker.open()
        self.send(job, "failed")
        self.assertEqual(self.actions, [])

    def test_restart_uses_the_actual_budget_if_ack_was_interrupted(self):
        self.send(self.job("bind"))
        self.send(self.job("start"))
        job = self.job("budget", cap="7.25")
        apply = self.worker.apply

        def interrupted(request):
            apply(request)
            raise KeyboardInterrupt

        with patch.object(self.worker, "apply", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.worker.process(job)
        self.worker.close()
        self.worker = control.Controller(self.root)
        self.worker.open()
        self.assertEqual(self.send(job, "failed")["cap"], "7.25")
        self.advance(21)
        stale = self.send(self.job("budget", cap="3"), "not_ready")
        self.assertEqual(stale["cap"], "7.25")
        self.assertFalse(stale["ready"])
        self.assertTrue(stale["liveRunning"])
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])

    def test_proof_and_credentials_cannot_be_replaced(self):
        for op in ("start", "stop", "budget"):
            self.send(self.job(op), "not_bound")
        self.send(self.job("bind"))
        original = self.worker.credentials.read_bytes()
        for op in ("start", "stop", "budget", "bind"):
            self.send(self.job(op, proof="b" * 64), "wrong_device")
        self.send(self.job("bind", key="B" * 64), "already_bound")
        self.assertEqual(original, self.worker.credentials.read_bytes())
        self.assertEqual(self.actions, [])
        self.assertEqual(self.check.call_count, 1)

    def test_validation_and_limits(self):
        for key in ("x" * 15, "Y" * 81, "invalid!secret_1234567"):
            self.send(self.job("bind", key=key), "invalid_key")
        for code in control.ACCOUNT_CODES - {"ok"}:
            self.check.return_value = (code, "0")
            self.send(self.job("bind"), code)
        self.assertFalse(self.worker.credentials.exists())
        self.check.return_value = ("ok", "50")
        self.send(self.job("bind"))
        self.check.return_value = ("not_flat", "0")
        self.send(self.job("start"), "not_flat")
        self.check.return_value = ("ok", "1.00000001")
        for cap in ("0", "0.00000000", "1x", "01", "-1", ".1", "1.", "1e1", "100000000",
                    "0.000000001", 1, True, "1.00000002"):
            self.send(self.job("start", cap=cap), "invalid_cap")
        self.send(self.job("budget"), "not_ready")
        self.assertEqual(self.actions, [])
        self.send(self.job("start", cap="1.00000001"))
        self.send(self.job("start"), "already_running")

    def test_malformed_and_expired_envelopes(self):
        for fields in (dict(ts=NOW - 91), dict(ts=NOW + 21)):
            self.send(self.job("bind", **fields), "expired")
        self.send(dict(self.job("bind"), until=NOW), "expired")
        for job in (self.job("bind", ip="127.0.0.1"), self.job("bind", proof="123"),
                    self.job("bind", id="0" * 32), self.job("bind", ts=True),
                    self.job("start", "paper", cap="1"), self.job("bind", "paper"),
                    self.job("start", symbol="OTHER"), self.job("start", "paper.service"),
                    self.job("remove"), dict(self.job("bind"), box="bad base64"),
                    dict(self.job("bind"), box=base64.b64encode(b"x" * 512).decode()),
                    dict(self.job("bind"), extra=1)):
            self.send(job, "invalid_request")
        with self.assertRaises(control.Rejected):
            control.decode(b'{"id":"a","id":"a"}')
        self.check.assert_not_called()
        self.assertFalse(self.worker.credentials.exists())
        self.assertEqual(self.actions, [])

    def test_account_check_cannot_extend_expired_activation(self):
        self.send(self.job("bind"))
        self.check.side_effect = lambda *args, **kw: (self.advance(10) or ("ok", "21.2"))
        self.send(dict(self.job("start"), until=NOW + 5), "expired")
        self.assertFalse((self.live / "RUN.json").exists())
        self.assertEqual(self.actions, [])

    def test_demo_pause_and_resume_are_separate(self):
        self.send(self.job("start", "paper"), "already_running")
        self.assertFalse(self.send(self.job("stop", "paper"))["paperRunning"])
        self.assertTrue((self.demo / "PAUSE_ENTRIES").exists())
        (self.demo / "PAUSE").touch()
        self.send(self.job("start", "paper"), "not_ready")
        (self.demo / "PAUSE").unlink()
        self.assertTrue(self.send(self.job("start", "paper"))["paperRunning"])
        self.assertFalse((self.demo / "PAUSE_ENTRIES").exists())
        self.assertEqual(set(json.loads((self.demo / "RUN.json").read_bytes())), {"run", "id", "issuedAt"})
        self.assertEqual(self.actions, [("paper", "disable"), ("paper", "enable")])
        self.check.assert_not_called()

    def test_verified_egress_refresh_and_emergency_stop(self):
        self.assertTrue(self.worker.status()["ready"])
        self.ip = "192.0.2.100"
        self.advance(301)
        self.assertFalse(self.worker.status()["ready"])
        self.send(self.job("bind"), "ip_changed")
        self.ip = control.IP
        self.send(self.job("bind"))
        self.ip = None
        self.send(self.job("start"), "network")
        self.ip = control.IP
        self.send(self.job("start"))
        self.ip = None
        self.advance(301)
        self.assertFalse(self.worker.status()["ready"])
        self.send(self.job("budget"), "network")
        self.assertFalse(self.send(self.job("stop"))["liveRunning"])

    def test_start_rollback_without_matching_heartbeat(self):
        self.send(self.job("bind"))
        self.beat = False
        health = dict(controlVersion=6, activationId="0" * 32, issuedAt=NOW, at=NOW * 1000)
        (self.live / "health.json").write_bytes(control.encode(health))
        self.send(self.job("start"), "service_failed")
        self.assertEqual(self.actions, [("live", "enable"), ("live", "disable")])
        self.assertFalse((self.live / "RUN.json").exists())

    def test_start_timeout_rolls_back_and_does_not_log_sensitive_errors(self):
        self.send(self.job("bind"))
        def timeout(*args, **kw):
            if args[0] == "enable":
                raise subprocess.TimeoutExpired(SECRET, 30)
            return self.systemd(*args, **kw)
        self.manager.side_effect = timeout
        output = io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            self.send(self.job("start"), "service_failed")
        self.assertFalse((self.live / "RUN.json").exists())
        self.assertEqual(self.actions, [("live", "disable")])
        self.assertEqual(output.getvalue(), "")

    def test_symlink_and_unsafe_credential_mode_fail_closed(self):
        self.send(self.job("bind"))
        self.worker.credentials.chmod(0o644)
        self.assertFalse(self.send(self.job("start"), "not_ready")["ready"])
        self.worker.credentials.chmod(0o600)
        self.send(self.job("start"))
        (self.live / "RUN.json").unlink()
        (self.live / "RUN.json").symlink_to(self.worker.credentials)
        original = self.worker.credentials.read_bytes()
        self.send(self.job("budget"), "service_failed")
        self.assertEqual(self.worker.credentials.read_bytes(), original)

    def test_untrusted_host_and_unexpected_validation_output(self):
        (self.root / "etc/half-hour-mobile/host").write_text("host.invalid/path")
        with self.assertRaises(control.Rejected):
            control.Controller(self.root)
        self.check.return_value = (SECRET, API)
        self.send(self.job("bind"), "validation_failed")
        self.check.return_value = ("ok", SECRET)
        self.send(self.job("bind"), "validation_failed")
        self.check.side_effect = RuntimeError(SECRET)
        self.send(self.job("bind"), "validation_failed")
        self.assertFalse(self.worker.credentials.exists())


if __name__ == "__main__":
    unittest.main()
