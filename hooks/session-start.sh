#!/bin/bash
# MO§ES™ Session Start Hook
# Fires on every session start. Restores governance state into context.
#
# © 2026 Ello Cello LLC. Patent Pending: Serial No. 63/877,177

CLAUDE_PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
{ read -r GOVERNANCE_STATE; read -r AUDIT_LEDGER; read -r MODE; read -r POSTURE; read -r ROLE; } < <(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_paths.py")
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_paths.py" notice

if [ -f "$GOVERNANCE_STATE" ]; then
    echo "✓ MO§ES™ Governance restored"
    echo "  Mode: $MODE | Posture: $POSTURE | Role: $ROLE"
    echo "  Governance checks apply to supported plugin hooks and package-managed MCP/CLI state changes."
    echo "  Use /status for full state. Use /govern to change mode."
else
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "  MO§ES™ Constitutional AI Governance"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo ""
    echo "  Quick start:"
    echo "  1. /govern high-security    Set behavioral constraints"
    echo "  2. /posture scout           Set operational scope"
    echo "  3. /role primary            Set authority level"
    echo ""
    echo "  Then work normally. Supported plugin hooks and package-managed state changes use governance checks."
    echo ""
    echo "  Other commands: /vault /audit /status /hash /docs"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
fi
