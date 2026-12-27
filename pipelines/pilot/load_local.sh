#!/usr/bin/env bash
# Load the deterministic pilot corpus into local Wrangler D1 + R2 and run the
# required activation lifecycle: REL_PILOT_1 -> REL_PILOT_2 -> rollback REL_PILOT_1.
# Usage: bash pipelines/pilot/load_local.sh [--reset]
set -euo pipefail
cd "$(dirname "$0")/../.."

if [[ "${1:-}" == "--reset" ]]; then
  rm -rf .wrangler/state
fi

echo "1/5 applying D1 migrations (--local)"
npx wrangler d1 migrations apply lexgraph-index --local >/dev/null

echo "2/5 loading REL_PILOT_1 into local D1"
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/REL_PILOT_1.sql >/dev/null

echo "3/5 loading REL_PILOT_2 into local D1"
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/REL_PILOT_2.sql >/dev/null

echo "4/5 uploading R2 objects to local buckets (production name + dev preview name)"
while IFS= read -r file; do
  key="${file#build/pilot/r2/}"
  for bucket in lexgraph-content lexgraph-content-preview; do
    npx wrangler r2 object put "${bucket}/${key}" --file "$file" --local \
      --content-type "application/json" \
      --cache-control "public, max-age=31536000, immutable" --force >/dev/null
  done
done < <(find build/pilot/r2 -type f | sort)

echo "5/5 activation lifecycle: REL_PILOT_1 -> REL_PILOT_2 -> rollback REL_PILOT_1"
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/activate_rel_pilot_1.sql >/dev/null
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/activate_rel_pilot_2.sql >/dev/null
npx wrangler d1 execute lexgraph-index --local --file=build/pilot/sql/rollback_rel_pilot_1.sql >/dev/null

echo "Done. Active release should be REL_PILOT_1 with 3 activation-history events."
