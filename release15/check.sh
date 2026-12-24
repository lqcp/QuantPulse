#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
python3 release15/render.py
(cd server/strategy/bnb_fee_hedge && python3 -B -m unittest -q test_hedge)
node release15/check-bnb.cjs --dom
(
 cd numeric
 node transfer/checkapp.cjs
 python3 mobile/tests/check_updater.py
 python3 mobile/tests/check_lifecycle.py
)
python3 -B ci/package.py --strategy-only
python3 -B server/tests/test_bnb_paper.py
QP_TEST_BNB_ZIP="$PWD/dist/bnb_fee_hedge.zip" python3 -B server/tests/test_bnb_worker.py
bash ci/check-server.sh
