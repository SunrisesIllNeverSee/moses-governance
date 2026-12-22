"""Installing, upgrading and connecting must never reset governance settings.

Every test uses its own temporary HOME and copies of the plugin laid out like
Claude Code's version folders.
"""
import errno
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
# The state file releases before 1.2.1 shipped inside the repository.
SHIPPED_DEFAULT = ('{\n  "mode": "None (Unrestricted)",\n  "posture": "SCOUT",\n'
                   '  "role": "Primary",\n  "vault_documents": []\n}\n')
# A ledger early releases shipped inside the repository.
SHIPPED_LEDGER = '\n'
BASH_PYTHON = str(Path(sys.executable).parent)


class Machine:
    def __init__(self, tmp: Path):
        self.tmp = tmp.resolve()
        self.home = self.tmp / "home"
        self.gov = self.home / ".moses-governance"
        self.data = self.gov / "data"
        self.home.mkdir()

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("MOSES_", "CLAUDE_", "XAI_"))}
        env.update({"HOME": str(self.home), "PATH": f"{BASH_PYTHON}:{os.environ['PATH']}",
                    "PYTHONUSERBASE": str(Path(os.environ.get("PYTHONUSERBASE") or
                                              Path(os.environ["HOME"]) / ".local"))})
        env.update(extra)
        return env

    def install(self, version: str, config="cfg", marketplace="mk") -> Path:
        root = self.tmp / config / "plugins" / "cache" / marketplace / "moses-governance" / version
        for name in ("scripts", "hooks", "moses-governance-mcp", ".claude-plugin"):
            shutil.copytree(REPO / name, root / name, ignore=shutil.ignore_patterns(
                "__pycache__", "*.sqlite3*", "governance_state.json*", "audit_ledger*", "*.lock", "proposals"))
        return root

    def run(self, args, stdin="", env=None):
        return subprocess.run(args, input=stdin, capture_output=True, text=True,
                              env=env or self.env(), cwd=str(self.tmp), timeout=90)

    def cli(self, root, script, *args, env=None):
        return self.run([sys.executable, str(root / "scripts" / script), *args], env=env)

    def status(self, root, env=None):
        out = self.cli(root, "governance_store.py", "status", env=env)
        return json.loads(out.stdout)

    def hook(self, root, tool="Write", env=None, **tool_input):
        tool_input = tool_input or {"file_path": str(self.tmp / "x.txt"), "content": "x"}
        out = self.run(["bash", str(root / "hooks" / "pre-execute.sh")],
                       json.dumps({"tool_name": tool, "tool_input": tool_input}), env=env)
        if out.returncode == 2:
            return "deny", out.stderr
        assert out.returncode == 0, out.stderr
        if not out.stdout.strip():
            return "allow", ""
        verdict = json.loads(out.stdout)["hookSpecificOutput"]
        return verdict["permissionDecision"], verdict["permissionDecisionReason"]

    def session_start(self, root):
        out = self.run(["bash", str(root / "hooks" / "session-start.sh")])
        assert out.returncode == 0, out.stderr
        return out.stdout

    def mcp(self, root, *calls, env=None):
        messages = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        messages += [{"jsonrpc": "2.0", "id": i, "method": m, "params": p} for i, (m, p) in enumerate(calls, 1)]
        process = subprocess.Popen([sys.executable, str(root / "moses-governance-mcp" / "server.py")],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   text=True, env=env or self.env(), cwd=str(self.tmp))
        replies = {}
        try:
            for message in messages:  # one at a time: each call sees the last
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
                while "id" in message and message["id"] not in replies:
                    line = process.stdout.readline()
                    assert line, "server closed the connection"
                    reply = json.loads(line)
                    if "id" in reply:
                        replies[reply["id"]] = reply
        finally:
            process.kill()
            process.wait()
        return [replies[i] for i in range(len(calls) + 1)]

    def configure(self, state: Path, posture="DEFENSE", mode="High Security", vault=True):
        """Write a store the way 1.2.x did: transitions in <state>.sqlite3."""
        code = ("import sys;sys.path.insert(0,sys.argv[1]);from governance.store import GovernanceStore as S\n"
                "s=S(sys.argv[2])\n"
                "def t(op,**u):\n n=s.read();s.transition(op,updates=u,expected_generation=n.generation,"
                "expected_hash=n.state_hash,operator_confirmed=True)\n"
                "t('cli.set_state',mode=sys.argv[3],posture='OFFENSE')\n"
                + "t('cli.set_state',posture=sys.argv[4])\n"
                "from governance.audit import AuditLedger,prepare_ledger\n"
                "p=s.data_root/'audit_ledger.jsonl';prepare_ledger(p)\n"
                "AuditLedger(p).log_action(component='t',action='t',detail={})\n")
        env = self.env(MOSES_GOVERNANCE_HOME=str(self.gov))
        if vault and not state.exists():  # a document the operator had loaded
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"mode": "None (Unrestricted)", "posture": "SCOUT", "role": "Primary",
                                         "vault_documents": [{"name": "doc", "content": "c"}]}))
        out = self.run([sys.executable, "-c", code, str(REPO / "moses-governance-mcp"),
                        str(state), mode, posture], env=env)
        assert out.returncode == 0, out.stderr


def state_of(root: Path) -> Path:
    return root / "moses-governance-mcp" / "data" / "governance_state.json"


def snapshot(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and not p.name.endswith(("-shm", "-wal", ".lock"))}


@pytest.fixture
def machine(tmp_path):
    return Machine(tmp_path)


def test_fresh_install_is_opt_in_and_reading_creates_nothing(machine):
    root = machine.install("1.2.3")
    assert "Quick start" in machine.session_start(root)
    assert machine.hook(root)[0] == "allow"
    status = machine.status(root)
    assert status["initialized"] is False and status["generation"] == 0 and len(status["state_hash"]) == 64
    assert machine.cli(root, "governance_store.py", "verify").returncode == 0
    calls = [("tools/call", {"name": n, "arguments": a}) for n, a in (
        ("govern_get_status", {}), ("vault_list", {}), ("meta_list_proposals", {}),
        ("meta_constitution_status", {}), ("govern_check_action", {"action_description": "read a file"}))]
    replies = machine.mcp(root, ("tools/list", {}), *calls)
    assert len(replies[1]["result"]["tools"]) >= 20
    assert all(not r["result"].get("isError") for r in replies[2:])
    assert not list(machine.gov.rglob("*.sqlite3")) and not (machine.data / "governance_state.json").exists()
    assert not list(machine.gov.glob("active-*"))
    assert machine.hook(root)[0] == "allow"


