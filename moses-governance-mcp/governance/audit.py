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
        """Load existing ledger from disk. Never raises on what it finds there:
        anything that is not a readable chain of records becomes a load error."""
        self._entries = []
        self._last_hash = "0" * 64
        self._load_error = None
        try:
            if not os.path.lexists(self._path):
                return
            if not self._path.is_file():  # broken link, directory, pipe
                return self._fail("ledger is not a readable file", unreadable=True)
            with open(self._path, "rb") as f:
                for line_number, raw in enumerate(f, start=1):
                    try:
                        line = raw.decode("utf-8").strip()
                        if not line:
                            return self._fail("blank ledger record", line=line_number)
                        entry = json.loads(line)
                        if not isinstance(entry, dict):
                            raise ValueError("ledger record must be a JSON object")
                        # A lone surrogate parses but can be neither hashed nor written.
                        json.dumps(entry, ensure_ascii=False).encode("utf-8")
                    except (ValueError, RecursionError) as exc:
                        return self._fail(f"malformed ledger record: {exc}", line=line_number)
                    self._entries.append(entry)
                    self._last_hash = entry.get("hash", self._last_hash)
        except OSError as exc:
            self._fail(f"ledger cannot be read ({type(exc).__name__}); fix its permissions "
                       "or move it aside with /audit archive", unreadable=True)

    def _fail(self, reason: str, **extra) -> None:
        self._load_error = {"valid": False, "entries_checked": len(self._entries),
                            "first_failure": len(self._entries), "reason": reason, **extra}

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

        held = earlier_record(self._path)["held"]
        if held:
            return {"valid": False, "entries_checked": len(self._entries), "first_failure": 0,
                    "reason": f"the check of an earlier audit ledger failed: {'; '.join(held)}. "
                              "The operator can accept it as it is with /audit archive"}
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


LEDGER_FORMAT = "2"


def earlier_record(path: Path) -> dict:
    """What location.adopt_earlier_ledgers has brought next to this ledger:
    the sources it has handled and any failure still waiting for the operator.
    A damaged record is itself such a failure."""
    target = path.with_name(path.name + ".earlier")
    try:
        if not os.path.lexists(target):
            return {"sources": [], "held": []}
        if not target.is_file():
            raise ValueError("not a file")
        record = json.loads(target.read_text(encoding="utf-8"))
        if not (isinstance(record, dict) and all(
                isinstance(record.get(key), list) and all(isinstance(item, str) for item in record[key])
                for key in ("sources", "held"))):
            raise ValueError("unexpected contents")
        return record
    except (OSError, ValueError, RecursionError) as exc:
        return {"sources": [], "damaged": True,
                "held": [f"the record {target.name} is damaged ({type(exc).__name__})"]}


def save_earlier_record(path: Path, record: dict) -> None:
    """Caller holds the ledger lock."""
    target = path.with_name(path.name + ".earlier")
    partial = target.with_name(target.name + ".tmp")
    partial.write_text(json.dumps(record), encoding="utf-8")
    os.replace(partial, target)


def _release_held(path: Path) -> list[str]:
    with _ledger_lock(path) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            record = earlier_record(path)
            held = record["held"]
            if record.get("damaged"):
                # Which sources were handled is unknown. Keep the damaged record,
                # and let the next look copy what is missing without blocking again.
                target = path.with_name(path.name + ".earlier")
                os.rename(target, _free_name(target.with_name(target.name + ".damaged")))
                save_earlier_record(path, {"sources": [], "held": [], "accepted": True})
            elif held:
                save_earlier_record(path, {**record, "held": []})
            return held
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _mark_strict(path: Path) -> None:
    marker = path.with_name(path.name + ".format")
    if not os.path.lexists(marker):  # only its presence counts
        marker.write_text(LEDGER_FORMAT)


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
    if os.path.lexists(path.with_name(path.name + ".format")):
        _rotate_if_large(path)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        _mark_strict(path)
        return
    integrity = AuditLedger(path).verify_integrity()
    if integrity.get("valid"):
        _mark_strict(path)
        return
    if integrity.get("unreadable") or earlier_record(path)["held"]:
        return  # not an old format: it stays blocked until the operator acts
    archive_ledger(path, integrity, label="legacy", action="legacy_ledger_archived")


