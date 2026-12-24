"""Outbound-only phone control worker. Never print request or account data."""
import base64
import fcntl
import grp
import hashlib
import hmac
import http.client
import json
import os
import pwd
import re
import sqlite3
import pgstore
import ssl
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from decimal import Decimal
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import check_account
import bnb_control
import strategy_registry as registry


IP = "192.0.2.1"
# These are route keys. A plugin ID never selects a unit or a filesystem path.
SYMBOL = registry.SINGLE.engine_id
ZHIPU_SCHEDULE = registry.SINGLE.schedule
LIVE_TARGETS = {s.strategy_id: s.env for s in registry.SLOTS}
LIVE_SYMBOLS = {s.env: s.engine_id for s in registry.SLOTS}
LIVE_LIMITS = registry.LIMITS
UNITS = {"paper": "half-hour-demo.service", **{s.env: s.unit for s in registry.SLOTS}}
GROUPS = {"paper": "hh-demo", **{s.env: "hh-live" for s in registry.SLOTS}}
ID = r"[0-9a-f]{32}"
PROOF = r"[0-9a-f]{64}"
AMOUNT = r"(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,8})?"
SETTLED = r"-?(?:0|[1-9][0-9]{0,15})(?:[.][0-9]{1,8})?"
KEY = r"[a-zA-Z0-9]{16,80}"
ACCOUNT_CODES = {
    "ok", "invalid_key", "ip_denied", "unsafe_key", "no_futures", "account_mode",
    "not_flat", "market_closed", "no_balance", "network", "clock", "validation_failed",
}
CODES = ACCOUNT_CODES | {
    "idle", "expired", "wrong_device", "already_bound", "not_bound", "already_running",
    "invalid_cap", "service_failed", "invalid_request", "not_ready", "ip_changed", "failed",
}


class Rejected(Exception):
    """Only fixed local status codes cross the worker boundary."""


def require(test, code="invalid_request"):
    if not test:
        raise Rejected(code)


def matches(pattern, value):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def amount(value):
    return matches(AMOUNT, value) and Decimal(value) > 0


def valid_params(params, env):
    """Only numerical settings can vary. Scope and directions belong to the strategy."""
    if type(env) is not str or env not in registry.BY_ENV:
        return False
    registered = registry.registration(registry.BY_ENV[env])
    return registered is not None and registered.accepts(params)


def installed(env):
    if env == "paper":
        return registry.registration(registry.POOL, "demo")
    return registry.registration(registry.BY_ENV[env])


def approved(env, cmd):
    """Bind each v2 Start/Budget to both the trusted route and exact package.

    The phone signs the public worker+manifest digest. Legacy commands cannot
    be interpreted as consent to a replacement v2 package, even with the same ID.
    """
    registered = installed(env)
    require(registered is not None, "not_ready")
    if registered.digest:
        require(cmd.get("strategy") == registered.strategy_id and
                cmd.get("plugin") == registered.digest and
                (env == "paper" or cmd.get("route") == registered.slot.strategy_id))
    else:
        require("plugin" not in cmd and "route" not in cmd)
    return registered


def encode(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False, ensure_ascii=False).encode("utf-8")


def decode(raw):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result
    obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    require(type(obj) is dict)
    return obj


def read_file(path, limit, private=True, owner=None):
    # Never follow a symlink or block on a FIFO in a service-owned directory.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        uid = os.geteuid() if owner is None else owner
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid, "not_ready")
        require(not (info.st_mode & (0o077 if private else 0o022)), "not_ready")
        data = f.read(limit + 1)
        require(0 < len(data) <= limit, "not_ready")
        return data


