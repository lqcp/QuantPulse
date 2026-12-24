"""Apply the existing synthetic waiting-slot fixture to new metadata cases."""
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import strategy_registry as registry
import test_waiting as fixture


class Projection(unittest.TestCase):
    # Borrow a fixture without re-running the previous version's tests.
    replace = fixture.InitialSlot.replace
    advance = fixture.InitialSlot.advance
    seed = fixture.InitialSlot.seed
    permit = fixture.InitialSlot.permit
    candles = fixture.InitialSlot.candles
    snapshot = fixture.InitialSlot.snapshot
    change = fixture.InitialSlot.change

    def setUp(self):
        fixture.InitialSlot.setUp(self)
        base = self.root.parent / "plugins"
        for slot in registry.SLOTS:
            (base / slot.plugin).mkdir(parents=True)
            shutil.copyfile(registry.ROOT / slot.plugin / "manifest.json", base / slot.plugin / "manifest.json")
        patcher = patch.object(registry, "ROOT", base)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.file = base / "rotation/manifest.json"

    def items(self):
        return {s["run"]: s for s in self.snapshot()["strategies"]}

    def test_owner_params_both_legacy_run_ids(self):
        items = self.items()
        for slot in registry.SLOTS:
            item = items[slot.run]
            self.assertEqual(item["version"], slot.engine_id)
            self.assertEqual(item["params"], fixture.PARAMS)
            self.assertEqual(item["strategyId"], slot.strategy_id)
        doc = json.loads(self.file.read_text())
        self.file.write_text(json.dumps(dict(doc, name="轮选2", version="v2")))
        updated = self.items()
        self.assertEqual(items[registry.SINGLE.run], updated[registry.SINGLE.run])
        self.assertEqual(updated[registry.POOL.run]["name"], "轮选2")
        self.assertEqual(updated[registry.POOL.run]["strategyVersion"], "v2")
        self.assertEqual(updated[registry.POOL.run]["run"], registry.POOL.run)

    def test_unregistered_slot_isolated_in_snapshot(self):
        self.file.unlink()
        result = self.items()
        self.assertEqual(result[registry.SINGLE.run]["params"], fixture.PARAMS)
        item = result[registry.POOL.run]
        self.assertFalse(item["ready"] or item["enabled"])
        self.assertNotIn("params", item)
        self.assertNotIn("parameterLimits", item)

    def test_read_only_core_never_inherits_the_previous_account_view(self):
        for path in (self.file, self.rot / "RUN.json"):
            path.unlink()
        info = dict(controlVersion=6, at=fixture.f.NOW*1000, venue="live", entryAuthorized=False,
                    strategyState="OBSERVING", state="READ_ONLY", observation=dict(private="private details"))
        (self.rot / "health.json").write_text(json.dumps(info))
        item = self.items()[registry.POOL.run]
        self.assertFalse(item["enabled"] or item["account"]["managed"] or item["entryAuthorized"])
        self.assertEqual(item["strategyState"], "OBSERVING")
        self.assertNotIn("private details", json.dumps(item))

    def test_unconfirmed_params_suppressed(self):
        for name in ("RUN.json", "health.json"):
            path = self.rot / name
            original = path.read_bytes()
            doc = json.loads(original)
            doc["params"]["samples"] = True
            path.write_text(json.dumps(doc))
            self.assertNotIn("params", self.items()[registry.POOL.run])
            path.write_bytes(original)
        self.change(self.rot, activation=dict(id=fixture.f.ID, issuedAt=fixture.f.NOW,
                                             params=dict(fixture.PARAMS, usage=99)))
        self.assertNotIn("params", self.items()[registry.POOL.run])

    def test_v2_projection_is_bound_to_session_package_and_cadence(self):
        self.file.write_text(json.dumps(dict(abi=2, engine_id=registry.POOL.engine_id, strategy_id="custom",
                                             name="外部计算", version="2.1", cadence_sec=37)))
        worker = self.file.parent / "worker-live"
        worker.write_bytes(b"fixture")
        worker.chmod(0o700)
        package = registry.load(registry.POOL)
        for name in ("RUN.json", "health.json"):
            path = self.rot / name
            doc = json.loads(path.read_text())
            doc["plugin"] = package.binding
            if name == "health.json":
                doc.update(strategyState="READY", entryAuthorized=True)
            path.write_text(json.dumps(doc))
        self.change(self.rot, activation=dict(id=fixture.f.ID, issuedAt=fixture.f.NOW,
                                             params=fixture.PARAMS, plugin=package.binding),
                    done=fixture.f.NOW // package.cadence * package.cadence)
        item = self.items()[registry.POOL.run]
        self.assertEqual(item["name"], package.name)
        self.assertEqual(item["strategyId"], "custom")
        self.assertEqual(item["strategyCadenceSec"], 37)
        self.assertEqual(item["historyScope"], "route")
        self.assertEqual(item["risk"], dict(stop=30, usage=100))
        self.assertNotIn("params", item)
        self.assertEqual(item["status"], "OFF_SESSION")
        self.assertTrue(item["entryAuthorized"] and item["account"]["managed"])
        path = self.rot / "health.json"
        original = fixture.report._owner_funds
        def while_reading(run, *args, **kwargs):
            if run == registry.POOL.run:
                path.write_text(json.dumps(dict(doc, strategyState="BUSY")))
            return original(run, *args, **kwargs)
        with patch.object(fixture.report, "_owner_funds", while_reading):
            busy = self.items()[registry.POOL.run]
            self.assertEqual(busy["strategyState"], "BUSY")
            self.assertTrue(busy["entryAuthorized"])
        path.write_text(json.dumps(dict(doc, strategyState="FAULT")))
        fault = self.items()[registry.POOL.run]
        self.assertEqual(fault["strategyState"], "FAULT")
        self.assertFalse(fault["entryAuthorized"] or fault["account"]["managed"])
        path.write_text(json.dumps(doc))
        self.change(self.rot, activation=dict(id=fixture.f.ID, issuedAt=fixture.f.NOW, params=fixture.PARAMS))
        stale = self.items()[registry.POOL.run]
        self.assertFalse(stale["entryAuthorized"] or stale["enabled"])
        self.assertNotIn("risk", stale)
        worker.write_bytes(b"other binary with same version")
        replacement = self.items()[registry.POOL.run]
        self.assertFalse(replacement["entryAuthorized"] or replacement["enabled"])
        self.assertNotEqual(replacement["pluginDigest"], package.digest)
        self.assertNotIn("risk", replacement)
