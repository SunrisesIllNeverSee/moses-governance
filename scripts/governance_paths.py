#!/usr/bin/env python3
"""Tell the shell hooks where governance state lives and what it says.

Prints five lines: state file, audit ledger, mode, posture, role (the last
three are empty when governance is not set up). With the argument "notice" it
prints anything the operator should be told at session start.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "moses-governance-mcp"))
from governance.audit import default_ledger_path  # noqa: E402
from governance.location import NOTICE_NAME, governance_home, missing_state_message  # noqa: E402
from governance.store import GovernanceStore, default_state_path, is_marked_active  # noqa: E402


def main() -> int:
    state = default_state_path()
    if sys.argv[1:] == ["notice"]:
        notice = governance_home() / NOTICE_NAME
        claimed = notice.with_name(notice.name + ".shown")
        try:  # claim first: only one of several starting sessions reports it
            notice.rename(claimed)
        except FileNotFoundError:
            pass
        else:
            print(claimed.read_text(encoding="utf-8").strip())
        if not state.exists() and not state.with_suffix(state.suffix + ".sqlite3").exists() and is_marked_active(state):
            print(missing_state_message())
        else:
            reason = GovernanceStore(state).writes_blocked_reason()
            if reason:
                print(reason)
        return 0
    values = ["", "", ""]
    if state.is_file():
        try:
            data = json.loads(state.read_text(encoding="utf-8"))
            values = [str(data.get(key, default)).replace("\n", " ") for key, default in
                      (("mode", "None (Unrestricted)"), ("posture", "SCOUT"), ("role", "Primary"))]
        except (OSError, ValueError, AttributeError):
            values = ["unknown", "unknown", "unknown"]
    print("\n".join([str(state), str(default_ledger_path()), *values]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
