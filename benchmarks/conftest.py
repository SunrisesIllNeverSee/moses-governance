"""Shared fixtures for the CodSpeed benchmarks.

Every benchmark works in a temporary governance home, store and audit ledger,
never in the operator's real ~/.moses-governance.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

os.environ["MOSES_GOVERNANCE_HOME"] = tempfile.mkdtemp(prefix="moses-gov-bench-home-")

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "moses-governance-mcp"))

from governance.audit import AuditLedger  # noqa: E402
from governance.store import GovernanceStore  # noqa: E402


def load_script(name: str):
    """Import a file from scripts/ (not a package) as a module."""
    spec = importlib.util.spec_from_file_location(f"bench_{name}", REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def extend_ledger(path: Path, count: int) -> None:
    """Append `count` valid, hash-chained entries shaped like the ones the
    post-execute hook writes. Written in one pass: building them through
    log_action would re-verify the whole chain for every entry."""
    ledger = AuditLedger(str(path))
    entry_id, previous = ledger.count, ledger.last_hash
    tools = ("Bash", "Edit", "Write", "Read", "mcp__github__create_pull_request")
    with open(path, "a", encoding="utf-8") as f:
        for i in range(count):
            entry = {
                "id": entry_id,
                "timestamp": 1_767_225_600.0 + i,
                "iso_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1_767_225_600 + i)),
                "component": "hook",
                "action": "post_execute",
                "agent": "claude-code",
                "governance": {"mode": "High Security", "posture": "DEFENSE", "role": "Primary"},
                "detail": {"tool": tools[i % len(tools)], "summary": f"governed tool call number {i}",
                           "session": "bench-session"},
                "previous_hash": previous,
            }
            entry["hash"] = ledger._hash_entry(entry)
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            entry_id, previous = entry_id + 1, entry["hash"]


@pytest.fixture
def governed_home(tmp_path, monkeypatch):
    """A governance store in High Security / DEFENSE with a short transition
    history, and its audit ledger. Returns (state_path, ledger_path)."""
    data = tmp_path / "data"
    data.mkdir()
    state = data / "governance_state.json"
    ledger = data / "audit_ledger.jsonl"
    monkeypatch.setenv("MOSES_GOVERNANCE_STATE_FILE", str(state))
    monkeypatch.setenv("MOSES_GOVERNANCE_AUDIT_FILE", str(ledger))
    monkeypatch.delenv("MOSES_GOVERNANCE_DATA_DIR", raising=False)
    state.write_text(json.dumps({"mode": "High Security", "posture": "DEFENSE", "role": "Primary",
                                 "vault_documents": []}))
    store = GovernanceStore(state)
    snapshot = store.read()
    for _ in range(5):
        snapshot = store.transition("bench.set_mode", updates={"mode": "High Security"},
                                    expected_generation=snapshot.generation,
                                    expected_hash=snapshot.state_hash)
    return state, ledger
