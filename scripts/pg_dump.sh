#!/usr/bin/env bash
set -euo pipefail
# Custom-format dump of the Compose Postgres volume. Restore with scripts/pg_restore.sh.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="${1:-data/backups/market_agent_${STAMP}.dump}"
mkdir -p "$(dirname "$OUT")"
# Write aside and rename: a cut dump must never look like a good one.
PART="$OUT.part"
trap 'rm -f "$PART"' EXIT
docker compose exec -T db pg_dump -U market -d market_agent -Fc > "$PART"
mv "$PART" "$OUT"
echo "wrote $OUT"
