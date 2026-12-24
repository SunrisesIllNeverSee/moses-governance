#!/usr/bin/env python3
"""Fail-closed policy adapter for supported Codex PreToolUse event payloads."""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "moses-governance-mcp"))

try:
    from governance.engine import GovernanceState, check_action_permitted  # noqa: E402
    from governance.store import GovernanceStore, GovernanceStoreError, is_marked_active  # noqa: E402
    from governance.audit import AuditLedger, default_ledger_path, prepare_ledger  # noqa: E402
    from governance.location import governance_home_as_named, missing_state_message  # noqa: E402
except Exception as _import_error:  # pragma: no cover - exercised only on broken installs
    # Never crash open: tell the shell wrapper to block (it allows only when
    # governance was never configured).
    print(f"MO§ES governance could not load ({type(_import_error).__name__}: {_import_error})", file=sys.stderr)
    raise SystemExit(3)


_GIT_BRANCH_LIST_FLAGS = {"--list", "-l", "-a", "--all", "-r", "--remotes", "-v", "-vv",
                          "--verbose", "--show-current", "--no-color", "--color"}

# sed scripts that only print or substitute to stdout. Anything else (w/W/e
# commands, s///w or s///e flags, in-place edits) is treated as a write.
_SED_PRINT = re.compile(r"^(?:\d+|\$)?(?:,(?:\d+|\$))?p$|^/[^/]*/p$|^\d+q$|^\$=$")
_SED_SUBST = re.compile(r"^s(.)(?:(?!\1).)*\1(?:(?!\1).)*\1[gpI0-9]*$")


def _sed_is_read_only(args: list[str]) -> bool:
    scripts: list[str] = []
    expect_script = False
    for arg in args:
        if expect_script:
            scripts.append(arg)
            expect_script = False
        elif arg in {"-e", "--expression"}:
            expect_script = True
        elif arg in {"-n", "--quiet", "--silent", "-E", "-r", "--regexp-extended"}:
            continue
        elif arg.startswith("-"):
            return False  # -i, -f, --in-place, and anything unrecognised
        elif not scripts:
            scripts.append(arg)
    if not scripts:
        return False
    for script in scripts:
        for part in (p.strip() for p in script.split(";")):
            if part and not (_SED_PRINT.match(part) or _SED_SUBST.match(part)):
                return False
    return True


# A line continued onto the next --option, as the slash commands write them. Any
# other backslash-newline is left alone, so the newline stays visible below and
# the command is not treated as a single one.
_CONTINUATION = re.compile(r"(?<=[ \t])\\\n(?=[ \t]*--[a-z])")


def _one_line(command: str, root: str) -> str:
    """Resolve the plugin-root variable and join continued option lines.

    A comment cannot be continued, and telling a comment from a quoted "#" means
    parsing the shell, so a command with any "#" is not joined."""
    joinable = "#" not in command
    command = command.replace("${CLAUDE_PLUGIN_ROOT}", root).replace("$CLAUDE_PLUGIN_ROOT", root)
    return _CONTINUATION.sub(" ", command) if joinable else command


# Clearing the vault removes every document. Saying so in the action lets the
# mode's existing rules for destructive actions apply to it.
_CLEARS_VAULT = " (clear all vault documents)"
_VAULT_CLEAR_COMMAND = re.compile(r"""\bvault\.py["']?\s+["']?clear\b""")
_VAULT_OTHER_SUBCOMMANDS = {"load", "unload", "list", "context", "categories", "-h", "--help"}


