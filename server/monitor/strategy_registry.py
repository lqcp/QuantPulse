"""Trusted execution routes, independent of an installed calculation package.

Legacy packages can narrow numerical limits. No package can select a unit,
directory, account, ledger, symbol universe, confirmation scope or order prefix.
Read the current release on demand so failed registration cannot block Stop.
"""
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from types import MappingProxyType

_INSTALLED_ROOT = Path("/opt/quantpulse6/current/strategy")
ROOT = _INSTALLED_ROOT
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

    @property
    def modes(self):
        return ("live",) if self.single else ("paper", "live")


@dataclass(frozen=True)
class AccountStrategy:
    strategy_id: str
    modes: tuple

    @property
    def session_modes(self):
        return tuple(mode for mode in self.modes if mode != "preview")


@dataclass(frozen=True)
class AccountRegistration(AccountStrategy):
    name: str
    version: str
    digest: str
    folder: Path
    runner_bytes: bytes = field(repr=False)
    hedge_bytes: bytes = field(repr=False)

    def matches(self, request):
        return (type(request) is dict and request.get("mode") in self.session_modes
                and request.get("strategy") == self.strategy_id
                and request.get("strategyDigest") == self.digest)


SINGLE = Slot("zhipu", "zhipu", "ZHIPUUSDT", "live", "half-hour-live.service",
              "", "hhL6", 1, "zhipu-fixed-20261222-v1")
POOL = Slot("rotation", "rotate236", "ROTATE236", "rotation", "half-hour-rotation.service",
            "rotation", "hhR11", 236)
# The catalog covers both scopes. Only single-target slots may select a
# native engine, symbol universe, order prefix or RUN.json authorization.
BNB = AccountStrategy("bnb_fee_hedge", ("preview", "paper", "live"))
ACCOUNT_STRATEGIES = (BNB,)
SLOTS = (SINGLE, POOL)
CATALOG = MappingProxyType({s.strategy_id: s for s in SLOTS + ACCOUNT_STRATEGIES})
BY_ID = MappingProxyType({s.strategy_id: s for s in SLOTS})
BY_ENV = MappingProxyType({s.env: s for s in SLOTS})
BY_RUN = MappingProxyType({s.run: s for s in SLOTS})
RUNTIME_STATES = frozenset(("STARTING", "READY", "BUSY", "FAULT", "DETACHED", "REVOKED", "OBSERVING"))
RISK_LIMITS = MappingProxyType({key: LIMITS[key] for key in ("stop", "usage")})


def runtime(health):
    """A valid heartbeat can come from a running core with no attached strategy."""
    state = health.get("strategyState")
    if type(state) is not str or state not in RUNTIME_STATES:
        return {}
    return dict(strategyState=state, entryAuthorized=(
        state in ("READY", "BUSY") and health.get("entryAuthorized") is True))


def observing(health, venue, now):
    """An idle core has no activation. Expose its mode, never raw account observations."""
    return (health.get("strategyState") == "OBSERVING" and health.get("state") == "READ_ONLY"
            and health.get("venue") == venue and health.get("controlVersion") == 6
            and health.get("entryAuthorized") is False and "activationId" not in health
            and "plugin" not in health and type(health.get("at")) is int
            and -5000 <= now * 1000 - health["at"] <= 20000)


def observer_status(folder, venue, now):
    try:
        health = metadata(folder / "health.json", 65536)
        if observing(health, venue, now):
            return runtime(health)
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def confirmed_runtime(registered, permit, health, venue, now):
    """Expose only state flags for this exact session, never raw health data."""
    issued = permit.get("issuedAt")
    if (permit.get("run") is True and type(issued) is int and issued > 0
            and type(permit.get("id")) is str and re.fullmatch("[0-9a-f]{32}", permit["id"])
            and registered.matches(permit) and registered.matches(health)
            and health.get("activationId") == permit["id"]
            and type(health.get("issuedAt")) is int and health["issuedAt"] == issued
            and health.get("venue") == venue and health.get("controlVersion") == 6
            and type(health.get("entryAuthorized")) is bool
            and type(health.get("at")) is int and health["at"] >= issued * 1000
            and -5000 <= now * 1000 - health["at"] <= 20000
            and (venue == "demo" or (permit.get("symbol") == registered.slot.engine_id
                 and registered.accepts(permit.get("params")) and registered.accepts(health.get("params"))
                 and permit["params"] == health["params"]))):
        return runtime(health)
    return {}


