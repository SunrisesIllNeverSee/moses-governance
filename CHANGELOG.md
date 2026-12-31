# Changelog

All notable changes to the MO§ES™ Governance plugin will be documented in this file.

Format based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), versioned per [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.2.5] - 2026-12-22

### Security
- Enforce the policy for clearing all vault documents inside the transactional store, independently of shell command parsing. When the policy requires trusted operator confirmation, fail closed until an authenticated approval provider exists; no agent-supplied flag can authorize it. Explicit named load/unload still follow the existing policy. Vault mutations cannot disguise a bulk clear as a different operation.
- Do not misclassify literal Git staging paths as a vault clear; shell composition and plugin-file protections remain unchanged.

## [1.2.4] - 2026-12-22

### Fixed
- Vault changes work again: load through the MCP tool `vault_load`, `governance.py vault_load` and `vault.py load`; unload through `governance.py vault_unload` and `vault.py unload`; clear through the MCP tool `vault_clear` and `vault.py clear`. Each was refused with "Operation ... is resource-only." Vault operations can change only the vault documents: never mode, posture or role. SCOUT still refuses them.
- A vault change on a fresh install is refused without creating a store, so it no longer switches on the SCOUT default before `/govern`.
- `--file` with an empty path or one that cannot be read is an error. It used to store an empty document.
- A load with no text is refused: neither a file nor content, blank content, or an empty file, through the command-line scripts and the MCP tool `vault_load`. It used to store an empty document, replacing one of the same name.
- `vault.py unload` of an unknown name exits 1.
- The command-line scripts report a refused or stale vault change as `{"error": ...}` instead of a traceback.
- The hook no longer refuses the `/vault load` command as written over several lines. A backslash-newline now joins only a following `--option`, and nothing is joined in a command containing `#`, so it can no longer hide a second command.
- Clearing the vault, through `vault.py clear` or `vault_clear`, now asks for confirmation wherever the mode already requires it for destructive actions. The hook reads the command as words, so quoting, a backslash, `--` or a continued line do not skip the question; it also asks when it cannot tell which `vault.py` subcommand will run.
- `/vault` describes what works: a load needs a file or text, `clear` is documented, and loaded documents reach the model through `govern_assemble_context`, not through every prompt.

## [1.2.3] - 2026-12-22

### Fixed
- Updating the plugin no longer resets governance. State, audit ledger and proposals now live in one folder outside the versioned plugin, `${MOSES_GOVERNANCE_HOME:-~/.moses-governance}/data`, used by the hooks, the command-line scripts and the MCP server.
- The MCP server starts when the plugin is installed (from any folder) and when this repository is opened as a project.
- The plugin manifest no longer lists `hooks/hooks.json`, which Claude Code loads by itself (some versions report it as a duplicate).
- Reading status (MCP or CLI) no longer creates a store, so it cannot switch on SCOUT before `/govern`.
- On a fresh install `governance_store.py status` reports the `generation` and `state_hash` that the first `/govern` needs.
- The MCP server now names the missing Python package and the install command instead of only closing the connection.
- Server, manifest and package versions agree.
- The MCP server writes the same audit ledger as the hooks and command-line scripts, including when `MOSES_GOVERNANCE_AUDIT_FILE` is set.
- A relative `MOSES_GOVERNANCE_HOME` is relative to your home folder, not to whichever folder a process started in. Activation records from the old location are still found when Claude Code starts in the same folder as before. If nothing is found, governed writes are blocked until the variable is set to a full path.
- With `MOSES_GOVERNANCE_STATE_FILE` set and no `MOSES_GOVERNANCE_AUDIT_FILE`, the hooks, command-line scripts, MCP server and the check before a state change all use `audit_ledger.jsonl` beside that state file, where the 1.2.2 MCP server kept it.
- The 1.2.2 hooks and command-line scripts of such a setup wrote a second ledger inside the plugin. It is copied next to the state file once: as the active ledger if there is none, otherwise preserved as `audit_ledger.earlier-<hash>.jsonl`. The session start names it. If it fails verification, protected actions are blocked until the operator runs `/audit archive`. Originals are not changed.
- An audit ledger damaged in any way (bad encoding, cut off, unreadable, a broken link or a directory in its place) fails verification with a reason instead of crashing, and `/audit archive` recovers. The same holds for the record of earlier ledgers.
- The hook protects the governance records under both their configured paths and the paths that symlinks resolve to.

### Upgrading
- On first run, earlier settings are copied (never moved) into the new folder. This install, the stores earlier versions recorded as active and other installed version folders are all compared, and the most recently changed usable one is used. The session start says so.
- A link to a governance file is copied as the file's contents. An audit ledger that already failed verification is carried over unchanged and reported.
- State files that earlier releases shipped in the repository are not treated as your settings.
- If a store that is missing, unreadable or fails verification is newer than every usable one (or there is no usable one), protected actions stay blocked and the message gives the command that turns governance off. A missing store is dated by its activation record. Older missing or unusable stores are only listed.