def _shell_words(text: str) -> list[str]:
    """Words and operators, with quotes and backslashes removed as bash would."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _is_operator(word: str, characters: str = "();<>|&") -> bool:
    return bool(word) and all(c in characters for c in word)


def _clears_vault(command: str) -> bool:
    """Whether a shell command may run `vault.py clear`. Detection only: it decides
    what to ask about, never what is allowed. In doubt it says yes."""
    joined = command.replace("\\\n", "")
    try:
        words = _shell_words(joined)
    except ValueError:
        return "vault.py" in re.sub(r"""["'\\]""", "", joined).lower()
    # Literal Git staging paths are data, not executable Python scripts.
    # Do not exempt shell composition, substitutions or arbitrary Git flags.
    if (len(words) >= 3 and words[:2] == ["git", "add"]
            and not re.search(r"[$`\n\r;|&<>]", joined)
            and all(w == "--" or (not w.startswith("-") and not _is_operator(w)) for w in words[2:])):
        return False
    # One plain load: its text and path are data, whatever they mention.
    if (len(words) > 2 and words[0] in {"python", "python3"} and os.path.basename(words[1]) == "vault.py"
            and words[2] == "load" and not re.search(r"[$`\n\r]", joined)
            and not any(_is_operator(w) for w in words)):
        return False
    if _VAULT_CLEAR_COMMAND.search(command) or _VAULT_CLEAR_COMMAND.search(joined):
        return True
    for index, word in enumerate(words):
        # A command inside a string, as in bash -c "..." or eval "...".
        before = words[index - 1] if index else ""
        if (before == "eval" or re.fullmatch(r"-[A-Za-z]*c", before)) and word != command and _clears_vault(word):
            return True
        lowered = word.lower()  # the file system may ignore case
        if re.search(r"vault\.py[$`]", lowered):
            return True
        if os.path.basename(lowered) != "vault.py":
            continue
        following = next((w for w in words[index + 1:] if w != "--"), None)
        # Nothing, or the end of this command: vault.py only prints its help,
        # unless xargs supplies the arguments.
        if (following is None or _is_operator(following, "();|&")) and "xargs" not in words:
            continue
        if following not in _VAULT_OTHER_SUBCOMMANDS:
            return True
    return False

_ASK_LOOSEN = "__ask_operator_loosen__"
_ASK_ARCHIVE = "__ask_operator_archive__"
_ASK_DEACTIVATE = "__ask_operator_deactivate__"


def _operator_flag(words: list[str]) -> bool:
    """Any spelling argparse could expand to --operator-confirmed."""
    for w in words:
        flag = w.split("=", 1)[0]
        if len(flag) > 2 and flag.startswith("--") and "--operator-confirmed".startswith(flag):
            return True
    return False


def _touches_plugin_files(command: str) -> bool:
    """Best effort: a shell command that names the plugin's own state, hooks or
    code, or the activation records in ~/.moses-governance. A plain call to one
    of the plugin's own scripts is not "touching" them. The backstop for what
    string matching misses is the activation record: missing state fails closed."""
    if not re.search(r"[;|&<>`\n]", command):
        try:
            words = shlex.split(command)
        except ValueError:
            words = []
        if len(words) >= 2 and words[0] in {"python", "python3"}:
            try:
                target = Path(os.path.expandvars(words[1])).expanduser().resolve()
            except (OSError, RuntimeError):
                target = None
            if target is not None and target.parent == (ROOT / "scripts").resolve():
                return False
    lowered = command.lower()
    return (str(ROOT).lower() in lowered or "moses-gov" in lowered
            or any(str(p).lower() in lowered for p in _governance_paths()[0])
            or "moses_governance_home" in lowered
            or "governance_state" in lowered or "audit_ledger" in lowered)
# This plugin's own MCP server, as Claude Code and other hosts name it.
_OWN_MCP_PREFIXES = ("mcp__plugin_moses-governance_moses-governance__", "mcp__moses-governance__",
                     "mcp__moses_governance__")
# Claude Code tools that read, plan, or delegate without changing anything themselves
# (a subagent's own tool calls are checked by this hook too).
_HOST_READ_ONLY = {"skill", "toolsearch", "agent", "task", "askuserquestion", "taskoutput", "taskget",
                   "tasklist", "bashoutput", "exitplanmode", "enterplanmode", "listmcpresourcestool",
                   "readmcpresourcetool", "ls", "multiread"}
_GIT_WRITE_FLAGS = ("-c", "--exec-path", "--config-env", "--output", "--ext-diff", "--textconv")
_RG_EXEC_FLAGS = ("--pre", "--hostname-bin", "--search-zip", "-z")


def _flag_used(words: list[str], flags: tuple[str, ...]) -> bool:
    return any(w == f or w.startswith(f + "=") or (f.startswith("--") and w.startswith(f)) for w in words for f in flags)
_PROTECTED = ("data", "hooks", "scripts", "moses-governance-mcp", ".claude-plugin",
              "plugin.json", "settings.json", "marketplace.json")
_FILE_TOOLS = {"write", "edit", "multiedit", "notebookedit", "apply_patch", "create", "delete", "move", "rename"}
# MCP file servers name their tools differently (write_file, edit-file, save_text_file...).
_MCP_FILE_VERB = re.compile(r"^(?:write|edit|create|delete|remove|move|rename|append|copy|save|patch|"
                            r"str_replace|mkdir|make_directory|overwrite|truncate|upload)(?:_|$)")


