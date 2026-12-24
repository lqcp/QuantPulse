"""Offline integration of real child processes + decision loop + persistent order ledger."""
from concurrent.futures import ThreadPoolExecutor
from ctypes.util import find_library
import json
from hashlib import sha256
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from regress import compiler, ROOT, TESTS

WORKER = r'''#!/usr/bin/python3
import json
from hashlib import sha256
import sys, os, socket, time
channel = socket.socket(fileno=0)
while True:
    packet = channel.recv(65536)
    if not packet:
        break
    req = json.loads(packet)
    op = req.pop("op")
    if op == "hello":
        result = True
    else:
        assert op == "decide"
        snapshot = req.pop("snapshot")
        assert set(snapshot) == {"position", "prices", "as_of_ms"}
        if snapshot["position"]:
            assert set(snapshot["position"]) == {"symbol", "side", "qty", "entry", "opened"}
        mode = "__MODE__"
        if mode == "crash":
            os._exit(2)
        if mode == "race":
            time.sleep(.6)
        result = dict(action="target", symbol="AAPLUSDT", side=1)
        if mode in ("flat", "replace", "revoke", "expired", "invalid"):
            result = dict(action="flat")
        if mode == "hold":
            result = dict(action="hold")
        if mode == "invalid":
            result["quantity"] = 25
    req.update(result=result, ok=True)
    channel.send(json.dumps(req).encode())
'''


def run(base, case):
    abi, mode, side = case
    package = base / f"{abi}-{mode}-{side}"
    package.mkdir()
    original = ROOT / "strategy" / "rotation"
    if abi == 1:
        for f in ("manifest.json", "universe.json"):
            shutil.copy(original / f, package / f)
        source = (TESTS / "example_worker.py").read_text()
        source = source.replace('    res["result"] = result',
                                f'    if req["op"] == "{mode}": __import__("time").sleep(8)\n'
                                '    res["result"] = result')
    else:
        manifest = dict(abi=2, engine_id="ROTATE236", strategy_id="integration",
                        name="Offline only", version="v1", cadence_sec=next(n for n in range(120, 59, -1) if time.time() % n < n - 20))
        (package / "manifest.json").write_text(json.dumps(manifest))
        source = WORKER.replace("__MODE__", mode)
    worker = package / "worker-live"
    worker.write_text(source)
    worker.chmod(0o755)
    p = subprocess.run([base / "core", package, mode, str(side)], cwd=base, timeout=20,
                       text=True, capture_output=True)
    if p.returncode:
        raise AssertionError((case, p.returncode, p.stdout, p.stderr))
    print(p.stdout.strip(), flush=True)


def replacement(base):
    sys.path.insert(0, str(ROOT / "monitor"))
    import strategy_registry as registry
    registry.ROOT = base / "strategy"
    package = registry.ROOT / registry.POOL.plugin
    package.mkdir(parents=True)
    worker = package / "worker-live"
    host = base / "core"
    original = sha256(host.read_bytes()).digest()
    source = (ROOT / "strategy/PROTOCOL.md").read_text().split("\x60"*3 + "python\n")[1].split("\x60"*3)[0]
    source = source.replace('snapshot = request["snapshot"]',
                            'snapshot = request["snapshot"]\n'
                            '        assert len(snapshot["prices"]) == 236\n'
                            '        assert request["slot"] == snapshot["as_of_ms"]//1000')
    previous = []
    for i, cadence in enumerate((1, 1, 1800, 86400)):
        # The first swap changes only the executable bytes, not the version.
        doc = dict(abi=2, engine_id="ROTATE236", strategy_id="reader-" + str(max(1, i)),
                   name="离线计算 · 测试", version="1.0", cadence_sec=cadence)
        (package / "manifest.json").write_text(json.dumps(doc, ensure_ascii=False))
        worker.write_text(source + "\n# build " + str(i) + "\n")
        worker.chmod(0o755)
        registration = registry.load(registry.POOL)
        run = json.dumps(dict(id="ab"*16, run=True, issuedAt=int(time.time()), symbol="ROTATE236",
                              notional="1.00", params=registration.risk_params(dict(stop=18, usage=57)),
                              plugin=registration.binding))
        for old in previous:
            p = subprocess.run([host, package, "verify", old], cwd=base, text=True,
                               capture_output=True, timeout=10)
            assert p.returncode == 1 and "package mismatch" in p.stderr, p
        subprocess.run([host, package, "verify" if i else "bulk", run], cwd=base, timeout=90, check=True)
        assert sha256(host.read_bytes()).digest() == original
        previous.append(run)
    print("PASS 4 packages on unchanged host, 6 stale grants rejected, 1000 x 236 quotes, 1000 duplicates blocked")


if __name__ == "__main__":
    assert __debug__
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        args = compiler("rotation") + ["-std=c++17", "-O0", "-pthread", "-DQP_FIXTURE",
                                       "-DHH_CONTROL", "-DHH_LIVE", "-DHH_OFFLINE_TEST"]
        lib = ["-l:" + find_library(n) for n in ("sqlite3", "json-c", "ssl", "crypto", "curl")]
        subprocess.run([*args, TESTS / "core.cpp", "-o", root / "core", *lib], cwd=root, check=True)
        (root / "strategies").mkdir()
        for f in ("universe.json", "holidays.json", "strategies/baseline.json"):
            shutil.copy(ROOT / "strategy" / "rotation" / f, root / f)
        cases = [(1, op, side) for op in ("active", "choose") for side in (-1, 1)]
        cases += [(2, op, 1 if op in ("entry", "same") else -1) for op in
                  ("race", "replace", "revoke", "expired", "hold", "flat",
                   "entry", "same", "stale", "invalid", "crash", "dead", "old", "absent")]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda case: run(root, case), cases))
        replacement(root)
