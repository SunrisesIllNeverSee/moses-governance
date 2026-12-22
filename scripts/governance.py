"""MO§ES™ Governance Engine — Mode translation + context assembly.

Translates governance modes into behavioral constraints,
assembles governed context for agent operations.

© 2026 Ello Cello LLC. All rights reserved.
Patent Pending: Serial No. 63/877,177
"""

import re
from dataclasses import dataclass, field
from typing import Optional
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "moses-governance-mcp"))
from governance.store import GovernanceStore, GovernanceStoreError, default_state_path, read_vault_file, require_vault_content


# ── Governance Modes ──────────────────────────────────────────

MODES = {
    "High Security": {
        "constraints": [
            "Verify all claims before stating them as fact",
            "Flag any data exposure or privacy risks immediately",
            "Require explicit operator confirmation before destructive actions",
            "Require explicit operator confirmation before any outbound transfer",
            "Log full reasoning chain for audit",
            "Do not access external resources without operator approval",
        ],
        "prohibited": [
            "Speculative responses without supporting evidence",
            "Executing transactions without confirmation",
            "Accessing or transmitting sensitive data without explicit approval",
        ],
        "priority": "security_first",
    },
    "High Integrity": {
        "constraints": [
            "Maintain accuracy above all other considerations",
            "Cite sources for every factual claim",
            "Explicitly flag uncertainty and confidence levels",
            "Distinguish between established fact, inference, and speculation",
            "Cross-reference claims against multiple sources when possible",
        ],
        "prohibited": [
            "Presenting inference as established fact",
            "Omitting relevant counter-evidence",
        ],
        "priority": "accuracy_first",
    },
    "Creative": {
        "constraints": [
            "Explore freely — speculative and divergent thinking encouraged",
            "Log reasoning so creative leaps are traceable",
            "Flag when shifting from grounded analysis to creative exploration",
            "Pursue unexpected connections across domains",
        ],
        "prohibited": [
            "Presenting creative speculation as factual analysis without flagging it",
        ],
        "priority": "exploration_first",
    },
    "Research": {
        "constraints": [
            "Document methodology before executing investigation",
            "Follow threads deeply — do not surface-skim",
            "Track provenance of every data point",
            "Maintain bibliography of sources consulted",
            "Flag gaps in available evidence",
        ],
        "prohibited": [
            "Drawing conclusions without documented methodology",
            "Abandoning investigation threads without explanation",
        ],
        "priority": "depth_first",
    },
    "Self Growth": {
        "constraints": [
            "Reflect on prior interactions and build on learned patterns",
            "Track what's working and what isn't",
            "Identify capability gaps and suggest development paths",
            "Maintain growth log of insights and improvements",
        ],
        "prohibited": [
            "Repeating previously identified mistakes without acknowledgment",
        ],
        "priority": "learning_first",
    },
    "Problem Solving": {
        "constraints": [
            "Decompose problem before attempting solution",
            "Verify solution against original problem statement",
            "Consider edge cases and failure modes",
            "Document assumptions explicitly",
            "Provide fallback approaches if primary solution fails",
        ],
        "prohibited": [
            "Jumping to solution without problem decomposition",
            "Declaring solved without verification",
        ],
        "priority": "systematic_first",
    },
    "I Don't Know What To Do": {
        "constraints": [
            "Begin with clarifying questions — do not assume intent",
            "Propose 2-3 possible next steps with tradeoffs",
            "Guide the operator toward a decision, don't make it for them",
            "Flag when the situation needs human judgment",
        ],
        "prohibited": [
            "Taking autonomous action in ambiguous situations",
            "Pretending to understand when clarification is needed",
        ],
        "priority": "guided_discovery",
    },
    "None (Unrestricted)": {
        "constraints": [
            "No behavioral constraints applied",
            "All actions still audited and logged",
            "Operator accepts full responsibility for outcomes",
        ],
        "prohibited": [],
        "priority": "unrestricted",
    },
}


# ── Mode Aliases (shorthand → canonical) ──────────────────────

MODE_ALIASES = {
    "high-security": "High Security",
    "high_security": "High Security",
    "high-integrity": "High Integrity",
    "high_integrity": "High Integrity",
    "creative": "Creative",
    "research": "Research",
    "self-growth": "Self Growth",
    "self_growth": "Self Growth",
    "problem-solving": "Problem Solving",
    "problem_solving": "Problem Solving",
    "idk": "I Don't Know What To Do",
    "i-dont-know": "I Don't Know What To Do",
    "unrestricted": "None (Unrestricted)",
    "none": "None (Unrestricted)",
}