def _is_file_tool(name: str) -> bool:
    leaf = name.rsplit("__", 1)[-1].replace("-", "_")
    return name in _FILE_TOOLS or leaf in _FILE_TOOLS or (name.startswith("mcp__") and bool(_MCP_FILE_VERB.match(leaf)))


def _own_script(words: list[str], name: str, subcommands: set[str]) -> bool:
    """True only for this plugin's own script, never a same-named file elsewhere."""
    if len(words) < 3 or words[0] not in {"python", "python3"} or words[2] not in subcommands:
        return False
    try:
        target = Path(os.path.expandvars(words[1])).expanduser().resolve()
    except (OSError, RuntimeError):
        return False
    return target == (ROOT / "scripts" / name).resolve()


def _both(path: str | Path) -> list[Path]:
    """A path as named and as it resolves, so neither spelling gets past."""
    named = Path(os.path.abspath(os.path.expanduser(os.path.expandvars(str(path)))))
    try:
        return [named, named.resolve()]
    except (OSError, RuntimeError):
        return [named]


def _governance_paths() -> tuple[list[Path], list[Path]]:
    """(folders and files that hold governance records, ledgers whose rotated
    segments sit beside them), each as named and as resolved."""
    home = governance_home_as_named()
    named: list = [home]
    folders: list = [home / "data"]
    ledgers: list = []
    data_dir = os.environ.get("MOSES_GOVERNANCE_DATA_DIR")
    if data_dir:
        named.append(data_dir)
        folders.append(data_dir)
    state = os.environ.get("MOSES_GOVERNANCE_STATE_FILE")
    states = [state] if state else []
    audit_file = os.environ.get("MOSES_GOVERNANCE_AUDIT_FILE")
    if audit_file:
        ledgers.append(audit_file)
    states += [Path(os.path.expanduser(os.path.expandvars(str(f)))) / "governance_state.json" for f in folders]
    for item in states:
        database = f"{item}.sqlite3"
        named += [item, database, f"{database}-wal", f"{database}-shm"]
        # A linked database keeps its write-ahead files beside the target.
        real = os.path.realpath(os.path.expanduser(os.path.expandvars(database)))
        named += [f"{real}-wal", f"{real}-shm"]
    named += folders
    for folder in folders:  # linked ledgers, segments, constitution, proposals
        root = Path(os.path.expanduser(os.path.expandvars(str(folder))))
        for current, directories, files in os.walk(root):
            named += [os.path.join(current, n) for n in directories + files
                      if os.path.islink(os.path.join(current, n))]
    for ledger in ledgers:
        named += [ledger, f"{ledger}.lock", f"{ledger}.format"]
    return ([p for item in named for p in _both(item)], [p for item in ledgers for p in _both(item)])


def _protected_bases() -> list[Path]:
    bases = [(ROOT / rel).resolve() for rel in _PROTECTED]
    configured = os.environ.get("MOSES_GOVERNANCE_STATE_FILE")
    if configured:
        bases += [p.parent for p in _both(configured)]
    return bases + _governance_paths()[0]


_PATH_KEYS = {"file_path", "path", "notebook_path", "target", "destination", "source", "filename", "paths",
              "sources", "files", "old_path", "new_path", "src", "dst", "from", "to", "directory", "dir",
              "folder", "edits", "entries", "file"}


def _path_strings(value, under_path_key: bool = False):
    """Every string under a path-like key, looking inside nested lists and dicts."""
    if isinstance(value, str):
        if under_path_key and value:
            yield value
    elif isinstance(value, list):
        for item in value:
            yield from _path_strings(item, under_path_key)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _path_strings(item, under_path_key or key in _PATH_KEYS)


def _protected_path(tool_input: dict) -> str:
    """Return the governance-owned local path a tool would touch, or ''.

    Only absolute (or ~) paths are checked: relative paths in MCP tools usually
    belong to a remote repository, not to this machine's plugin folder."""
    bases = _protected_bases()
    ledgers = _governance_paths()[1]
    for value in _path_strings(tool_input):
        if not (value.startswith("/") or value.startswith("~") or value.startswith("$")):
            continue
        for target in _both(value):
            if any(target == base or base in target.parents for base in bases):
                return value
            if any(target.parent == ledger.parent and target.name.startswith(ledger.stem + ".")
                   for ledger in ledgers):
                return value
    return ""


