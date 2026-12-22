#!/usr/bin/env python3
"""Inspect and recover the shared governance state store."""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "moses-governance-mcp"))
from governance.location import decline_migration, missing_state_message, recovery_command, stable_state_path
from governance.store import GovernanceStore, clear_active, default_state_path, is_marked_active


def main() -> int:
    parser = argparse.ArgumentParser(description="Shared governance state status and recovery", allow_abbrev=False)
    parser.add_argument("command", choices=("status", "verify", "export", "backup", "deactivate"))
    parser.add_argument("--operator-confirmed", action="store_true",
                        help="Required for deactivate. The MO§ES hook asks the human to approve it.")
    parser.add_argument("--state", default=None, help="Canonical governance state path")
    parser.add_argument("--output", help="SQLite backup destination (backup only)")
    args = parser.parse_args()
    if args.command == "deactivate":
        # Operator-only: forget that governance was turned on for this state
        # path, so a missing store means "not set up" again.
        if not args.operator_confirmed:
            parser.error("deactivate requires --operator-confirmed")
        target = Path(args.state).expanduser().resolve() if args.state else default_state_path()
        clear_active(target)
        if target == stable_state_path() and not target.exists() \
                and not target.with_suffix(target.suffix + ".sqlite3").exists():
            decline_migration()
        print(json.dumps({"deactivated": True}))
        return 0
    state_path = Path(args.state) if args.state else default_state_path()
    if args.command in {"status", "verify"} and not state_path.exists() \
            and not state_path.with_suffix(state_path.suffix + ".sqlite3").exists() \
            and not GovernanceStore(state_path).writes_blocked_reason():
        # Reading status must not create a store (that would switch on SCOUT
        # before the operator ever ran /govern).
        if is_marked_active(state_path.resolve()):
            print(json.dumps({"initialized": True, "valid": False, "reason": missing_state_message(),
                              "recovery": recovery_command()}, ensure_ascii=False))
            return 1
        fresh = GovernanceStore(state_path).read()
        print(json.dumps({"initialized": False, "message": "Governance is not active. Run /govern <mode> to start.",
                          "generation": fresh.generation, "state_hash": fresh.state_hash}))
        return 0
    store = GovernanceStore(state_path)
    reason = store.writes_blocked_reason()
    if reason:
        print(json.dumps({"initialized": False, "valid": False, "reason": reason}, ensure_ascii=False))
        return 1
    if args.command == "status":
        report = store.inspect()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report.get("valid") else 1
    if args.command == "verify":
        report = store.verify()
        print(json.dumps(report, indent=2))
        return 0 if report.get("valid") else 1
    if args.command == "export":
        print(json.dumps(store.export(), indent=2))
        return 0
    verification = store.verify()
    if not verification.get("valid"):
        print(json.dumps(verification, indent=2))
        return 1
    if not args.output:
        parser.error("backup requires --output")
    target = Path(args.output).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(store.db_path) as source, sqlite3.connect(target) as destination:
        source.backup(destination)
    print(json.dumps({"backup": str(target), **store.read().public_metadata()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
