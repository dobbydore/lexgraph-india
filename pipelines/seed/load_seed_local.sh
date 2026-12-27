#!/usr/bin/env bash
# Build a clean local Phase 5A state: deterministic REL_SEED_STATUTES_1 plus
# the REL_PILOT_1/REL_PILOT_2 regression fixtures kept in the same local D1
# so pilot regression tests can still be exercised by reactivating them.
# Usage: bash pipelines/seed/load_seed_local.sh [--reset]
set -euo pipefail
cd "$(dirname "$0")/../.."

if [[ "${1:-}" == "--reset" ]]; then
  rm -rf .wrangler/state
fi

echo "1/7 applying D1 migrations (--local)"
npx wrangler d1 migrations apply lexgraph-index --local >/dev/null

echo "2/7 loading REL_PILOT_1 and REL_PILOT_2 fixtures into local D1"
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/REL_PILOT_1.sql >/dev/null
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/REL_PILOT_2.sql >/dev/null

echo "3/7 preserving pilot lifecycle fixtures (REL1 -> REL2 -> rollback REL1)"
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/activate_rel_pilot_1.sql >/dev/null
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/activate_rel_pilot_2.sql >/dev/null
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/rollback_rel_pilot_1.sql >/dev/null

echo "4/7 loading REL_SEED_STATUTES_1 into local D1"
npx wrangler d1 execute lexgraph-index --local --file=build/seed/sql/REL_SEED_STATUTES_1.sql >/dev/null

echo "5/7 uploading immutable R2 objects for pilot + seed (production and preview buckets)"
for tree in build/pilot/r2 build/seed/r2; do
  while IFS= read -r file; do
    key="${file#${tree}/}"
    for bucket in lexgraph-content lexgraph-content-preview; do
      npx wrangler r2 object put "${bucket}/${key}" --file "$file" --local \
        --content-type "application/json" \
        --cache-control "public, max-age=31536000, immutable" --force >/dev/null
    done
  done < <(find "$tree" -type f | sort)
done

echo "6/7 activating REL_SEED_STATUTES_1 locally"
npx wrangler d1 execute lexgraph-index --local --file=build/seed/sql/activate_rel_seed_statutes_1.sql >/dev/null

echo "7/7 local seed state ready: REL_SEED_STATUTES_1 active; REL_PILOT_1/REL_PILOT_2 fixtures retained."