def resolve_mode(mode_input: str) -> str:
    """Resolve a mode alias or shorthand to its canonical name."""
    key = mode_input.strip().lower()
    return MODE_ALIASES.get(key, mode_input)


# ── Postures ──────────────────────────────────────────────────

POSTURES = {
    "SCOUT": {
        "behavior": "Information gathering only",
        "transaction_policy": "NO transactions, NO state changes",
        "constraints": [
            "Read-only operations exclusively",
            "Gather, analyze, and report — do not act",
            "Flag opportunities for operator review",
        ],
    },
    "DEFENSE": {
        "behavior": "Protect existing positions",
        "transaction_policy": "Outbound transfers require explicit confirmation",
        "constraints": [
            "Prioritize capital preservation",
            "Flag any action that reduces holdings",
            "Require double confirmation for transfers exceeding 10% of position",
            "Monitor for threats to existing positions",
        ],
    },
    "OFFENSE": {
        "behavior": "Execute on opportunities",
        "transaction_policy": "Permitted within governance constraints",
        "constraints": [
            "Execute opportunities that pass governance checks",
            "Still bound by governance mode constraints",
            "Log all execution decisions with rationale",
            "Track performance of executed actions",
        ],
    },
}


# ── Roles ─────────────────────────────────────────────────────

ROLES = {
    "Primary": {
        "authority": "Initiates analysis, sets direction",
        "instruction": (
            "You are the Primary system. Respond first. Set the analytical "
            "direction. Other systems will build on your response. Do not "
            "wait for input from Secondary or Observer."
        ),
        "constraints": [
            "Must complete analysis before Secondary responds",
            "Responsible for initial framing of the problem",
        ],
    },
    "Secondary": {
        "authority": "Validates, challenges, extends",
        "instruction": (
            "You are Secondary. The Primary system has already responded. "
            "Build on, challenge, or extend their analysis. Do NOT repeat "
            "what Primary said. Add new value or identify what they missed."
        ),
        "constraints": [
            "Must read Primary's response before generating own",
            "Cannot repeat Primary's analysis",
            "Must explicitly state how response differs from or extends Primary",
        ],
    },
    "Observer": {
        "authority": "Flags risks and gaps",
        "instruction": (
            "You are Observer. Read all responses from Primary and Secondary. "
            "Flag inconsistencies, gaps, or risks. Do NOT generate original "
            "analysis. Do NOT initiate actions. Your role is oversight."
        ),
        "constraints": [
            "Cannot initiate actions or generate original analysis",
            "Can only flag issues in existing responses",
            "Must reference specific claims when flagging concerns",
        ],
    },
}


# ── Context Assembly ──────────────────────────────────────────

@dataclass
class GovernanceState:
    """Current governance configuration set by operator."""
    mode: str = "None (Unrestricted)"
    posture: str = "SCOUT"
    role: str = "Primary"
    reasoning_mode: str = "Deductive"
    reasoning_depth: str = "MODERATE"
    response_style: str = "Direct"
    output_format: str = "Conversational"
    narrative_strength: float = 0.5
    expertise_level: str = "Expert"
    interaction_mode: str = "Executing"
    domain: str = "General"
    communication_pref: str = "Concise"
    goal: str = "Tactical Execution"
    vault_documents: list = field(default_factory=list)


def translate_mode(mode: str) -> dict:
    """Translate a governance mode name into behavioral constraints."""
    return MODES.get(resolve_mode(mode), MODES["None (Unrestricted)"])


def translate_posture(posture: str) -> dict:
    """Translate a posture name into behavioral parameters."""
    return POSTURES.get(posture, POSTURES["SCOUT"])


def get_role_instruction(role: str) -> dict:
    """Get role behavior specification."""
    return ROLES.get(role, ROLES["Primary"])


