#!/bin/bash
# MO§ES™ UserPromptSubmit Hook
# Fires before Claude processes each user prompt.
# Injects active governance state into context so every response is governed.
#
# © 2026 Ello Cello LLC. Patent Pending: Serial No. 63/877,177

CLAUDE_PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
command -v python3 >/dev/null 2>&1 || exit 0
{ read -r GOVERNANCE_STATE; read -r AUDIT_LEDGER; read -r MODE; read -r POSTURE; read -r ROLE; } < <(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_paths.py")

if [ -n "$MODE" ] && [ "$MODE" != "None (Unrestricted)" ]; then
    echo "[GOVERNANCE ACTIVE: $MODE | $POSTURE | $ROLE]"
fi
exit 0
