"""Trusted host bindings for the two APK v14 slots and their strategy metadata.

An installed strategy can narrow numerical limits. It cannot select a unit,
directory, account, ledger, symbol universe, confirmation scope or order prefix.
Read the current release on demand so failed registration cannot block Stop.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType

ROOT = Path("/opt/quantpulse6/current/strategy")
UNIVERSE = Path("/opt/half_hour_live/native-v11/universe.json")
UNIVERSE_HASH = "38b21520b16b3097e9abae4652743604554152e16e1831f6ab24150eb49e7e4c"

# stop and score are tenths of a percent, usage is a whole percent.
LIMITS = MappingProxyType(dict(days=(30, 90), stop=(1, 100), samples=(1, 90),
                              score=(0, 50), usage=(1, 100)))
SINGLE_LIMITS = MappingProxyType(dict(LIMITS, days=(60, 60), samples=(1, 1), score=(0, 0)))


@dataclass(frozen=True)
class Slot:
    plugin: str
    strategy_id: str
    engine_id: str
    env: str
    unit: str
    subdir: str
    order_prefix: str
    expected: int
    schedule: object = None

    @property
    def run(self):
        return "live/baseline/" + self.engine_id

    @property
    def single(self):
        return self.expected == 1


SINGLE = Slot("zhipu", "zhipu", "ZHIPUUSDT", "live", "half-hour-live.service",
              "", "hhL6", 1, "zhipu-fixed-20261222-v1")
POOL = Slot("rotation", "rotate236", "ROTATE236", "rotation", "half-hour-rotation.service",
            "rotation", "hhR11", 236)
SLOTS = (SINGLE, POOL)
BY_ID = MappingProxyType({s.strategy_id: s for s in SLOTS})
BY_ENV = MappingProxyType({s.env: s for s in SLOTS})
BY_RUN = MappingProxyType({s.run: s for s in SLOTS})


@dataclass(frozen=True)
class Registration:
    slot: Slot
    name: str
    version: str
    limits: MappingProxyType

    def accepts(self, params):
        return (type(params) is dict and set(params) == set(self.limits) | {"side"}
                and params["side"] == "both"
                and all(type(params[k]) is int and lo <= params[k] <= hi
                        for k, (lo, hi) in self.limits.items()))

    def projection(self, params=None):
        """Publish only reviewed metadata and confirmed six-field parameters."""
        result = dict(strategyId=self.slot.strategy_id, strategyVersion=self.version,
                      parameterLimits=dict(self.limits))
        if self.accepts(params):
            result["params"] = dict(params)
        return result


def _guard(test):
    if not test:
        raise ValueError("invalid strategy registration")


def _unique(pairs):
    obj = dict(pairs)
    _guard(len(obj) == len(pairs))
    return obj


def _trusted(info):
    _guard(info.st_uid == os.geteuid() and not info.st_mode & 0o022)


def load(slot):
    """Reject wrong identities, malformed/untrusted manifests and wider scopes."""
    _guard(slot in SLOTS)
    directory = ROOT / slot.plugin
    for parent in (ROOT, directory):
        info = parent.lstat()
        _trusted(info)
        _guard(stat.S_ISDIR(info.st_mode))
    fd = os.open(directory / "manifest.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        _trusted(info)
        _guard(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 4096)
        raw = src.read(4097)
        _guard(len(raw) == info.st_size)
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _guard(type(doc) is dict and set(doc) == {
        "abi", "engine_id", "strategy_id", "name", "version", "schedule", "limits"})
    _guard(type(doc["abi"]) is int and doc["abi"] == 1
           and doc["engine_id"] == slot.engine_id and doc["strategy_id"] == slot.strategy_id
           and doc["schedule"] == slot.schedule)
    name, version = doc["name"], doc["version"]
    _guard(type(name) is str and name == name.strip()
           and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 ·_+().（）-]{1,64}", name))
    _guard(type(version) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", version))
    limits = doc["limits"]
    bounds = SINGLE_LIMITS if slot.single else LIMITS
    _guard(type(limits) is dict and set(limits) == set(bounds))
    for key, (low, high) in bounds.items():
        pair = limits[key]
        _guard(type(pair) is list and len(pair) == 2 and all(type(v) is int for v in pair)
               and low <= pair[0] <= pair[1] <= high)
    return Registration(slot, name, version, MappingProxyType({k: tuple(v) for k, v in limits.items()}))


def registration(slot):
    try:
        return load(slot)
    except (OSError, ValueError, RecursionError):
        return None
