#!/bin/sh
# MO§ES™ PreToolUse adapter: runs scripts/pre_tool_use.py on the hook event
# (stdin JSON, or the legacy CLAUDE_TOOL_INPUT environment variable).
#
# Once governance is configured, anything that stops the policy check from
# running (no python3, a crash) blocks the tool call instead of allowing it.
PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}"
# Mirrors governance/location.py for the case where python3 cannot run
# (tests/test_install_upgrade.py keeps the two in step).
MARKERS="${MOSES_GOVERNANCE_HOME:-$HOME/.moses-governance}"
RELATIVE_HOME=
case "$MARKERS" in  # relative means relative to the home folder, never the cwd
    /*) ;;
    "~") MARKERS="$HOME" ;;
    "~/"*) MARKERS="$HOME/${MARKERS#??}" ;;
    *) MARKERS="$HOME/$MARKERS" RELATIVE_HOME=1 ;;
esac
if [ -n "${MOSES_GOVERNANCE_DATA_DIR:-}" ]; then
    STATE="${MOSES_GOVERNANCE_DATA_DIR}/governance_state.json"
else
    STATE="${MOSES_GOVERNANCE_STATE_FILE:-${MARKERS}/data/governance_state.json}"
fi
configured() {
    [ -e "$STATE" ] || [ -e "${STATE}.sqlite3" ] || [ -e "${PLUGIN_ROOT}/data/governance_state.json" ] ||
        [ -e "${PLUGIN_ROOT}/moses-governance-mcp/data/governance_state.json.sqlite3" ] ||
        ls "$MARKERS"/active-* >/dev/null 2>&1 ||
        # Old records may be in another project folder (see location.py).
        { [ -n "$RELATIVE_HOME" ] && [ ! -e "$MARKERS/no-migration" ]; }
}

if ! command -v python3 >/dev/null 2>&1; then
    if configured; then
        echo "MO§ES™ BLOCKED: python3 not found, so governance cannot be checked." >&2
        exit 2
    fi
    exit 0
fi

python3 "${PLUGIN_ROOT}/scripts/pre_tool_use.py"
STATUS=$?
if [ "$STATUS" -eq 0 ] || [ "$STATUS" -eq 2 ]; then
    exit "$STATUS"
fi
if configured; then
    echo "MO§ES™ BLOCKED: the governance check failed (exit $STATUS)." >&2
    exit 2
fi
exit 0
