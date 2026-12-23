#!/usr/bin/env python3
"""Build and run both one-way demo variants against the offline venue."""
from ctypes.util import find_library
import os
from pathlib import Path
import shlex
import subprocess
import tempfile

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent


def main():
    compiler = shlex.split(os.environ.get("CXX", "g++"))
    flags = ["-std=c++17", "-O0", "-g0", "-fno-fast-math", "-ffp-contract=off",
             "-DHH_OFFLINE_TEST", "-pthread"]
    includes = ["-I" + str(ROOT / name) for name in
                ("execution", "storage", "market", "monitor", "risk", "strategy")]
    with tempfile.TemporaryDirectory(prefix="demo-build-", dir=TESTS) as folder:
        env = dict(os.environ, TMPDIR=folder)
        libs = []
        for name in ("sqlite3", "json-c", "ssl", "crypto", "curl"):
            soname = find_library(name)
            libs.append("-l:" + soname if soname else "-l" + name)
        binary = str(Path(folder) / "demo_exit")
        for config in ([], ["-DHH_CONTROL"]):
            subprocess.run([*compiler, *flags, *includes, *config, str(TESTS / "demo_exit.cpp"),
                            "-o", binary, *libs], cwd=folder, env=env, check=True)
            subprocess.run([binary], cwd=folder, env=env, check=True)


if __name__ == "__main__":
    main()