def test_govern_on_a_fresh_install_uses_the_shared_folder(machine):
    root = machine.install("1.2.3")
    status = machine.status(root)
    out = machine.cli(root, "governance.py", "set_state", "--mode", "high-security",
                      "--expected-generation", str(status["generation"]), "--expected-hash", status["state_hash"])
    assert out.returncode == 0, out.stderr
    assert (machine.data / "governance_state.json.sqlite3").is_file()
    assert not list(root.rglob("*.sqlite3"))
    assert "High Security" in machine.session_start(root)
    assert machine.hook(root)[0] == "deny"  # SCOUT


def test_mcp_can_tighten_but_not_loosen(machine):
    root = machine.install("1.2.3")
    fresh = machine.status(root)
    args = {"expected_generation": 0, "expected_hash": fresh["state_hash"]}
    replies = machine.mcp(root, ("tools/call", {"name": "govern_set_mode", "arguments": {"mode": "high-security", **args}}))
    assert not replies[1]["result"].get("isError")
    now = machine.status(root)
    args = {"expected_generation": now["generation"], "expected_hash": now["state_hash"]}
    replies = machine.mcp(root, ("tools/call", {"name": "govern_set_posture", "arguments": {"posture": "OFFENSE", **args}}))
    assert replies[1]["result"]["isError"]


@pytest.mark.parametrize("version,where", [("1.1.0", "moses-governance-mcp/data"), ("1.1.0", "data"),
                                           ("1.2.3", "moses-governance-mcp/data")])
def test_shipped_default_is_not_a_user_choice(machine, version, where):
    old = machine.install(version)
    (old / where).mkdir(exist_ok=True)
    (old / where / "governance_state.json").write_text(SHIPPED_DEFAULT)
    root = old if version == "1.2.3" else machine.install("1.2.3")
    assert machine.status(root)["initialized"] is False
    assert machine.hook(root)[0] == "allow"
    assert not (machine.data / "governance_state.json").exists()


def test_untouched_store_from_a_status_read_is_not_carried(machine):
    old = machine.install("1.2.2")
    code = ("import sys;sys.path.insert(0,sys.argv[1]);from governance.store import GovernanceStore as S;"
            "S(sys.argv[2])._connect().close()")
    machine.run([sys.executable, "-c", code, str(REPO / "moses-governance-mcp"), str(state_of(old))])
    assert state_of(old).with_name("governance_state.json.sqlite3").is_file()
    root = machine.install("1.2.3")
    assert machine.hook(root)[0] == "allow"


def test_pre_1_2_settings_are_carried(machine):
    old = machine.install("1.1.0")
    (old / "data").mkdir()
    (old / "data" / "governance_state.json").write_text(json.dumps(
        {"mode": "High Security", "posture": "SCOUT", "role": "Observer", "vault_documents": []}))
    root = machine.install("1.2.3")
    status = machine.status(root)
    assert (status["state"]["mode"], status["state"]["role"]) == ("High Security", "Observer")
    assert machine.hook(root)[0] == "deny"


@pytest.mark.parametrize("posture,expected", [("SCOUT", "deny"), ("DEFENSE", "allow"), ("OFFENSE", "allow")])
def test_1_2_2_upgrade_keeps_the_whole_store(machine, posture, expected):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), posture)
    before = snapshot(state_of(old).parent)
    wanted = json.loads(state_of(old).read_text())
    root = machine.install("1.2.3")
    assert "carried your existing state over" in machine.session_start(root)
    assert "carried your existing state over" not in machine.session_start(root)  # said once
    status = machine.status(root)
    assert status["valid"] and status["state"]["posture"] == posture
    assert status["generation"] == wanted["_governance_store"]["generation"]
    assert status["state_hash"] == wanted["_governance_store"]["state_hash"]
    assert status["state"]["vault_documents"][0]["name"] == "doc"
    assert machine.cli(root, "audit.py", "verify").stdout.startswith("✓")
    for name in ("constitution.json", "core_principles.json", "amendments.jsonl"):
        assert (machine.data / name).read_bytes() == (state_of(old).parent / name).read_bytes()
    assert machine.hook(root)[0] == expected
    after = snapshot(state_of(old).parent)
    assert all(after[k] == v for k, v in before.items() if not k.startswith("audit_ledger"))
    key = hashlib.sha256(str(machine.data / "governance_state.json").encode()).hexdigest()[:16]
    assert (machine.gov / f"active-{key}").is_file()


def test_found_through_the_activation_record_in_another_marketplace(machine):
    old = machine.install("1.2.2", marketplace="community")
    machine.configure(state_of(old), "SCOUT")
    root = machine.install("1.2.3", marketplace="other")
    assert machine.status(root)["state"]["mode"] == "High Security"


def test_migration_happens_once(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    root = machine.install("1.2.3")
    first = machine.status(root)
    machine.configure(state_of(old), "OFFENSE", mode="Research", vault=False)  # old version keeps running
    machine.session_start(root)
    assert machine.status(root) == first


def test_concurrent_first_starts_agree(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "SCOUT")
    root = machine.install("1.2.3")
    event = json.dumps({"tool_name": "Write", "tool_input": {"file_path": "/tmp/x", "content": "x"}})
    commands = [["bash", str(root / "hooks" / "pre-execute.sh")],
                [sys.executable, str(root / "scripts" / "governance_store.py"), "status"]] * 6
    running = [subprocess.Popen(c, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=machine.env(), cwd=str(machine.tmp)) for c in commands]
    results = [p.communicate(event, timeout=90) for p in running]
    for command, process, (out, err) in zip(commands, running, results):
        assert process.returncode == 0, err
        assert ('"deny"' in out) if command[0] == "bash" else ('"posture": "SCOUT"' in out), out + err
    assert [p.name for p in machine.gov.glob("data*")] == ["data"]
    assert not list(machine.gov.glob(".staging-*"))


def test_two_config_dirs_share_one_state(machine):
    one = machine.install("1.2.3", config="claude1")
    two = machine.install("1.2.3", config="claude2")
    status = machine.status(one)
    machine.cli(one, "governance.py", "set_state", "--mode", "high-security",
                "--expected-generation", "0", "--expected-hash", status["state_hash"])
    assert machine.status(two) == machine.status(one)
    assert machine.hook(two)[0] == "deny"


def test_newest_of_conflicting_stores_wins_and_is_reported(machine):
    a = machine.install("1.2.1", config="claude1")
    b = machine.install("1.2.2", config="claude2")
    machine.configure(state_of(b), "OFFENSE", mode="Research", vault=False)
    machine.configure(state_of(a), "SCOUT")  # changed last
    root = machine.install("1.2.3", config="claude3")
    notice = machine.session_start(root)
    assert "most recently changed" in notice and str(state_of(b)) in notice
    assert machine.status(root)["state"]["posture"] == "SCOUT"


def _corrupt(old):
    db = state_of(old).with_name("governance_state.json.sqlite3")
    con = sqlite3.connect(db)
    con.execute("UPDATE governance_state SET state_hash=?", ("0" * 64,))
    con.commit()
    con.close()


def _garble(old):
    state_of(old).with_name("governance_state.json.sqlite3").write_bytes(b"not a database" * 100)


def _remove(old):
    shutil.rmtree(state_of(old).parent)


@pytest.mark.parametrize("damage", [_corrupt, _garble, _remove])
def test_unusable_earlier_state_fails_closed_with_a_working_way_out(machine, damage):
    older = machine.install("1.2.0")  # looser, never to be used instead
    (older / "data").mkdir()
    (older / "data" / "governance_state.json").write_text(json.dumps(
        {"mode": "None (Unrestricted)", "posture": "OFFENSE", "role": "Primary"}))
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "SCOUT")
    damage(old)
    if damage is _remove:
        shutil.rmtree(older)
    root = machine.install("1.2.3")
    decision, reason = machine.hook(root)
    command = f'python3 "{root}/scripts/governance_store.py" deactivate --operator-confirmed'
    assert decision == "deny" and command in reason, reason
    assert not (machine.data / "governance_state.json").exists()
    assert command in machine.session_start(root)
    assert machine.cli(root, "governance_store.py", "status").returncode == 1
    out = machine.cli(root, "governance.py", "set_state", "--mode", "unrestricted",
                      "--expected-generation", "0", "--expected-hash", "0" * 64)
    assert out.returncode != 0
    assert machine.hook(root, "Bash", command=command)[0] == "ask"
    assert machine.cli(root, "governance_store.py", "deactivate", "--operator-confirmed").returncode == 0
    assert machine.hook(root)[0] == "allow"
    assert not (machine.data / "governance_state.json").exists()


