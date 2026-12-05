#!/bin/bash
# Harbor's "oracle" agent runs this: it applies our reference solution to
# click, to prove the task can be solved and the tests agree with it.
set -euo pipefail
cd /app
git apply --verbose --whitespace=nowarn /solution/solution.patch
git status --short
