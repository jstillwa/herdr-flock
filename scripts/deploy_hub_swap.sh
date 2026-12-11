#!/usr/bin/env bash
# Runs ON the hub host (piped by scripts/deploy.sh). Swaps the staged source tree in,
# restarts team-hub, and rolls back automatically if /healthz does not come up.
# Usage: bash -s <hub_url> < deploy_hub_swap.sh
set -eu
URL="$1"
LIVE="$HOME/.local/share/herdr-team-src"
NEW="$HOME/.local/share/herdr-team-src.new"
PREV="$HOME/.local/share/herdr-team-src.prev-$(date -u +%Y%m%dT%H%M%SZ)"
DB="$HOME/.local/state/herdr-team/hub.db"
TOKEN="$HOME/.local/state/herdr-team/hub-token"

test -f "$NEW/src/herdr_team/hub/app.py"
echo "schema before: $(sqlite3 "$DB" 'select max(version) from schema_version')"
mv "$LIVE" "$PREV"
mv "$NEW" "$LIVE"
systemctl --user restart herdr-team-hub.service
ok=0
for _ in $(seq 1 30); do
  if curl -fsS -m 3 -H "Authorization: Bearer $(cat "$TOKEN")" "$URL/healthz" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" != 1 ]; then
  echo "HEALTHZ FAILED: rolling back"
  journalctl --user -u herdr-team-hub.service -n 30 --no-pager || true
  systemctl --user stop herdr-team-hub.service || true
  mv "$LIVE" "$NEW"; mv "$PREV" "$LIVE"
  systemctl --user start herdr-team-hub.service
  exit 9
fi
echo "schema after: $(sqlite3 "$DB" 'select max(version) from schema_version')"
echo "previous source kept at $PREV"
# Keep the three newest previous trees.
ls -dt "$HOME"/.local/share/herdr-team-src.prev-* 2>/dev/null | tail -n +4 | xargs -r rm -rf
