"""MO§ES™ Audit Spine — SHA-256 hashing + append-only governance ledger.

Every governed action is logged. Every log entry is hashed.
The chain is append-only. Nothing is deleted. Nothing is modified.

© 2026 Ello Cello LLC. All rights reserved.
Patent Pending: Serial No. 63/877,177
"""

from __future__ import annotations

import hashlib
import fcntl
import json
import os
import time
from pathlib import Path
from typing import Optional


# ── Audit Ledger ──────────────────────────────────────────────

class AuditLedger:
    """Append-only governance audit trail with integrity hashing."""

    def __init__(self, ledger_path: str = "./data/audit_ledger.jsonl"):
        self._path = Path(ledger_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._entries: list[dict] = []
        self._last_hash: str = "0" * 64  # genesis hash
        self._load_error: dict | None = None
        self._load()

    def _load(self):
        """Load existing ledger from disk."""
        self._entries = []
        self._last_hash = "0" * 64
        self._load_error = None
        if not self._path.exists():
            return
        with open(self._path, "r", encoding="utf-8") as f:
            for line_number, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    self._load_error = {
                        "valid": False, "entries_checked": len(self._entries),
                        "first_failure": len(self._entries), "line": line_number,
                        "reason": "blank ledger record",
                    }
                    return
                try:
                    entry = json.loads(line)
                    if not isinstance(entry, dict):
                        raise ValueError("ledger record must be a JSON object")
                    self._entries.append(entry)
                    self._last_hash = entry.get("hash", self._last_hash)
                except (json.JSONDecodeError, ValueError) as exc:
                    self._load_error = {
                        "valid": False, "entries_checked": len(self._entries),
                        "first_failure": len(self._entries), "line": line_number,
                        "reason": f"malformed ledger record: {exc}",
                    }
                    return

    def _save_entry(self, entry: dict):
        """Append single entry to ledger file."""
        with open(self._path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def log_action(
        self,
        component: str,
        action: str,
        detail: dict,
        governance_mode: str = "",
        posture: str = "",
        role: str = "",
        agent: str = "",
    ) -> dict:
        """
        Log a governed action to the audit trail.

        Args:
            component: Which system component (governance, mcp, store, vault, sequence)
            action: What happened (action_permitted, action_blocked, message_sent, etc.)
            detail: Action-specific data
            governance_mode: Active governance mode at time of action
            posture: Active posture at time of action
            role: Agent's role at time of action
            agent: Agent identity

        Returns:
            The complete audit entry with hash.
        """
        prepare_ledger(self._path)
        lock_path = self._path.with_suffix(self._path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            self._load()
            integrity = self.verify_integrity()
            if not integrity["valid"]:
                raise ValueError(f"Refusing to append to invalid audit ledger: {integrity.get('reason')}")
            entry = {
                "id": len(self._entries),
                "timestamp": time.time(),
                "iso_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "component": component,
                "action": action,
                "agent": agent,
                "governance": {"mode": governance_mode, "posture": posture, "role": role},
                "detail": detail,
                "previous_hash": self._last_hash,
            }
            entry["hash"] = self._hash_entry(entry)
            self._save_entry(entry)
            self._entries.append(entry)
            self._last_hash = entry["hash"]
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return entry

    def _hash_entry(self, entry: dict) -> str:
        """SHA-256 hash of an audit entry. Deterministic serialization."""
        # Exclude the hash field itself from the hash input
        hashable = {k: v for k, v in entry.items() if k != "hash"}
        payload = json.dumps(hashable, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get_recent(self, n: int = 20) -> list[dict]:
        """Return the last N audit entries."""
        self._load()
        return self._entries[-n:]

    def get_all(self) -> list[dict]:
        """Return a fresh, complete view of the ledger."""
        self._load()
        return list(self._entries)

    def get_since(self, entry_id: int) -> list[dict]:
        """Return entries after a given ID."""
        self._load()
        return [e for e in self._entries if e["id"] > entry_id]

    def get_by_agent(self, agent: str, n: int = 20) -> list[dict]:
        """Return recent entries for a specific agent."""
        self._load()
        agent_entries = [e for e in self._entries if e.get("agent") == agent]
        return agent_entries[-n:]

    def verify_integrity(self) -> dict:
        """
        Verify the entire chain. Every entry's hash must match
        its content, and its previous_hash must match the prior entry.

        Returns: {"valid": bool, "entries_checked": int, "first_failure": int | None}
        """
        self._load()
        if self._load_error:
            return dict(self._load_error)
        prev_hash = "0" * 64
        for i, entry in enumerate(self._entries):
            if entry.get("id") != i:
                return {
                    "valid": False,
                    "entries_checked": i,
                    "first_failure": i,
                    "reason": "entry id mismatch",
                }
            # Check previous hash linkage
            if entry.get("previous_hash") != prev_hash:
                return {
                    "valid": False,
                    "entries_checked": i,
                    "first_failure": i,
                    "reason": "previous_hash mismatch",
                }
            # Check self-hash
            expected = self._hash_entry(entry)
            if entry.get("hash") != expected:
                return {
                    "valid": False,
                    "entries_checked": i,
                    "first_failure": i,
                    "reason": "entry hash mismatch — data tampered",
                }
            prev_hash = entry["hash"]

        return {
            "valid": True,
            "entries_checked": len(self._entries),
            "first_failure": None,
        }

    @property
    def count(self) -> int:
        return len(self._entries)

    @property
    def last_hash(self) -> str:
        return self._last_hash


# ── Session Hashing ───────────────────────────────────────────

def hash_governance_state(
    mode: str,
    posture: str,
    role: str,
    vault_docs: list[str],
    systems: list[dict],
    **kwargs,
) -> str:
    """
    Generate Session Hash ① — Config Fingerprint.
    SHA-256 of the complete governance configuration.
    
    This is what populates COMMAND's Session Hash ① field.
    """
    state = {
        "mode": mode,
        "posture": posture,
        "role": role,
        "vault_docs": sorted(vault_docs),
        "systems": sorted([s.get("name", "") for s in systems]),
        **{k: v for k, v in sorted(kwargs.items())},
    }
    payload = json.dumps(state, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def hash_conversation(messages: list[dict]) -> str:
    """
    Generate Session Hash ② — Content Integrity.
    SHA-256 of the full conversation content.
    
    This is what populates COMMAND's Session Hash ② field.
    """
    # Hash message content in order — sender + text + id
    content = [
        {"id": m.get("id"), "sender": m.get("sender"), "text": m.get("text")}
        for m in messages
    ]
    payload = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def format_for_onchain(
    config_hash: str,
    content_hash: str,
    session_id: Optional[str] = None,
) -> str:
    """
    Format hashes for Solana memo transaction.
    This is Session Hash ③ — the onchain anchor.

    Returns a string suitable for a Solana memo instruction.
    """
    memo = f"MOSES|{config_hash[:16]}|{content_hash[:16]}"
    if session_id:
        memo += f"|{session_id}"
    # Solana memo max is ~566 bytes, this is well under
    return memo


def verify_appended(path: str | Path) -> dict:
    """Verify only what was appended since the last successful check.

    The PreToolUse hook runs on every tool call, so it must not re-hash the
    whole ledger each time. A sidecar ``<ledger>.verified`` remembers the byte
    offset, last hash, next id and the last line already verified. If the file
    shrank or that last line changed, this falls back to a full
    ``verify_integrity``. Full verification also runs on every state transition
    and on ``audit.py verify``.
    """
    path = Path(path)
    cache_path = path.with_name(path.name + ".verified")
    if not path.exists():
        return {"valid": True, "entries_checked": 0, "first_failure": None}

    def full() -> dict:
        ledger = AuditLedger(path)
        result = ledger.verify_integrity()
        if result.get("valid"):
            raw = path.read_bytes()
            lines = raw.rstrip(b"\n").split(b"\n") if raw.strip() else []
            cache_path.write_text(json.dumps({
                "offset": len(raw),
                "last_hash": ledger._entries[-1]["hash"] if ledger._entries else "0" * 64,
                "next_id": len(ledger._entries),
                "tail": lines[-1].decode("utf-8") if lines else "",
            }))
        return result

    try:
        cache = json.loads(cache_path.read_text())
        offset, last_hash, next_id, tail = cache["offset"], cache["last_hash"], cache["next_id"], cache["tail"]
    except (OSError, ValueError, KeyError, TypeError):
        return full()
    size = path.stat().st_size
    tail_bytes = (tail + "\n").encode("utf-8") if tail else b""
    if size < offset or offset < len(tail_bytes):
        return full()
    with path.open("rb") as f:
        f.seek(offset - len(tail_bytes))
        if f.read(len(tail_bytes)) != tail_bytes:
            return full()
        appended = f.read()
    checked = 0
    for line in appended.split(b"\n"):
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            return {"valid": False, "entries_checked": next_id, "first_failure": next_id,
                    "reason": "malformed ledger record"}
        if (not isinstance(entry, dict) or entry.get("id") != next_id
                or entry.get("previous_hash") != last_hash
                or entry.get("hash") != AuditLedger._hash_entry(None, entry)):
            return {"valid": False, "entries_checked": next_id, "first_failure": next_id,
                    "reason": "appended entry does not continue the chain"}
        last_hash, next_id, tail, checked = entry["hash"], next_id + 1, line.decode("utf-8"), checked + 1
    if appended and not appended.endswith(b"\n"):
        return full()  # a write in progress; let the full check decide
    cache_path.write_text(json.dumps({"offset": size, "last_hash": last_hash, "next_id": next_id, "tail": tail}))
    return {"valid": True, "entries_checked": checked, "first_failure": None, "incremental": True}


LEDGER_FORMAT = "2"


def prepare_ledger(path: str | Path) -> None:
    """One-time upgrade of a ledger written before strict verification.

    Ledgers created by this version carry a ``<ledger>.format`` marker and are
    verified strictly forever. A ledger without the marker predates it: if it
    verifies, it is adopted as is; if it does not (older versions skipped blank
    or malformed lines and wrote without a lock), it is moved aside to
    ``<name>.legacy-<UTC>.jsonl`` and a new chain starts whose first entry
    records the archived file's name, SHA-256 and failure reason. Nothing is
    deleted.
    """
    path = Path(path)
    marker = path.with_name(path.name + ".format")
    if marker.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        marker.write_text(LEDGER_FORMAT)
        return
    integrity = AuditLedger(path).verify_integrity()
    if integrity.get("valid"):
        marker.write_text(LEDGER_FORMAT)
        return
    archive_ledger(path, integrity, label="legacy", action="legacy_ledger_archived")


def archive_ledger(path: str | Path, integrity: dict | None = None, *, label: str = "damaged",
                   action: str = "damaged_ledger_archived") -> Path:
    """Move a ledger aside (never delete it) and start a new chain whose first
    entry records the archived file's name, SHA-256 and why it was archived."""
    path = Path(path)
    if integrity is None:
        integrity = AuditLedger(path).verify_integrity() if path.exists() else {"valid": True}
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    archive = path.with_name(f"{path.stem}.{label}-{stamp}{path.suffix}")
    if path.exists():
        os.replace(path, archive)
    path.with_name(path.name + ".format").write_text(LEDGER_FORMAT)
    AuditLedger(path).log_action(
        component="audit",
        action=action,
        detail={"archived_to": archive.name, "sha256": digest,
                "reason": integrity.get("reason"), "entries_checked": integrity.get("entries_checked")},
    )
    return archive


def default_ledger_path() -> Path:
    configured = os.environ.get("MOSES_GOVERNANCE_AUDIT_FILE")
    if configured:
        return Path(os.path.expandvars(configured)).expanduser().resolve()
    return Path(__file__).resolve().parent.parent / "data" / "audit_ledger.jsonl"


# ── CLI Entry Point ────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="MO§ES™ Audit CLI", allow_abbrev=False)
    subparsers = parser.add_subparsers(dest="command")

    # log_action subcommand (used by post-execute.sh hook)
    log_parser = subparsers.add_parser("log_action", help="Append an audit entry")
    log_parser.add_argument("--component", default="hook")
    log_parser.add_argument("--action", default="post_execute")
    log_parser.add_argument("--mode", default="")
    log_parser.add_argument("--posture", default="")
    log_parser.add_argument("--role", default="")
    log_parser.add_argument("--agent", default="")
    log_parser.add_argument("--detail", default="{}")
    log_parser.add_argument("--ledger", default=str(default_ledger_path()))

    # verify subcommand
    verify_parser = subparsers.add_parser("verify", help="Verify chain integrity")
    verify_parser.add_argument("--ledger", default=str(default_ledger_path()))

    # recent subcommand
    recent_parser = subparsers.add_parser("recent", help="Show recent entries")
    recent_parser.add_argument("-n", "--n", "--count", dest="n", type=int, default=10)
    recent_parser.add_argument("--ledger", default=str(default_ledger_path()))

    # archive subcommand: operator recovery for a damaged ledger
    archive_parser = subparsers.add_parser(
        "archive", help="Move a damaged ledger aside and start a new chain (operator only)")
    archive_parser.add_argument("--ledger", default=str(default_ledger_path()))
    archive_parser.add_argument("--operator-confirmed", action="store_true", required=True,
                                help="Required. The MO§ES hook asks the human to approve this command.")

    args = parser.parse_args()

    if args.command == "archive":
        moved = archive_ledger(args.ledger)
        print(f"✓ Ledger archived to {moved.name}; a new chain was started")

    elif args.command == "log_action":
        import json as _json
        ledger = AuditLedger(args.ledger)
        entry = ledger.log_action(
            component=args.component,
            action=args.action,
            detail=_json.loads(args.detail),
            governance_mode=args.mode,
            posture=args.posture,
            role=args.role,
            agent=args.agent,
        )
        print(f"✓ Audit entry #{entry['id']} logged | hash: {entry['hash'][:16]}...")

    elif args.command == "verify":
        ledger = AuditLedger(args.ledger)
        result = ledger.verify_integrity()
        if result["valid"]:
            print(f"✓ Chain valid — {result['entries_checked']} entries verified")
        else:
            print(f"⛔ Chain INVALID at entry {result['first_failure']}: {result['reason']}")

    elif args.command == "recent":
        import json as _json
        ledger = AuditLedger(args.ledger)
        for entry in ledger.get_recent(args.n):
            print(_json.dumps(entry, indent=2))

    else:
        parser.print_help()
