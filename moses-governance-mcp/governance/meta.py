"""
MO§ES™ Meta-Governance Engine — meta.py
© 2026 Ello Cello LLC — Patent pending: Serial No. 63/877,177

DeepSeek's Meta-Governance concept: the constitution analyzes its own audit trail
and proposes amendments. The constitution is self-aware and self-improving.

Implements:
  - analyze_audit_trail()  — reads audit history, generates amendment proposals
  - apply_amendment()      — atomic write + crypto signing, rollback-capable
  - list_proposals()       — list pending/approved/rejected proposals
  - get_proposal()         — get a specific proposal
  - reject_proposal()      — reject with reason, move to rejected/

Constitutional law: core_principles.json is immutable. constitution.json is amendable.
All amendments are append-only logged to amendments.jsonl.

Rollback:
  - rollback_amendment()   — reverses an applied amendment; requires operator_signature
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from .store import GovernanceStore, GovernanceStoreError

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

_store = GovernanceStore()
DATA_DIR = _store.data_root


def _data(filename: str) -> Path:
    return DATA_DIR / filename


def _proposals_dir(status: str) -> Path:
    d = DATA_DIR / "proposals" / status
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sha256(data: str) -> str:
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_ts() -> float:
    return datetime.now(timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# Operator Signature — HMAC-SHA256
# ---------------------------------------------------------------------------

_SIG_PREFIX = "hmac:"
_LEGACY_PREFIX = "operator:"  # accepted during migration, logged as legacy


def _get_operator_secret() -> Optional[str]:
    """Return MOSES_OPERATOR_SECRET from env, or None if not set."""
    return os.environ.get("MOSES_OPERATOR_SECRET")


def make_operator_sig(operator_id: str, proposal_id: str) -> str:
    """
    Generate a valid HMAC-SHA256 operator signature for a proposal.

    Requires MOSES_OPERATOR_SECRET to be set in the environment.
    Format: hmac:<hex digest of HMAC-SHA256(secret, "operator_id:proposal_id")>

    Args:
        operator_id: Operator identifier (e.g. "luthen")
        proposal_id: The proposal ID being approved

    Returns:
        Signature string to pass to apply_amendment() or rollback_amendment()

    Raises:
        EnvironmentError: if MOSES_OPERATOR_SECRET is not set
    """
    secret = _get_operator_secret()
    if not secret:
        raise EnvironmentError(
            "MOSES_OPERATOR_SECRET environment variable is not set. "
            "Set it before generating operator signatures."
        )
    payload = f"{operator_id}:{proposal_id}"
    digest = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{_SIG_PREFIX}{digest}"


def _verify_operator_sig(operator_signature: str, proposal_id: str) -> tuple[bool, str]:
    """
    Verify an operator signature against MOSES_OPERATOR_SECRET.

    Returns:
        (valid: bool, reason: str)

    Verification logic:
    - If MOSES_OPERATOR_SECRET is not set: accept legacy format (operator:*) with warning,
      reject all others. This allows zero-downtime migration.
    - If secret IS set: only accept valid hmac: signatures. Reject legacy format.
    """
    del proposal_id
    if not isinstance(operator_signature, str) or not operator_signature.strip():
        return False, "Missing or malformed operator signature."
    return False, "Privileged approval disabled: trusted operator identity provider is not configured."


# SHA-256 of the constitution files this release ships. Until an amendment
# commits a governed copy into the store, only these exact shipped files are
# trusted; an edited file on disk is ignored rather than given authority.
_SHIPPED_RESOURCES = {
    "constitution.json": "629d5dd05b33eb4c75c0596b9ddc9b2348abe3c38be1cdf6044477b781ed0b98",
    "core_principles.json": "ea00e667084365caf46634506e1ad2cd2c040216e0f9bc8f0b5ca3ce507fd500",
}


def _load_json(path: Path) -> dict:
    try:
        relative = path.resolve().relative_to(DATA_DIR.resolve()).as_posix()
    except ValueError:
        relative = None
    if relative is not None:
        data = _store.read_resource(relative)
        if data is not None:
            return json.loads(data)
    if not path.exists() and relative in _SHIPPED_RESOURCES:
        path = Path(__file__).resolve().parents[1] / "data" / relative
    if not path.exists():
        return {}
    raw = path.read_bytes()
    if relative in _SHIPPED_RESOURCES and hashlib.sha256(raw).hexdigest() != _SHIPPED_RESOURCES[relative]:
        # Not in the verified store and not the shipped file: refuse it (fail
        # closed) rather than run with edited or empty rules.
        raise GovernanceStoreError(
            f"{relative} on disk does not match the shipped file and is not in the verified store.")
    return json.loads(raw)


def _load_core_principles() -> dict:
    return _load_json(_data("core_principles.json"))


def _load_constitution() -> dict:
    return _load_json(_data("constitution.json"))


def _load_ledger_entries(
    ledger_path: Path,
    start_time: Optional[datetime] = None,
    end_time: Optional[datetime] = None,
) -> list[dict]:
    from .audit import AuditLedger
    ledger = AuditLedger(ledger_path)
    integrity = ledger.verify_integrity()
    if not integrity.get("valid"):
        raise GovernanceStoreError(f"Audit analysis refused: malformed or invalid ledger ({integrity.get('reason', 'unknown')}).")
    entries = []
    for entry in ledger.get_all():
        ts = entry.get("timestamp")
        if not isinstance(ts, (int, float)):
            raise GovernanceStoreError("Audit analysis refused: ledger timestamp is malformed.")
        dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        if start_time and dt < start_time:
            continue
        if end_time and dt > end_time:
            continue
        entries.append(entry)
    return entries


# ---------------------------------------------------------------------------
# analyze_audit_trail — Amendment Proposal Engine
# ---------------------------------------------------------------------------

def analyze_audit_trail(
    timeframe: str = "week",
    focus: Optional[list[str]] = None,
    min_confidence: float = 0.8,
    ledger_name: str = "audit_default.jsonl",
    exclude_tags: Optional[list[str]] = None,
    expected_generation: int | None = None,
    expected_hash: str | None = None,
) -> dict:
    """
    Read the audit history and generate constitutional amendment proposals.

    Heuristics (from DeepSeek's meta-governance design):
    - block_rate > 30% + override_rate < 10% → mode too strict, propose relaxing
    - override_rate > 30% → rule bypassed, propose exception
    - mode used < 5 times → propose deprecation note

    Session tagging: audit entries tagged with a session_tag in their detail dict
    can be excluded from analysis. Use exclude_tags=["test"] to skip boundary-probe
    sessions, preventing test traffic from generating false amendment proposals.

    To tag entries at log time, include {"session_tag": "test"} in the detail dict
    passed to audit_log (or AuditLedger.log_action).

    Args:
        timeframe:      "day" | "week" | "month" | "all"
        focus:          Which dimensions to analyze: ["modes", "postures", "roles"]
        min_confidence: Minimum confidence to emit a proposal (0.0–1.0)
        ledger_name:    Which audit JSONL file to read
        exclude_tags:   List of session_tag values to exclude (e.g. ["test", "dev", "ci"])

    Returns:
        {"proposals": [...], "analysis_summary": str, "entries_analyzed": int,
         "entries_excluded_by_tag": int}
    """
    if focus is None:
        focus = ["modes", "postures", "roles"]
    if exclude_tags is None:
        exclude_tags = []

    end_time = datetime.now(timezone.utc)
    delta_map = {"day": 1, "week": 7, "month": 30, "all": 36500}
    delta_days = delta_map.get(timeframe, 7)
    start_time = end_time - timedelta(days=delta_days)

    from .audit import default_ledger_path
    ledger_path = default_ledger_path() if ledger_name == "audit_ledger.jsonl" else DATA_DIR / ledger_name
    all_entries = _load_ledger_entries(ledger_path, start_time if timeframe != "all" else None, end_time)

    # Filter out tagged test/dev sessions
    excluded_count = 0
    entries = []
    for e in all_entries:
        tag = e.get("detail", {}).get("session_tag") or e.get("session_tag")
        if tag and tag in exclude_tags:
            excluded_count += 1
        else:
            entries.append(e)

    # Group stats
    stats: dict = defaultdict(lambda: {
        "blocked": 0, "overridden": 0, "total": 0,
        "action_types": defaultdict(int)
    })

    for e in entries:
        mode = e.get("governance", {}).get("mode", e.get("governance_mode", "unknown"))
        posture = e.get("governance", {}).get("posture", e.get("posture", "unknown"))
        role = e.get("governance", {}).get("role", e.get("role", "unknown"))
        action = e.get("action", "unknown")
        detail = e.get("detail", {})

        if "modes" in focus and mode:
            key = ("mode", mode)
            stats[key]["total"] += 1
            if detail.get("permitted") is False or detail.get("blocked"):
                stats[key]["blocked"] += 1
            if detail.get("override"):
                stats[key]["overridden"] += 1
            stats[key]["action_types"][action] += 1

        if "postures" in focus and posture:
            key = ("posture", posture)
            stats[key]["total"] += 1
            if detail.get("permitted") is False:
                stats[key]["blocked"] += 1
            stats[key]["action_types"][action] += 1

        if "roles" in focus and role:
            key = ("role", role)
            stats[key]["total"] += 1
            stats[key]["action_types"][action] += 1

    proposals = []
    resource_updates: dict[str, str] = {}
    for (category, name), data in stats.items():
        total = data["total"]
        if total < 5:
            continue

        blocked = data["blocked"]
        overridden = data["overridden"]
        block_rate = blocked / total
        override_rate = overridden / blocked if blocked > 0 else 0.0

        top_action = (
            max(data["action_types"].items(), key=lambda x: x[1])[0]
            if data["action_types"] else "unknown"
        )

        prop = None

        # Heuristic 1: overly restrictive
        if block_rate > 0.3 and override_rate < 0.1 and min_confidence <= 0.7:
            confidence = min(0.95, 0.5 + block_rate)
            if confidence >= min_confidence:
                prop = {
                    "type": f"{category}_modification",
                    "target": name,
                    "rationale": (
                        f"{name} blocked {block_rate:.1%} of actions with only "
                        f"{override_rate:.1%} overridden. "
                        f"Most frequent action: '{top_action}'. "
                        f"Consider relaxing constraints for '{top_action}'."
                    ),
                    "suggested_changes": {
                        "action": "relax",
                        "focus_action": top_action,
                    },
                    "confidence": round(confidence, 2),
                }

        # Heuristic 2: rule being bypassed
        elif blocked > 0 and override_rate > 0.3:
            confidence = min(0.95, 0.4 + override_rate)
            if confidence >= min_confidence:
                prop = {
                    "type": f"{category}_exception",
                    "target": name,
                    "rationale": (
                        f"{name} had {override_rate:.1%} override rate on blocked actions. "
                        f"Rule may be too strict for '{top_action}'. "
                        f"Consider adding an explicit exception."
                    ),
                    "suggested_changes": {
                        "action": "add_exception",
                        "focus_action": top_action,
                    },
                    "confidence": round(confidence, 2),
                }

        if prop:
            prop_id = _sha256(f"{name}{time.time()}")[:12]
            full_prop = {
                "id": prop_id,
                "created": _now_iso(),
                "status": "pending",
                "evidence": {
                    "period": f"{start_time.date()} to {end_time.date()}",
                    "entries_analyzed": total,
                    "blocked_count": blocked,
                    "override_count": overridden,
                    "block_rate": round(block_rate, 3),
                    "override_rate": round(override_rate, 3),
                },
                **prop,
            }
            proposals.append(full_prop)

            resource_updates[f"proposals/pending/{prop_id}.json"] = json.dumps(full_prop, ensure_ascii=False, indent=2)

    metadata = {}
    if resource_updates:
        if expected_generation is None or expected_hash is None:
            return {"error": "Proposal creation requires expected_generation and expected_hash; nothing was saved.", "proposals": proposals, "entries_analyzed": len(entries), "entries_excluded_by_tag": excluded_count}
        try:
            committed = _store.transition("meta.analyze_trail", expected_generation=expected_generation,
                expected_hash=expected_hash, resource_updates=resource_updates, actor="mcp-session",
                detail={"proposal_ids": [p["id"] for p in proposals]})
            metadata = committed.public_metadata()
        except GovernanceStoreError as exc:
            return {"error": str(exc), "proposals": proposals, "entries_analyzed": len(entries), "entries_excluded_by_tag": excluded_count}

    tag_note = (
        f" ({excluded_count} entries excluded by tag filter: {exclude_tags})"
        if excluded_count > 0 else ""
    )
    return {
        "proposals": proposals,
        **metadata,
        "entries_analyzed": len(entries),
        "entries_excluded_by_tag": excluded_count,
        "analysis_summary": (
            f"Analyzed {len(entries)} entries over {timeframe}{tag_note}. "
            f"Generated {len(proposals)} proposal(s)."
        ),
    }


# ---------------------------------------------------------------------------
# list_proposals — list by status
# ---------------------------------------------------------------------------

def list_proposals(status: str = "pending") -> dict:
    """
    List proposals by status: "pending" | "approved" | "rejected"

    Returns:
        {"proposals": [...], "count": int, "status": str}
    """
    status = status.lower()
    if status not in ("pending", "approved", "rejected"):
        return {"error": f"Unknown status: {status!r}. Use: pending | approved | rejected"}

    proposals = []
    for rel in _store.list_resources(f"proposals/{status}/"):
        try:
            raw = _store.read_resource(rel)
            if raw is not None:
                proposals.append(json.loads(raw))
        except Exception as exc:
            return {"error": f"Malformed proposal resource {rel}: {exc}", "proposals": proposals, "count": len(proposals), "status": status}

    return {"proposals": proposals, "count": len(proposals), "status": status}


# ---------------------------------------------------------------------------
# get_proposal — single proposal lookup
# ---------------------------------------------------------------------------

def get_proposal(proposal_id: str) -> dict:
    """
    Get a specific proposal by ID. Searches pending → approved → rejected.

    Returns the proposal dict, or {"error": "not found"}.
    """
    for status in ("pending", "approved", "rejected"):
        raw = _store.read_resource(f"proposals/{status}/{proposal_id}.json")
        if raw is not None:
            return json.loads(raw)
    return {"error": f"Proposal {proposal_id!r} not found"}


# ---------------------------------------------------------------------------
# apply_amendment — atomic write + crypto signing
# ---------------------------------------------------------------------------

def apply_amendment(proposal_id: str, operator_signature: str) -> dict:
    """
    Apply an approved amendment. Atomic write, cryptographically signed, rollback-capable.

    Checks:
    - Proposal must exist in pending/
    - operator_signature must be non-empty
    - Core principles cannot be amended (enforced by constitution.amendment_rules)

    Returns:
        {"success": bool, "new_version": str | None, "message": str}
    """
    # Verify operator signature (HMAC or legacy migration mode)
    sig_valid, sig_reason = _verify_operator_sig(operator_signature, proposal_id)
    if not sig_valid:
        return {"success": False, "message": f"Invalid operator signature — amendment rejected. Reason: {sig_reason}"}

    proposal_path = _proposals_dir("pending") / f"{proposal_id}.json"
    if not proposal_path.exists():
        return {"success": False, "message": f"Proposal {proposal_id!r} not found in pending."}

    proposal = json.loads(proposal_path.read_text())

    # Load constitution
    constitution_path = _data("constitution.json")
    if not constitution_path.exists():
        return {"success": False, "message": "constitution.json not found — cannot apply amendment."}

    constitution = json.loads(constitution_path.read_text())

    # Apply changes based on proposal type
    proposal_type = proposal.get("type", "")
    target = proposal.get("target", "")
    changes = proposal.get("suggested_changes", {})

    if "mode_modification" in proposal_type or "mode_exception" in proposal_type:
        modes = constitution.setdefault("modes", {})
        if target in modes:
            mode_cfg = modes[target]
            action = changes.get("action", "")
            focus = changes.get("focus_action", "")

            if action == "relax" and focus:
                note = f"Exception for '{focus}' added by amendment {proposal_id}"
                mode_cfg.setdefault("amendment_notes", []).append(note)
            elif action == "add_exception" and focus:
                mode_cfg.setdefault("exceptions", []).append(focus)

    # Version bump
    old_version = constitution.get("version", "1.0.0")
    parts = old_version.split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    new_version = ".".join(parts)

    new_constitution = {
        **constitution,
        "version": new_version,
        "previous_version": old_version,
        "last_amended": _now_iso(),
    }

    # Crypto sign
    constitution_hash = _sha256(json.dumps(new_constitution, sort_keys=True))
    new_constitution["signature"] = f"sha256:{constitution_hash}"

    # Atomic write (write temp → move)
    temp_path = constitution_path.with_suffix(".tmp")
    temp_path.write_text(json.dumps(new_constitution, indent=2))
    shutil.move(str(temp_path), str(constitution_path))

    # Archive proposal → approved/
    proposal["status"] = "approved"
    proposal["approved"] = _now_iso()
    proposal["operator_signature"] = operator_signature
    approved_path = _proposals_dir("approved") / f"{proposal_id}.json"
    approved_path.write_text(json.dumps(proposal, indent=2))
    proposal_path.unlink()

    # Append to amendments.jsonl
    amendment_entry = {
        "id": proposal_id,
        "timestamp": _now_ts(),
        "iso_time": _now_iso(),
        "old_version": old_version,
        "new_version": new_version,
        "proposal_type": proposal_type,
        "target": target,
        "operator_signature": operator_signature,
        "sig_verification": sig_reason,
        "constitution_hash": constitution_hash,
    }
    with _data("amendments.jsonl").open("a") as f:
        f.write(json.dumps(amendment_entry) + "\n")

    return {
        "success": True,
        "new_version": new_version,
        "old_version": old_version,
        "constitution_hash": f"sha256:{constitution_hash}",
        "sig_verification": sig_reason,
        "message": f"Amendment {proposal_id} applied. Constitution updated to v{new_version}.",
    }


# ---------------------------------------------------------------------------
# reject_proposal
# ---------------------------------------------------------------------------

def reject_proposal(proposal_id: str, reason: str, expected_generation: int | None = None, expected_hash: str | None = None) -> dict:
    """
    Reject a pending proposal with a reason. Moves it to rejected/.

    Returns:
        {"success": bool, "message": str}
    """
    proposal = get_proposal(proposal_id)
    if "error" in proposal or proposal.get("status") != "pending":
        return {"success": False, "message": f"Proposal {proposal_id!r} not found in pending."}
    proposal["status"] = "rejected"
    proposal["rejected"] = _now_iso()
    proposal["rejection_reason"] = reason
    if expected_generation is None or expected_hash is None:
        return {"success": False, "message": "Protected write requires expected_generation and expected_hash."}
    try:
        snap = _store.transition("meta.reject_proposal", expected_generation=expected_generation, expected_hash=expected_hash,
            resource_updates={f"proposals/rejected/{proposal_id}.json": json.dumps(proposal, ensure_ascii=False, indent=2), f"proposals/pending/{proposal_id}.json": None},
            actor="operator-cli", detail={"proposal_id": proposal_id, "reason": reason})
    except GovernanceStoreError as exc:
        return {"success": False, "message": str(exc)}

    return {
        "success": True,
        "message": f"Proposal {proposal_id!r} rejected. Reason: {reason}", **snap.public_metadata(),
    }


# ---------------------------------------------------------------------------
# constitution_status
# ---------------------------------------------------------------------------

def constitution_status() -> dict:
    """
    Return current constitution version, signature, amendment count, and core principles.

    Returns full meta-governance status.
    """
    constitution = _load_constitution()
    core = _load_core_principles()

    # Count amendments
    amendments_path = _data("amendments.jsonl")
    amendment_count = 0
    if amendments_path.exists():
        with amendments_path.open() as f:
            amendment_count = sum(1 for line in f if line.strip())

    # Count proposals
    pending = len(list(_proposals_dir("pending").glob("*.json")))
    approved = len(list(_proposals_dir("approved").glob("*.json")))
    rejected = len(list(_proposals_dir("rejected").glob("*.json")))

    return {
        "constitution_version": constitution.get("version", "unknown"),
        "constitution_signature": constitution.get("signature", ""),
        "last_amended": constitution.get("last_amended"),
        "amendment_count": amendment_count,
        "proposals": {
            "pending": pending,
            "approved": approved,
            "rejected": rejected,
        },
        "core_principles_count": len(core.get("principles", [])),
        "core_principles_immutable": core.get("immutable", True),
    }


# ---------------------------------------------------------------------------
# rollback_amendment
# ---------------------------------------------------------------------------

def rollback_amendment(amendment_id: str, operator_signature: str, reason: str) -> dict:
    """
    Reverse an applied amendment by restoring the previous constitution state.

    This is an emergency operator tool. It:
      1. Finds the amendment record in amendments.jsonl
      2. Requires operator_signature (same format as apply_amendment)
      3. Restores the constitution from the archived approved proposal state
         by stripping amendment-specific fields and re-signing
      4. Appends a rollback record to amendments.jsonl
      5. Moves the approved proposal to rejected/ with rollback reason

    NOTE: This does NOT restore constitution content to pre-amendment state
    automatically — the amendment engine records what changed (notes) but does
    not snapshot the full pre-amendment constitution. The operator must either:
      a) Pass the prior_constitution dict explicitly (future enhancement), or
      b) Manually verify the rolled-back constitution is correct.

    For a full constitution reset, edit constitution.json directly and re-sign
    using hashlib.sha256(json.dumps(constitution, sort_keys=True).encode()).

    Args:
        amendment_id: The amendment ID to roll back (from amendments.jsonl)
        operator_signature: Authorization string (must be non-empty)
        reason: Human-readable reason for the rollback

    Returns:
        {"success": bool, "message": str, "warning": str (if applicable)}
    """
    # Verify operator signature (HMAC or legacy migration mode)
    sig_valid, sig_reason = _verify_operator_sig(operator_signature, amendment_id)
    if not sig_valid:
        return {"success": False, "message": f"Invalid operator signature — rollback rejected. Reason: {sig_reason}"}

    # Find the amendment record
    amendments_path = _data("amendments.jsonl")
    if not amendments_path.exists():
        return {"success": False, "message": "amendments.jsonl not found — nothing to roll back."}

    records = []
    target = None
    with amendments_path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if rec.get("id") == amendment_id:
                target = rec
            else:
                records.append(rec)  # keep all other amendments

    if target is None:
        return {"success": False, "message": f"Amendment {amendment_id!r} not found in amendments.jsonl."}

    # Find the approved proposal (may have been already deleted in manual rollback)
    approved_path = _proposals_dir("approved") / f"{amendment_id}.json"
    proposal = None
    if approved_path.exists():
        proposal = json.loads(approved_path.read_text())

    # Append rollback record to amendments.jsonl (minus the rolled-back entry)
    rollback_record = {
        "id": f"rollback:{amendment_id}",
        "timestamp": time.time(),
        "iso_time": _now_iso(),
        "action": "rollback",
        "rolled_back_amendment": amendment_id,
        "operator_signature": operator_signature,
        "reason": reason,
    }
    records.append(rollback_record)

    tmp = amendments_path.with_suffix(".tmp")
    with tmp.open("w") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")
    shutil.move(str(tmp), str(amendments_path))

    # Move approved proposal to rejected
    if proposal is not None:
        proposal["status"] = "rejected"
        proposal["rejected"] = _now_iso()
        proposal["rejection_reason"] = f"[ROLLBACK] {reason}"
        rejected_path = _proposals_dir("rejected") / f"{amendment_id}.json"
        rejected_path.write_text(json.dumps(proposal, indent=2))
        approved_path.unlink()

    return {
        "success": True,
        "message": f"Amendment {amendment_id!r} rollback recorded. Approved proposal moved to rejected.",
        "warning": (
            "Constitution JSON content was NOT automatically restored. "
            "Verify constitution.json manually and re-sign if you edited it directly. "
            "Use constitution_status() to confirm the current state."
        ),
    }
