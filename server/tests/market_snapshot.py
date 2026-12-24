"""Inject synthetic candles into both market routes without opening a socket."""
from ctypes.util import find_library
import os
from pathlib import Path
import shlex
import subprocess
import tempfile


def main():
    root = Path(__file__).resolve().parents[1]
    cmd = shlex.split(os.environ.get("CXX", "g++"))
    cmd += ["-std=c++17", "-O0", "-g0", "-DHH_OFFLINE_TEST", "-pthread"]
    cmd += ["-I" + str(root / name) for name in ("execution", "market", "risk", "storage")]
    lib = find_library("json-c")
    with tempfile.TemporaryDirectory(prefix="market-snapshot-") as temp:
        for flags in ([], ["-DHH_CONTROL", "-DHH_LIVE", "-DQP_SINGLE"]):
            subprocess.run([*cmd, *flags, str(root / "tests/market_snapshot.cpp"),
                            "-o", "market-test", "-l:" + lib if lib else "-ljson-c"],
                           check=True, cwd=temp, timeout=90)
            subprocess.run(["./market-test"], cwd=temp, check=True, timeout=5)


if __name__ == "__main__":
    main()
