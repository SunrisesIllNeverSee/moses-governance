#!/bin/bash
# MO§ES™ Post-Execute Hook
# Runs after any action to log to audit trail.
# Place in .claude/hooks/post-execute.sh

CLAUDE_PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
# Check Python availability
if ! command -v python3 >/dev/null 2>&1; then
    echo "⚠ MO§ES™: Python 3 not found — audit logging disabled."
    exit 0
fi

{ read -r GOVERNANCE_STATE; read -r AUDIT_LEDGER; read -r MODE; read -r POSTURE; read -r ROLE; } < <(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_paths.py")

if [ -f "$GOVERNANCE_STATE" ]; then
    ERROR_LOG="$(dirname "$GOVERNANCE_STATE")/hook_errors.log"
    python3 "${CLAUDE_PLUGIN_ROOT}/scripts/audit.py" log_action \
        --component "hook" \
        --action "post_execute" \
        --mode "$MODE" \
        --posture "$POSTURE" \
        --ledger "$AUDIT_LEDGER" 2>>"$ERROR_LOG"
    echo "✓ Action completed under governance: $MODE / $POSTURE"
    echo "✓ Audit entry appended"
else
    echo "⚠ Action completed without governance state file"
fi