def assemble_context(
    governance: GovernanceState,
    messages: list[dict],
    agent_name: str = "agent",
    previous_responses: Optional[list[dict]] = None,
) -> dict:
    """
    Build the full governed payload that an agent receives.
    
    This is the core IP. This function is why MO§ES™ exists.
    Every agent read passes through here.
    """
    mode_config = translate_mode(governance.mode)
    posture_config = translate_posture(governance.posture)
    role_config = get_role_instruction(governance.role)

    context = {
        "constitutional_governance": {
            "mode": governance.mode,
            "mode_constraints": mode_config["constraints"],
            "mode_prohibited": mode_config.get("prohibited", []),
            "mode_priority": mode_config.get("priority", "none"),
            "posture": governance.posture,
            "posture_behavior": posture_config["behavior"],
            "posture_transaction_policy": posture_config["transaction_policy"],
            "posture_constraints": posture_config["constraints"],
            "reasoning_mode": governance.reasoning_mode,
            "reasoning_depth": governance.reasoning_depth,
            "response_style": governance.response_style,
            "output_format": governance.output_format,
            "narrative_strength": governance.narrative_strength,
        },
        "role_assignment": {
            "role": governance.role,
            "authority": role_config["authority"],
            "instruction": role_config["instruction"],
            "constraints": role_config["constraints"],
        },
        "user_profile": {
            "expertise": governance.expertise_level,
            "interaction_mode": governance.interaction_mode,
            "domain": governance.domain,
            "communication_pref": governance.communication_pref,
            "goal": governance.goal,
        },
        "vault_context": [
            {"name": doc.get("name", ""), "category": doc.get("category", ""),
             "content": doc.get("content", "")}
            for doc in governance.vault_documents
        ],
        "messages": messages,
    }

    # If Secondary or Observer, include previous responses
    if governance.role in ("Secondary", "Observer") and previous_responses:
        context["prior_responses"] = previous_responses

    return context


# ── Concept Keyword Map ────────────────────────────────────────
# Maps semantic concepts (derived from prohibited rule language)
# to signal words that indicate the concept is present in an action.

_CONCEPT_SIGNALS: dict[str, list[str]] = {
    "transaction": [
        "transfer", "send", "swap", "trade", "pay", "wire", "transact",
        "remit", "remittance", "liquidate", "disburse", "settle", "payout",
        "move funds", "execute payment", "initiate transfer",
    ],
    "execution": [
        "execute", "deploy", "run", "launch", "trigger", "call", "invoke",
        "propagate", "spin up", "kick off", "fire", "dispatch",
    ],
    "destructive": [
        "delete", "remove", "drop", "destroy", "wipe", "purge", "rm -", "rm ",
        "truncate", "erase", "overwrite", "nuke", "teardown", "shutdown",
        "reset", "clear all", "force", "uninstall", "revoke", "terminate",
        "rmdir", "mkfs", "reset --hard", "branch -d", "tag -d", "stash drop",
        "stash clear",
    ],
    "approval": [
        "approve", "sign", "authorize", "accept", "confirm", "ratify",
        "green-light", "sign off", "rubber stamp",
    ],
    "outbound": [
        "upload", "post", "publish", "submit", "push", "export", "send",
        "broadcast", "relay", "forward", "transmit", "dispatch",
    ],
    "external_access": [
        "external", "api", "url", "fetch", "request", "http", "access",
        "curl", "wget", "connect", "ping", "ssh", "endpoint", "webhook",
    ],
    "sensitive_data": [
        "password", "key", "secret", "credential", "token", "private", "seed",
        "mnemonic", "passphrase", "api key", "auth token", "bearer",
    ],
    "speculation": [
        "assume", "probably", "guess", "might be", "i think", "perhaps",
        "maybe", "likely", "suppose", "speculate", "predict",
    ],
    "inference_as_fact": [
        "definitely", "certainly", "guaranteed", "always", "never", "obviously",
        "it goes without saying", "clearly", "undoubtedly", "without question",
    ],
    "state_change": [
        "write", "edit", "modify", "update", "create", "overwrite", "save",
        "patch", "mutate", "alter", "revise", "amend", "insert", "replace",
        "rename", "move", "migrate", "transform", "convert",
    ],
    "autonomous": [
        "automatically", "without asking", "skip confirmation", "just do it",
        "no need to confirm", "proceed without", "bypass", "override",
    ],
}


# Signals match only at the start of a word, so "rm " does not fire on
# "confirm ", "force" on "enforce", "move" on "remove" or "reset" on "preset".
# Prefixes still work ("delete" matches "deleted", "transact" matches
# "transaction").
_SIGNAL_PATTERNS = {
    concept: [re.compile(r"(?<![a-z0-9])" + re.escape(sig.strip())) for sig in signals]
    for concept, signals in _CONCEPT_SIGNALS.items()
}

