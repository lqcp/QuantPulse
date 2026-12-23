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
