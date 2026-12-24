"""Build observer fixtures with a GET-only fake, no strategy headers or workers."""
from ctypes.util import find_library
import os
from pathlib import Path
import shlex
import subprocess
import tempfile


def main():
    root = Path(__file__).resolve().parents[1]
    cmd = shlex.split(os.environ.get("CXX", "g++"))
    cmd += ["-std=c++17", "-O0", "-g0", "-DHH_OFFLINE_TEST"]
    cmd += ["-I" + str(root / folder) for folder in ("execution", "storage", "risk", "monitor")]
    lib = find_library("json-c")
    with tempfile.TemporaryDirectory(prefix="observer-") as directory:
        for flags in ([], ["-DHH_CONTROL", "-DHH_LIVE"], ["-DHH_CONTROL", "-DHH_LIVE", "-DQP_SINGLE"]):
            subprocess.run([*cmd, *flags, str(root / "tests/observer.cpp"), "-o", "read-only",
                            "-l:" + lib if lib else "-ljson-c"], cwd=directory, check=True)
            subprocess.run(["./read-only"], cwd=directory, check=True, timeout=10)


if __name__ == "__main__":
    main()