def _tool_action(tool_name: str, tool_input: dict) -> tuple[bool, str]:
    name = tool_name.lower()
    read_only = {"read", "search", "glob", "grep", "list", "web_search", "web_fetch",
                 "webfetch", "websearch", "notebookread", "todowrite",
                 "govern_check_action", "govern_get_status", "govern_assemble_context",
                 "vault_list", "audit_verify", "audit_recent", "audit_hash_session",
                 "meta_list_proposals", "meta_constitution_status"}
    leaf = name.rsplit("__", 1)[-1]
    own_server = name.startswith(_OWN_MCP_PREFIXES)
    if name in read_only or name in _HOST_READ_ONLY or (own_server and leaf in read_only):
        return False, ""
    if own_server and leaf in {"govern_set_mode", "govern_set_posture", "govern_set_role"}:
        # Governance configuration is the control-plane recovery path. Its
        # handler still requires a fresh generation/hash and verified store.
        return False, ""
    if name == "bash":
        command = str(tool_input.get("command", ""))
        # The plugin's own commands are written as "${CLAUDE_PLUGIN_ROOT}/scripts/...",
        # often across continuation lines. Resolve exactly that variable (nothing
        # else) before looking for shell metacharacters.
        root = str(ROOT)
        command = _one_line(command, root)
        # Classify by what the command does, not by where the plugin is installed:
        # an install path such as /private/tmp/... or ~/send/... must not trip the
        # keyword rules (e.g. "private" -> sensitive data), so show the variable form.
        shown = command.replace(root, "${CLAUDE_PLUGIN_ROOT}")
        if _clears_vault(command):
            shown += _CLEARS_VAULT
        if re.search(r"[;|&<>`$\n]", command):
            return True, f"write/update governance state via shell action: {shown}"
        try:
            words = shlex.split(command)
        except ValueError:
            words = []
        safe_commands = {"pwd", "ls", "cat", "head", "tail"}
        if words and words[0] in safe_commands:
            return False, ""
        # rg --pre / --pre-glob run an arbitrary program on every file.
        if words and words[0] == "rg" and not _flag_used(words[1:], _RG_EXEC_FLAGS):
            return False, ""
        # Accept only harmless git -C <path> prefixes before known read commands.
        # Do not widen the allowlist for arbitrary git global options.
        git_words = words[:]
        while len(git_words) >= 3 and git_words[:2] == ["git", "-C"]:
            git_words = ["git", *git_words[3:]]
        if len(git_words) >= 2 and git_words[0] == "git" and git_words[1] in {"status", "diff", "log", "show", "rev-parse"}:
            if not _flag_used(words[1:], _GIT_WRITE_FLAGS):
                return False, ""
        # git branch is read-only only when listing (no -D/-m/-c/new name).
        if len(words) >= 2 and words[0] == "git" and words[1] == "branch":
            if all(arg in _GIT_BRANCH_LIST_FLAGS for arg in words[2:]):
                return False, ""
        if words and words[0] == "sed" and _sed_is_read_only(words[1:]):
            return False, ""
        if words and words[0] == "find" and not any(arg in {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"} for arg in words[1:]):
            return False, ""
        if _own_script(words, "governance_store.py", {"deactivate"}):
            return True, _ASK_DEACTIVATE
        if _own_script(words, "governance_store.py", {"status", "verify"}) and not _flag_used(words, ("--state",)):
            return False, ""
        if _own_script(words, "governance.py", {"set_state"}):
            if _operator_flag(words):
                return True, _ASK_LOOSEN
            return False, ""
        if _own_script(words, "audit.py", {"archive"}):
            return True, _ASK_ARCHIVE
        if _own_script(words, "audit.py", {"verify", "recent"}) and not _flag_used(words, ("--ledger",)):
            return False, ""
        if (_own_script(words, "governance.py", {"vault_list", "list_modes", "translate_mode"}) or
                _own_script(words, "vault.py", {"list"})) and not _flag_used(words, ("--state",)):
            return False, ""
        return True, f"write/update governance state via shell action: {shown}"
    if _is_file_tool(name):
        # Judge file tools by what they do, not by the words in the file: content
        # such as "requests.get(url)" must not trip keyword rules.
        leaf = name.rsplit("__", 1)[-1]
        verb = "delete" if leaf.startswith(("delete", "remove")) else "write/update"
        return True, f"{verb} a file via {tool_name}"
    if own_server and leaf == "vault_clear":
        return True, f"write/update governance state via {tool_name}{_CLEARS_VAULT}"
    writes = {"bash", "apply_patch", "edit", "write", "create", "delete", "move", "rename"}
    if name in writes or name.startswith("mcp__"):
        return True, f"write/update governance state via {json.dumps({'tool_name': tool_name, 'tool_input': tool_input}, ensure_ascii=False)}"
    return True, f"write/update governance state via {json.dumps({'tool_name': tool_name, 'tool_input': tool_input}, ensure_ascii=False)}"


def _decide(decision: str, reason: str) -> int:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}))
    return 0


