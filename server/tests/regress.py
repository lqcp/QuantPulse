#!/usr/bin/env python3
"""Offline regression suite for the six-module release, Python 3.9+ and GNU C++17.

Run all checks with python3 -B tests/regress.py, or combine --python, --native
and --rank. Every native test uses a fake venue and a fresh working directory.
"""
import argparse
from ctypes.util import find_library
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SLOTS = ("rotation", "zhipu")
MODULES = ("market", "storage", "execution", "risk", "monitor", "strategy")


def monitor_tests():
    print("Running offline controller and monitor checks", flush=True)
    sys.path[:0] = [str(ROOT / "monitor"), str(TESTS / "monitor")]
    import strategy_registry
    import test_strategy_registry

    strategy_registry.ROOT = ROOT / "strategy"
    test_strategy_registry.SOURCE = strategy_registry.ROOT
    loader = unittest.TestLoader()
    suite = loader.discover(str(TESTS / "monitor"))
    suite.addTests(loader.loadTestsFromModule(test_strategy_registry))
    if suite.countTestCases() < 99:
        raise RuntimeError("incomplete controller and monitor suite")
    result = unittest.TextTestRunner().run(suite)
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit(1)


def compiler(slot):
    args = shlex.split(os.environ.get("CXX", "g++"))
    args += ["-I" + str(ROOT / name) for name in MODULES]
    args += ["-I" + str(ROOT / "strategy" / slot), "-I" + str(TESTS)]
    if slot == "zhipu":
        args.append("-DQP_SINGLE")
    return args


def native_tests(slot, folder, env):
    src = TESTS / slot
    binary = folder / "test_control_live"
    flags = ["-std=c++17", "-O0", "-g0", "-fno-fast-math", "-ffp-contract=off",
             "-DHH_OFFLINE_TEST", "-DHH_CONTROL", "-DHH_LIVE", "-pthread"]
    libs = []
    for name in ("sqlite3", "json-c", "ssl", "crypto", "curl"):
        soname = find_library(name)
        libs.append("-l:" + soname if soname else "-l" + name)
    print("Compiling fake-venue and exit checks for " + slot, flush=True)
    subprocess.run([*compiler(slot), *flags, str(src / "test_control.cpp"), "-o", str(binary), *libs],
                   cwd=folder, env=env, check=True)
    subprocess.run([str(binary)], cwd=folder, env=env, check=True)

    # The snapshot fixtures exercise that same offline binary in rank-only mode.
    shutil.copyfile(src / "test_snapshot.py", folder / "test_snapshot.py")
    shutil.copyfile(ROOT / "storage" / slot / "snapshot-market.py", folder / "snapshot-market.py")
    shutil.copyfile(ROOT / "storage/history_merge.py", folder / "history_merge.py")
    subprocess.run([sys.executable, "-B", "test_snapshot.py"], cwd=folder, env=env, check=True)


def rank_tests(slot, folder, env):
    print("Running synthetic rank checks for " + slot, flush=True)
    for ext in ("cpp", "py"):
        name = "test_rank_rotation." + ext
        shutil.copyfile(TESTS / slot / name, folder / name)
    # Legacy fixtures take a single CXX executable. Keep their test logic
    # intact while supplying precisely the same include paths and slot macro.
    wrapper = folder / "cxx"
    wrapper.write_text('#!/bin/sh\nexec ' + shlex.join(compiler(slot)) + ' "$@"\n')
    wrapper.chmod(0o700)
    subprocess.run([sys.executable, "-B", "test_rank_rotation.py"], cwd=folder,
                   env=dict(env, CXX=str(wrapper)), check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", action="store_true", help="controller and monitoring fixtures")
    parser.add_argument("--native", action="store_true", help="fake execution, exits and snapshots")
    parser.add_argument("--rank", action="store_true", help="both strategy decision fixtures")
    opts = parser.parse_args()
    all_checks = not any(vars(opts).values())
    if not __debug__ or os.environ.get("PYTHONOPTIMIZE"):
        parser.error("run without Python optimization to retain fixture assertions")
    sys.dont_write_bytecode = True
    if all_checks or opts.python:
        monitor_tests()
    if all_checks or opts.native or opts.rank:
        # Sequential compilation keeps peak memory bounded on the small host.
        for slot in SLOTS:
            with tempfile.TemporaryDirectory(prefix=".regress-" + slot + "-", dir=TESTS) as tmp:
                folder = Path(tmp)
                env = dict(os.environ, TMPDIR=tmp)
                (folder / "strategies").mkdir()
                for name in ("universe.json", "holidays.json", "strategies/baseline.json"):
                    shutil.copyfile(ROOT / "strategy" / slot / name, folder / name)
                if all_checks or opts.native:
                    native_tests(slot, folder, env)
                if all_checks or opts.rank:
                    rank_tests(slot, folder, env)
    if all_checks or opts.native:
        subprocess.run([sys.executable, "-B", str(TESTS / "demo_exit.py")], cwd=ROOT, check=True)
    print("PASS selected QuantPulse offline regression suites", flush=True)


if __name__ == "__main__":
    main()