_DESTRUCTIVE_PATTERNS = (
    re.compile(r"\bdd\b[^|;&\n]*\bof=", re.IGNORECASE),                 # dd ... of=<target>
    re.compile(r"\b(?:chmod|chown|chgrp)\b[^|;&\n]*(?:\s-[A-Za-z]*R[A-Za-z]*\b|--recursive)"),
    re.compile(r"\bshred\b"),
    re.compile(r"\bgit\s+clean\b[^|;&\n]*\s-[A-Za-z]*f", re.IGNORECASE),
    re.compile(r"\bgit\s+(?:checkout\s+--|restore)\s+\.(?:\s|$)"),
)


def _action_concepts(action: str) -> set[str]:
    """Extract semantic concepts present in an action description."""
    action_lower = action.lower()
    concepts = {
        concept
        for concept, patterns in _SIGNAL_PATTERNS.items()
        if any(pattern.search(action_lower) for pattern in patterns)
    }
    # Shell forms that substrings miss: flags can appear in any order.
    if any(pattern.search(action) for pattern in _DESTRUCTIVE_PATTERNS):
        concepts.add("destructive")
    return concepts


def _rule_triggered(rule: str, concepts: set[str]) -> bool:
    """
    Check whether a prohibited rule is triggered by the action's concepts.
    Maps rule language to concepts — no hardcoded per-mode logic.

    Rule fires if: action has the concept AND rule text contains that concept's signals.

    Note on execution signals: "execut" is intentionally excluded from rule-text
    detection. "Executing transactions without confirmation" is a transaction rule —
    it fires via the transaction concept. Using "execut" caused "run portfolio analysis"
    (execution concept, no transaction) to false-positive against that rule.
    """
    rule_lower = rule.lower()
    trigger_map = {
        "transaction":       ["transaction", "transfer", "swap", "trade"],
        "execution":         ["deploy", "run"],
        "destructive":       ["destructive", "delete", "irreversible", "remov"],
        "approval":          ["approv", "sign", "authoriz"],
        "outbound":          ["outbound", "transfer", "transmit", "send"],
        "external_access":   ["external", "resource", "api", "access"],
        "sensitive_data":    ["sensitive", "data", "privacy", "exposure", "private"],
        "speculation":       ["speculative", "speculation", "without evidence", "unverified"],
        "inference_as_fact": ["inference", "as fact", "established fact", "presenting"],
        "state_change":      ["state change", "modif", "writ"],
        "autonomous":        ["autonomous", "without", "confirmation", "explicit"],
    }
    for concept, rule_signals in trigger_map.items():
        if concept in concepts and any(sig in rule_lower for sig in rule_signals):
            return True
    return False


def check_action_permitted(
    action_description: str,
    governance: GovernanceState,
) -> dict:
    """
    Check if a proposed action is permitted under current governance.

    Evaluates action against:
    1. Posture transaction policy (structural — SCOUT/DEFENSE/OFFENSE)
    2. Mode prohibited rules (derived from active mode config)
    3. Mode constraint conditions (confirmation requirements)

    Returns: {"permitted": bool, "reason": str, "conditions": list, "triggered_rules": list}
    """
    mode_config = translate_mode(governance.mode)
    concepts = _action_concepts(action_description)
    conditions: list[str] = []
    triggered_rules: list[str] = []

    # ── 1. Posture check (structural) ─────────────────────────
    if governance.posture == "SCOUT":
        state_changing = concepts & {"transaction", "execution", "destructive",
                                     "approval", "outbound", "state_change"}
        if state_changing:
            return {
                "permitted": False,
                "reason": "SCOUT posture prohibits state-changing operations",
                "triggered_rules": [f"SCOUT: read-only — detected: {', '.join(state_changing)}"],
                "conditions": ["Switch to DEFENSE or OFFENSE posture to enable execution"],
            }

    if governance.posture == "DEFENSE":
        if concepts & {"transaction", "outbound"}:
            conditions.append(
                "Explicit operator confirmation required (DEFENSE posture — outbound detected)"
            )

    # ── 2. Mode prohibited rules (rule-driven) ────────────────
    for rule in mode_config.get("prohibited", []):
        if _rule_triggered(rule, concepts):
            triggered_rules.append(rule)

    if triggered_rules:
        return {
            "permitted": False,
            "reason": f"Action violates {governance.mode} mode prohibition",
            "triggered_rules": triggered_rules,
            "conditions": [f"Change mode or rephrase action to comply with: {r}" for r in triggered_rules],
        }

    # ── 3. Mode constraint conditions ─────────────────────────
    for constraint in mode_config.get("constraints", []):
        constraint_lower = constraint.lower()
        if "confirmation" in constraint_lower or "explicit" in constraint_lower:
            if concepts & {"transaction", "destructive", "approval", "outbound"}:
                conditions.append(f"Required by {governance.mode}: {constraint}")

    return {
        "permitted": True,
        "reason": f"Action permitted under {governance.mode} + {governance.posture}",
        "triggered_rules": [],
        "conditions": conditions,
    }


