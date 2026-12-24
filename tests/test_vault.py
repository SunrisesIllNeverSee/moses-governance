"""Vault load, unload and clear through every supported entry point."""
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "moses-governance-mcp"))

sys.path.insert(1, str(ROOT))

from governance.engine import MODES, GovernanceState, assemble_context, check_action_permitted
from governance.store import GovernanceStore, GovernanceStoreError, StaleStateError

VAULT_OPERATIONS = ("vault.load", "vault.unload", "vault.clear", "cli.vault_load", "cli.vault_unload")
DOC = {"name": "doc", "category": "general", "content": "Cite every figure."}


class Vault:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.state_file = tmp / "gov" / "governance_state.json"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("MOSES_", "CLAUDE_"))}
        self.env.update({"MOSES_GOVERNANCE_STATE_FILE": str(self.state_file),
                         "MOSES_GOVERNANCE_HOME": str(tmp / "home"),
                         "CLAUDE_PLUGIN_ROOT": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
                         "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"})

    def turn_on(self, posture="DEFENSE", mode="None (Unrestricted)"):
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(json.dumps(
            {"mode": mode, "posture": posture, "role": "Primary", "vault_documents": []}))
        self.store.read()
        return self

    @property
    def store(self):
        return GovernanceStore(self.state_file)

    @property
    def created(self):
        return self.store.db_path.exists() or self.state_file.exists()

    def expected(self):
        snap = self.store.read()
        return ["--expected-generation", str(snap.generation), "--expected-hash", snap.state_hash]

    def names(self):
        return [d["name"] for d in self.store.read().state["vault_documents"]]

    def run(self, *args):
        return subprocess.run([sys.executable, *args], env=self.env, text=True, capture_output=True,
                              cwd=str(self.tmp), timeout=60)

    def script(self, script, *args):
        return self.run(str(ROOT / "scripts" / script), *args)

    def mcp(self, calls):
        """Call tools on a freshly started server; "current" fills in the snapshot."""
        proc = subprocess.Popen([sys.executable, str(ROOT / "moses-governance-mcp" / "server.py")],
                                env=self.env, cwd=str(self.tmp), text=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def send(message):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            proc.stdin.flush()
            while "id" in message:
                reply = json.loads(proc.stdout.readline())
                if reply.get("id") == message["id"]:
                    return reply["result"]

        try:
            send({"id": 0, "method": "initialize", "params": {
                "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
            send({"method": "notifications/initialized"})
            results = []
            for index, (name, arguments) in enumerate(calls, 1):
                if arguments.get("expected_generation") == "current":
                    snap = self.store.read()
                    arguments = {**arguments, "expected_generation": snap.generation,
                                 "expected_hash": snap.state_hash}
                result = send({"id": index, "method": "tools/call",
                               "params": {"name": name, "arguments": arguments}})
                text = result["content"][0]["text"]
                results.append((result.get("isError", False), text if result.get("isError") else json.loads(text)))
            return results
        finally:
            proc.kill()
            proc.wait()

    def hook(self, tool, tool_input):
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / "pre_tool_use.py")], env=self.env,
                             input=json.dumps({"tool_name": tool, "tool_input": tool_input}),
                             text=True, capture_output=True, timeout=60)
        assert out.returncode == 0, out.stderr
        if not out.stdout.strip():
            return "allow", ""
        verdict = json.loads(out.stdout)["hookSpecificOutput"]
        return verdict["permissionDecision"], verdict["permissionDecisionReason"]


@pytest.fixture
def vault(tmp_path):
    return Vault(tmp_path.resolve())


def commit(vault, operation, **changes):
    snap = vault.store.read()
    return vault.store.transition(operation, expected_generation=snap.generation,
                                  expected_hash=snap.state_hash, **changes)


# ── The store boundary ────────────────────────────────────────

@pytest.mark.parametrize("operation", VAULT_OPERATIONS)
def test_vault_operations_change_vault_documents_only(vault, operation):
    vault.turn_on()
    if operation in {"vault.clear", "vault.unload", "cli.vault_unload"}:
        commit(vault, "vault.load", updates={"vault_documents": [DOC]})
        target = []
    else:
        target = [DOC]
    before = vault.store.read().state
    after = commit(vault, operation, updates={"vault_documents": target}).state
    assert after == {**before, "vault_documents": target}
    assert vault.store.verify()["valid"]
    for updates in ({"mode": "High Security"}, {"posture": "SCOUT"}, {"role": "Observer"},
                    {"vault_documents": [], "role": "Observer"}):
        with pytest.raises(GovernanceStoreError, match="unrelated state fields"):
            commit(vault, operation, updates=updates)
    with pytest.raises(GovernanceStoreError, match="cannot update resources"):
        commit(vault, operation, resource_updates={"proposals/pending/x.json": "{}"})
    assert vault.store.read().state == after


@pytest.mark.parametrize("operation", ("meta.analyze_trail", "meta.reject_proposal", "lineage.initialize"))
def test_resource_only_operations_stay_resource_only(vault, operation):
    vault.turn_on()
    with pytest.raises(GovernanceStoreError):
        commit(vault, operation, updates={"vault_documents": [DOC]})


@pytest.mark.parametrize("operation", VAULT_OPERATIONS)
def test_scout_refuses_vault_changes_and_says_why(vault, operation):
    vault.turn_on("SCOUT")
    with pytest.raises(GovernanceStoreError, match="SCOUT posture prohibits"):
        commit(vault, operation, updates={"vault_documents": [DOC]})
    assert vault.names() == []


@pytest.mark.parametrize("operation", VAULT_OPERATIONS)
def test_refused_vault_change_on_a_fresh_install_does_not_turn_governance_on(vault, operation):
    with pytest.raises(GovernanceStoreError, match="Governance is not active.*/govern"):
        commit(vault, operation, updates={"vault_documents": [DOC]})
    assert not vault.created


# ── MCP ───────────────────────────────────────────────────────

def test_mcp_load_list_reload_context_restart_and_clear(vault):
    vault.turn_on()
    current = {"expected_generation": "current"}
    one, two, listed, context = vault.mcp([
        ("vault_load", {"name": "alpha", "content": "first", "category": "protocol", **current}),
        ("vault_load", {"name": "alpha", "content": "second", "category": "business", **current}),
        ("vault_list", {}),
        ("govern_assemble_context", {"messages": []}),
    ])
    assert [one[0], two[0], listed[0], context[0]] == [False] * 4, (one, two)
    assert one[1]["vault_count"] == two[1]["vault_count"] == 1
    assert listed[1]["documents"] == [{"name": "alpha", "category": "business"}]
    expected = [{"name": "alpha", "category": "business", "content": "second"}]
    assert context[1]["vault_context"] == expected
    # A new server process, then the library call, see the same document.
    (_, restarted), = vault.mcp([("govern_assemble_context", {"messages": []})])
    assert restarted["vault_context"] == expected
    state = vault.store.read().state
    assert assemble_context(GovernanceState(**state), [])["vault_context"] == expected

    stale = vault.store.read()
    cleared, refused = vault.mcp([
        ("vault_clear", current),
        ("vault_load", {"name": "late", "content": "x", "expected_generation": stale.generation,
                        "expected_hash": stale.state_hash}),
    ])
    assert cleared[0] is False and cleared[1]["cleared"] == 1
    assert refused[0] is True and "Stale governance state" in refused[1]
    after = vault.store.read().state
    assert after == {**state, "vault_documents": []}


def test_mcp_refuses_under_scout_and_before_setup(vault):
    calls = [("vault_load", {"name": "a", "content": "x", "expected_generation": "current"}),
             ("vault_clear", {"expected_generation": "current"})]
    for failed, text in vault.mcp(calls):
        assert failed and "Governance is not active" in text
    assert not vault.created
    vault.turn_on("SCOUT")
    for failed, text in vault.mcp(calls):
        assert failed and "SCOUT posture prohibits" in text
    assert vault.store.read().generation == 0


# ── Command-line scripts ──────────────────────────────────────

CLIS = {"governance.py": ("vault_load", "vault_unload", "vault_list"),
        "vault.py": ("load", "unload", "list")}


@pytest.mark.parametrize("script", CLIS)
def test_cli_load_reload_unload_and_list(vault, script):
    load, unload, listing = CLIS[script]
    vault.turn_on()
    document = vault.tmp / "rules.md"
    document.write_text("From a file.\n", encoding="utf-8")

    out = vault.script(script, load, "rules", "--category", "protocol", "--file", str(document), *vault.expected())
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["vault_count"] == 1
    assert vault.store.read().state["vault_documents"] == [
        {"name": "rules", "category": "protocol", "content": "From a file.\n"}]

    stale = vault.expected()
    out = vault.script(script, load, "note", "--content", "Inline.", *stale)
    assert out.returncode == 0, out.stderr
    out = vault.script(script, load, "rules", "--content", "Replaced.", *vault.expected())
    assert out.returncode == 0, out.stderr
    assert vault.names() == ["note", "rules"]
    assert vault.store.read().state["vault_documents"][1]["content"] == "Replaced."

    out = vault.script(script, listing)
    assert "[general] note" in out.stdout and "[general] rules" in out.stdout

    generation = vault.store.read().generation
    out = vault.script(script, unload, "note", *stale)
    assert out.returncode == 1 and "Stale governance state" in json.loads(out.stdout)["error"]
    out = vault.script(script, unload, "nothing-by-this-name", *vault.expected())
    assert out.returncode == 1 and "not found in vault" in json.loads(out.stdout)["error"]
    assert vault.store.read().generation == generation

    out = vault.script(script, unload, "note", *vault.expected())
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["vault_count"] == 1
    assert vault.names() == ["rules"]


@pytest.mark.parametrize("script", CLIS)
def test_cli_refuses_a_missing_file_instead_of_loading_nothing(vault, script):
    vault.turn_on()
    out = vault.script(script, CLIS[script][0], "rules", "--file", str(vault.tmp / "nope.md"), *vault.expected())
    assert out.returncode == 1
    assert "nope.md" in json.loads(out.stdout)["error"]
    assert vault.names() == []


@pytest.mark.parametrize("script", CLIS)
def test_cli_refusals_under_scout_and_before_setup(vault, script):
    load = CLIS[script][0]
    out = vault.script(script, load, "a", "--content", "x", *vault.expected())
    assert out.returncode == 1 and "Governance is not active" in json.loads(out.stdout)["error"]
    assert not vault.created
    vault.turn_on("SCOUT")
    out = vault.script(script, load, "a", "--content", "x", *vault.expected())
    assert out.returncode == 1 and "SCOUT posture prohibits" in json.loads(out.stdout)["error"]
    assert vault.names() == []


def test_cli_clear(vault):
    vault.turn_on()
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    out = vault.script("vault.py", "clear", *vault.expected())
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["cleared"] == 1 and vault.names() == []


# ── The /vault command as written ─────────────────────────────

def documented_commands():
    text = (ROOT / "commands" / "vault.md").read_text(encoding="utf-8")
    return [block.strip() for block in re.findall(r"```bash\n(.*?)```", text, re.S)]


def fill(command, vault, document):
    snap = vault.store.read()
    for placeholder, value in (("[NAME]", "rules"), ("[CATEGORY]", "protocol"),
                               ("[PATH]", str(document)), ("[CONTENT]", "Short inline rule."),
                               ("[GENERATION]", str(snap.generation)), ("[STATE_HASH]", snap.state_hash)):
        command = command.replace(placeholder, value)
    assert not re.search(r"\[[A-Z_]+\]", command), command
    return command


def run_documented(vault, document, subcommand, flag=""):
    """The hook's verdict on a documented command, then the command itself."""
    matches = [c for c in documented_commands()
               if f' {subcommand}' in c.split("\n")[0] and flag in c]
    assert matches, (subcommand, flag)
    command = fill(matches[0], vault, document)
    verdict = vault.hook("Bash", {"command": command})
    out = subprocess.run(["bash", "-c", command], env=vault.env, text=True, capture_output=True, timeout=60)
    return verdict, out


def test_documented_commands_pass_the_hook_and_work(vault):
    vault.turn_on()
    document = vault.tmp / "rules.md"
    document.write_text("From a file.\n", encoding="utf-8")
    for subcommand, flag, names in (('vault_load "[NAME]"', "--file", ["rules"]),
                                    ('vault_load "[NAME]"', "--content", ["rules"]),
                                    ("vault_list", "", ["rules"]),
                                    ('vault_unload "[NAME]"', "", []),
                                    ('vault_load "[NAME]"', "--file", ["rules"]),
                                    ("clear", "", [])):
        verdict, out = run_documented(vault, document, subcommand, flag)
        assert verdict == ("allow", ""), (subcommand, flag, verdict)
        assert out.returncode == 0, out.stdout + out.stderr
        assert vault.names() == names, (subcommand, flag)


def test_hook_refuses_documented_vault_changes_under_scout(vault):
    vault.turn_on("SCOUT")
    document = vault.tmp / "rules.md"
    document.write_text("x", encoding="utf-8")
    for subcommand, flag in (('vault_load "[NAME]"', "--file"), ('vault_unload "[NAME]"', ""), ("clear", "")):
        command = next(c for c in documented_commands() if f" {subcommand}" in c.split("\n")[0] and flag in c)
        decision, reason = vault.hook("Bash", {"command": fill(command, vault, document)})
        assert decision == "deny" and "SCOUT" in reason, (subcommand, reason)
    for tool in ("vault_load", "vault_clear"):
        decision, reason = vault.hook(f"mcp__plugin_moses-governance_moses-governance__{tool}", {})
        assert decision == "deny" and "SCOUT" in reason


@pytest.mark.parametrize("tail", (
    " vault_list \\\\\nrm -rf /synthetic/x",          # escaped backslash, then a new command
    " vault_list # \\\nrm -rf /synthetic/x",          # a comment cannot be continued
    " vault_list \\\n  --state /x\nrm -rf /synthetic/x",
))
def test_line_continuation_cannot_hide_a_second_command(vault, tail):
    vault.turn_on("SCOUT")
    command = f"python3 {shlex.quote(str(ROOT / 'scripts' / 'governance.py'))}{tail}"
    assert vault.hook("Bash", {"command": command})[0] == "deny"


@pytest.mark.parametrize("script", ("scripts/governance.py", "scripts/vault.py",
                                    "moses-governance-mcp/governance/engine.py"))
def test_an_empty_file_argument_is_an_error_and_replaces_nothing(vault, script):
    vault.turn_on()
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    load = "load" if script.endswith("vault.py") else "vault_load"
    out = vault.run(str(ROOT / script), load, "doc", "--file", "", "--state", str(vault.state_file), *vault.expected())
    assert out.returncode != 0, out.stdout
    assert vault.store.read().state["vault_documents"] == [DOC]


# ── Clearing needs the confirmation the mode requires ─────────

MCP_PREFIX = "mcp__plugin_moses-governance_moses-governance__"


@pytest.mark.parametrize("mode", MODES)
def test_clearing_asks_like_any_destructive_action(vault, mode):
    vault.turn_on("DEFENSE", mode)
    rule = check_action_permitted("clear all vault documents", GovernanceState(mode=mode, posture="DEFENSE"))
    expected = "ask" if rule["conditions"] else "allow"
    # Which modes require confirmation is the evaluator's existing rule, not the vault's.
    if mode in ("High Security", "None (Unrestricted)"):
        assert expected == ("ask" if mode == "High Security" else "allow")
    script = ROOT / "scripts" / "vault.py"
    documented = fill(next(c for c in documented_commands() if " clear " in c.split("\n")[0]), vault, vault.tmp)
    for command in (documented, f'python3 "{script}" clear --expected-generation 0 --expected-hash x',
                    f'cd /tmp && python3 {script} clear --expected-generation 0 --expected-hash x'):
        decision = vault.hook("Bash", {"command": command})[0]
        # A shell command that does more than call the plugin's script is refused outright.
        assert decision == ("deny" if "&&" in command else expected), command
    assert vault.hook(MCP_PREFIX + "vault_clear", {})[0] == expected


def test_loading_and_unloading_ask_nothing_new(vault):
    vault.turn_on("DEFENSE", "High Security")
    script = ROOT / "scripts" / "vault.py"
    for command in (f'python3 "{script}" load clear --content "Plain."', f'python3 "{script}" unload clear'):
        assert vault.hook("Bash", {"command": command})[0] == "allow", command
    for tool in ("vault_load", "vault_list"):
        assert vault.hook(MCP_PREFIX + tool, {"name": "n", "content": "Plain."})[0] == "allow", tool


# ── The hook against bash itself ──────────────────────────────

# Records every command bash runs. PATH is empty, so nothing external runs.
ORACLE = """PATH=/nonexistent
set -T
trap 'printf "%s\\0" "$BASH_COMMAND" >&3' DEBUG
"""

# Ways one line can run into the next, as typed at the end of the first.
BREAKS = (" \\\n", "\\\n", "\t\\\n", " \\\\\n", " \\ \n", " \\\t\n", " \\\r\n", "\r\n", "\n",
          " \\\n\\\n", " \\\n \\\n", " \\\n --a \\\n")
# What can stand before that break.
BEFORE = ("", " # ", " #", " x#y", " '#'", ' "#"', " \\#", " '", ' "', " \\", " \\\\", " $'a'", " $'\\''",
          " <<E", " <<'E'", " '\\'' #", ' "\\"" #', ' "a\n" #', " 'a\n# ' ", " ;#", " `#`", " --state=#")
AFTER = ("--probe", "  --probe", "\t--probe", "probe", "--probe\nprobe", "--probe # x \\\nprobe",
         "E\nprobe", "--probe '\nprobe")


def bash_commands(command, cwd):
    read, write = os.pipe()
    try:
        subprocess.run(["bash", "--noprofile", "--norc", "-c",
                        f"exec 3>&{write}\n{ORACLE}{command}"], cwd=cwd, pass_fds=(write,),
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    finally:
        os.close(write)
    with os.fdopen(read, "rb") as stream:
        return [part for part in stream.read().split(b"\0") if part]


def test_the_oracle_sees_a_hidden_second_command(tmp_path):
    assert len(bash_commands("cat /dev/null # \\\n--probe", tmp_path)) == 2
    assert len(bash_commands("cat /dev/null \\\n--probe", tmp_path)) == 1


def test_hook_never_allows_what_bash_runs_as_more_than_one_command(tmp_path):
    from scripts.pre_tool_use import _tool_action
    heads = ("cat /dev/null", f'python3 "{ROOT}/scripts/governance.py" vault_list',
             'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" set_state')
    allowed, hidden = 0, []
    for head in heads:
        for before in BEFORE:
            for end in BREAKS:
                for after in AFTER:
                    command = head + before + end + after
                    if _tool_action("Bash", {"command": command})[0]:
                        continue  # refused or checked as a write
                    allowed += 1
                    if len(bash_commands(command, tmp_path)) > 1:
                        hidden.append(command)
    assert not hidden, f"{len(hidden)} allowed, e.g. {hidden[:5]!r}"
    assert allowed > 50  # honest continuations are still recognised


# ── Every spelling of a clear asks ────────────────────────────

@pytest.mark.parametrize("tail", (
    "vault.py \\\n  clear", "vault.py cle\\\nar", "vault.py -- clear", "vault.py -- -- clear",
    "vault.py cle''ar", "vault.py c\\lear", 'vault.py "cl"ear', "VAULT.py clear", "vault.py $'clear'",
    "vault.py $SUB", "vault.py {clear,}", "vault.py cle*", "vault.py >log clear", "vault.py 2>&1 clear",
    "vault.py 'clear", "vault.py${IFS}clear",
))
def test_every_spelling_of_a_clear_asks(vault, tail):
    vault.turn_on("DEFENSE", "High Security")
    command = f"python3 scripts/{tail} --expected-generation 0 --expected-hash x"
    assert vault.hook("Bash", {"command": command})[0] == "ask", command


@pytest.mark.parametrize("inner", ("-- clear", "cle''ar"))
@pytest.mark.parametrize("wrapper", ("bash -c", "sh -lc", "eval"))
def test_a_clear_inside_another_shell_is_noticed(vault, wrapper, inner):
    from scripts.pre_tool_use import _clears_vault
    assert _clears_vault(f"{wrapper} {shlex.quote(f'python3 {ROOT}/scripts/vault.py {inner}')}")


@pytest.mark.parametrize("command", (
    'python3 "{script}" load n --content "Plain."', 'python3 "{script}" \\\n  load n --content "Plain."',
    'python3 "{script}" load n --content "Never run vault.py clear."',
    'python3 "{script}" load n --file "/tmp/about vault.py clear.md"',
    'python3 "{script}" -- unload n', 'python3 "{script}" list', 'python3 "{script}" list > out.txt',
    'python3 "{script}" context', 'python3 "{script}" categories', 'python3 "{script}" --help',
    'python3 "{script}" -h', 'python3 "{script}"', 'python3 "{script}"; echo done',
    'cat "{script}"', 'cat "{script}" notes.txt', 'head "{script}" notes.txt',
))
def test_other_vault_commands_are_not_treated_as_a_clear(command):
    from scripts.pre_tool_use import _tool_action
    action = _tool_action("Bash", {"command": command.format(script=ROOT / "scripts" / "vault.py")})[1]
    assert "(clear all vault documents)" not in action, action


@pytest.mark.parametrize("tail", (
    'load n --content "$(python3 {script} clear)"', 'load n --content x; python3 {script} -- clear',
    'load n --content x\npython3 {script} -- clear',
))
def test_a_load_does_not_hide_a_clear(tail):
    from scripts.pre_tool_use import _clears_vault
    script = ROOT / "scripts" / "vault.py"
    assert _clears_vault(f"python3 {script} " + tail.replace("{script}", str(script)))


def test_arguments_from_xargs_are_treated_as_a_clear():
    from scripts.pre_tool_use import _clears_vault
    assert _clears_vault(f"echo clear | xargs python3 {ROOT / 'scripts' / 'vault.py'}")


# ── A load needs text ─────────────────────────────────────────

LOADERS = ("scripts/governance.py", "scripts/vault.py", "moses-governance-mcp/governance/engine.py")
NO_TEXT = (None, ("--content", ""), ("--content", "  \n\t"), ("--file", "{empty}"), ("--file", "{blank}"))


def empty_files(vault):
    files = {"empty": vault.tmp / "empty.md", "blank": vault.tmp / "blank.md"}
    files["empty"].write_text("", encoding="utf-8")
    files["blank"].write_text(" \n\n", encoding="utf-8")
    return files


@pytest.mark.parametrize("source", NO_TEXT)
@pytest.mark.parametrize("script", LOADERS)
def test_cli_refuses_a_load_with_no_text(vault, script, source):
    load = "load" if script.endswith("vault.py") else "vault_load"
    arguments = [part.format(**empty_files(vault)) for part in source or ()]
    state = ["--state", str(vault.state_file)]

    def attempt(generation, digest):
        out = vault.run(str(ROOT / script), load, "doc", *arguments, *state,
                        "--expected-generation", generation, "--expected-hash", digest)
        assert out.returncode == 1, out.stdout + out.stderr
        assert "needs text" in json.loads(out.stdout)["error"]

    attempt("0", "0" * 64)
    assert not vault.created
    vault.turn_on()
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    before = vault.store.read()
    attempt(*vault.expected()[1::2])
    assert vault.store.read() == before


@pytest.mark.parametrize("content", ("", " \n\t"))
def test_mcp_refuses_a_load_with_no_text(vault, content):
    call = ("vault_load", {"name": "doc", "content": content, "expected_generation": 0,
                           "expected_hash": "0" * 64})
    (failed, text), = vault.mcp([call])
    assert failed and "needs text" in text
    assert not vault.created
    vault.turn_on()
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    before = vault.store.read()
    (failed, text), = vault.mcp([("vault_load", {**call[1], "expected_generation": "current"})])
    assert failed and "needs text" in text
    assert vault.store.read() == before


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("posture", ("DEFENSE", "OFFENSE"))
def test_clear_enforced_at_store_for_each_policy(vault, mode, posture):
    vault.turn_on(posture, mode)
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    before = vault.store.read()
    decision = check_action_permitted("clear all vault documents", GovernanceState(**before.state))
    if not decision["permitted"] or decision["conditions"]:
        with pytest.raises(GovernanceStoreError):
            commit(vault, "vault.clear", updates={"vault_documents": []})
        assert vault.store.read() == before
        with pytest.raises(GovernanceStoreError):
            commit(vault, "vault.clear", updates={"vault_documents": []}, operator_confirmed=True)
        assert vault.store.read() == before
    else:
        assert commit(vault, "vault.clear", updates={"vault_documents": []}).state["vault_documents"] == []


def test_high_security_clear_refused_through_cli_and_mcp(vault):
    vault.turn_on("DEFENSE", "High Security")
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    before = vault.store.read()
    out = vault.script("vault.py", "clear", *vault.expected())
    assert out.returncode == 1 and "trusted operator confirmation" in json.loads(out.stdout)["error"]
    (failed, text), = vault.mcp([("vault_clear", {"expected_generation": "current"})])
    assert failed and "trusted operator confirmation" in text
    assert vault.store.read() == before


def test_vault_operation_labels_cannot_disguise_bulk_clear(vault):
    vault.turn_on("DEFENSE", "High Security")
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    other = {**DOC, "name": "other"}
    commit(vault, "vault.load", updates={"vault_documents": [DOC, other]})
    before = vault.store.read()
    for op in ("vault.load", "cli.vault_load", "vault.unload", "cli.vault_unload", "other.operation"):
        with pytest.raises(GovernanceStoreError):
            commit(vault, op, updates={"vault_documents": []})
        assert vault.store.read() == before
    # A named unload remains permitted as before; do not broaden policy.
    assert commit(vault, "vault.unload", updates={"vault_documents": [DOC]}).state["vault_documents"] == [DOC]


def test_literal_git_staging_is_not_a_vault_clear(vault):
    vault.turn_on("DEFENSE", "High Security")
    from scripts.pre_tool_use import _clears_vault
    assert not _clears_vault("git add scripts/vault.py other.py")
    assert vault.hook("Bash", {"command": "git add scripts/vault.py other.py"})[0] == "allow"
    assert _clears_vault("git add scripts/vault.py other.py; python3 vault.py clear")


def test_aliased_cli_invocation_cannot_skip_store_policy(vault):
    vault.turn_on("DEFENSE", "High Security")
    commit(vault, "vault.load", updates={"vault_documents": [DOC]})
    before = vault.store.read()
    alias = vault.tmp / "fixture-alias.py"
    alias.symlink_to(ROOT / "scripts" / "vault.py")
    result = vault.run(str(alias), "clear", *vault.expected())
    assert result.returncode == 1
    assert "trusted operator confirmation" in json.loads(result.stdout)["error"]
    assert vault.store.read() == before


@pytest.mark.parametrize("doc", [{}, {**DOC, "name": " "}, {**DOC, "name": 42}, {**DOC, "content": " "}, {**DOC, "content": 42}, {**DOC, "category": []}])
@pytest.mark.parametrize("op", ("vault.load", "cli.vault_load"))
def test_invalid_documents_refused_at_store(vault, doc, op):
    vault.turn_on()
    before = vault.store.read()
    with pytest.raises(GovernanceStoreError):
        commit(vault, op, updates={"vault_documents": [doc]})
    assert vault.store.read() == before


def test_unknown_vault_write_does_not_activate_governance(vault):
    before = vault.store.read()
    assert not vault.created
    with pytest.raises(GovernanceStoreError, match="Only a vault operation"):
        commit(vault, "other.operation", updates={"vault_documents": [DOC]})
    assert not vault.created
    assert vault.store.read() == before
