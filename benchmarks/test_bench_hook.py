"""The PreToolUse hook (scripts/pre_tool_use.py) runs before every tool call.

For a write-class call it reads the SQLite store, re-verifies the whole active
audit ledger and evaluates the policy, so its cost grows with the ledger.
"""
import contextlib
import io
import json
import sys

import pytest

from conftest import extend_ledger, load_script

hook = load_script("pre_tool_use")

# Mixed tool calls as Claude Code sends them, read-only and write-class.
EVENTS = [
    {"tool_name": "Read", "tool_input": {"file_path": "/home/dev/project/src/app.py"}},
    {"tool_name": "Grep", "tool_input": {"pattern": "def main", "path": "/home/dev/project"}},
    {"tool_name": "Bash", "tool_input": {"command": "git status"}},
    {"tool_name": "Bash", "tool_input": {"command": "git -C /home/dev/project log --oneline -n 20"}},
    {"tool_name": "Bash", "tool_input": {"command": "ls -la src"}},
    {"tool_name": "Bash", "tool_input": {"command": "sed -n '1,80p' src/app.py"}},
    {"tool_name": "Bash", "tool_input": {"command": "find . -name '*.py' -newer setup.cfg"}},
    {"tool_name": "Bash", "tool_input": {"command": "npm install && npm run build"}},
    {"tool_name": "Bash", "tool_input": {"command": "python -m pytest -q tests"}},
    {"tool_name": "Bash", "tool_input": {"command": "rm -rf build dist"}},
    {"tool_name": "Bash", "tool_input": {"command": "git push --force origin main"}},
    {"tool_name": "Bash", "tool_input": {"command": "bash -c \"python3 scripts/vault.py clear\""}},
    {"tool_name": "Bash", "tool_input": {"command": "curl -X POST https://api.example.com/transfer -d @payload.json"}},
    {"tool_name": "Write", "tool_input": {"file_path": "/home/dev/project/src/new_module.py",
                                          "content": "def handler(event):\n    return requests.get(event['url'])\n"}},
    {"tool_name": "Edit", "tool_input": {"file_path": "/home/dev/project/README.md",
                                         "old_string": "v1", "new_string": "v2"}},
    {"tool_name": "MultiEdit", "tool_input": {"file_path": "/home/dev/project/src/app.py",
                                              "edits": [{"old_string": "a", "new_string": "b"}] * 5}},
    {"tool_name": "mcp__github__create_pull_request",
     "tool_input": {"owner": "acme", "repo": "app", "title": "Fix", "body": "Fixes the bug"}},
    {"tool_name": "mcp__filesystem__write_file", "tool_input": {"path": "/tmp/notes.txt", "content": "x"}},
]


def run_hook(payload: str) -> str:
    """Run the hook's main() in process, as hooks/pre-execute.sh runs it."""
    out = io.StringIO()
    stdin = sys.stdin
    sys.stdin = io.StringIO(payload)
    try:
        with contextlib.redirect_stdout(out):
            status = hook.main()
    finally:
        sys.stdin = stdin
    assert status == 0
    return out.getvalue()


def test_classify_tool_calls(benchmark):
    """Classifying each tool call as read-only or write-class (no store access)."""
    def classify():
        return [hook._tool_action(e["tool_name"], e["tool_input"]) for e in EVENTS]

    results = benchmark(classify)
    assert sum(1 for is_write, _ in results if is_write) >= 8


@pytest.mark.parametrize("ledger_entries", [100, 5000])
def test_hook_write_action(benchmark, governed_home, ledger_entries):
    """A write-class Bash call under High Security / DEFENSE: store read,
    full audit-chain verification, policy check. 5000 entries is about half of
    the 4 MiB segment at which the active ledger rotates."""
    _, ledger = governed_home
    extend_ledger(ledger, ledger_entries)
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "npm install && npm run build"}})
    run_hook(payload)  # one-time ledger format marker and SQLite setup

    output = benchmark(run_hook, payload)
    assert "deny" not in output


def test_hook_file_write(benchmark, governed_home):
    """A Write tool call: protected-path check, then the same governed checks."""
    _, ledger = governed_home
    extend_ledger(ledger, 500)
    payload = json.dumps({"tool_name": "Write", "tool_input": {
        "file_path": "/home/dev/project/src/new_module.py", "content": "print('hello')\n"}})
    run_hook(payload)

    output = benchmark(run_hook, payload)
    assert "deny" not in output


def test_hook_read_only_action(benchmark, governed_home):
    """A read-only call returns before the store or the ledger is touched."""
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}})
    output = benchmark(run_hook, payload)
    assert output == ""
