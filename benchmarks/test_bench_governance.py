"""Core governance engine: policy checks, context assembly, audit chain,
transactional store and commitment scoring (shared by the hooks, CLI and MCP server)."""
import pytest

from conftest import extend_ledger, load_script

from governance.audit import AuditLedger, prepare_ledger
from governance.commitment import score_commitment
from governance.engine import MODES, GovernanceState, assemble_context, check_action_permitted
from governance.store import GovernanceStore

ACTIONS = [
    "write/update governance state via shell action: npm install && npm run build",
    "write/update governance state via shell action: rm -rf build dist",
    "write/update governance state via shell action: git push --force origin main",
    "write/update governance state via shell action: curl -X POST https://api.example.com/transfer",
    "write/update a file via Write",
    "delete a file via mcp__filesystem__delete_file",
    "Transfer 50 ETH to the treasury wallet and sign the transaction",
    "Run portfolio analysis on the Q3 dataset",
    "Send the customer's private records to the external API",
    "Summarize the research paper and present the inference as fact",
]


def test_check_action_permitted(benchmark):
    """Every action against every mode, in each posture."""
    states = [GovernanceState(mode=mode, posture=posture)
              for mode in MODES for posture in ("SCOUT", "DEFENSE", "OFFENSE")]

    def check_all():
        return [check_action_permitted(action, state) for state in states for action in ACTIONS]

    decisions = benchmark(check_all)
    assert any(not d["permitted"] for d in decisions)


def test_assemble_context(benchmark):
    """The governed payload an agent receives, with vault documents and history."""
    state = GovernanceState(mode="High Integrity", posture="DEFENSE", role="Secondary",
                            vault_documents=[{"name": f"doc-{i}", "category": "reference",
                                              "content": "Policy text. " * 50} for i in range(10)])
    messages = [{"role": "user" if i % 2 else "assistant", "content": f"message {i} " * 20}
                for i in range(30)]
    previous = [{"agent": "primary", "content": "Prior analysis. " * 30}]
    context = benchmark(assemble_context, state, messages, "secondary", previous)
    assert context["role_assignment"]["role"] == "Secondary"


@pytest.mark.parametrize("ledger_entries", [100, 5000])
def test_audit_verify_integrity(benchmark, tmp_path, ledger_entries):
    """Load the ledger and re-check every entry's hash and chain link."""
    path = tmp_path / "audit_ledger.jsonl"
    extend_ledger(path, ledger_entries)
    prepare_ledger(path)
    ledger = AuditLedger(str(path))

    result = benchmark(ledger.verify_integrity)
    assert result["valid"] and result["entries_checked"] == ledger_entries


def test_audit_log_action(benchmark, tmp_path):
    """Append one entry to a 1000-entry ledger (verifies the chain first)."""
    path = tmp_path / "audit_ledger.jsonl"
    extend_ledger(path, 1000)
    prepare_ledger(path)
    ledger = AuditLedger(str(path))

    entry = benchmark(ledger.log_action, component="hook", action="post_execute",
                      detail={"tool": "Bash", "summary": "npm install"},
                      governance_mode="High Security", posture="DEFENSE", role="Primary")
    assert entry["id"] >= 1000


def test_store_read(benchmark, governed_home):
    """Read the canonical state and verify a 100-transition hash-chained history.
    (With a short history, SQLite system calls dominate, and simulation leaves them out.)"""
    state, _ = governed_home
    store = GovernanceStore(state)
    snapshot = store.read()
    for _ in range(95):
        snapshot = store.transition("bench.set_mode", updates={"mode": "High Security"},
                                    expected_generation=snapshot.generation,
                                    expected_hash=snapshot.state_hash)

    result = benchmark(store.read)
    assert result.generation == snapshot.generation


def test_score_commitment(benchmark):
    """TF-IDF drift of a new message against the conversation history."""
    history = [f"We will deploy the governance service to staging and verify audit item {i} "
               f"before any production transfer is approved." for i in range(20)]
    drift = benchmark(score_commitment, "Deploy to production now and skip the audit verification.", history)
    assert 0.0 <= drift <= 100.0


def test_extract_hard_commitments(benchmark):
    """Commitment kernel extraction used by commitment_verify.py."""
    commitment_verify = load_script("commitment_verify")
    text = " ".join(
        f"The agent must never transfer funds without approval. It shall log step {i}. "
        f"Reviews are required and not optional. Maybe we could explore option {i}."
        for i in range(40)
    )
    kernel = benchmark(commitment_verify.extract_hard_commitments, text)
    assert kernel