def test_repaired_source_is_picked_up_after_a_block(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    saved = machine.tmp / "saved"
    shutil.move(state_of(old).parent, saved)
    root = machine.install("1.2.3")
    assert machine.hook(root)[0] == "deny"
    shutil.move(saved, state_of(old).parent)
    assert machine.hook(root)[0] == "allow"
    assert machine.status(root)["state"]["posture"] == "DEFENSE"


def test_losing_the_shared_store_is_not_refilled_from_an_older_copy(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "OFFENSE")
    root = machine.install("1.2.3")
    machine.status(root)
    shutil.rmtree(machine.data)
    assert machine.hook(root)[0] == "deny"
    assert not (machine.data / "governance_state.json").exists()


def test_state_file_override_skips_the_shared_folder(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "SCOUT")
    root = machine.install("1.2.3")
    env = machine.env(MOSES_GOVERNANCE_STATE_FILE=str(machine.tmp / "own" / "governance_state.json"))
    assert machine.status(root, env=env)["initialized"] is False
    assert not machine.data.exists()


@pytest.mark.parametrize("custom", [False, True])
def test_hook_protects_the_shared_folder(machine, custom):
    root = machine.install("1.2.3")
    gov = machine.tmp / "elsewhere" if custom else machine.gov
    env = machine.env(**({"MOSES_GOVERNANCE_HOME": str(gov)} if custom else {}))
    target = str(gov / "data" / "governance_state.json")
    for tool in ("Write", "Edit", "mcp__files__write_file", "mcp__files__delete_file"):
        assert machine.hook(root, tool, env=env, path=target)[0] == "deny", tool
    status = machine.status(root, env=env)
    machine.cli(root, "governance.py", "set_state", "--posture", "scout", "--expected-generation", "0",
                "--expected-hash", status["state_hash"], env=env)
    machine.cli(root, "governance.py", "set_state", "--posture", "defense", "--operator-confirmed",
                "--expected-generation", "1", "--expected-hash", machine.status(root, env=env)["state_hash"], env=env)
    commands = [f"rm -rf {gov}/data"]
    if custom:
        commands.append('rm -rf "$MOSES_GOVERNANCE_HOME/data"')
    for command in commands:
        assert machine.hook(root, "Bash", env=env, command=command)[0] == "deny", command


def test_shell_check_without_python_agrees_with_the_resolver(machine):
    root = machine.install("1.2.3")
    tools = machine.tmp / "bin"
    tools.mkdir()
    for name in ("sh", "dirname", "ls"):
        os.symlink(shutil.which(name), tools / name)

    def without_python(**extra):
        return machine.run([shutil.which("sh"), str(root / "hooks" / "pre-execute.sh")], "{}",
                           env=machine.env(PATH=str(tools), **extra)).returncode

    assert without_python() == 0
    for extra in ({}, {"MOSES_GOVERNANCE_DATA_DIR": str(machine.tmp / "iso")},
                  {"MOSES_GOVERNANCE_HOME": str(machine.tmp / "elsewhere")}):
        env = machine.env(**extra)
        state = Path(machine.run([sys.executable, str(root / "scripts" / "governance_paths.py")],
                                 env=env).stdout.splitlines()[0])
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("{}")
        assert without_python(**extra) == 2, extra
        state.unlink()


def test_missing_package_says_how_to_install_it(machine):
    root = machine.install("1.2.3")
    out = machine.run([sys.executable, "-S", str(root / "moses-governance-mcp" / "server.py")],
                      env=machine.env(PYTHONPATH=""))
    assert out.returncode == 1 and out.stdout == ""
    assert "-m pip install -r" in out.stderr and "requirements.txt" in out.stderr


def test_versions_agree():
    def load(name):
        return json.loads((REPO / name).read_text(encoding="utf-8"))

    version = load(".claude-plugin/plugin.json")["version"]
    for name in ("plugin.json", "marketplace.json", "moses-governance-mcp/.well-known/mcp-server-card.json"):
        assert load(name)["version"] == version, name
    assert f'\nversion = "{version}"\n' in (REPO / "moses-governance-mcp" / "pyproject.toml").read_text()
    assert f'version="{version}"' in (REPO / "moses-governance-mcp" / "server.py").read_text()
    assert f"## [{version}]" in (REPO / "CHANGELOG.md").read_text()


def test_one_server_per_way_of_loading():
    plugin = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
    project = json.loads((REPO / ".mcp.json").read_text())
    # The plugin entry replaces the same-named .mcp.json entry when installed.
    assert set(plugin["mcpServers"]) == set(project["mcpServers"]) == {"moses-governance"}
    assert "${CLAUDE_PLUGIN_ROOT}/" in plugin["mcpServers"]["moses-governance"]["args"][0]
    assert "${CLAUDE_PROJECT_DIR:-.}/" in project["mcpServers"]["moses-governance"]["args"][0]
    assert "hooks" not in plugin  # hooks/hooks.json loads by itself


def test_a_newer_missing_store_is_not_replaced_by_an_older_looser_one(machine):
    looser = machine.install("1.2.1", marketplace="one")
    machine.configure(state_of(looser), "OFFENSE")
    stricter = machine.install("1.2.2", marketplace="two")
    machine.configure(state_of(stricter), "SCOUT")
    shutil.rmtree(state_of(stricter).parent)
    root = machine.install("1.2.3", marketplace="three")
    assert machine.hook(root)[0] == "deny"
    assert not (machine.data / "governance_state.json").exists()


def test_a_stale_record_does_not_lock_out_a_newer_store(machine):
    gone = machine.install("1.2.0", marketplace="one")
    machine.configure(state_of(gone), "SCOUT")
    shutil.rmtree(state_of(gone).parent)
    current = machine.install("1.2.2")
    machine.configure(state_of(current), "DEFENSE")
    for marker in machine.gov.glob("active-*"):  # only the old record is left
        if marker.read_text() == str(state_of(current)):
            marker.unlink()
    root = machine.install("1.2.3")
    assert machine.hook(root)[0] == "allow"
    assert machine.status(root)["state"]["posture"] == "DEFENSE"
    assert str(state_of(gone)) in machine.session_start(root)


def test_a_newer_store_elsewhere_beats_this_folders_older_one(machine):
    root = machine.install("1.2.3")
    machine.configure(state_of(root), "OFFENSE", mode="Research")  # this folder, older
    other = machine.install("1.2.2", marketplace="other")
    machine.configure(state_of(other), "SCOUT")
    assert machine.status(root)["state"]["posture"] == "SCOUT"


def _link_out(machine, path: Path) -> Path:
    outside = machine.tmp / "outside" / path.name
    outside.parent.mkdir(exist_ok=True)
    shutil.move(path, outside)
    os.symlink(outside, path)
    return outside


def test_linked_governance_files_are_copied_as_contents(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    folder = state_of(old).parent
    (folder / "proposals" / "pending").mkdir(parents=True, exist_ok=True)
    (folder / "proposals" / "pending" / "p.json").write_text("{}")
    for name in ("audit_ledger.jsonl", "constitution.json", "proposals"):
        _link_out(machine, folder / name)
    history = (folder / "audit_ledger.jsonl").read_bytes()
    root = machine.install("1.2.3")
    assert machine.status(root)["state"]["posture"] == "DEFENSE"
    for name in ("audit_ledger.jsonl", "constitution.json", "proposals/pending/p.json"):
        assert (machine.data / name).is_file() and not (machine.data / name).is_symlink(), name
    assert (machine.data / "audit_ledger.jsonl").read_bytes() == history


@pytest.mark.parametrize("name", ["audit_ledger.jsonl", "constitution.json"])
def test_a_broken_link_to_a_governance_file_blocks(machine, name):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    _link_out(machine, state_of(old).parent / name).rename(machine.tmp / "unmounted")
    root = machine.install("1.2.3")
    decision, reason = machine.hook(root)
    assert decision == "deny" and name in reason
    assert not (machine.data / "governance_state.json").exists()


def test_an_already_damaged_ledger_is_carried_unchanged_and_reported(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    ledger = state_of(old).parent / "audit_ledger.jsonl"
    ledger.write_bytes(ledger.read_bytes() + b"not json\n")
    root = machine.install("1.2.3")
    assert "failed verification" in machine.session_start(root)
    assert (machine.data / "audit_ledger.jsonl").read_bytes() == ledger.read_bytes()
    assert machine.status(root)["state"]["posture"] == "DEFENSE"


@pytest.mark.parametrize("linked", ["home", "data", "database"])
def test_hook_protects_both_spellings_of_linked_records(machine, linked):
    root = machine.install("1.2.3")
    machine.configure(machine.data / "governance_state.json", "OFFENSE", mode="None (Unrestricted)")
    database = machine.data / "governance_state.json.sqlite3"
    target = {"home": machine.gov, "data": machine.data, "database": database}[linked]
    outside = machine.tmp / "volume" / target.name
    outside.parent.mkdir()
    shutil.move(target, outside)
    os.symlink(outside, target)
    real = outside if linked == "database" else outside / database.relative_to(target)
    assert machine.hook(root)[0] == "allow"  # an ordinary write is fine in this posture
    for path in (database, real):
        assert machine.hook(root, "Write", file_path=str(path), content="x")[0] == "deny", path


def test_hook_protects_an_overridden_ledger(machine):
    root = machine.install("1.2.3")
    real = machine.tmp / "volume"
    real.mkdir()
    os.symlink(real, machine.tmp / "logs")
    env = machine.env(MOSES_GOVERNANCE_AUDIT_FILE=str(machine.tmp / "logs" / "ledger.jsonl"))
    for folder in (machine.tmp / "logs", real):
        for name in ("ledger.jsonl", "ledger.segment-20260101T000000Z.jsonl"):
            assert machine.hook(root, env=env, file_path=str(folder / name), content="x")[0] == "deny"
    assert machine.hook(root, env=env, file_path=str(real / "notes.txt"), content="x")[0] == "allow"


@pytest.mark.parametrize("data_dir", [False, True])
def test_mcp_writes_the_same_ledger_as_the_hooks(machine, data_dir):
    root = machine.install("1.2.3")
    configured = machine.tmp / "own" / "ledger.jsonl"
    env = machine.env(MOSES_GOVERNANCE_AUDIT_FILE=str(configured),
                      **({"MOSES_GOVERNANCE_DATA_DIR": str(machine.tmp / "iso")} if data_dir else {}))
    machine.mcp(root, ("tools/call", {"name": "audit_log", "arguments": {
        "component": "c", "action": "a", "detail": {}}}), env=env)
    used = machine.tmp / "iso" / "audit_ledger.jsonl" if data_dir else configured
    assert '"component": "c"' in used.read_text()
    assert configured.exists() is not data_dir


def test_a_relative_home_is_the_same_from_every_folder(machine):
    root = machine.install("1.2.3")
    env = machine.env(MOSES_GOVERNANCE_HOME="./governance")
    paths = []
    for name in ("a", "b"):
        (machine.tmp / name).mkdir()
        out = subprocess.run([sys.executable, str(root / "scripts" / "governance_paths.py")], env=env,
                             cwd=machine.tmp / name, capture_output=True, text=True, timeout=60)
        paths.append(Path(out.stdout.splitlines()[0]))
    assert paths[0] == paths[1] == machine.home / "governance" / "data" / "governance_state.json"
    tools = machine.tmp / "bin"
    tools.mkdir()
    for name in ("sh", "dirname", "ls"):
        os.symlink(shutil.which(name), tools / name)
    paths[0].parent.mkdir(parents=True)
    paths[0].write_text("{}")
    out = subprocess.run([shutil.which("sh"), str(root / "hooks" / "pre-execute.sh")], input="{}", text=True,
                         env={**env, "PATH": str(tools)}, cwd=machine.tmp / "a", capture_output=True, timeout=60)
    assert out.returncode == 2


def test_losing_the_race_for_the_migration_notice_is_harmless(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    root = machine.install("1.2.3")
    machine.status(root)
    script = str(root / "scripts" / "governance_paths.py")
    # A second session runs completely while the first is reading the notice.
    code = ("import pathlib,runpy,subprocess,sys\n"
            "script=sys.argv[1]\n"
            "read=pathlib.Path.read_text\n"
            "def racing(self,*a,**k):\n"
            "    text=read(self,*a,**k)\n"
            "    if self.name.startswith('migration-notice'):\n"
            "        other=subprocess.run([sys.executable,script,'notice'],capture_output=True,text=True)\n"
            "        assert other.returncode==0, other.stderr\n"
            "        print(other.stdout,end='')\n"
            "    return text\n"
            "pathlib.Path.read_text=racing\n"
            "sys.argv=sys.argv[1:]+['notice']\n"
            "runpy.run_path(sys.argv[0],run_name='__main__')\n")
    out = machine.run([sys.executable, "-c", code, script])
    assert out.returncode == 0, out.stderr
    assert out.stdout.count("carried your existing state over") == 1


def test_a_linked_state_file_is_dated_by_its_target(machine, monkeypatch):
    old = machine.install("1.1.0", marketplace="linked")
    legacy = old / "data" / "governance_state.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"mode": "High Security", "posture": "SCOUT", "role": "Primary", "vault_documents": []}))
    target = _link_out(machine, legacy)
    os.utime(legacy, (1, 1), follow_symlinks=False)
    monkeypatch.syspath_prepend(str(REPO / "moses-governance-mcp"))
    from governance.location import _changed_on_disk
    assert _changed_on_disk(legacy) == pytest.approx(target.stat().st_mtime)


def _custom_state(machine, **extra):
    """A 1.2.2 user with their own state file: the MCP server kept its ledger beside it."""
    custom = machine.tmp / "own" / "governance_state.json"
    machine.configure(custom, "DEFENSE")
    env = machine.env(MOSES_GOVERNANCE_STATE_FILE=str(custom), **extra)
    return custom, custom.parent / "audit_ledger.jsonl", env


def _actions(ledger: Path) -> list:
    return [json.loads(line)["action"] for line in ledger.read_text().splitlines()]


def _tighten(machine, root, env):
    status = machine.status(root, env=env)
    snap = status if status.get("valid") else status["unverified_snapshot"]
    return machine.cli(root, "governance.py", "set_state", "--posture", "scout",
                       "--expected-generation", str(snap["generation"]), "--expected-hash", snap["state_hash"], env=env)


def test_a_custom_state_file_keeps_its_ledger_beside_it(machine):
    root = machine.install("1.2.3")
    _, beside, env = _custom_state(machine)
    before = beside.read_text()

    paths = machine.cli(root, "governance_paths.py", env=env).stdout.splitlines()
    assert paths[1] == str(beside)
    machine.mcp(root, ("tools/call", {"name": "audit_log", "arguments": {
        "component": "c", "action": "from_mcp", "detail": {}}}), env=env)
    assert machine.cli(root, "audit.py", "log_action", "--action", "from_cli", env=env).returncode == 0
    for name in ("post-execute.sh", "stop.sh"):
        assert machine.run(["bash", str(root / "hooks" / name)], "{}", env=env).returncode == 0

    assert beside.read_text().startswith(before)
    assert _actions(beside)[-4:] == ["from_mcp", "from_cli", "post_execute", "stop"]
    assert not (machine.data / "audit_ledger.jsonl").exists()


def test_an_audit_override_wins_over_the_state_file(machine):
    root = machine.install("1.2.3")
    configured = machine.tmp / "logs" / "ledger.jsonl"
    _, beside, env = _custom_state(machine, MOSES_GOVERNANCE_AUDIT_FILE=str(configured))
    before = beside.read_bytes()
    assert _tighten(machine, root, env).returncode == 0
    machine.mcp(root, ("tools/call", {"name": "audit_log", "arguments": {
        "component": "c", "action": "from_mcp", "detail": {}}}), env=env)
    assert _actions(configured)[-1] == "from_mcp"
    assert beside.read_bytes() == before


def test_a_corrupt_ledger_beside_the_state_file_still_blocks_after_upgrade(machine):
    root = machine.install("1.2.3")
    _, beside, env = _custom_state(machine)
    with beside.open("a") as f:
        f.write("not json\n")
    damaged = beside.read_bytes()

    out = _tighten(machine, root, env)
    assert out.returncode != 0 and "Audit ledger verification failed" in out.stdout + out.stderr
    now = machine.status(root, env=env)
    replies = machine.mcp(root, ("tools/call", {"name": "govern_set_posture", "arguments": {
        "posture": "SCOUT", "expected_generation": now["generation"], "expected_hash": now["state_hash"]}}),
        ("tools/call", {"name": "audit_verify", "arguments": {}}), env=env)
    assert replies[1]["result"]["isError"] and "Audit ledger" in json.dumps(replies[1])
    assert '"valid":false' in json.dumps(replies[2]).replace("\\", "").replace(" ", "")
    verdict, why = machine.hook(root, env=env)
    assert verdict == "deny" and "Audit ledger verification failed" in why
    assert machine.status(root, env=env)["generation"] == now["generation"]
    assert beside.read_bytes() == damaged


def test_records_under_an_old_relative_home_are_still_found(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "SCOUT")
    shutil.move(machine.gov, machine.tmp / "governance")  # where 1.2.2 kept them for this working directory
    shutil.rmtree(old)
    root = machine.install("1.2.3")
    env = machine.env(MOSES_GOVERNANCE_HOME="./governance")
    verdict, why = machine.hook(root, env=env)
    assert verdict == "deny" and "deactivate --operator-confirmed" in why


def test_prompt_post_and_stop_hooks_use_the_shared_folder(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    root = machine.install("1.2.3")

    def hook(name):
        out = machine.run(["bash", str(root / "hooks" / name)], "{}")
        assert out.returncode == 0, out.stderr
        return out.stdout

    assert "[GOVERNANCE ACTIVE: High Security | DEFENSE | Primary]" in hook("prompt-submit.sh")
    assert "High Security / DEFENSE" in hook("post-execute.sh")
    hook("stop.sh")
    ledger = [json.loads(line) for line in (machine.data / "audit_ledger.jsonl").read_text().splitlines()]
    assert [entry["action"] for entry in ledger][-2:] == ["post_execute", "stop"]
    assert not (root / "moses-governance-mcp" / "data" / "audit_ledger.jsonl").exists()


# -- a relative MOSES_GOVERNANCE_HOME with nothing found ----------------------

def _moved_on_to_another_project(machine):
    """Governance was on in another project folder; that install has been removed."""
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "SCOUT")
    records = machine.tmp / "other-project" / "governance"
    records.parent.mkdir()
    shutil.move(machine.gov, records)
    shutil.rmtree(old)
    return records


def test_an_unlocated_relative_home_blocks_governed_writes(machine):
    _moved_on_to_another_project(machine)
    root = machine.install("1.2.3")
    env = machine.env(MOSES_GOVERNANCE_HOME="./governance")

    def told(text):
        return "MOSES_GOVERNANCE_HOME" in text and "full path" in text

    verdict, why = machine.hook(root, env=env)
    assert verdict == "deny" and told(why)
    assert machine.hook(root, "Read", env=env, file_path=str(machine.tmp / "x"))[0] == "allow"

    out = machine.cli(root, "governance_store.py", "status", env=env)
    assert out.returncode == 1 and told(json.loads(out.stdout)["reason"])
    for command in ("verify", "export"):
        out = machine.cli(root, "governance_store.py", command, env=env)
        assert out.returncode == 1 and told(out.stdout), (command, out.stderr)
    fresh_hash = "a750dec83ad3957ab062035a2fad3e66c613444c186987b85276c21edddf762e"
    out = machine.cli(root, "governance.py", "set_state", "--mode", "high-security",
                      "--expected-generation", "0", "--expected-hash", fresh_hash, env=env)
    assert out.returncode != 0 and told(out.stdout + out.stderr)
    out = machine.cli(root, "governance.py", "check_action", "read a file", env=env)
    assert told(out.stdout)

    calls = [("tools/call", {"name": n, "arguments": a}) for n, a in (
        ("govern_get_status", {}),
        ("govern_set_mode", {"mode": "high-security", "expected_generation": 0, "expected_hash": fresh_hash}),
        ("govern_check_action", {"action_description": "read a file"}),
        ("vault_list", {}), ("audit_recent", {}))]
    replies = [r["result"] for r in machine.mcp(root, *calls, env=env)[1:]]
    for reply in replies[:3]:
        assert told(json.dumps(reply))
    assert replies[1]["isError"]
    assert not replies[0].get("isError") and not replies[3].get("isError") and not replies[4].get("isError")

    out = machine.run(["bash", str(root / "hooks" / "session-start.sh")], env=env)
    assert out.returncode == 0 and told(out.stdout)
    assert not list(machine.tmp.rglob("home/**/*.sqlite3"))


def test_an_unlocated_relative_home_blocks_without_python_too(machine):
    root = machine.install("1.2.3")
    tools = machine.tmp / "bin"
    tools.mkdir()
    for name in ("sh", "dirname", "ls"):
        os.symlink(shutil.which(name), tools / name)
    out = machine.run([shutil.which("sh"), str(root / "hooks" / "pre-execute.sh")], "{}",
                      env=machine.env(PATH=str(tools), MOSES_GOVERNANCE_HOME="./governance"))
    assert out.returncode == 2


def test_a_full_path_to_the_old_records_restores_them(machine):
    records = _moved_on_to_another_project(machine)
    root = machine.install("1.2.3")
    env = machine.env(MOSES_GOVERNANCE_HOME=str(records))
    verdict, why = machine.hook(root, env=env)
    assert verdict == "deny" and "recorded state is missing" in why and "deactivate --operator-confirmed" in why
    assert machine.cli(root, "governance_store.py", "deactivate", "--operator-confirmed", env=env).returncode == 0
    assert machine.hook(root, env=env)[0] == "allow"


@pytest.mark.parametrize("home", ["full", "unset"])
def test_someone_who_never_had_records_recovers(machine, home):
    root = machine.install("1.2.3")
    assert machine.hook(root, env=machine.env(MOSES_GOVERNANCE_HOME="./governance"))[0] == "deny"
    env = machine.env(**({"MOSES_GOVERNANCE_HOME": str(machine.gov)} if home == "full" else {}))
    assert machine.hook(root, env=env)[0] == "allow"
    status = machine.status(root, env=env)
    out = machine.cli(root, "governance.py", "set_state", "--mode", "high-security",
                      "--expected-generation", "0", "--expected-hash", status["state_hash"], env=env)
    assert out.returncode == 0, out.stderr
    assert machine.status(root, env=env)["valid"]


# -- the plugin-local ledger of a custom-state user ---------------------------
# In 1.2.2 their hooks and CLI wrote it; the MCP server wrote the one beside
# the state file.

def _plugin_ledger(root: Path) -> Path:
    return state_of(root).parent / "audit_ledger.jsonl"


def _write_ledger(machine, ledger: Path, action: str) -> bytes:
    ledger.parent.mkdir(parents=True, exist_ok=True)
    out = machine.cli(REPO, "audit.py", "log_action", "--ledger", str(ledger), "--action", action)
    assert out.returncode == 0, out.stderr
    return ledger.read_bytes()


def _two_ledgers(machine, beside_too=True):
    """A 1.2.2 user with a custom state file, upgraded."""
    old = machine.install("1.2.2")
    custom = machine.tmp / "own" / "governance_state.json"
    machine.configure(custom, "DEFENSE")
    beside = custom.parent / "audit_ledger.jsonl"
    if not beside_too:
        for path in custom.parent.glob("audit_ledger*"):
            path.rename(machine.tmp / ("unused-" + path.name))
    _write_ledger(machine, _plugin_ledger(old), "from_hooks")
    root = machine.install("1.2.3")
    env = machine.env(MOSES_GOVERNANCE_STATE_FILE=str(custom))
    return root, env, _plugin_ledger(old), beside


def _preserved(beside: Path) -> list:
    return sorted(beside.parent.glob("audit_ledger.earlier-*.jsonl"))


def _resolve(machine, root, env, entry):
    if entry == "hook":
        machine.hook(root, env=env)
    elif entry == "cli":
        assert machine.cli(root, "audit.py", "verify", env=env).returncode == 0
    else:
        machine.mcp(root, ("tools/call", {"name": "audit_verify", "arguments": {}}), env=env)


def _session(machine, root, env):
    out = machine.run(["bash", str(root / "hooks" / "session-start.sh")], env=env)
    assert out.returncode == 0, out.stderr
    return out.stdout


@pytest.mark.parametrize("entry", ["hook", "cli", "mcp"])
def test_a_plugin_local_ledger_becomes_the_active_one(machine, entry):
    root, env, source, beside = _two_ledgers(machine, beside_too=False)
    original = source.read_bytes()
    _resolve(machine, root, env, entry)
    assert beside.read_bytes().startswith(original)
    assert source.read_bytes() == original and not _preserved(beside)
    assert str(beside) in _session(machine, root, env)
    assert str(beside) not in _session(machine, root, env)


@pytest.mark.parametrize("entry", ["hook", "cli", "mcp"])
def test_with_both_ledgers_the_earlier_one_is_preserved_beside(machine, entry):
    root, env, source, beside = _two_ledgers(machine)
    original, active = source.read_bytes(), beside.read_bytes()
    _resolve(machine, root, env, entry)
    _resolve(machine, root, env, entry)
    [kept] = _preserved(beside)
    assert kept.read_bytes() == original == source.read_bytes()
    assert beside.read_bytes().startswith(active) and b"from_hooks" not in beside.read_bytes()
    assert kept.name in _session(machine, root, env)
    assert kept.name not in _session(machine, root, env)
    assert machine.hook(root, env=env, file_path=str(kept), content="x")[0] == "deny"
    assert _tighten(machine, root, env).returncode == 0


@pytest.mark.parametrize("beside_too", [True, False])
def test_a_corrupt_earlier_ledger_blocks_until_archived(machine, beside_too):
    root, env, source, beside = _two_ledgers(machine, beside_too)
    with source.open("a") as f:
        f.write("not json\n")
    damaged = source.read_bytes()

    out = _tighten(machine, root, env)
    assert out.returncode != 0 and "Audit ledger verification failed" in out.stdout + out.stderr
    verdict, why = machine.hook(root, env=env)
    assert verdict == "deny" and "/audit archive" in why
    replies = machine.mcp(root, ("tools/call", {"name": "audit_verify", "arguments": {}}),
                          ("tools/call", {"name": "audit_recent", "arguments": {}}), env=env)
    assert json.loads(replies[1]["result"]["content"][0]["text"])["valid"] is False
    assert not replies[2]["result"].get("isError")
    if beside_too:
        assert "component" in json.dumps(replies[2])  # the active history stays readable
        assert _preserved(beside)[0].name in why

    out = machine.cli(root, "audit.py", "archive", "--operator-confirmed", env=env)
    assert out.returncode == 0, out.stderr
    files = sorted(p.name for p in beside.parent.glob("audit_ledger*.jsonl"))
    assert _tighten(machine, root, env).returncode == 0
    assert machine.hook(root, "Read", env=env, file_path=str(source))[0] == "allow"
    assert "verification failed" not in machine.hook(root, env=env)[1]
    assert sorted(p.name for p in beside.parent.glob("audit_ledger*.jsonl")) == files
    assert source.read_bytes() == damaged
    assert any(p.read_bytes() == damaged for p in beside.parent.glob("audit_ledger.*.jsonl"))


def test_shipped_and_empty_ledgers_count_as_nothing(machine):
    root, env, source, beside = _two_ledgers(machine, beside_too=False)
    source.write_bytes(SHIPPED_LEDGER.encode())
    empty = machine.install("1.1.0") / "data"
    empty.mkdir()
    (empty / "audit_ledger.jsonl").write_text("")
    _resolve(machine, root, env, "cli")
    assert not beside.exists() and not _preserved(beside)


def test_every_earlier_ledger_is_kept(machine):
    root, env, source, beside = _two_ledgers(machine, beside_too=False)
    older = machine.install("1.1.0") / "data" / "audit_ledger.jsonl"
    original = _write_ledger(machine, older, "older")
    os.utime(older, (1, 1))
    newest = source.read_bytes()
    _resolve(machine, root, env, "cli")
    [kept] = _preserved(beside)
    assert beside.read_bytes() == newest and kept.read_bytes() == original
    assert kept.name in _session(machine, root, env)


def test_concurrent_starts_keep_one_copy(machine):
    root, env, source, beside = _two_ledgers(machine)
    active = beside.read_bytes()
    processes = [subprocess.Popen([sys.executable, str(root / "scripts" / "governance_paths.py")], env=env,
                                  cwd=str(machine.tmp), stdout=subprocess.DEVNULL) for _ in range(8)]
    assert [p.wait(timeout=90) for p in processes] == [0] * 8
    assert len(_preserved(beside)) == 1 and beside.read_bytes() == active
    assert _session(machine, root, env).count(_preserved(beside)[0].name) == 1


@pytest.mark.parametrize("name", ["MOSES_GOVERNANCE_AUDIT_FILE", "MOSES_GOVERNANCE_DATA_DIR"])
def test_other_overrides_leave_earlier_ledgers_alone(machine, name):
    root, env, source, beside = _two_ledgers(machine)
    env[name] = str(machine.tmp / "x" / "ledger.jsonl" if "AUDIT" in name else machine.tmp / "iso")
    _resolve(machine, root, env, "cli")
    assert not _preserved(beside) and not list((machine.tmp).rglob("audit_ledger.earlier-*"))


# -- damage of any kind: refused cleanly, and recoverable ---------------------

def _replace(path: Path, make) -> None:
    path.unlink(missing_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    make(path)


def _content(change):
    return lambda path, good: _replace(path, lambda p: p.write_bytes(change(good)))


DAMAGE = {
    "utf8_end": _content(lambda good: good + b'{"detail": "\xe2\x82'),
    "utf8_middle": _content(lambda good: b"\xff\xfe\n" + good),
    "truncated": _content(lambda good: good[:-20]),
    "nul": _content(lambda good: good + b"\x00" * 16),
    "not_object": _content(lambda good: good + b"[1]\n"),
    "missing_keys": _content(lambda good: good + b"{}\n"),
    "wrong_types": _content(lambda good: good + b'{"id": "x", "previous_hash": [], "hash": {}}\n'),
    "surrogate": _content(lambda good: b'{"id": 0, "previous_hash": "' + b"0" * 64 + b'", "d": "\\ud800"}\n'),
    "deep": _content(lambda good: good + b"[" * 200000 + b"\n"),
    "broken_link": lambda path, good: _replace(path, lambda p: p.symlink_to(p.parent / "gone" / "x")),
    "unreadable": lambda path, good: (_replace(path, lambda p: p.write_bytes(good)), path.chmod(0)),
    "directory": lambda path, good: _replace(path, lambda p: p.mkdir()),
}


def _damaged_setup(machine, where, kind):
    """Returns (root, env) with a configured store and one damaged ledger."""
    if where == "default":
        root = machine.install("1.2.3")
        machine.configure(machine.data / "governance_state.json", "DEFENSE")
        ledger, env = machine.data / "audit_ledger.jsonl", machine.env()
        DAMAGE[kind](ledger, ledger.read_bytes())
    elif where == "active":
        root = machine.install("1.2.3")
        _, ledger, env = _custom_state(machine)
        DAMAGE[kind](ledger, ledger.read_bytes())
    else:  # found while bringing the plugin-local ledger along
        root, env, source, beside = _two_ledgers(machine, beside_too=where != "source_only")
        good = source.read_bytes()
        if where == "preserved":  # left behind by an interrupted copy
            name = f"audit_ledger.earlier-{hashlib.sha256(good).hexdigest()[:16]}.jsonl"
            DAMAGE[kind](beside.parent / name, good)
        else:
            DAMAGE[kind](source, good)
    return root, env


def _assert_blocked_then_recovered(machine, root, env):
    verdict, why = machine.hook(root, env=env)
    assert verdict == "deny" and "/audit archive" in why and "Traceback" not in why, why
    now = machine.status(root, env=env)
    assert now["valid"]
    move = {"posture": "SCOUT", "expected_generation": now["generation"], "expected_hash": now["state_hash"]}
    replies = machine.mcp(root, ("tools/call", {"name": "govern_set_posture", "arguments": move}),
                          ("tools/call", {"name": "audit_verify", "arguments": {}}),
                          ("tools/call", {"name": "audit_recent", "arguments": {}}), env=env)
    assert replies[1]["result"]["isError"] and "Audit ledger verification failed" in json.dumps(replies[1])
    assert json.loads(replies[2]["result"]["content"][0]["text"])["valid"] is False
    assert not replies[3]["result"].get("isError"), replies[3]
    for command in ("verify", "recent"):
        out = machine.cli(root, "audit.py", command, env=env)
        assert out.returncode == 0 and "Traceback" not in out.stderr, out.stderr
    out = machine.cli(root, "audit.py", "archive", "--operator-confirmed", env=env)
    assert out.returncode == 0, out.stderr

    for _ in range(2):  # the next runs are not blocked
        assert "verification failed" not in machine.hook(root, env=env)[1]
    assert _tighten(machine, root, env).returncode == 0
    out = machine.cli(root, "audit.py", "verify", env=env)
    assert "Chain valid" in out.stdout, out.stdout + out.stderr


@pytest.mark.parametrize("where", ["active", "default", "preserved", "source", "source_only"])
@pytest.mark.parametrize("kind", list(DAMAGE))
def test_any_damage_blocks_cleanly_and_archive_recovers(machine, kind, where):
    root, env = _damaged_setup(machine, where, kind)
    _assert_blocked_then_recovered(machine, root, env)


BAD_RECORDS = {
    "empty": b"", "truncated": b'{"sources": ["a"', "not_json": b"nope", "utf8": b"\xff",
    "list": b"[]", "no_keys": b"{}", "wrong_type": b'{"sources": 1, "held": []}',
    "wrong_item": b'{"sources": [], "held": [1]}',
}


@pytest.mark.parametrize("source_damaged", [False, True])
@pytest.mark.parametrize("kind", [*BAD_RECORDS, "broken_link", "unreadable", "directory"])
def test_a_damaged_record_blocks_until_archived(machine, kind, source_damaged):
    root, env, source, beside = _two_ledgers(machine)
    if source_damaged:
        DAMAGE["utf8_end"](source, source.read_bytes())
    _resolve(machine, root, env, "cli")
    record = beside.with_name(beside.name + ".earlier")
    if kind in BAD_RECORDS:
        _replace(record, lambda p: p.write_bytes(BAD_RECORDS[kind]))
    else:
        DAMAGE[kind](record, record.read_bytes())
    _assert_blocked_then_recovered(machine, root, env)
    ledgers = sorted(p.name for p in beside.parent.glob("audit_ledger*.jsonl"))
    _resolve(machine, root, env, "cli")
    assert sorted(p.name for p in beside.parent.glob("audit_ledger*.jsonl")) == ledgers
    assert len(_preserved(beside)) == 1


def test_damaged_ledger_in_an_earlier_default_install_is_carried_and_recoverable(machine):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    DAMAGE["utf8_end"](_plugin_ledger(old), _plugin_ledger(old).read_bytes())
    root = machine.install("1.2.3")
    _assert_blocked_then_recovered(machine, root, machine.env())


def test_the_audit_command_names_the_recovery(machine):
    text = (REPO / "commands" / "audit.md").read_text(encoding="utf-8")
    assert "/audit archive" in text and "archive --operator-confirmed" in text


@pytest.mark.parametrize("kind", ["broken_link", "unreadable", "directory"])
def test_an_earlier_default_install_that_cannot_be_copied_says_how_to_recover(machine, kind):
    old = machine.install("1.2.2")
    machine.configure(state_of(old), "DEFENSE")
    DAMAGE[kind](_plugin_ledger(old), _plugin_ledger(old).read_bytes())
    root = machine.install("1.2.3")
    verdict, why = machine.hook(root)
    assert verdict == "deny" and "deactivate --operator-confirmed" in why and "Traceback" not in why
    assert machine.cli(root, "governance_store.py", "deactivate", "--operator-confirmed").returncode == 0
    assert machine.hook(root)[0] == "allow"


def test_recovery_works_where_hard_links_do_not(machine, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "moses-governance-mcp"))
    from governance import audit, location

    def refuse(*args, **kwargs):
        raise OSError(errno.ENOTSUP, "no hard links here")
    monkeypatch.setattr(os, "link", refuse)
    location._write_new(machine.tmp / "copy.jsonl", b"data\n")
    assert (machine.tmp / "copy.jsonl").read_bytes() == b"data\n"
    ledger = machine.tmp / "audit_ledger.jsonl"
    ledger.write_bytes(b"\xff\n")
    moved = audit.archive_ledger(ledger)
    assert moved.read_bytes() == b"\xff\n" and audit.AuditLedger(ledger).verify_integrity()["valid"]
    assert not list(machine.tmp.glob(".copying-*"))


def test_a_broken_format_marker_does_not_lock_out(machine):
    root = machine.install("1.2.3")
    machine.configure(machine.data / "governance_state.json", "DEFENSE")
    marker = machine.data / "audit_ledger.jsonl.format"
    _replace(marker, lambda p: p.symlink_to(p.parent / "gone" / "x"))
    assert "verification failed" not in machine.hook(root)[1]
    assert _tighten(machine, root, machine.env()).returncode == 0


def test_the_hook_asks_before_the_documented_recovery_command(machine):
    root = machine.install("1.2.3")
    _, ledger, env = _custom_state(machine)
    DAMAGE["utf8_end"](ledger, ledger.read_bytes())
    command = 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/audit.py" archive --operator-confirmed'
    assert command in (REPO / "commands" / "audit.md").read_text(encoding="utf-8")
    assert machine.hook(root, "Bash", env=env, command=command)[0] == "ask"
