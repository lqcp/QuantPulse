"""Offline checks for APK v14 strategy metadata, registration and revocation.

Run from a directory containing the new control modules and a strategy/ tree,
or supply the strategy tree as the first argument to this test script.
"""
import base64
import json
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import control
import strategy_registry as registry

SOURCE = Path(__file__).resolve().parent / "strategy"
PARAMS = dict(days=60, stop=30, samples=1, score=0, usage=100, side="both")


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "strategy"
        for slot in registry.SLOTS:
            dest = self.root / slot.plugin
            dest.mkdir(parents=True)
            shutil.copyfile(SOURCE / slot.plugin / "manifest.json", dest / "manifest.json")
        p = patch.object(registry, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        self.file = self.root / "zhipu/manifest.json"
        self.original = json.loads(self.file.read_text())

    def write(self, **attrs):
        self.file.write_text(json.dumps(dict(self.original, **attrs)))

    def test_two_slots_and_phone_projection(self):
        self.assertEqual(control.LIVE_TARGETS, {"zhipu": "live", "rotate236": "rotation"})
        for slot in registry.SLOTS:
            registered = registry.load(slot)
            self.assertTrue(control.valid_params(PARAMS, slot.env))
            self.assertEqual(registered.projection(PARAMS)["params"], PARAMS)
            self.assertEqual(registered.projection()["strategyId"], slot.strategy_id)
            for invalid in (None, dict(PARAMS, samples=True), dict(PARAMS, usage=1.0),
                            dict(PARAMS, side="long"), dict(PARAMS, secret="hidden")):
                self.assertNotIn("params", registered.projection(invalid))
                self.assertFalse(control.valid_params(invalid, slot.env))

    def test_manifest_only_update(self):
        self.write(name="新版 2", version="v2", limits=dict(self.original["limits"], usage=[1, 80]))
        self.assertEqual(registry.load(registry.SINGLE).name, "新版 2")
        self.assertEqual(registry.load(registry.SINGLE).projection()["strategyVersion"], "v2")
        self.assertFalse(control.valid_params(PARAMS, "live"))
        self.assertTrue(control.valid_params(dict(PARAMS, usage=80), "live"))
        self.assertTrue(control.valid_params(PARAMS, "rotation"))

    def test_bad_identity_scope_and_fields(self):
        for change in (dict(abi=True), dict(abi=1.0), dict(abi=2), dict(strategy_id="rotate236"),
                       dict(engine_id="ROTATE236"), dict(schedule=None), dict(version="../v2"),
                       dict(name="  "), dict(name="<b>x</b>"), dict(unit="other.service"),
                       dict(subdir="/tmp"), dict(extra=99), dict(limits={}), dict(limits=[])):
            with self.subTest(change=change):
                self.write(**change)
                self.assertIsNone(registry.registration(registry.SINGLE))
                self.assertFalse(control.valid_params(PARAMS, "live"))
        self.file.write_bytes((self.root / "rotation/manifest.json").read_bytes())
        self.assertIsNone(registry.registration(registry.SINGLE))
        self.assertIsNotNone(registry.registration(registry.POOL))

    def test_no_expansion_or_type_coercion(self):
        for key, bounds in (("days", [59, 60]), ("samples", [1, 2]), ("score", [0, 1]),
                            ("stop", [1, 101]), ("usage", [True, 50]), ("stop", [2.0, 3]),
                            ("stop", [5, 4]), ("usage", [1, 2, 3]), ("side", [1, 1])):
            with self.subTest(key=key, bounds=bounds):
                self.write(limits={**self.original["limits"], key:bounds})
                self.assertIsNone(registry.registration(registry.SINGLE))

    def test_invalid_or_untrusted_files(self):
        raw = self.file.read_bytes()
        for damaged in (b"", b"[]", b"x"*4097, b'{"abi":1,' + raw[1:], b"\xff", b"["*1800 + b"]"*1800):
            self.file.write_bytes(damaged)
            self.assertIsNone(registry.registration(registry.SINGLE))
        self.file.write_bytes(raw)
        self.file.chmod(0o666)
        self.assertIsNone(registry.registration(registry.SINGLE))
        self.file.chmod(0o644)
        self.file.parent.chmod(0o777)
        self.assertIsNone(registry.registration(registry.SINGLE))
        self.file.parent.chmod(0o755)
        self.file.unlink()
        self.assertIsNone(registry.registration(registry.SINGLE))
        self.file.symlink_to(SOURCE / "zhipu/manifest.json")
        self.assertIsNone(registry.registration(registry.SINGLE))

    def test_missing_registration_blocks_start_and_budget_but_never_stop(self):
        self.file.unlink()
        now = int(time.time())
        box = base64.b64encode(bytes(512)).decode()
        job = dict(id="0"*32, until=now + 90, box=box)
        common = dict(id=job["id"], ts=now, ip=control.IP, proof="0"*64, env="live", strategy="zhipu")
        dummy = Mock()
        for op in ("start", "budget"):
            cmd = dict(common, op=op, cap="1.00", hedge=True, isolated=True)
            if op == "start":
                cmd.update(schedule=control.ZHIPU_SCHEDULE, params=PARAMS)
            dummy.decrypt.return_value = control.encode(cmd)
            with self.assertRaisesRegex(control.Rejected, "not_ready"):
                control.unseal(dummy, job)
        for targeted in (True, False):
            cmd = dict(common, op="stop")
            if not targeted:
                del cmd["strategy"]
            dummy.decrypt.return_value = control.encode(cmd)
            self.assertEqual(control.unseal(dummy, job), cmd)


if __name__ == "__main__":
    if len(sys.argv) > 1 and not sys.argv[1].startswith("-"):
        SOURCE = Path(sys.argv.pop(1)).resolve()
    unittest.main()
