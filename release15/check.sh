#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
python3 release15/render.py
(cd bnb_fee_hedge && python3 -m unittest -q test_hedge test_runner)
node release15/check-bnb.cjs --dom
(
 cd numeric
 node transfer/checkapp.cjs
 python3 mobile/tests/check_updater.py
 python3 mobile/tests/check_lifecycle.py
)
python3 -B ci/package.py --strategy-only
python3 -B server/tests/test_bnb_paper.py
bash ci/check-server.sh