def main() -> int:
    raw = sys.stdin.read()
    try:
        event = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return _decide("deny", "Malformed hook event; protected action could not be classified.")
    if not isinstance(event, dict):
        return _decide("deny", "Malformed hook event; protected action could not be classified.")
    if event:
        tool_name = event.get("tool_name") or event.get("toolName") or ""
        tool_input = event.get("tool_input", event.get("toolInput", {}))
        if not tool_name:
            return _decide("deny", "Hook event has no tool name; action could not be classified.")
    else:
        # Legacy hosts pass the Bash command in the environment instead of stdin.
        tool_name = os.environ.get("CLAUDE_TOOL_NAME", "")
        tool_input = {}
        if os.environ.get("CLAUDE_TOOL_INPUT"):
            tool_name, tool_input = tool_name or "Bash", {"command": os.environ["CLAUDE_TOOL_INPUT"]}
        if not tool_name:
            return _decide("deny", "Empty hook event; action could not be classified.")
    if not isinstance(tool_input, dict):
        return _decide("deny", "Hook event tool_input is not an object; action could not be classified.")
    name = str(tool_name).lower()
    if name == "bash" and not (isinstance(tool_input.get("command"), str) and tool_input["command"].strip()):
        return _decide("deny", "Bash event carried no command.")
    if _is_file_tool(name) or (name.startswith("mcp__") and not name.startswith(_OWN_MCP_PREFIXES)):
        protected = _protected_path(tool_input)
        if protected:
            return _decide("deny", f"{tool_name} on MO§ES governance's own files is not allowed: {protected}")

    is_write, action = _tool_action(str(tool_name), tool_input)
    if not is_write:
        return 0
    if action == _ASK_DEACTIVATE:
        return _decide("ask", "MO§ES governance: this turns governance off for this install. "
                              "Approve only if you (the operator) asked for it.")
    if action == _ASK_ARCHIVE:
        return _decide("ask", "MO§ES governance: this archives the audit ledger and starts a new chain. "
                              "Approve only if you (the operator) asked for it.")
    if action == _ASK_LOOSEN:
        return _decide("ask", "MO§ES governance: this loosens the mode, posture or role. "
                              "Approve only if you (the operator) asked for it.")

    try:
        store = GovernanceStore()
        if not store.db_path.exists() and not store.state_path.exists():
            if is_marked_active(store.state_path):
                return _decide("deny", missing_state_message())
            unlocated = store.writes_blocked_reason()
            if unlocated:
                return _decide("deny", unlocated)
            # Governance is opt-in: until /govern is run, nothing is enforced.
            print("MO§ES governance is not active yet. Run /govern <mode> to turn it on.", file=sys.stderr)
            return 0
        if name == "bash" and _touches_plugin_files(_one_line(str(tool_input.get("command", "")), str(ROOT))):
            return _decide("deny", "Shell commands may not touch MO§ES governance's own state, hooks or code. "
                                   "Use the /govern, /posture, /role and /audit commands.")
        snapshot = store.read()
        ledger_path = default_ledger_path()
        prepare_ledger(ledger_path)
        audit = AuditLedger(ledger_path).verify_integrity()
        if not audit.get("valid"):
            raise GovernanceStoreError(f"Audit ledger verification failed: {audit.get('reason', 'unknown error')}")
        decision = check_action_permitted(action, GovernanceState(**snapshot.state))
    except Exception as exc:
        return _decide("deny", f"Governance state could not be verified; protected write blocked "
                               f"({type(exc).__name__}: {exc}). If the audit ledger is damaged, the operator can run "
                               f"/audit archive to move it aside and start a new chain.")

    if not decision.get("permitted", False):
        return _decide("deny", decision.get("reason") or "Action blocked by governance policy.")
    if decision.get("conditions"):
        # Permitted only with conditions (e.g. "explicit operator confirmation
        # before destructive actions"): the operator decides, never a silent allow.
        return _decide("ask", "MO§ES governance: " + "; ".join(str(c) for c in decision["conditions"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
