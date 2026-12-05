#!/bin/bash
# Harbor runs this after the agent is done, to score its work.
# It runs click's whole test suite plus the hidden feature tests, then
# grade.py writes the score (0.0 to 1.0) to /logs/verifier/reward.txt.
set -uo pipefail

mkdir -p /logs/verifier
cd /app || { echo 0.0 > /logs/verifier/reward.txt; exit 0; }

# Put the hidden tests next to click's own tests so they can use click's
# test helpers (like the ``runner`` fixture).
cp /tests/test_feature_*.py /app/tests/

export PYTHONPATH=/tests
export PYTHONDONTWRITEBYTECODE=1
export TF_RESULTS=/logs/verifier/test_results.json

python -m pytest -p no:cacheprovider -p tf_results -q -rfE tests
echo "pytest exit code: $?"

python /tests/grade.py \
  --results "$TF_RESULTS" \
  --fail-to-pass /tests/fail_to_pass.json \
  --pass-to-pass /tests/pass_to_pass.json \
  --reward /logs/verifier/reward.txt \
  --details /logs/verifier/grading.json \
  || echo 0.0 > /logs/verifier/reward.txt

exit 0
