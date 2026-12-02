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
    res = _run("replay", str(EXAMPLE))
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
    res = _run("replay", str(bad))
    assert res.returncode == 1
    assert f"step {idx + 1:>3} MISMATCH" in res.stdout


def test_replay_does_not_touch_repo_data():
    data = MCP / "data"
    before = sorted(p.name for p in data.iterdir())
    _run("replay", str(EXAMPLE))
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
