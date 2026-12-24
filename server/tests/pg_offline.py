"""Exercise the production PostgreSQL Book on a private socket and disposable data."""
import argparse
from ctypes.util import find_library
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = """
CREATE ROLE qp_rotation LOGIN;
CREATE ROLE qp_zhipu;
CREATE SCHEMA qp_rotation AUTHORIZATION qp_rotation;
CREATE SCHEMA qp_zhipu AUTHORIZATION qp_zhipu;
CREATE TABLE qp_zhipu.state (id integer PRIMARY KEY, data text NOT NULL);
SET ROLE qp_rotation;
CREATE TABLE qp_rotation.state (id integer PRIMARY KEY, data text NOT NULL);
CREATE TABLE qp_rotation.journal (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, utc bigint NOT NULL,
    kind text NOT NULL CHECK (kind <> 'FAIL_JOURNAL'), data text NOT NULL);
CREATE TABLE qp_rotation.fills (
    symbol text, oid bigint, tid bigint, data text NOT NULL, PRIMARY KEY (symbol, oid, tid));
"""


def build(work):
    # Quoted includes resolve adjacent headers first. Keep the entire storage
    # include chain local and never add the original storage directory to -I.
    storage = work / "storage"
    storage.mkdir()
    for header in (ROOT / "storage").glob("*.h*"):
        shutil.copyfile(header, storage / header.name)
    pg = storage / "pg.hpp"
    source = pg.read_text()
    old = "/run/quantpulse-pg"
    if source.count(old) != 1:
        raise RuntimeError("unexpected PostgreSQL endpoint layout")
    pg.write_text(source.replace(old, str(work)))
    cmd = shlex.split(os.environ.get("CXX", "g++"))
    cmd += ["-std=c++17", "-O0", "-g0", "-pthread", "-DQP_PG", "-DHH_CONTROL", "-DHH_LIVE",
            "-DHH_OFFLINE_TEST", "-DQP_TEMP_PG", "-I" + str(storage)]
    cmd += ["-I" + str(ROOT / name) for name in ("execution", "monitor", "risk", "market")]
    cmd += [str(ROOT / "tests/pg_offline.cpp"), "-o", "book-test"]
    for name in ("pq", "json-c"):
        lib = find_library(name)
        cmd.append("-l:" + lib if lib else "-l" + name)
    subprocess.run(cmd, cwd=work, check=True)
    binary = (work / "book-test").read_bytes()
    if old.encode() in binary or bytes(work) not in binary:
        raise RuntimeError("test binary is not isolated from the installed service")


def exercise(work, tools):
    # No inherited PGHOSTADDR, service files, credentials or other libpq options.
    env = dict(PATH="/usr/bin:/bin", HOME=str(work), LC_ALL="C", TZ="UTC")

    def run(*args, **kwargs):
        return subprocess.run(args, cwd=work, env=env, text=True, timeout=60, **kwargs)

    data = work / "data"
    run(tools / "initdb", "-D", data, "-U", "fixture", "--no-locale", "-E", "UTF8",
        "--auth=trust", check=True, stdout=subprocess.DEVNULL)
    (data / "pg_hba.conf").write_text("local all all trust\n")
    with (data / "postgresql.conf").open("a") as config:
        config.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{work}'\n"
                     "unix_socket_permissions = 0700\nport = 5432\n")
    ctl = [tools / "pg_ctl", "-D", data, "-w", "-t", "40", "-l", work / "postgres.log"]
    psql = [tools / "psql", "-X", "-q", "-w", "-v", "ON_ERROR_STOP=1",
            "-U", "fixture", "-h", work, "-p", "5432"]
    try:
        run(*ctl, "start", check=True)
        settings = run(*psql, "-d", "postgres", "-At", "-c",
                       "SELECT current_setting('unix_socket_directories'), current_setting('listen_addresses')",
                       check=True, stdout=subprocess.PIPE)
        if settings.stdout.strip() != f"{work}|":
            raise RuntimeError("expected only the temporary Unix socket")
        run(*psql, "-d", "postgres", "-c", "CREATE DATABASE quantpulse", check=True)
        run(*psql, "-d", "quantpulse", input=SCHEMA, check=True)
        run("./book-test", "seed", check=True)
        run(*ctl, "-m", "fast", "restart", check=True)
        # Book intentionally halts the process on an uncertain durable write.
        for phase in ("stale", "rollback"):
            result = run("./book-test", phase, capture_output=True)
            if result.returncode != 74 or "PG_LEDGER_WRITE_FAILED" not in result.stderr:
                raise AssertionError((phase, result.returncode, result.stderr))
        run("./book-test", "verify", check=True)
    finally:
        if (data / "postmaster.pid").exists():
            run(*ctl, "-m", "immediate", "stop", check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require", action="store_true", help="fail when PostgreSQL is unavailable")
    args = parser.parse_args()
    if os.geteuid() == 0:
        if args.require:
            raise SystemExit("PostgreSQL fixture requires an unprivileged user")
        print("SKIP PostgreSQL fixture cannot initialize a cluster as root")
        return
    versions = sorted(Path("/usr/lib/postgresql").glob("*/bin"), reverse=True)
    tools = next((p for p in versions if all(os.access(p / name, os.X_OK)
                                             for name in ("initdb", "pg_ctl", "psql"))), None)
    if tools is None:
        msg = "missing local PostgreSQL initdb, pg_ctl or psql"
        if args.require and not any(os.access(p / "initdb", os.X_OK) for p in versions):
            raise SystemExit(msg)
        print("SKIP", msg)
        return
    # Use a short, private socket path even when the CI runner has a long TMPDIR.
    with tempfile.TemporaryDirectory(prefix="qp-pg-", dir="/tmp") as folder:
        work = Path(folder)
        build(work)
        exercise(work, tools)
    print("PASS isolated PostgreSQL activation recovery, stale writes, rollback, fills and schema guards")


if __name__ == "__main__":
    main()