def metadata(path, limit):
    """Bounded local reads. Never follow links or open a FIFO for a blocking read."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        _guard(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= limit)
        raw = src.read(limit + 1)
        _guard(len(raw) == info.st_size and _stamp(info) == _stamp(path.lstat()))
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _guard(type(value) is dict)
    return value


@dataclass(frozen=True)
class Registration:
    slot: Slot
    name: str
    version: str
    limits: MappingProxyType
    strategy_id: str
    cadence: int = 0
    digest: str = ""

    @property
    def binding(self):
        if self.digest:
            return dict(id=self.strategy_id, version=self.version,
                        cadence=self.cadence, digest=self.digest)
        return None

    def matches(self, record):
        if not self.digest:
            return "plugin" not in record
        p = record.get("plugin")
        return type(p) is dict and type(p.get("cadence")) is int and p == self.binding

    def risk_params(self, risk):
        # Keep the legacy ledger shape. Only these two risk controls have meaning
        # for external workers. They are never interpreted as strategy parameters.
        if self.digest and type(risk) is dict and risk.keys() == RISK_LIMITS.keys():
            params = dict(days=60, samples=1, score=0, side="both", **risk)
            if self.accepts(params):
                return params
        return None

    def accepts(self, params):
        return (type(params) is dict and set(params) == set(self.limits) | {"side"}
                and params["side"] == "both"
                and all(type(params[k]) is int and lo <= params[k] <= hi
                        for k, (lo, hi) in self.limits.items()))

    def projection(self, params=None):
        """Publish reviewed metadata and confirmed user settings for the active ABI."""
        if self.digest:
            result = dict(strategyId=self.strategy_id, strategyVersion=self.version,
                          strategyRoute=self.slot.strategy_id, strategyAbi=2,
                          strategyCadenceSec=self.cadence, pluginDigest=self.digest,
                          parameterLimits=dict(RISK_LIMITS))
            if self.accepts(params):
                result["risk"] = {k: params[k] for k in RISK_LIMITS}
            return result
        result = dict(strategyId=self.strategy_id, strategyVersion=self.version,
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


def _trusted(info, owner):
    _guard(info.st_uid == owner and not info.st_mode & 0o022)


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns


def _trusted_tree(directory):
    # Installed packages are root-owned, independent of the reading service's
    # uid. Only an explicitly injected offline tree may belong to the tester.
    root = ROOT.lstat()
    owner = root.st_uid
    _guard(owner == 0 or (ROOT != _INSTALLED_ROOT and owner == os.geteuid()))
    stamps = {}
    for path, info in ((ROOT, root), (directory, directory.lstat())):
        _trusted(info, owner)
        _guard(stat.S_ISDIR(info.st_mode))
        stamps[path] = _stamp(info)
    return owner, stamps


@lru_cache(maxsize=6)
def _hash_worker(path, raw, stamp):
    # Status polling may inspect one package several times. Reuse only a
    # completed hash for the exact manifest and unchanged trusted inode.
    digest = hashlib.sha256(raw + b"\0")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        _guard(_stamp(info) == stamp)
        left = info.st_size
        while left:
            data = src.read(min(1 << 20, left))
            _guard(data)
            left -= len(data)
            digest.update(data)
        _guard(_stamp(os.fstat(src.fileno())) == stamp)
    return digest.hexdigest()


def _worker_digest(directory, venue, raw, owner):
    path = directory / ("worker-" + venue)
    info = path.lstat()
    _trusted(info, owner)
    _guard(stat.S_ISREG(info.st_mode) and info.st_mode & 0o111 and not info.st_mode & 0o6000
           and 0 < info.st_size <= 64 * 1024 * 1024)
    digest = _hash_worker(path, raw, _stamp(info))
    _guard(_stamp(info) == _stamp(path.lstat()))
    return digest


def _account_file(path, owner, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as src:
        info = os.fstat(src.fileno())
        _trusted(info, owner)
        _guard(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
               and 0 < info.st_size <= limit)
        raw = src.read(limit + 1)
        _guard(len(raw) == info.st_size and b"\0" not in raw)
        return raw, _stamp(info)


def _account_manifest(raw):
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _guard(type(doc) is dict and set(doc) == {
        "strategy_id", "name", "version", "kind", "symbol", "scope",
        "entrypoint", "modes", "live", "params", "rules", "autoStart"})
    _guard(doc["strategy_id"] == BNB.strategy_id and doc["kind"] == "fee_hedge"
           and doc["scope"] == "account" and doc["symbol"] == "BNBUSDT"
           and doc["entrypoint"] == "runner.py" and doc["modes"] == list(BNB.modes)
           and doc["live"] is True and doc["autoStart"] is False)
    _guard(type(doc["name"]) is str and doc["name"] == doc["name"].strip()
           and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 ·_+().（）-]{1,64}", doc["name"]))
    # 2.0 still bundled an execution loop. Only accept the policy-only API.
    _guard(type(doc["version"]) is str and re.fullmatch(r"2\.[1-9][0-9]{0,5}\.[0-9]{1,6}", doc["version"]))
    params = doc["params"]
    _guard(params == {"budgetUSDT": {"type": "decimal", "decimals": 2, "required": True}}
           and type(params["budgetUSDT"]["decimals"]) is int
           and params["budgetUSDT"]["required"] is True)
    # Policy values belong to the package. Check the metadata contract,
    # without copying the strategy's thresholds into the control plane.
    rules = doc["rules"]
    _guard(type(rules) is dict and set(rules) == {
        "leverage", "initial_margin_pct", "cash_floor_pct", "add_below_pct",
        "restore_pct", "release_above_pct", "convert_buffer_pct", "fee_buffer_pct",
        "taker_pct"} and type(rules["leverage"]) is int
        and all(type(v) in (int, float) and 0 < v < float("inf") for v in rules.values()))
    return doc


def bnb_registration():
    """Pin a trusted account package without importing or executing its code."""
    try:
        directory = ROOT / BNB.strategy_id
        owner, stamps = _trusted_tree(directory)
        folder = directory.resolve(strict=True)
        parts = []
        for name, limit in (("manifest.json", 4096), ("runner.py", 262144), ("hedge.py", 262144)):
            path = directory / name
            raw, stamps[path] = _account_file(path, owner, limit)
            parts.append(raw)
        _guard(all(_stamp(path.lstat()) == stamp for path, stamp in stamps.items()))
        doc = _account_manifest(parts[0])
        digest = hashlib.sha256(b"\0".join(parts)).hexdigest()
        return AccountRegistration(BNB.strategy_id, BNB.modes, doc["name"], doc["version"],
                                   digest, folder, parts[1], parts[2])
    except (OSError, ValueError, RuntimeError):
        return None


def load(slot, venue="live"):
    """Reject wrong identities, malformed/untrusted manifests and wider scopes."""
    _guard(slot in SLOTS and (venue == "live" or (venue == "demo" and slot == POOL)))
    directory = ROOT / slot.plugin
    owner, stamps = _trusted_tree(directory)
    manifest = directory / "manifest.json"
    fd = os.open(manifest, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(fd)
        _trusted(info, owner)
        _guard(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 4096)
        raw = src.read(4097)
        _guard(len(raw) == info.st_size)
    stamps[manifest] = _stamp(info)
    _guard(all(_stamp(path.lstat()) == stamp for path, stamp in stamps.items()))
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _guard(type(doc) is dict and type(doc.get("abi")) is int and doc["abi"] in (1, 2))
    common = {"abi", "engine_id", "strategy_id", "name", "version"}
    _guard(set(doc) == common | ({"schedule", "limits"} if doc["abi"] == 1 else {"cadence_sec"})
           and doc["engine_id"] == slot.engine_id)
    name, version = doc["name"], doc["version"]
    _guard(type(name) is str and name == name.strip()
           and re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9 ·_+().（）-]{1,64}", name))
    _guard(type(version) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", version))
    if doc["abi"] == 2:
        sid, cadence = doc["strategy_id"], doc["cadence_sec"]
        _guard(type(sid) is str and re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", sid)
               and sid not in {s.strategy_id for s in ACCOUNT_STRATEGIES}
               and type(cadence) is int and 1 <= cadence <= 86400)
        digest = _worker_digest(directory, venue, raw, owner)
        _guard(all(_stamp(path.lstat()) == stamp for path, stamp in stamps.items()))
        fixed = MappingProxyType(dict(RISK_LIMITS, days=(60, 60), samples=(1, 1), score=(0, 0)))
        return Registration(slot, name, version, fixed, sid, cadence, digest)
    _guard(doc["strategy_id"] == slot.strategy_id and doc["schedule"] == slot.schedule)
    limits = doc["limits"]
    bounds = SINGLE_LIMITS if slot.single else LIMITS
    _guard(type(limits) is dict and set(limits) == set(bounds))
    for key, (low, high) in bounds.items():
        pair = limits[key]
        _guard(type(pair) is list and len(pair) == 2 and all(type(v) is int for v in pair)
               and low <= pair[0] <= pair[1] <= high)
    return Registration(slot, name, version, MappingProxyType({k: tuple(v) for k, v in limits.items()}),
                        slot.strategy_id)


def registration(slot, venue="live"):
    if slot is BNB:
        return bnb_registration() if venue in BNB.modes else None
    try:
        return load(slot, venue)
    except (OSError, ValueError, RecursionError):
        return None
