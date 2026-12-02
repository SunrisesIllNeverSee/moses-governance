"""Tests for the participation replay script (moses-governance-mcp/scripts)."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastmcp")

MCP = Path(__file__).resolve().parents[1] / "moses-governance-mcp"
SCRIPT = MCP / "scripts" / "replay_transcript.py"
EXAMPLE = MCP / "examples" / "example_transcript.json"


def _run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=180)


def test_example_transcript_replays_clean():
    # HEAD moves on every commit, so the committed example is replayed with the
    # commit check relaxed; a freshly recorded transcript is checked strictly below.
    res = _run("replay", str(EXAMPLE), "--allow-commit-mismatch")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "MISMATCH" not in res.stdout
    assert "steps match" in res.stdout


def test_tampered_decision_is_reported(tmp_path):
    t = json.loads(EXAMPLE.read_text())
    idx = next(i for i, s in enumerate(t["steps"]) if s["tool"] == "govern_check_action")
    t2 = copy.deepcopy(t)
    t2["steps"][idx]["output"]["permitted"] = not t2["steps"][idx]["output"]["permitted"]
    bad = tmp_path / "tampered.json"
    bad.write_text(json.dumps(t2))
    res = _run("replay", str(bad), "--allow-commit-mismatch")
    assert res.returncode == 1
    assert f"step {idx + 1:>3} MISMATCH" in res.stdout


def test_replay_does_not_touch_repo_data():
    data = MCP / "data"
    before = sorted(p.name for p in data.iterdir())
    _run("replay", str(EXAMPLE), "--allow-commit-mismatch")
    assert sorted(p.name for p in data.iterdir()) == before


def test_data_dir_env_isolates_state(tmp_path):
    code = (
        "import os,sys;sys.path.insert(0,%r);"
        "from governance.store import default_state_path;"
        "print(default_state_path())" % str(MCP)
    )
    env = {"MOSES_GOVERNANCE_DATA_DIR": str(tmp_path / "d"), "PATH": "/usr/bin:/bin",
           "MOSES_GOVERNANCE_HOME": str(tmp_path / "h")}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    assert Path(out.stdout.strip()) == (tmp_path / "d" / "governance_state.json").resolve()
    assert (tmp_path / "d" / "constitution.json").is_file()


def _record(tmp_path):
    out = tmp_path / "fresh.json"
    res = _run("record", str(MCP / "examples" / "participation_calls.json"), "-o", str(out))
    assert res.returncode == 0, res.stderr
    return out, json.loads(out.read_text())


def test_fresh_recording_replays_without_flags(tmp_path):
    out, t = _record(tmp_path)
    assert {"fastmcp", "scikit_learn", "python"} <= set(t["environment"])
    res = _run("replay", str(out))
    assert res.returncode == 0, res.stdout
    assert "14/14" in res.stdout


def test_commit_mismatch_fails_unless_allowed(tmp_path):
    out, t = _record(tmp_path)
    t["server"]["commit"] = "0" * 40
    out.write_text(json.dumps(t))
    res = _run("replay", str(out))
    assert res.returncode == 1 and "commit mismatch" in res.stdout
    assert _run("replay", str(out), "--allow-commit-mismatch").returncode == 0


def test_scorer_mismatch_fails_unless_allowed(tmp_path):
    out, t = _record(tmp_path)
    t["environment"]["scikit_learn"] = not t["environment"]["scikit_learn"]
    out.write_text(json.dumps(t))
    res = _run("replay", str(out))
    assert res.returncode == 1 and "scorer mismatch" in res.stdout


def test_deterministic_hashes_are_compared_not_scrubbed(tmp_path):
    out, t = _record(tmp_path)
    for s in t["steps"]:
        if s["tool"] == "govern_get_status":
            s["output"]["state_hash"] = "f" * 64
            break
    out.write_text(json.dumps(t))
    res = _run("replay", str(out))
    assert res.returncode == 1 and "MISMATCH" in res.stdout and "state_hash" in res.stdout


def test_error_steps_compare_on_message_not_wrapper(tmp_path):
    out, t = _record(tmp_path)
    for s in t["steps"]:
        if "error" in s["output"]:
            s["output"]["error"] = "Error calling tool 'other': " + s["output"]["error"].split(": ", 1)[1]
    out.write_text(json.dumps(t))
    assert _run("replay", str(out)).returncode == 0


def _state_path(tmp_path, extra_env):
    code = ("import sys;sys.path.insert(0,%r);from governance.store import default_state_path as d;"
            "from governance.audit import default_ledger_path as l;print(d());print(l())" % str(MCP))
    env = {"PATH": "/usr/bin:/bin", "MOSES_GOVERNANCE_HOME": str(tmp_path / "h"), **extra_env}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    return [Path(x) for x in out.stdout.split()]


def test_data_dir_wins_over_state_and_audit_file(tmp_path):
    d = tmp_path / "iso"
    state, ledger = _state_path(tmp_path, {
        "MOSES_GOVERNANCE_DATA_DIR": str(d),
        "MOSES_GOVERNANCE_STATE_FILE": str(tmp_path / "real" / "governance_state.json"),
        "MOSES_GOVERNANCE_AUDIT_FILE": str(tmp_path / "real" / "ledger.jsonl")})
    assert state == (d / "governance_state.json").resolve()
    assert ledger == (d / "audit_ledger.jsonl").resolve()
    assert not (tmp_path / "real").exists()


@pytest.mark.parametrize("tool", [
    "govern_oracle_verify", "govern_run_swarm_round", "vault_load", "vault_clear",
    "audit_log", "meta_apply_amendment", "meta_reject_proposal", "not_a_tool",
])
def test_out_of_scope_tools_are_refused_before_running(tmp_path, tool):
    t = json.loads(EXAMPLE.read_text())
    t["steps"].append({"tool": tool, "args": {}, "output": {}})
    bad = tmp_path / "out_of_scope.json"
    bad.write_text(json.dumps(t))
    res = _run("replay", str(bad), "--allow-commit-mismatch")
    assert res.returncode == 2, res.stdout + res.stderr
    assert "refusing to run out-of-scope tools" in res.stderr
    assert "steps match" not in res.stdout  # nothing was executed


def test_record_refuses_out_of_scope_tools(tmp_path):
    calls = tmp_path / "calls.json"
    calls.write_text(json.dumps({"steps": [{"tool": "govern_oracle_verify", "args": {}}]}))
    res = _run("record", str(calls))
    assert res.returncode == 2
    assert "refusing to run out-of-scope tools" in res.stderr
