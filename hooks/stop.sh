#!/bin/bash
# MO§ES™ Stop Hook
# Fires after every Claude response. Logs response completion to audit trail.
#
# © 2026 Ello Cello LLC. Patent Pending: Serial No. 63/877,177

CLAUDE_PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
command -v python3 >/dev/null 2>&1 || exit 0
{ read -r GOVERNANCE_STATE; read -r AUDIT_LEDGER; read -r MODE; read -r POSTURE; read -r ROLE; } < <(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_paths.py")

if [ -f "$GOVERNANCE_STATE" ]; then
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/audit.py" log_action \
        --component "response" \
        --action "stop" \
        --mode "$MODE" \
        --posture "$POSTURE" \
        --role "$ROLE" \
        --ledger "$AUDIT_LEDGER" 2>/dev/null
fi