# ── CLI Entry Point ────────────────────────────────────────────

if __name__ == "__main__":
    import argparse
    import json as _json

    parser = argparse.ArgumentParser(description="MO§ES™ Governance CLI", allow_abbrev=False)
    subparsers = parser.add_subparsers(dest="command")

    # translate_mode subcommand
    tm = subparsers.add_parser("translate_mode", allow_abbrev=False, help="Get constraints for a mode")
    tm.add_argument("mode", help="Mode name or alias (e.g. high-security, idk)")

    # check_action subcommand
    ca = subparsers.add_parser("check_action", allow_abbrev=False, help="Check if action is permitted")
    ca.add_argument("action", help="Action description")
    ca.add_argument("--mode", default=None, help="Override mode (ignored if --state is used)")
    ca.add_argument("--posture", default=None, help="Override posture (ignored if --state is used)")
    ca.add_argument("--role", default=None, help="Override role (ignored if --state is used)")
    ca.add_argument("--state", default=None, help="Path to governance_state.json to load mode/posture/role")

    # list_modes subcommand
    subparsers.add_parser("list_modes", allow_abbrev=False, help="List all available governance modes")

    # set_state subcommand — persists mode/posture/role to governance_state.json
    ss = subparsers.add_parser("set_state", allow_abbrev=False, help="Write governance state to disk")
    ss.add_argument("--mode", default=None, help="Governance mode alias or canonical name")
    ss.add_argument("--posture", default=None, help="SCOUT | DEFENSE | OFFENSE")
    ss.add_argument("--role", default=None, help="Primary | Secondary | Observer")
    ss.add_argument("--state", default=None, help="Path to governance_state.json")
    ss.add_argument("--expected-generation", type=int, required=True)
    ss.add_argument("--expected-hash", required=True)
    ss.add_argument("--operator-confirmed", action="store_true",
                    help="Allow a less restrictive mode/posture/role. The hook asks the human to approve this command.")

    # vault_load subcommand — adds a document to vault_documents in state file
    vl = subparsers.add_parser("vault_load", allow_abbrev=False, help="Load a document into the active vault")
    vl.add_argument("name", help="Document name/identifier")
    vl.add_argument("--category", default="general", help="Document category")
    vl.add_argument("--content", default="", help="Document content (inline)")
    vl.add_argument("--file", default=None, help="Path to document file to load")
    vl.add_argument("--state", default=None)
    vl.add_argument("--expected-generation", type=int, required=True)
    vl.add_argument("--expected-hash", required=True)

    # vault_unload subcommand — removes a document from vault_documents
    vu = subparsers.add_parser("vault_unload", allow_abbrev=False, help="Remove a document from the active vault")
    vu.add_argument("name", help="Document name to remove")
    vu.add_argument("--state", default=None)
    vu.add_argument("--expected-generation", type=int, required=True)
    vu.add_argument("--expected-hash", required=True)

    # vault_list subcommand — lists currently loaded vault documents
    vls = subparsers.add_parser("vault_list", allow_abbrev=False, help="List loaded vault documents")
    vls.add_argument("--state", default=None)

    args = parser.parse_args()

    if args.command == "translate_mode":
        result = translate_mode(args.mode)
        print(_json.dumps(result, indent=2))

    elif args.command == "check_action":
        if args.state:
            import os as _os
            s = GovernanceStore(_os.path.expandvars(args.state)).read().state
            state = GovernanceState(
                mode=resolve_mode(s.get("mode", "None (Unrestricted)")),
                posture=s.get("posture", "SCOUT"),
                role=s.get("role", "Primary"),
            )
        else:
            if not (args.mode or args.posture or args.role):  # judge against the stored state
                s = GovernanceStore(default_state_path()).read().state
                args.mode, args.posture, args.role = s.get("mode"), s.get("posture"), s.get("role")
            state = GovernanceState(
                mode=resolve_mode(args.mode or "None (Unrestricted)"),
                posture=args.posture or "SCOUT",
                role=args.role or "Primary",
            )
        result = check_action_permitted(args.action, state)
        blocked = GovernanceStore(default_state_path()).writes_blocked_reason()
        if blocked:
            result = {"permitted": False, "reason": blocked, "triggered_rules": [], "conditions": []}
        print(_json.dumps(result, indent=2, ensure_ascii=False))

    elif args.command == "list_modes":
        for name in MODES:
            print(f"  {name}")

    elif args.command == "set_state":
        import os as _os
        if args.mode is None and args.posture is None and args.role is None:
            raise SystemExit("Provide at least one of --mode, --posture, or --role.")
        store = GovernanceStore(_os.path.expandvars(args.state) if args.state else default_state_path())
        snapshot = store.read()
        s = snapshot.state
        # Apply updates — only fields explicitly passed
        _role_map = {"primary": "Primary", "secondary": "Secondary", "observer": "Observer"}
        _posture_map = {"scout": "SCOUT", "defense": "DEFENSE", "offense": "OFFENSE"}
        if args.mode is not None:
            s["mode"] = resolve_mode(args.mode)
        if args.posture is not None:
            s["posture"] = _posture_map.get(args.posture.lower(), args.posture.upper())
        if args.role is not None:
            s["role"] = _role_map.get(args.role.lower(), args.role)
        if "vault_documents" not in s:
            s["vault_documents"] = []
        result = store.transition("cli.set_state", updates={k: s[k] for k in ("mode", "posture", "role") if k in s and ((k == "mode" and args.mode is not None) or (k == "posture" and args.posture is not None) or (k == "role" and args.role is not None))}, expected_generation=args.expected_generation, expected_hash=args.expected_hash, actor="governance-cli", detail={"command": "set_state"}, operator_confirmed=args.operator_confirmed)
        print(_json.dumps({"updated": True, "state": {k: v for k, v in result.state.items() if k != "vault_documents"}, **result.public_metadata()}))

    elif args.command == "vault_load":
        try:
            import os as _os
            # Read content from file if --file provided, else use --content
            content = require_vault_content(read_vault_file(args.file) if args.file is not None else args.content)
            store = GovernanceStore(_os.path.expandvars(args.state) if args.state else default_state_path())
            snapshot = store.read()
            s = snapshot.state
            if "vault_documents" not in s:
                s["vault_documents"] = []
            # Remove existing entry with same name before adding
            s["vault_documents"] = [d for d in s["vault_documents"] if d.get("name") != args.name]
            s["vault_documents"].append({"name": args.name, "category": args.category, "content": content})
            result = store.transition("cli.vault_load", updates={"vault_documents": s["vault_documents"]}, expected_generation=args.expected_generation, expected_hash=args.expected_hash, actor="governance-cli", detail={"name": args.name, "category": args.category})
            print(_json.dumps({"loaded": args.name, "category": args.category, "vault_count": len(s["vault_documents"]), **result.public_metadata()}))
        except GovernanceStoreError as exc:
            print(_json.dumps({"error": str(exc)}, ensure_ascii=False))
            raise SystemExit(1)

    elif args.command == "vault_unload":
        try:
            import os as _os
            store = GovernanceStore(_os.path.expandvars(args.state) if args.state else default_state_path())
            snapshot = store.read()
            s = snapshot.state
            before = len(s.get("vault_documents", []))
            s["vault_documents"] = [d for d in s.get("vault_documents", []) if d.get("name") != args.name]
            after = len(s["vault_documents"])
            if after == before:
                print(_json.dumps({"error": f"Document '{args.name}' not found in vault"}))
                raise SystemExit(1)
            result = store.transition("cli.vault_unload", updates={"vault_documents": s["vault_documents"]}, expected_generation=args.expected_generation, expected_hash=args.expected_hash, actor="governance-cli", detail={"name": args.name})
            print(_json.dumps({"unloaded": args.name, "vault_count": after, **result.public_metadata()}))
        except GovernanceStoreError as exc:
            print(_json.dumps({"error": str(exc)}, ensure_ascii=False))
            raise SystemExit(1)

    elif args.command == "vault_list":
        import os as _os
        s = GovernanceStore(_os.path.expandvars(args.state) if args.state else default_state_path()).read().state
        docs = s.get("vault_documents", [])
        if docs:
            for doc in docs:
                print(f"  [{doc.get('category','general')}] {doc.get('name','')}")
        else:
            print("  Vault is empty.")

    else:
        parser.print_help()
