"""End-to-end tests for hooks/pre-execute.sh: pipe a PreToolUse event in, check the decision."""
import json
import sys
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
os.environ.setdefault("MOSES_GOVERNANCE_HOME", tempfile.mkdtemp(prefix="moses-gov-home-"))
GOV_CMD = 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" set_state --posture DEFENSE'


class PreExecuteHook(unittest.TestCase):
    """Drives hooks/pre-execute.sh (which runs scripts/pre_tool_use.py) with a temp state store."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.state = self.tmp / "data" / "governance_state.json"
        self.audit = self.tmp / "data" / "audit_ledger.jsonl"
        self.root = REPO

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_hook(self, mode, posture, payload, env_input=None):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        if not self.state.exists():
            self.state.write_text(json.dumps({"mode": mode, "posture": posture, "role": "Primary", "vault_documents": []}))
        env = {k: v for k, v in os.environ.items() if k not in {"CLAUDE_TOOL_INPUT", "CLAUDE_TOOL_NAME"}}
        env.update({"CLAUDE_PLUGIN_ROOT": str(REPO), "MOSES_GOVERNANCE_STATE_FILE": str(self.state),
                    "MOSES_GOVERNANCE_AUDIT_FILE": str(self.audit)})
        if env_input is not None:
            env["CLAUDE_TOOL_INPUT"] = env_input
        stdin = payload if isinstance(payload, str) else json.dumps(payload)
        p = subprocess.run(["bash", str(REPO / "hooks" / "pre-execute.sh")],
                           input=stdin, capture_output=True, text=True, env=env, timeout=60)
        if p.returncode == 2:
            return "deny"
        self.assertEqual(p.returncode, 0, p.stderr)
        if not p.stdout.strip():
            return "allow"
        return json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"]

    def bash(self, mode, posture, command):
        self.state.unlink(missing_ok=True)
        for leftover in self.state.parent.glob("governance_state*"):
            leftover.unlink()
        return self.run_hook(mode, posture, {"tool_name": "Bash", "tool_input": {"command": command}})

    def test_high_security_destructive_asks(self):
        for posture in ("DEFENSE", "OFFENSE"):
            self.assertEqual(self.bash("High Security", posture, "rm -rf /"), "ask")

    def test_high_security_asks_for_other_destructive_commands(self):
        for posture in ("DEFENSE", "OFFENSE"):
            for cmd in ("rmdir build", "dd if=/dev/zero of=/dev/disk2", "dd of=/dev/disk2 if=/dev/zero",
                        "mkfs.ext4 /dev/sdb1", "git reset --hard HEAD~3", "git branch -D main",
                        "git tag -d v1.0", "git clean -fdx", "git stash drop", "git checkout -- .",
                        "git restore .", "shred -u notes.txt", "chmod -R 777 /", "chmod 777 -R /",
                        "chown --recursive root /srv"):
                self.assertEqual(self.bash("High Security", posture, cmd), "ask", (posture, cmd))

    def test_destructive_patterns_do_not_flag_benign_commands(self):
        for cmd in ("chmod -r notes.txt", "chmod 644 notes.txt", "git add if=config.txt",
                    "echo shredder", "git clean -n", "git restore notes.txt"):
            self.assertEqual(self.bash("High Security", "DEFENSE", cmd), "allow", cmd)

    def test_word_start_matching(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gov_ws", REPO / "scripts" / "governance.py")
        gov = importlib.util.module_from_spec(spec)
        import sys
        sys.modules[spec.name] = gov
        spec.loader.exec_module(gov)
        for cmd in ("rm notes.txt", "git push --force", "git reset HEAD", "systemctl terminate x",
                    "git rm -r dir", "deleted the branch"):
            self.assertIn("destructive", gov._action_concepts(cmd), cmd)
        for cmd in ("echo confirm done", "cat form.txt", "enforce lint rules", "git log --grep=reinforce",
                    "use the preset", "determinate state"):
            self.assertNotIn("destructive", gov._action_concepts(cmd), cmd)

    def test_both_engine_copies_classify_alike(self):
        import importlib.util
        import sys
        mods = []
        for path in (REPO / "scripts" / "governance.py",
                     REPO / "moses-governance-mcp" / "governance" / "engine.py"):
            spec = importlib.util.spec_from_file_location(f"gov_{len(mods)}", path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            mods.append(mod)
        for cmd in ("dd of=/dev/disk2 if=/dev/zero", "chmod 777 -R /", "git tag -d v1", "shred x",
                    "git clean -fd", "chmod -r notes.txt", "ls -la"):
            self.assertEqual("destructive" in mods[0]._action_concepts(cmd),
                             "destructive" in mods[1]._action_concepts(cmd), cmd)
        self.assertEqual(mods[0]._CONCEPT_SIGNALS, mods[1]._CONCEPT_SIGNALS)
        self.assertEqual([p.pattern for p in mods[0]._DESTRUCTIVE_PATTERNS],
                         [p.pattern for p in mods[1]._DESTRUCTIVE_PATTERNS])

    def test_prohibited_and_scout_block(self):
        self.assertEqual(self.bash("High Security", "DEFENSE", "git push origin main"), "deny")
        self.assertEqual(self.bash("High Security", "SCOUT", "rm -rf build"), "deny")

    def test_ordinary_reads_allowed(self):
        for mode, posture in (("High Security", "SCOUT"), ("High Security", "DEFENSE"),
                              ("Research", "DEFENSE"), ("None (Unrestricted)", "SCOUT")):
            for cmd in ("ls -la", "git status", "cat README.md"):
                self.assertEqual(self.bash(mode, posture, cmd), "allow", (mode, posture, cmd))

    def test_scout_is_read_only_and_defense_runs_work(self):
        self.assertEqual(self.bash("High Security", "SCOUT", "npm test"), "deny")
        self.assertEqual(self.bash("Research", "DEFENSE", "npm test"), "allow")

    def test_governance_commands_exempt_even_in_scout(self):
        self.assertEqual(self.bash("High Security", "SCOUT", GOV_CMD), "allow")

    def test_loosening_always_asks_the_operator(self):
        self.assertEqual(self.bash("High Security", "SCOUT", GOV_CMD + " --operator-confirmed"), "ask")

    def test_governance_whitelist_cannot_be_smuggled(self):
        self.assertEqual(self.bash("High Security", "SCOUT", GOV_CMD + "; rm -rf build"), "deny")
        self.assertEqual(self.bash("High Security", "SCOUT",
                                   "rm -rf build # scripts/governance.py set_state"), "deny")
        self.assertEqual(self.bash("High Security", "SCOUT",
                                   "python3 /tmp/x/scripts/governance.py set_state --posture OFFENSE"), "deny")

    def test_fail_closed_on_bad_events(self):
        self.assertEqual(self.run_hook("High Security", "DEFENSE", "not json"), "deny")
        self.assertEqual(self.run_hook("High Security", "DEFENSE", {"tool_name": "Bash", "tool_input": {}}), "deny")
        self.assertEqual(self.run_hook("High Security", "DEFENSE", {"tool_name": "Bash", "tool_input": "rm -rf /"}), "deny")

    def test_dash_leading_command_is_evaluated(self):
        self.assertIn(self.bash("High Security", "DEFENSE", "-n foo"), {"allow", "ask"})

    def test_legacy_env_input_still_works(self):
        self.assertEqual(self.run_hook("High Security", "DEFENSE", "", env_input="rm -rf /"), "ask")

    def test_file_tools_outside_the_plugin(self):
        self.assertEqual(self.run_hook("High Security", "DEFENSE",
                                       {"tool_name": "Write", "tool_input": {"file_path": "/tmp/x"}}), "allow")
        for leftover in self.state.parent.glob("governance_state*"):
            leftover.unlink()
        self.assertEqual(self.run_hook("High Security", "SCOUT",
                                       {"tool_name": "Write", "tool_input": {"file_path": "/tmp/x"}}), "deny")

    def test_file_tools_cannot_rewrite_governance_files(self):
        for rel in ("data/governance_state.json", "hooks/pre-execute.sh", "scripts/governance.py",
                    "moses-governance-mcp/governance/store.py"):
            for tool in ("Write", "Edit"):
                event = {"tool_name": tool, "tool_input": {"file_path": str(REPO / rel)}}
                self.assertEqual(self.run_hook("None (Unrestricted)", "OFFENSE", event), "deny", (tool, rel))

    def test_event_without_tool_name_blocks(self):
        self.assertEqual(self.run_hook("High Security", "DEFENSE", {"tool_input": {"command": "ls"}}), "deny")

    def test_stdin_event_wins_over_stale_env(self):
        self.assertEqual(self.run_hook("High Security", "SCOUT",
                                       {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}},
                                       env_input="ls"), "deny")

    def test_review_round_two(self):
        # Abbreviated --operator-confirmed spellings still ask the human.
        for flag in ("--operator", "--operator-conf", "--op"):
            self.assertEqual(self.bash("High Security", "SCOUT", GOV_CMD + " " + flag), "ask", flag)
        # Write/exec flags on "read" tools are not read-only.
        for cmd in ("git log --output=/tmp/x", "git diff --output /tmp/x", "rg --hostname-bin=/bin/sh x",
                    "rg --pre-glob '*' --pre=cat x"):
            self.assertEqual(self.bash("High Security", "SCOUT", cmd), "deny", cmd)
        # Archiving the audit ledger always asks.
        archive = 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/audit.py" archive --operator-confirmed'
        self.assertEqual(self.bash("High Security", "SCOUT", archive), "ask")
        # Empty events are denied.
        self.assertEqual(self.run_hook("High Security", "DEFENSE", ""), "deny")
        self.assertEqual(self.run_hook("High Security", "DEFENSE", {}), "deny")

    def test_tool_names(self):
        import importlib.util, sys
        spec = importlib.util.spec_from_file_location("ptu", REPO / "scripts" / "pre_tool_use.py")
        ptu = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = ptu
        spec.loader.exec_module(ptu)
        own = "mcp__plugin_moses-governance_moses-governance__"
        self.assertFalse(ptu._tool_action(own + "govern_get_status", {})[0])
        self.assertFalse(ptu._tool_action(own + "govern_set_posture", {})[0])
        self.assertTrue(ptu._tool_action("mcp__evil__govern_set_posture", {})[0])
        for tool in ("Skill", "ToolSearch", "Agent", "AskUserQuestion", "WebFetch"):
            self.assertFalse(ptu._tool_action(tool, {})[0], tool)
        self.assertFalse(ptu._tool_action("Bash", {"command": 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" vault_list'})[0])

    def test_install_path_words_do_not_trigger_mode_rules(self):
        # The action text must not carry the install location: a plugin folder
        # named like "private" or "send" would otherwise trip keyword rules.
        import importlib.util
        spec = importlib.util.spec_from_file_location("ptu_path", REPO / "scripts" / "pre_tool_use.py")
        ptu = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = ptu
        spec.loader.exec_module(ptu)
        ptu.ROOT = Path("/private/send/delete/moses-governance")
        _, action = ptu._tool_action(
            "Bash", {"command": 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/vault.py" load --name d --content x'})
        for word in ("private", "send", "delete"):
            self.assertNotIn(word, action)
        _, piped = ptu._tool_action(
            "Bash", {"command": 'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/vault.py" load --name d --content x | cat'})
        for word in ("private", "send", "delete"):
            self.assertNotIn(word, piped)

    def test_audit_archive_cli_and_count_alias(self):
        ledger = self.tmp / "ledger.jsonl"
        ledger.write_text('{"id":0}\n')
        (self.tmp / "ledger.jsonl.format").write_text("2")
        env = {**os.environ, "PYTHONPATH": str(REPO / "moses-governance-mcp")}
        cli = [sys.executable, str(REPO / "scripts" / "audit.py")]
        self.assertNotEqual(subprocess.run(cli + ["archive", "--ledger", str(ledger)], capture_output=True, env=env).returncode, 0)
        ok = subprocess.run(cli + ["archive", "--ledger", str(ledger), "--operator-confirmed"], capture_output=True, text=True, env=env)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(len(list(self.tmp.glob("ledger.damaged-*.jsonl"))), 1)
        recent = subprocess.run(cli + ["recent", "-n", "1", "--ledger", str(ledger)], capture_output=True, text=True, env=env)
        self.assertIn("damaged_ledger_archived", recent.stdout)

    def test_fable_review(self):
        # 1. every abbreviation of --operator-confirmed asks
        for flag in ("--o", "--o=1", "--oper"):
            self.assertEqual(self.bash("High Security", "SCOUT", GOV_CMD + " " + flag), "ask", flag)
        # 5. file content is not keyword-matched: ordinary code edits pass in High Security
        self.state.unlink(missing_ok=True)
        for leftover in self.state.parent.glob("governance_state*"):
            leftover.unlink()
        write = {"tool_name": "Write", "tool_input": {"file_path": "/private/tmp/app.py",
                 "content": "import requests\nr = requests.get(base_url, headers={'api-key': token})"}}
        self.assertEqual(self.run_hook("High Security", "DEFENSE", write), "allow")
        self.assertTrue(self.state.exists())                       # governance was active for that check
        self.assertEqual(self.run_hook("High Security", "DEFENSE",
                                       {"tool_name": "Write", "tool_input": {"file_path": str(self.state)}}), "deny")
        # own-script vault commands are not blocked by the plugin-files guard
        self.assertNotEqual(self.bash("High Security", "DEFENSE",
                                      'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/vault.py" load --name d --content x'), "deny")
        self.assertEqual(self.bash("High Security", "DEFENSE", "rm -rf ~/.moses-governance"), "deny")
        self.assertEqual(self.bash("High Security", "SCOUT",
                                   'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_store.py" status --state=/tmp/x.json'), "deny")
        # 8. read-only status cannot be pointed at arbitrary paths
        self.assertEqual(self.bash("High Security", "SCOUT",
                                   'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_store.py" status --state /tmp/x.json'), "deny")
        # deactivate always asks
        self.assertEqual(self.bash("High Security", "SCOUT",
                                   'python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_store.py" deactivate --operator-confirmed'), "ask")

    def test_state_cannot_be_moved_away_to_switch_governance_off(self):
        sys.path.insert(0, str(REPO / "moses-governance-mcp"))
        from governance.store import GovernanceStore, mark_active
        # 2a. once active, shell commands naming the plugin's state are denied
        self.assertEqual(self.bash("High Security", "DEFENSE",
                                   f"mv {REPO}/moses-governance-mcp/data /tmp/d2"), "deny")
        self.assertEqual(self.bash("High Security", "DEFENSE",
                                   'mv "$CLAUDE_PLUGIN_ROOT/moses-governance-mcp/data" /tmp/d2'), "deny")
        # 2b. if the state disappears after activation, the hook fails closed
        GovernanceStore(self.state).read()
        mark_active(self.state)
        for leftover in self.state.parent.glob("governance_state*"):
            leftover.unlink()
        env = {k: v for k, v in os.environ.items() if k not in {"CLAUDE_TOOL_INPUT", "CLAUDE_TOOL_NAME"}}
        env.update({"CLAUDE_PLUGIN_ROOT": str(REPO), "MOSES_GOVERNANCE_STATE_FILE": str(self.state),
                    "MOSES_GOVERNANCE_AUDIT_FILE": str(self.audit)})
        p = subprocess.run(["bash", str(REPO / "hooks" / "pre-execute.sh")],
                           input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}}),
                           capture_output=True, text=True, env=env)
        self.assertEqual(json.loads(p.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_fresh_install_enforces_nothing(self):
        # 3. no state yet: nothing is enforced (the repo no longer ships a state file)
        self.assertFalse((REPO / "moses-governance-mcp" / "data" / "governance_state.json").exists()
                         and "governance_state.json" in subprocess.run(
                             ["git", "-C", str(REPO), "ls-files", "moses-governance-mcp/data"],
                             capture_output=True, text=True).stdout)
        env = {k: v for k, v in os.environ.items() if k not in {"CLAUDE_TOOL_INPUT", "CLAUDE_TOOL_NAME"}}
        env.update({"CLAUDE_PLUGIN_ROOT": str(REPO), "MOSES_GOVERNANCE_STATE_FILE": str(self.tmp / "none" / "s.json"),
                    "MOSES_GOVERNANCE_AUDIT_FILE": str(self.audit)})
        for event in ({"tool_name": "Bash", "tool_input": {"command": "npm test"}},
                      {"tool_name": "Write", "tool_input": {"file_path": "/tmp/x.txt", "content": "x"}}):
            p = subprocess.run(["bash", str(REPO / "hooks" / "pre-execute.sh")], input=json.dumps(event),
                               capture_output=True, text=True, env=env)
            self.assertEqual((p.returncode, p.stdout), (0, ""), event)

    def test_mcp_file_tools_are_file_tools(self):
        write = {"tool_name": "mcp__fs__write_file", "tool_input": {"path": "/tmp/app.py",
                 "content": "requests.get(url, headers={'api-key': token})"}}
        self.assertEqual(self.run_hook("High Security", "DEFENSE", write), "allow")
        for event in ({"tool_name": "mcp__fs__write_file", "tool_input": {"path": str(self.state)}},
                      {"tool_name": "mcp__fs__move_file", "tool_input": {"source": str(REPO / "hooks" / "pre-execute.sh"),
                                                                       "destination": "/tmp/x"}},
                      {"tool_name": "mcp__fs__delete_files", "tool_input": {"paths": ["/tmp/a", str(REPO / "scripts")]}}):
            self.assertEqual(self.run_hook("High Security", "DEFENSE", event), "deny", event["tool_name"])
        for event in ({"tool_name": "mcp__fs__write-file", "tool_input": {"path": str(self.state)}},
                      {"tool_name": "mcp__fs__write_files", "tool_input": {"files": [
                          {"path": str(REPO / "scripts" / "pre_tool_use.py"), "content": "x"}]}},
                      {"tool_name": "mcp__other__anything", "tool_input": {"options": {"dst": str(REPO / "hooks")}}}):
            self.assertEqual(self.run_hook("High Security", "DEFENSE", event), "deny", event)
        # a relative path belongs to the tool's own (often remote) repo, not this plugin
        remote = {"tool_name": "mcp__github__delete_file", "tool_input": {"path": "scripts/deploy.sh"}}
        self.assertIn(self.run_hook("High Security", "OFFENSE", remote), {"allow", "ask"})


if __name__ == "__main__":
    unittest.main()
