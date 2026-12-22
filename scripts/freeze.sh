#!/usr/bin/env bash
# Freeze or unfreeze live deploys on this server. While frozen, ./scripts/deploy.sh --live refuses
# (see the top of deploy.sh). The test copy is never frozen.
#
#   ./scripts/freeze.sh on "Core testing voice, no restarts"   freeze, saying why
#   ./scripts/freeze.sh status                                  show whether live is frozen and why
#   ./scripts/freeze.sh off                                     lift the freeze
set -euo pipefail
FREEZE_FILE=${SWITCH_FREEZE_FILE:-$HOME/switch-freeze}
case "${1:-status}" in
  on)
    reason=${2:-}
    [[ -n "$reason" ]] || { echo "Say why, e.g. ./scripts/freeze.sh on \"Core testing voice\""; exit 1; }
    printf '%s\nFrozen by %s at %s\n' "$reason" "${SUDO_USER:-${USER:-someone}}" "$(date -u +%FT%TZ)" > "$FREEZE_FILE"
    echo "Live is now frozen: $reason"
    echo "$(date -u +%FT%TZ) production FREEZE ON: $reason" >> ~/deploys.log ;;
  off)
    if [[ -f "$FREEZE_FILE" ]]; then
      rm -f "$FREEZE_FILE"
      echo "Freeze lifted. Live deploys work again."
      echo "$(date -u +%FT%TZ) production FREEZE OFF" >> ~/deploys.log
    else
      echo "Live wasn't frozen."
    fi ;;
  status)
    if [[ -f "$FREEZE_FILE" ]]; then echo "Live is FROZEN:"; sed 's/^/  /' "$FREEZE_FILE"
    else echo "Live is not frozen."; fi ;;
  *) echo "Use: ./scripts/freeze.sh on \"why\" | off | status"; exit 1 ;;
esac