def sync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, obj, group=None, create=False):
    """Fsync before exposing the file. Initial credentials must never replace a file."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".control-")
    try:
        with os.fdopen(fd, "wb") as f:
            if group is not None:
                os.fchown(fd, -1, grp.getgrnam(group).gr_gid)
                os.fchmod(fd, 0o640)
            f.write(encode(obj))
            f.flush()
            os.fsync(fd)
        if create:
            os.link(name, path, follow_symlinks=False)
            os.unlink(name)
        else:
            os.replace(name, path)
        sync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def remove(path):
    path.unlink(missing_ok=True)
    sync_dir(path.parent)


def same_file(fd, path):
    info = os.fstat(fd)
    current = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and os.path.samestat(info, current), "not_ready")
    return info


@contextmanager
def allocation_lock(directory, create=False):
    """One persistent inode shared with engine entry authorization.

    Never replace it, block an emergency stop waiting for the engine, or
    silently recreate a missing lock while a strategy is active.
    """
    path = directory / "allocation.lock"
    group = grp.getgrnam(GROUPS["live"]).gr_gid
    flags = os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    new = False
    if create:
        try:
            fd = os.open(path, flags | os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            new = True
        except FileExistsError:
            pass
    if not new:
        try:
            fd = os.open(path, flags | os.O_RDONLY)
        except OSError:
            raise Rejected("not_ready") from None
    try:
        if new:
            os.fchown(fd, -1, group)
            os.fchmod(fd, 0o640)
            os.fsync(fd)
            sync_dir(directory)
        info = same_file(fd, path)
        require(info.st_uid == os.geteuid() and info.st_gid == group
                and stat.S_IMODE(info.st_mode) == 0o640, "not_ready")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("not_ready") from None
        same_file(fd, path)
        yield fd
    finally:
        os.close(fd)


def request(host, method, path, body=None, token=None, limit=4096):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    with closing(http.client.HTTPSConnection(host, timeout=5, context=context)) as conn:
        conn.set_debuglevel(0)
        headers = {} if token is None else {
            "Content-Type": "application/json", "Authorization": "Bearer " + token,
        }
        conn.request(method, path, body, headers=headers)
        with conn.getresponse() as response:
            require(response.status == 200, "network")
            data = response.read(limit + 1)
            require(len(data) <= limit and response.length in (0, None), "network")
            return data


def systemctl(*args, timeout=6):
    result = subprocess.run(
        ["/usr/bin/systemctl", *args], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=timeout, check=True, text=True,
    )
    return result.stdout


def service(env):
    output = systemctl("show", "--property=LoadState,ActiveState,UnitFileState", UNITS[env])
    state = dict(row.split("=", 1) for row in output.splitlines() if "=" in row)
    require(state.get("LoadState") == "loaded", "not_ready")
    return state["ActiveState"], state["UnitFileState"]


def running(state):
    # A transitional unit must not be treated as safe to rebind or restart.
    return state[0] not in ("inactive", "failed")


def fresh(job, command):
    now = int(time.time())
    require(type(job.get("until")) is int and type(command.get("ts")) is int)
    require(now < job["until"] <= now + 110 and now - 90 <= command["ts"] <= now + 20,
            "expired")


def unseal(private_key, job):
    require(set(job) == {"id", "until", "box"} and type(job["box"]) is str)
    try:
        box = base64.b64decode(job["box"], validate=True)
        require(len(box) == 512)
        plain = private_key.decrypt(box, padding.OAEP(
            mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA256(), label=None))
        cmd = decode(plain)
    except Exception:
        raise Rejected("invalid_request") from None
    require(cmd.get("id") == job["id"] and cmd.get("ip") == IP)
    require(matches(PROOF, cmd.get("proof")))
    fresh(job, cmd)
    env, op = cmd.get("env"), cmd.get("op")
    fields = {"id", "ts", "env", "op", "ip", "proof"}
    require(env in ("paper", "live"))
    if op in ("bnb_start","bnb_stop"):
        fields.add("strategy")
        require(cmd.get("strategy") == registry.BNB.strategy_id and env in registry.BNB.session_modes)
        if op=="bnb_start":
            fields.update(("cap","rounds","dedicated"))
            require(cmd.get("dedicated") is True)
            require(type(cmd.get("rounds")) is int and 1 <= cmd["rounds"] <= 48)
            require(matches(r"(?:0|[1-9][0-9]{0,7})(?:[.][0-9]{1,2})?",cmd.get("cap"))
                    and amount(cmd["cap"]), "invalid_cap")
        require(set(cmd)==fields)
        return cmd
    require(op in (("start", "stop") if env == "paper" else ("bind", "start", "stop", "budget")))
    if op == "bind":
        fields.update(("key", "secret"))
        require(matches(KEY, cmd.get("key")) and matches(KEY, cmd.get("secret")), "invalid_key")
    elif env == "live" and op == "stop" and ("strategy" in cmd or "route" in cmd):
        # A missing or damaged plugin must never make Stop unavailable.
        key = "route" if "route" in cmd else "strategy"
        fields.add(key)
        require(type(cmd[key]) is str and cmd[key] in LIVE_TARGETS)
    elif env == "paper" and op == "start":
        if approved("paper", cmd).digest:
            fields.update(("strategy", "plugin"))
    elif env == "live" and op in ("start", "budget"):
        # Do not silently reinterpret the old notional-limit confirmation.
        fields.update(("cap", "isolated", "hedge", "strategy"))
        route = cmd.get("route", cmd.get("strategy"))
        require(type(route) is str and route in LIVE_TARGETS)
        require(cmd.get("isolated") is True and cmd.get("hedge") is True)
        require(amount(cmd.get("cap")), "invalid_cap")
        registered = approved(LIVE_TARGETS[route], cmd)
        slot = registered.slot
        if registered.digest:
            fields.update(("route", "plugin"))
            if op == "start":
                fields.add("risk")
                require(registered.risk_params(cmd.get("risk")) is not None)
        elif op == "start":
            fields.add("params")
            require(registered.accepts(cmd.get("params")))
            if slot.schedule is not None:
                # All clients must explicitly confirm the reviewed three-window strategy.
                fields.add("schedule")
                require(cmd.get("schedule") == slot.schedule)
    require(set(cmd) == fields)
    return cmd


class Controller:
    def __init__(self, root=Path("/")):
        self.state = root / "var/lib/half-hour-control"
        self.credentials = root / "etc/half-hour-live/credentials"
        self.dirs = {env: root / "var/lib" / unit.removesuffix(".service")
                     for env, unit in UNITS.items()}
        for slot in registry.SLOTS:
            self.dirs[slot.env] = self.dirs["live"] / slot.subdir
        self.owners = {env: pwd.getpwnam(name).pw_uid for env, name in GROUPS.items()}
        for path in (self.state, self.credentials.parent, root / "etc/half-hour-control"):
            info = path.lstat()
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                    and not info.st_mode & 0o077, "not_ready")
        self.identities = {}
        for env, directory in self.dirs.items():
            info = directory.lstat()
            require(stat.S_ISDIR(info.st_mode), "not_ready")
            self.identities[env] = info
            self.verify_directory(env)
            grp.getgrnam(GROUPS[env])
        self.host = read_file(root / "etc/half-hour-mobile/host", 160, False).decode("ascii").strip()
        require(matches(r"[a-z0-9]+[.]execute-api[.]ap-southeast-2[.]amazonaws[.]com", self.host),
                "not_ready")
        self.token = read_file(root / "etc/half-hour-mobile/uplink", 128).decode("ascii").strip()
        require(matches(r"[!-~]{13,93}", self.token), "not_ready")
        pem = read_file(root / "etc/half-hour-control/box.pem", 8192)
        self.key = serialization.load_pem_private_key(pem, password=None)
        require(isinstance(self.key, rsa.RSAPrivateKey) and self.key.key_size == 4096, "not_ready")
        self.ip_result, self.next_check = "not_ready", 0

    def verify_directory(self, env):
        current = self.dirs[env].lstat()
        require(stat.S_ISDIR(current.st_mode) and os.path.samestat(current, self.identities[env]),
                "not_ready")
        if env in LIVE_SYMBOLS:
            require(current.st_uid == self.owners[env] and not current.st_mode & 0o022, "not_ready")
        return self.dirs[env]

    def open(self):
        self.lock = (self.state / "worker.lock").open("a")
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if pgstore.PG:
            self.db = pgstore.Store("qp_control")
            with self.db:
                self.db.execute("INSERT INTO status(singleton,lastId,available,cap) "
                                "VALUES(1,'','0','0') ON CONFLICT(singleton) DO NOTHING")
            return
        self.db = sqlite3.connect(str(self.state / "control.db"))
        self.db.executescript("""
            PRAGMA synchronous=FULL;
            PRAGMA trusted_schema=OFF;
            CREATE TABLE IF NOT EXISTS receipt(id TEXT PRIMARY KEY, result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS status(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                lastId TEXT NOT NULL, available TEXT NOT NULL, cap TEXT NOT NULL);
            INSERT OR IGNORE INTO status VALUES(1,'','0','0');
        """)

    def close(self):
        self.db.close()
        self.lock.close()

    def verify_ip(self, force=False):
        if force or time.monotonic() >= self.next_check:
            try:
                ip = request("checkip.amazonaws.com", "GET", "/", limit=64).strip()
                self.ip_result = "ok" if ip == IP.encode("ascii") else "ip_changed"
            except Exception:
                self.ip_result = "network"
            self.next_check = time.monotonic() + (300 if self.ip_result == "ok" else 30)
        return self.ip_result

    def bound(self):
        try:
            record = decode(read_file(self.credentials, 2048))
        except FileNotFoundError:
            return None
        require(set(record) == {"apiKey", "secretKey", "proofHash"}
                and matches(KEY, record["apiKey"]) and matches(KEY, record["secretKey"])
                and matches(PROOF, record["proofHash"]), "not_ready")
        return record

    def validate(self, key, secret, *, binding=False, strategy=None, sibling=None):
        try:
            extra = {} if sibling is None else {"sibling":sibling}
            code, available = check_account.validate(key, secret, binding=binding, strategy=strategy, **extra)
            require(code in ACCOUNT_CODES and (code != "ok" or amount(available)),
                    "validation_failed")
        except Exception:
            code, available = "validation_failed", "0"
        with self.db:
            self.db.execute("UPDATE status SET available=?",
                            (available if code == "ok" else "0",))
        require(code == "ok", code)
        return Decimal(available)

    def armed(self, env, state):
        return (running(state) or state[1] != "disabled"
                or os.path.lexists(self.verify_directory(env) / "RUN.json"))

    def require_idle(self, env):
        if env == "paper":
            require(not running(service(env)), "already_running")
        else:
            self.verify_directory(env)
            require(not self.armed(env, service(env)), "already_running")

    def require_active(self, env):
        directory = self.verify_directory(env)
        require(service(env) == ("active","enabled") and
                os.path.lexists(directory / "RUN.json"), "not_ready")

    @contextmanager
    def positions_lock(self, stopping=False):
        """Same inode and lock order as the two engines. Never create or replace it."""
        directory = self.dirs["live"] / "shared"
        path = directory / "positions.lock"
        uid, gid = self.owners["live"], grp.getgrnam(GROUPS["live"]).gr_gid
        fd = None
        try:
            try:
                self.verify_directory("live")
                parent = directory.lstat()
                require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == uid
                        and parent.st_gid == gid and stat.S_IMODE(parent.st_mode) == 0o700, "not_ready")
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                info = same_file(fd, path)
                require(info.st_uid == uid and info.st_gid == gid
                        and stat.S_IMODE(info.st_mode) == 0o600, "not_ready")
                deadline = time.monotonic() + (2 if stopping else 0)
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        require(time.monotonic() < deadline, "not_ready")
                        time.sleep(0.05)
                same_file(fd, path)
            except (OSError, Rejected):
                if not stopping:
                    raise Rejected("not_ready") from None
                # A missing/damaged or permanently busy lock must never prevent
                # revocation. Only Stop can proceed, never a start or adjustment.
                if fd is not None:
                    os.close(fd)
                    fd = None
            yield fd, path
        finally:
            if fd is not None:
                os.close(fd)

    def stop_live(self, selected=None):
        failed = False
        targets = set()
        names = tuple(LIVE_SYMBOLS) if selected is None else (selected,)
        with self.positions_lock(stopping=True):
            for name in names:
                try:
                    permit = self.verify_directory(name) / "RUN.json"
                    if os.path.lexists(permit):
                        targets.add(name)
                        remove(permit)
                    if self.armed(name, service(name)):
                        targets.add(name)
                except Exception:
                    targets.add(name)
                    failed = True
        # Never hold the common lock while waiting for process termination.
        for name in sorted(targets):
            try:
                systemctl("disable", "--now", UNITS[name], timeout=65)
                require(not self.armed(name, service(name)), "service_failed")
            except Exception:
                failed = True
        require(not failed, "service_failed")

    def stop(self, env):
        if env in LIVE_SYMBOLS:
            return self.stop_live(env)
        # Revoke the entry permit first. Do not flatten or cancel any orders.
        try:
            directory = self.verify_directory(env)
            try:
                if env == "paper":
                    publish(directory / "PAUSE_ENTRIES", {"pause": True}, GROUPS[env])
                    publish(directory / "managed", {"control": 6}, GROUPS[env])
            finally:
                remove(directory / "RUN.json")
        finally:
            systemctl("disable", "--now", UNITS[env], timeout=65)
        state = service(env)
        require(not running(state) and state[1] == "disabled", "service_failed")

    def heartbeat(self, env, run):
        try:
            raw = read_file(self.verify_directory(env) / "health.json", 65536, False, self.owners[env])
            health = decode(raw)
            registered = installed(env)
            if not registered:
                return False
            venue = "demo" if env == "paper" else "live"
            if registered.digest:
                flags = registry.confirmed_runtime(registered, run, health, venue, time.time())
                return flags.get("strategyState") in ("READY", "BUSY")
            runtime = registry.runtime(health)
            return (registered.matches(run) and registered.matches(health)
                    and ("strategyState" not in health or runtime.get("strategyState") in ("READY", "BUSY"))
                    and health["controlVersion"] == 6 and health["activationId"] == run["id"]
                    and health.get("venue") == venue
                    and (env == "paper" or (registered.accepts(health.get("params"))
                         and health["params"] == run["params"]))
                    and health["issuedAt"] == run["issuedAt"]
                    and type(health["at"]) is int and health["at"] >= run["issuedAt"] * 1000
                    and -5000 <= int(time.time() * 1000) - health["at"] <= 20000)
        except (OSError, ValueError, KeyError, Rejected, RecursionError):
            return False

    def start(self, env, cmd, job, record=None):
        directory = self.verify_directory(env)
        require(not os.path.lexists(directory / "PAUSE"), "not_ready")
        require(env == "paper" or not os.path.lexists(directory / "PAUSE_ENTRIES"), "not_ready")
        run = dict(id=cmd["id"], issuedAt=int(time.time()), run=True)
        registered = approved(env, cmd)
        if registered.digest:
            run["plugin"] = registered.binding
        if env in LIVE_SYMBOLS:
            require(LIVE_TARGETS[cmd.get("route", cmd["strategy"])] == env)
            if registry.BY_ENV[env].subdir:
                for pause in ("PAUSE", "PAUSE_ENTRIES"):
                    require(not os.path.lexists(self.verify_directory("live") / pause), "not_ready")
            params = registered.risk_params(cmd.get("risk")) if registered.digest else cmd.get("params")
            require(registered.accepts(params))
            run.update(symbol=LIVE_SYMBOLS[env], notional=cmd["cap"], params=params)
            with self.positions_lock() as (shared, lockpath), allocation_lock(directory, create=True) as fd:
                self.require_idle(env)
                self.ensure_vacant(env)
                self.check_capital(env, cmd, record, Decimal(0))
                self.require_idle(env)
                self.ensure_vacant(env)
                same_file(fd, directory / "allocation.lock")
                same_file(shared, lockpath)
                require(installed(env) == registered, "not_ready")
                fresh(job, cmd)
                run["issuedAt"] = int(time.time())
                try:
                    publish(directory / "RUN.json", run, GROUPS[env], create=True)
                except FileExistsError:
                    raise Rejected("already_running") from None
        else:
            require(installed(env) == registered, "not_ready")
            fresh(job, cmd)
        # Release the global lock after durable approval, before launching the
        # engine. It must take the same lock for activation and fresh ownership.
        try:
            if env == "paper":
                publish(directory / "RUN.json", run, GROUPS[env])
                remove(directory / "PAUSE_ENTRIES")
            systemctl("enable", "--now", UNITS[env], timeout=30)
            deadline = time.monotonic() + 25
            while True:
                require(service(env) == ("active", "enabled"), "service_failed")
                if self.heartbeat(env, run):
                    if env in LIVE_SYMBOLS:
                        self.require_active(env)
                        require(self.live_run(env) == run, "service_failed")
                        if registered.digest:
                            self.activation_state(env, run)
                    elif registered.digest:
                        require(decode(read_file(directory / "RUN.json", 2048, False)) == run, "service_failed")
                    break
                require(time.monotonic() < deadline, "service_failed")
                time.sleep(1)
        except Exception:
            # Even a timed-out enable may have reached systemd.
            self.stop(env)
            raise Rejected("service_failed") from None

    def live_run(self, env="live"):
        path = self.verify_directory(env) / "RUN.json"
        run = decode(read_file(path, 1024, False))
        registered = installed(env)
        require(registered is not None and registered.matches(run), "not_ready")
        fields = {"id", "issuedAt", "run", "symbol", "notional", "params"}
        if registered.digest:
            fields.add("plugin")
        require(set(run) == fields
                and run["run"] is True and run["symbol"] == LIVE_SYMBOLS[env]
                and type(run["issuedAt"]) is int and matches(ID, run["id"])
                and amount(run["notional"]) and registered.accepts(run["params"]), "not_ready")
        return run

    def ledger(self, env):
        # A flat exchange alone is not enough. An ambiguous submission, partial
        # settlement or uncollected protective order can still reserve capital.
        path = self.verify_directory(env) / "ledger.db"
        try:
            if pgstore.PG:
                with pgstore.readonly(pgstore.SLOTS[env]) as db:
                    row = db.execute("SELECT data FROM state WHERE id=1 AND length(data)<=262144").fetchone()
                    require(row and isinstance(row[0], str), "not_ready")
                    state = decode(row[0].encode("utf-8"))
            else:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    info = same_file(fd, path)
                    require(info.st_uid == self.owners[env] and not info.st_mode & 0o022,
                            "not_ready")
                    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
                        db.executescript("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;")
                        row = db.execute("SELECT data FROM state WHERE id=1 AND length(data)<=262144").fetchone()
                        require(row and isinstance(row[0], str), "not_ready")
                        state = decode(row[0].encode("utf-8"))
                    same_file(fd, path)
                finally:
                    os.close(fd)
        except (OSError, sqlite3.Error, ValueError, Rejected):
            raise Rejected("not_ready") from None
        require(state.get("venue") == "live" and state.get("symbol") == LIVE_SYMBOLS[env]
                and "pos" in state, "not_ready")
        return state

    @staticmethod
    def flat(state):
        require(all(state.get(k) is None for k in ("pos","pending","cleanup")), "not_flat")

    def ensure_vacant(self, env):
        # A previous stop is a manual handover. Never erase its open claim.
        self.flat(self.ledger(env))

    def activation_state(self, env, run):
        state = self.ledger(env)
        activation = state.get("activation")
        registered = installed(env)
        require(isinstance(activation, dict) and activation.get("id") == run["id"]
                and registered is not None and registered.matches(run) and registered.matches(activation)
                and type(activation.get("issuedAt")) is int
                and activation["issuedAt"] == run["issuedAt"]
                and registered.accepts(activation.get("params")) and activation["params"] == run["params"]
                and matches(SETTLED, state.get("allocationPnl")), "not_ready")
        return state

    def settled_pnl(self, env, run):
        state = self.activation_state(env, run)
        self.flat(state)
        return Decimal(state["allocationPnl"])

    def sibling_claim(self, env):
        peer, = (s for s in registry.SLOTS if s.env != env)
        other = peer.env
        if not self.armed(other, service(other)):
            # A stopped strategy's position is not attributed to a new run.
            # The exchange and execution engine treat it as foreign exposure.
            return Decimal(0), Decimal(0), None, None
        self.require_active(other)
        run = self.live_run(other)
        require(self.heartbeat(other, run), "not_ready")
        state = self.activation_state(other, run)
        require(state.get("pending") is None and state.get("cleanup") is None, "not_flat")
        pos = state["pos"]
        if pos is not None:
            prefix = peer.order_prefix
            require(isinstance(pos,dict) and pos.get("activationId") == run["id"]
                    and not any(pos.get(k) for k in ("quarantined","replacing","forceExit","partials"))
                    and pos.get("target") == pos.get("symbol")
                    and matches(r"[A-Z0-9]{1,24}USDT", pos.get("symbol"))
                    and pos["symbol"] in check_account.symbols_for(peer)
                    and matches(prefix + r"e[0-9_]+", pos.get("id"))
                    and matches(prefix + r"s[0-9_]+", pos.get("stop"))
                    and type(pos.get("oid")) is int and pos["oid"] > 0
                    and type(pos.get("stopAlgoId")) is int and pos["stopAlgoId"] > 0
                    and type(pos.get("side")) is int and pos["side"] in (-1,1)
                    and pos.get("positionSide") == ("LONG" if pos["side"] == 1 else "SHORT")
                    and pos.get("stopQty") == pos.get("qty")
                    and matches(r"[0-9]{1,20}(?:[.][0-9]{1,20})?", pos.get("qty"))
                    and Decimal(pos["qty"]) > 0, "not_ready")
        principal = Decimal(run["notional"])
        reserved = max(Decimal(0), principal + Decimal(state["allocationPnl"]))
        return principal, reserved, pos, run["id"]

    def check_capital(self, env, cmd, record, pnl):
        # Caller holds both locks through this read, remote preflight and
        # atomic write. Use only free USDT and never count floating gains.
        claim = self.sibling_claim(env)
        principal, reserved, sibling, _ = claim
        target = Decimal(cmd["cap"])
        require(target + principal <= Decimal("99999999.99999999"), "invalid_cap")
        require(target + pnl > 0, "invalid_cap")
        available = self.validate(record["apiKey"], record["secretKey"],
                                  strategy=registry.BY_ENV[env].strategy_id, sibling=sibling)
        hedge = bnb_control.reserved(self.state)
        require(target + pnl + reserved + hedge <= available, "invalid_cap")
        require(self.sibling_claim(env) == claim, "not_ready")

    def budget(self, cmd, job, record):
        env = LIVE_TARGETS[cmd.get("route", cmd["strategy"])]
        directory = self.verify_directory(env)
        path = directory / "RUN.json"
        self.require_active(env)
        require(path.exists(), "not_ready")
        with self.positions_lock() as (shared, lockpath), allocation_lock(directory) as fd:
            run = self.live_run(env)
            require(approved(env, cmd).matches(run), "not_ready")
            require(self.heartbeat(env, run), "not_ready")
            pnl = self.settled_pnl(env, run)
            self.check_capital(env, cmd, record, pnl)
            same_file(shared, lockpath)
            self.require_active(env)
            require(self.live_run(env) == run and self.heartbeat(env, run)
                    and self.settled_pnl(env, run) == pnl, "not_ready")
            same_file(fd, directory / "allocation.lock")
            fresh(job, cmd)
            run["notional"] = cmd["cap"]
            publish(path, run, GROUPS[env])

    def apply(self, job):
        cmd = unseal(self.key, job)
        op, env = cmd["op"], cmd["env"]
        if env == "live":
            record = self.bound()
            digest = hashlib.sha256(cmd["proof"].encode("ascii")).hexdigest()
            if record is not None:
                require(hmac.compare_digest(record["proofHash"], digest), "wrong_device")
                require(op != "bind", "already_bound")
            else:
                require(op == "bind", "not_bound")
        if op == "bnb_stop":
            bnb_control.stop(self.state, env)
            return
        if op == "bnb_start":
            require(bnb_control.enabled(), "not_ready")
            registered = registry.bnb_registration()
            require(registered is not None and env in registered.session_modes, "not_ready")
            ip = self.verify_ip(force=True)
            require(ip == "ok", ip)
            if env == "live":
                require(not bnb_control.reserved(self.state), "already_running")
                # Snapshot both existing allocations under the native position
                # lock. worker.lock serializes all approvals and changes to caps.
                with self.positions_lock() as (shared, lockpath):
                    claims = [self.sibling_claim(slot) for slot in LIVE_SYMBOLS]
                    available = self.validate(record["apiKey"], record["secretKey"], binding=True)
                    require(sum(c[1] for c in claims) + Decimal(cmd["cap"]) <= available, "invalid_cap")
                    require(claims == [self.sibling_claim(slot) for slot in LIVE_SYMBOLS], "not_ready")
                    same_file(shared, lockpath)
            require(registry.bnb_registration() == registered, "not_ready")
            fresh(job, cmd)
            bnb_control.start(self.state, env, dict(cmd, strategyDigest=registered.digest, until=job["until"]))
            return
        if op == "stop":
            if env == "live":
                try:
                    self.stop_live(LIVE_TARGETS.get(cmd.get("route", cmd.get("strategy"))))
                finally:
                    if ("strategy" not in cmd and "route" not in cmd
                            and (bnb_control.enabled() or bnb_control.can_stop(self.state, "live"))):
                        bnb_control.stop(self.state, "live")
            else:
                self.stop(env)
            return
        ip = self.verify_ip(force=op in ("bind", "start"))
        require(ip == "ok", ip)
        if op == "budget":
            fresh(job, cmd)
            self.budget(cmd, job, record)
            return cmd["cap"]
        if op == "bind":
            for name in LIVE_SYMBOLS:
                self.require_idle(name)
            self.validate(cmd["key"], cmd["secret"], binding=True)
            for name in LIVE_SYMBOLS:
                self.require_idle(name)
            fresh(job, cmd)
            publish(self.credentials, {"apiKey": cmd["key"], "secretKey": cmd["secret"],
                                       "proofHash": digest}, create=True)
            return
        if env == "live":
            env = LIVE_TARGETS[cmd.get("route", cmd["strategy"])]
        self.require_idle(env)
        fresh(job, cmd)
        self.start(env, cmd, job, record if env in LIVE_SYMBOLS else None)
        return cmd.get("cap")

    def process(self, job):
        require(type(job) is dict and matches(ID, job.get("id")))
        ident = job["id"]
        # Commit a failure receipt before any effect. If interrupted, a redelivery
        # returns this receipt and the observed unit state, never a second start.
        with self.db:
            first = self.db.execute("INSERT INTO receipt(id,result) VALUES(?,'failed') ON CONFLICT(id) DO NOTHING",
                                    (ident,)).rowcount
            self.db.execute("UPDATE status SET lastId=?", (ident,))
        if not first:
            return
        cap = None
        try:
            cap = self.apply(job)
            code = "ok"
        except Rejected as exc:
            code = exc.args[0] if exc.args[0] in CODES else "failed"
        except (OSError, subprocess.SubprocessError):
            code = "service_failed"
        except Exception:
            code = "failed"
        with self.db:
            if cap is not None:
                self.db.execute("UPDATE status SET cap=?", (cap,))
            self.db.execute("UPDATE receipt SET result=? WHERE id=?", (code, ident))

    def plugin_status(self, active, paper):
        """Device confirmation data. Do not guess that a missing package is ABI 1."""
        plugins, blocked, review = [], [], []
        for env in (*LIVE_SYMBOLS, "paper"):
            slot = registry.POOL if env == "paper" else registry.BY_ENV[env]
            mode = "paper" if env == "paper" else "live"
            registered = installed(env)
            if registered is None:
                blocked.append(mode + "/" + slot.strategy_id)
                continue
            busy = running(paper) if env == "paper" else env in active
            if busy:
                try:
                    directory = self.verify_directory(env)
                    h = decode(read_file(directory / "health.json", 65536, False, self.owners[env]))
                    session = decode(read_file(directory / "RUN.json", 2048, False))
                    if (type(h) is dict and type(session) is dict and h.get("exitReview") is True
                            and h.get("position") is True and h.get("entryAuthorized") is False
                            and h.get("venue") == ("demo" if env == "paper" else "live")
                            and type(h.get("at")) is int and -5000 <= time.time()*1000-h["at"] <= 20000
                            and session.get("run") is True and session.get("id")
                            and h.get("activationId") == session["id"] and h.get("issuedAt") == session.get("issuedAt")):
                        review.append(mode + "/" + slot.strategy_id)
                except (OSError, ValueError, KeyError, Rejected, RecursionError):
                    pass
            if not registered.digest:
                continue
            item = registered.projection()
            item.pop("parameterLimits")
            item.update(name=registered.name, env=mode, running=busy,
                        entryAuthorized=False, strategyState="UNKNOWN")
            if busy:
                try:
                    directory = self.verify_directory(env)
                    health = decode(read_file(directory / "health.json", 65536, False, self.owners[env]))
                    venue = "demo" if env == "paper" else "live"
                    if registry.observing(health, venue, time.time()):
                        item.update(registry.runtime(health))
                    else:
                        run = decode(read_file(directory / "RUN.json", 2048, False))
                        flags = registry.confirmed_runtime(registered, run, health, venue, time.time())
                        require(flags and service(env) == ("active", "enabled"), "not_ready")
                        if env in LIVE_SYMBOLS:
                            self.activation_state(env, run)
                        require(decode(read_file(directory / "RUN.json", 2048, False)) == run, "not_ready")
                        item.update(flags)
                except (OSError, ValueError, KeyError, Rejected, RecursionError, subprocess.SubprocessError):
                    item.update(entryAuthorized=False, strategyState="UNKNOWN")
            plugins.append(item)
        return {key: value for key, value in (("plugins", plugins), ("blockedRoutes", blocked),
                                             ("exitReviewRoutes", review)) if value}

    def status(self):
        ident, code, available, cap = self.db.execute("""
            SELECT lastId,coalesce(result,'idle'),available,cap
            FROM status LEFT JOIN receipt ON lastId=receipt.id
        """).fetchone()
        require((ident == "" or matches(ID, ident)) and code in CODES
                and matches(AMOUNT, available) and matches(AMOUNT, cap), "not_ready")
        ready = self.verify_ip() == "ok"
        try:
            bound = self.bound() is not None
        except Exception:
            ready, bound = False, False
        paper = service("paper")
        active = []
        for name in LIVE_SYMBOLS:
            try:
                if self.armed(name, service(name)):
                    active.append(name)
            except Exception:
                # Preserve emergency stop when a unit cannot be inspected.
                active.append(name)
                ready = False
        cap = "0"
        if active:
            # Older clients only receive a combined cap. Strategy-specific
            # identity and amounts come from the independent live snapshot.
            try:
                values = []
                for env in active:
                    self.require_active(env)
                    run = self.live_run(env)
                    values.append(run["notional"])
                    ready = ready and bound and self.heartbeat(env, run)
                cap = values[0] if len(values)==1 else format(sum(map(Decimal, values)), "f")
                require(amount(cap), "not_ready")
            except Exception:
                ready, cap = False, "0"
        extras = self.plugin_status(active, paper)
        if extras.get("exitReviewRoutes") or any(p["env"] == "live" and p["running"] and p["strategyState"] not in ("READY", "BUSY")
               for p in extras.get("plugins", ())):
            ready = False
        enabled = bnb_control.enabled()
        bnb_ready = enabled and ready and registry.bnb_registration() is not None
        for mode, key in (("paper", "bnbPaper"), ("live", "bnbLive")):
            if enabled or bnb_control.can_stop(self.state, mode):
                extras[key] = bnb_control.status(self.state, mode, bnb_ready and (mode == "paper" or bound))
        return dict(ip=IP, asOf=int(time.time()), liveBound=bound,
                    liveRunning=bool(active) or bool(bnb_control.reserved(self.state)),
                    paperRunning=running(paper), lastId=ident, result=code,
                    available=available, cap=cap, ready=ready, **extras)

    def poll(self):
        response = request(self.host, "PUT", "/v1/view?control=poll",
                           encode(self.status()), self.token)
        return decode(response)["request"]

    def serve(self):
        self.open()
        try:
            while True:
                try:
                    job = self.poll()
                    if job is not None:
                        self.process(job)
                        self.poll()  # Prompt ack. A newer queued command waits for next poll.
                except Exception:
                    if pgstore.PG and self.db.conn.closed:
                        # systemd will reconnect without replaying a lost command.
                        raise
                    print("control poll unavailable", flush=True)
                time.sleep(10)
        finally:
            self.close()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        require(sys.argv[1:] in ([], ["--check"]) and os.geteuid() == 0, "not_ready")
        worker = Controller()
        if len(sys.argv) == 1:
            worker.serve()
        else:
            worker.bound()
            print("control configuration ok")
    except Exception:
        print("control unavailable", file=sys.stderr)
        sys.exit(1)