# The hook re-verifies the whole active ledger on every write-class tool call.
# Past this size the active ledger is closed as a segment and a new one starts,
# so that per-call check stays bounded. Segments stay on disk and each new
# segment's first entry records the previous segment's file name, SHA-256 and
# final hash. Older segments are not checked per call; verify them with
# `audit.py verify --ledger <segment>`.
def _segment_bytes() -> int:
    try:
        value = int(os.environ.get("MOSES_GOVERNANCE_LEDGER_SEGMENT_BYTES", str(4 * 1024 * 1024)))
    except ValueError:
        value = 4 * 1024 * 1024
    return max(value, 64 * 1024)


SEGMENT_BYTES = _segment_bytes()


def _ledger_lock(path: Path):
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    return lock_path.open("a+")


def _rotate_if_large(path: Path) -> None:
    try:
        if path.stat().st_size < SEGMENT_BYTES:
            return
    except OSError:
        return
    with _ledger_lock(path) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if not path.exists() or path.stat().st_size < SEGMENT_BYTES:
                return  # another process rotated it first
            integrity = AuditLedger(path).verify_integrity()
            if not integrity.get("valid"):
                return  # never rotate a damaged ledger away; the hook fails closed on it
            _archive_locked(path, integrity, label="segment", action="ledger_segment_started")
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def archive_ledger(path: str | Path, integrity: dict | None = None, *, label: str = "damaged",
                   action: str = "damaged_ledger_archived") -> Path:
    """Move a ledger aside (never delete it) and start a new chain whose first
    entry records the archived file's name, SHA-256 and why it was archived.

    If the only problem is an earlier ledger preserved beside this one, this
    ledger is sound and stays; the acceptance is recorded in it instead."""
    path = Path(path)
    held = _release_held(path)
    if held and AuditLedger(path).verify_integrity().get("valid"):
        AuditLedger(path).log_action(component="audit", action="earlier_ledger_accepted", detail={"reasons": held})
        return path
    with _ledger_lock(path) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if integrity is None:
                integrity = AuditLedger(path).verify_integrity() if path.exists() else {"valid": True}
            return _archive_locked(path, integrity, label=label, action=action)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _free_name(wanted: Path) -> Path:
    name, counter = wanted, 1
    while os.path.lexists(name):
        name = wanted.with_name(f"{wanted.stem}-{counter}{wanted.suffix}")
        counter += 1
    return name


def _archive_locked(path: Path, integrity: dict, *, label: str, action: str) -> Path:
    """Caller holds the ledger lock. Moves the ledger to a unique name and writes
    the new chain's first entry directly, so no other append can come first."""
    try:
        raw = path.read_bytes() if path.is_file() else None
    except OSError:
        raw = None
    digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
    previous = AuditLedger(path).get_all() if path.exists() and integrity.get("valid") else []
    last_hash = previous[-1].get("hash") if previous else None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    archive = _free_name(path.with_name(f"{path.stem}.{label}-{stamp}{path.suffix}"))
    moved = os.path.lexists(path)
    if moved:
        try:
            os.link(path, archive)  # fails rather than overwrite an existing file
            path.unlink()
        except OSError:  # a directory, a broken link, or no hard links on this disk
            os.rename(path, archive)
    _mark_strict(path)
    entry = {
        "id": 0,
        "timestamp": time.time(),
        "iso_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "component": "audit",
        "action": action,
        "agent": "",
        "governance": {"mode": "", "posture": "", "role": ""},
        "detail": {"archived_to": archive.name if moved else None, "sha256": digest,
                   "previous_last_hash": last_hash, "reason": integrity.get("reason"),
                   "entries_checked": integrity.get("entries_checked")},
        "previous_hash": "0" * 64,
    }
    entry["hash"] = AuditLedger._hash_entry(None, entry)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return archive


