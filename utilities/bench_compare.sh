#!/bin/bash
#
# bench_compare.sh – benchmark a baseline git ref against the working tree.
#
#   bash utilities/bench_compare.sh                 # origin/main vs. current
#   BASE=abc123 SECONDS_PER_RUN=60 bash utilities/bench_compare.sh
#   CORES="1 2" SIZES="1280x720 1920x1080" bash utilities/bench_compare.sh
#
# Results are printed as a table and appended to bench_results.jsonl.
set -e
cd "$(dirname "$0")/.."

BASE="${BASE:-origin/main}"
CORES="${CORES:-1 0}"                 # 0 = all cores
SIZES="${SIZES:-1920x1080}"
SECS="${SECONDS_PER_RUN:-30}"
OUT="${OUT:-bench_results.jsonl}"
PY="${PYTHON:-python3}"

[ -d test_movies ] || "$PY" utilities/make_test_media.py

WT="$(mktemp -d)/base"
git worktree add -q --detach "$WT" "$BASE"
trap 'git worktree remove --force "$WT"' EXIT

for size in $SIZES; do
  for cores in $CORES; do
    for ov in "" "--overlay"; do
      for which in base current; do
        repo=$([ $which = base ] && echo "$WT" || pwd)
        echo "== $which  size=$size cores=${cores/#0/all} ${ov:-no-overlay}"
        "$PY" utilities/bench.py --repo "$repo" --movies test_movies \
          --seconds "$SECS" --size "$size" --cores "$cores" $ov \
          --label "$which" --json "$OUT" 2>&1 | grep -E '^\s+(cpu|fps|switch|drift)' || true
      done
    done
  done
done

"$PY" - "$OUT" <<'EOF'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1])]
cols = ["label", "size", "cores", "overlay", "cpu_pct_one_core", "fps",
        "draw_ms_p95", "switch_ms_p50", "switch_ms_max", "drift_ms_p95_abs", "rss_mb"]
w = [max(len(c), *(len(str(r.get(c))) for r in rows)) for c in cols]
print("\n" + "  ".join(c.ljust(n) for c, n in zip(cols, w)))
for r in rows:
    print("  ".join(str(r.get(c)).ljust(n) for c, n in zip(cols, w)))
EOF
