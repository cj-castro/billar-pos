#!/usr/bin/env bash
# Build a fresh scratch database and run the CI backend suite.
#
#   DATABASE_URL=postgresql://billiard:billiard@localhost:5432/billar_scratch \
#     scripts/ci/run_backend_tests.sh
#
# The database name must contain "scratch" (the DB tests refuse anything else)
# and must be empty: this runs init-db, seed.py and every migration.
set -euo pipefail
cd "$(dirname "$0")/../../backend"

: "${DATABASE_URL:?set DATABASE_URL to an empty *scratch* database}"
export FLASK_APP=wsgi.py

flask init-db
python seed.py
flask apply-migrations --strict

failed=()
ran=0
# Each test gets </dev/null: the loop reads the module list on stdin, and a test
# that reads stdin (seen on a fresh DB) swallowed the rest of the list -- the
# later modules never ran and the suite still said "All passed".
while IFS= read -r mod; do
  echo "::group::$mod"
  ran=$((ran + 1))
  if python -m "tests.$mod" </dev/null; then echo "OK  $mod"; else failed+=("$mod"); fi
  echo "::endgroup::"
done < <(sed 's/#.*//' tests/ci_suite.txt | awk 'NF {print $1}')

expected=$(sed 's/#.*//' tests/ci_suite.txt | awk 'NF' | wc -l)
if ((ran != expected)); then
  echo "FAILED: ran $ran of $expected modules in tests/ci_suite.txt"
  exit 1
fi
if ((${#failed[@]})); then
  echo "FAILED: ${failed[*]}"
  exit 1
fi
echo "All $ran backend CI tests passed."