def default_ledger_path(state_path: str | Path | None = None) -> Path:
    """The one place that decides which audit ledger is used: the hooks, the
    CLI, the MCP server and the check before a state transition all ask here.

    MOSES_GOVERNANCE_AUDIT_FILE wins (but never over MOSES_GOVERNANCE_DATA_DIR,
    see store.default_state_path). Otherwise the ledger sits beside the state
    file, ``state_path`` or the configured one."""
    configured = os.environ.get("MOSES_GOVERNANCE_AUDIT_FILE")
    if configured and not os.environ.get("MOSES_GOVERNANCE_DATA_DIR"):
        return Path(os.path.expandvars(configured)).expanduser().resolve()
    if state_path is None:
        from .store import default_state_path
        # Carries an earlier store over before anything appends to the new ledger.
        state_path = default_state_path()
    ledger = Path(state_path).parent / "audit_ledger.jsonl"
    if os.environ.get("MOSES_GOVERNANCE_STATE_FILE") and not os.environ.get("MOSES_GOVERNANCE_DATA_DIR"):
        from .location import adopt_earlier_ledgers
        from .store import default_state_path
        if Path(state_path) == default_state_path():
            adopt_earlier_ledgers(Path(state_path), ledger)
    return ledger


# ── CLI Entry Point ────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="MO§ES™ Audit CLI", allow_abbrev=False)
    subparsers = parser.add_subparsers(dest="command")

    # log_action subcommand (used by post-execute.sh hook)
    log_parser = subparsers.add_parser("log_action", allow_abbrev=False, help="Append an audit entry")
    log_parser.add_argument("--component", default="hook")
    log_parser.add_argument("--action", default="post_execute")
    log_parser.add_argument("--mode", default="")
    log_parser.add_argument("--posture", default="")
    log_parser.add_argument("--role", default="")
    log_parser.add_argument("--agent", default="")
    log_parser.add_argument("--detail", default="{}")
    log_parser.add_argument("--ledger", default=str(default_ledger_path()))

    # verify subcommand
    verify_parser = subparsers.add_parser("verify", allow_abbrev=False, help="Verify chain integrity")
    verify_parser.add_argument("--ledger", default=str(default_ledger_path()))

    # recent subcommand
    recent_parser = subparsers.add_parser("recent", allow_abbrev=False, help="Show recent entries")
    recent_parser.add_argument("-n", "--n", "--count", dest="n", type=int, default=10)
    recent_parser.add_argument("--ledger", default=str(default_ledger_path()))

    # archive subcommand: operator recovery for a damaged ledger
    archive_parser = subparsers.add_parser("archive", allow_abbrev=False, help="Move a damaged ledger aside and start a new chain (operator only)")
    archive_parser.add_argument("--ledger", default=str(default_ledger_path()))
    archive_parser.add_argument("--operator-confirmed", action="store_true", required=True,
                                help="Required. The MO§ES hook asks the human to approve this command.")

    args = parser.parse_args()

    if args.command == "archive":
        moved = archive_ledger(args.ledger)
        if moved == Path(args.ledger):
            print("✓ Earlier ledger failure accepted; the active ledger is unchanged")
        else:
            print(f"✓ Ledger archived to {moved.name}; a new chain was started")

    elif args.command == "log_action":
        import json as _json
        ledger = AuditLedger(args.ledger)
        try:
            entry = ledger.log_action(
                component=args.component,
                action=args.action,
                detail=_json.loads(args.detail),
                governance_mode=args.mode,
                posture=args.posture,
                role=args.role,
                agent=args.agent,
            )
        except ValueError as exc:
            raise SystemExit(f"⛔ {exc}")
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
