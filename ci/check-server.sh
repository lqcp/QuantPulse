#!/usr/bin/env bash
# CPU-only server checks. Build inside an isolated copy and never run the production hosts.
set -euo pipefail
umask 022
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
# Package setup is the sole network step, limited to an ephemeral GitHub Ubuntu runner.
# Ubuntu supplies the Python bindings alongside /usr/bin/python3, without a pip override.
if [[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_OS:-} == Linux && ${RUNNER_ENVIRONMENT:-github-hosted} == github-hosted ]]; then
  packages=(build-essential postgresql-16 libpq-dev libjson-c-dev libssl-dev libcurl4-openssl-dev
            libsqlite3-dev python3 python3-cryptography python3-psycopg2)
  missing=()
  for pkg in "${packages[@]}"; do
    if [[ "$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)" != "install ok installed" ]]; then
      missing+=("$pkg")
    fi
  done
  if (( ${#missing[@]} )); then
    sudo -n apt-get -q -o Acquire::Retries=3 update
    sudo -n env DEBIAN_FRONTEND=noninteractive apt-get -q -y --no-install-recommends -o Acquire::Retries=3 install "${missing[@]}"
  fi
fi
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
mkdir -m 700 "$work/home" "$work/tmp"
cp -R server "$work/server"
cd "$work/server"
# Isolate the test process from runner secrets, DB settings and command-line build overrides.
clean=(env -i PATH=/usr/bin:/bin HOME="$work/home" TMPDIR="$work/tmp" LC_ALL=C.UTF-8
       TZ=UTC PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1)
"${clean[@]}" /usr/bin/python3 -B - <<'PY'
import ctypes.util, cryptography, sqlite3, sys
assert sys.version_info >= (3, 9) and __debug__
for name in ('pq','json-c','crypto','ssl','curl','sqlite3'):
    if not ctypes.util.find_library(name):
        raise SystemExit('Missing system library: '+name)
PY
# Prove that none of the trading hosts needs a strategy directory.
mv strategy "$work/plugins"
"${clean[@]}" make -B -j2 host
"${clean[@]}" /usr/bin/python3 -B -c 'from execution import bnb_exchange, bnb_session; from market import bnb_public'
mv "$work/plugins" strategy
"${clean[@]}" make -B -j2 workers
targets=(bin/pulse bin/pulse-demo6 bin/pulse-live bin/pulse-rotation
         strategy/rotation/worker-demo strategy/rotation/worker-live strategy/zhipu/worker-live)
for target in "${targets[@]}"; do
  [[ -x $target && -s $target && ! -L $target ]] || { echo "Missing server target $target" >&2; exit 1; }
done
echo "PASS compiled ${#targets[@]} PostgreSQL server targets"
"${clean[@]}" /usr/bin/python3 -B tests/test_bnb_session.py
"${clean[@]}" /usr/bin/python3 -B tests/test_bnb_worker.py
"${clean[@]}" /usr/bin/python3 -B tests/regress.py
"${clean[@]}" /usr/bin/python3 -B tests/contract.py
"${clean[@]}" /usr/bin/python3 -B tests/core.py
"${clean[@]}" /usr/bin/python3 -B tests/port_v2.py
"${clean[@]}" /usr/bin/python3 -B tests/observer.py
"${clean[@]}" /usr/bin/python3 -B tests/market_snapshot.py
pg_args=()
if [[ ${GITHUB_ACTIONS:-} == true ]]; then pg_args+=(--require); fi
"${clean[@]}" /usr/bin/python3 -B tests/pg_offline.py "${pg_args[@]}"