### Compatibility
- `MOSES_GOVERNANCE_DATA_DIR`, `MOSES_GOVERNANCE_STATE_FILE` and `MOSES_GOVERNANCE_AUDIT_FILE` keep their precedence. The MCP server now honours `MOSES_GOVERNANCE_AUDIT_FILE`, which it ignored before.
- An older version that is still installed (for example under another Claude configuration folder) keeps using its own copy. Changes made there are not seen by 1.2.3, and the reverse.
- Settings held only by a 1.1.0 install under a different marketplace name or configuration folder are not found automatically. Set them again with `/govern`.
- Rolling back: install the earlier version again. Its own folder is unchanged, so it has the settings it had at the time of the upgrade. Changes made under 1.2.3 stay in `~/.moses-governance/data`; to use them with 1.2.2, set `MOSES_GOVERNANCE_STATE_FILE` to `governance_state.json` and `MOSES_GOVERNANCE_AUDIT_FILE` to `audit_ledger.jsonl` in that folder. The 1.2.2 hooks and command-line scripts use both. Its MCP server uses only the state variable and writes its ledger beside that file, which is the same ledger here. The 1.2.2 session banners still read the plugin folder.

## [1.2.2] - 2026-11-30

### Fixed
- File tools from other MCP servers (`write_file`, `edit-file`, `save_text_file`, `move_file`, `delete_files`, ...) are treated like Claude Code's Write/Edit: judged by what they do, not by words in their content. Any MCP tool whose input names an absolute path under governance-owned folders (nested lists and objects included) is denied.
- The per-call audit check stays bounded: past 4 MB (`MOSES_GOVERNANCE_LEDGER_SEGMENT_BYTES`) the active ledger is closed as a segment and a new one starts. Rotation takes the ledger lock and never overwrites an earlier segment. Each new segment's first entry records the previous segment's file name, SHA-256 and final hash. A damaged ledger is never rotated away. Invalid or tiny size settings fall back to safe values.

### Known limits
- Not a sandbox (see README "Current Limitations").
- Destructive-action detection is keyword- and pattern-based; commands such as `unlink`, `docker system prune` or `python -c "os.unlink(...)"` pass in DEFENSE without a prompt.
- Only the active ledger segment is checked on each call. Older segments are linked by recorded hashes but are only checked when you run `audit.py verify --ledger <segment>`.

## [1.2.1] - 2026-11-30

### Fixed (independent review)
- Approval bypass: argparse abbreviations such as `--o` reached `--operator-confirmed` without a prompt. Every subcommand now rejects abbreviations, and the hook asks for any spelling argparse could expand.
- Moving or deleting governance state no longer silently switches governance off: once on, a record kept outside the plugin (`~/.moses-governance`) makes a missing state fail closed, and shell commands that name the plugin's state, hooks, code or that record are denied (best effort). `governance_store.py deactivate --operator-confirmed` (always an approval prompt) turns governance off deliberately.
- `governance_store.py status`/`verify` no longer create a store (and so switch on SCOUT) before `/govern`.

### Security boundary (read this)
The hook runs from files in the plugin and home directories. In a posture that allows shell writes (DEFENSE, OFFENSE), a model determined to evade it can still edit or move those files with commands the text checks do not recognise (globs, `cd` then relative paths, `python -c`). The hook stops accidental and casual damage and makes deliberate tampering visible (missing state fails closed); it is not a sandbox. Use SCOUT, Claude Code's own permission rules, or OS-level isolation where that matters.
- Fresh installs were read-only before `/govern` because the repo shipped a state file; it is no longer shipped, so the opt-in promise holds and pre-1.2 state carries over on upgrade.
- High Security no longer denies ordinary file edits because of words in the file's content or path; file tools are judged by what they do.
- `governance_store.py status`/`verify` and `audit.py verify`/`recent` count as read-only only without `--state`/`--ledger`.

## [1.2.0] - 2026-11-30

### Changed
- Governance hardening (PR #2) merged onto the live hook work (#3, #5, #6): one transactional, hash-chained state store shared by the hook, CLI and MCP server; one all-tool PreToolUse hook (`scripts/pre_tool_use.py`) replaces the Bash-only `scripts/hook_gate.py`.
- Conditional permits (e.g. High Security "confirm before destructive actions") return `ask`, never a silent allow.
- Governance is opt-in: before `/govern` creates the store, the hook enforces nothing. Once configured, unverifiable state fails closed.

### Added
- Operator-approved loosening: `set_state --operator-confirmed` lifts SCOUT, raises role or relaxes mode; the hook always turns that command into a Claude Code approval prompt. MCP tools can only tighten.
- Write/Edit and other file tools cannot modify the plugin's own files (data, hooks, scripts, MCP server, manifests).
- One-time upgrade: state from `<plugin>/data/governance_state.json` is carried into the store; a pre-upgrade audit ledger that fails strict verification is archived (`*.legacy-<UTC>.jsonl`, SHA-256 recorded in the new chain's first entry), never deleted.

- Operator recovery for a damaged audit ledger: `audit.py archive --operator-confirmed` (always an approval prompt) moves it aside and starts a new chain.
- Once governance is configured, the hook fails closed if python3 is missing or the check crashes.

### Changed (interfaces)
- `set_state`, `vault_load` and `vault_unload` require `--expected-generation` and `--expected-hash` (from `governance_store.py status`).
- Governance CLIs no longer accept abbreviated flags.
- `meta_generate_sig` is removed; constitution amendments and signing need a trusted operator identity provider, which is not configured.
- The audit ledger and state live in `moses-governance-mcp/data/`.

### Fixed
- Read-only allowlist escapes: `rg --pre`, sed `w`/`e`, `find -fls`/`-fprint0`, `git branch -D`/`-m`/new branch.
- Script exemptions accept only this plugin's own scripts, not same-named files elsewhere.
- Claude Code tool names WebFetch/WebSearch/NotebookRead/TodoWrite recognised as read-only.
- Malformed or empty events (no tool name, non-object input, empty Bash command) are denied.
- `git --output=`, `--ext-diff`, `--textconv` and `rg --hostname-bin`/`--search-zip` are no longer treated as read-only.
- Governance MCP exemptions match this plugin's own server only; Claude Code's read-only tools (Skill, ToolSearch, Agent, AskUserQuestion, ...) pass.
- `meta_reject_proposal` refuses unknown or non-pending proposals.
- `audit.py recent` accepts `-n`/`--count` again; post-execute logging works on a fresh install.

## [1.1.0] - 2026-03-11

### Added
- MCP server (moses-governance-mcp/): 23 governance tools via FastMCP stdio transport
  - Core: govern_set_mode/posture/role, govern_check_action, govern_get_status, govern_assemble_context
  - Vault: vault_load, vault_list, vault_clear
  - Audit: audit_log, audit_verify, audit_recent, audit_hash_session
  - Commitment: govern_check_commitment (TF-IDF cosine drift scoring — McHenry Conservation Law)
  - Oracle: govern_oracle_verify (Grok xAI gate, graceful degradation without API key)
  - Swarm: govern_run_swarm_round (Primary→Secondary→Observer with commitment check)
  - Meta-governance: meta_analyze_trail, meta_apply_amendment, meta_rollback_amendment,
    meta_constitution_status, meta_list_proposals, meta_reject_proposal, meta_generate_sig
- Self-amending living constitution (data/constitution.json) with 7 immutable core principles
- HMAC-SHA256 operator signatures on all constitutional amendments (MOSES_OPERATOR_SECRET)
- Test session tagging: analyze_audit_trail() accepts exclude_tags to filter boundary-probe traffic
- UserPromptSubmit and Stop hooks — governance context injected before every prompt, every response logged
- session-start.sh — governance state restored from disk on every session start
- plugin.json now declares mcpServers — MCP server starts automatically on plugin install

### Fixed
- Commands (/govern, /posture, /role, /vault) now write to governance_state.json on execution —
  hooks and MCP server were previously reading stale defaults
- pre-execute.sh now calls check_action_permitted() via CLI — enforcement was checking state file
  existence but never evaluating whether the action was permitted
- Hook exit code corrected: exit 2 (block) instead of exit 1 (error)
- _rule_triggered(): removed "execut" from execution rule-text signals — prevented false positive
  where "run portfolio analysis" triggered "Executing transactions without confirmation"
- Expanded _CONCEPT_SIGNALS with synonym sets (remit, liquidate, disburse) to close paraphrase bypass

### Notes
- Patent pending: PPA4, Serial No. 63/877,177
- Preprint: Zenodo 10.5281/zenodo.18792459 — 60% recursion stability vs 20% baseline (+40pp)
- Grokipedia indexed

## [1.0.0] - 2026-03-07

### Added
- 9 slash commands: /govern, /posture, /role, /vault, /command, /audit, /hash, /status, /docs
- 6 auto-activating skills: governance-mode, posture-control, role-hierarchy, audit-trail, context-assembly, doc-numbering
- 3 agent definitions: Primary, Secondary, Observer
- 2 Python scripts: governance.py (mode translation + context assembly), audit.py (SHA-256 hash chain)
- 4 context files: high-security, research, creative, defense
- 1 rules file: constitutional governance rules (always-follow)
- Hooks: PreToolUse governance check, PostToolUse audit logging, SessionStart announcement
- 4 worked examples: treasury governance, code review, research pipeline, multi-agent coordination
- Documentation: Quickstart, Architecture, Enterprise Use, Patent Notice
- settings.json with safe defaults (Unrestricted mode + SCOUT posture)
- marketplace.json for plugin discovery
- Full patent and license documentation

### Notes
- Patent pending: PPA4, Serial No. 63/877,177
- Preprint published with independent validation
- Live demo at mos2es.io
