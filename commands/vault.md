---
description: Load, list, unload and clear governance documents in the vault. Loaded documents are returned in the assembled governance context.
argument-hint: [list|active|load name file-or-text|unload name|clear]
---

# /vault

Manage vault documents. Action: "$ARGUMENTS". If empty, show currently loaded documents.

## Usage

```
/vault list                                  # show loaded documents (same as /vault active)
/vault load security-protocol docs/sec.md    # store a file under the name security-protocol
/vault load tone "Answer in plain words."    # store a short line of text
/vault unload security-protocol              # remove one document
/vault clear                                 # remove all documents
```

There is no built-in document library: a load needs a file or the text itself. If the user gives only a name, ask which file or text to store.

## Before changing the vault

Loading, unloading and clearing are state changes:

- Governance must be on (`/govern <mode>`). A fresh install starts with it off, and vault changes are refused until then.
- The posture must allow writes: `/posture defense` or `/posture offense`. `/govern` starts in SCOUT, which refuses every vault change. Raising the posture asks the user to approve. Do not raise it unless the user asks.
- The mode can also refuse or ask for confirmation, because the command (including inline text and the file path) is checked against the mode's rules.

If a change is refused, tell the user the reason. Do not work around it.

## Categories

A free-text label stored with the document; the default is `general`. Suggested: protocol, persona, prompt, personal, professional, business.

## Behavior

**On `/vault load [name] [file or text]`:**

1. Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_store.py" status` to read the current generation and state hash. Use those exact values for the write; if stale, read status again and reassess.

2. Load from a file:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" vault_load "[NAME]" \
  --category "[CATEGORY]" \
  --file "[PATH]" \
  --expected-generation [GENERATION] \
  --expected-hash [STATE_HASH]
```

or from a short single line of text:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" vault_load "[NAME]" \
  --category "[CATEGORY]" \
  --content "[CONTENT]" \
  --expected-generation [GENERATION] \
  --expected-hash [STATE_HASH]
```

Put anything longer, or with several lines, quotes or shell characters, in a file and use `--file`. A `#` anywhere in the multi-line command (including the file path) gets it refused. Loading a name that is already loaded replaces that document. A file that cannot be read is an error. Size is not limited, so keep documents short: their full text goes into the model's context.

3. Confirm the returned generation, state hash, and vault count. The committed transition is recorded in the shared history.

**On `/vault unload [name]`:**

First read the current generation and state hash with `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance_store.py" status`.

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" vault_unload "[NAME]" \
  --expected-generation [GENERATION] \
  --expected-hash [STATE_HASH]
```

Confirm the returned generation, state hash, and vault count. An unknown name is reported as not found and changes nothing.

**On `/vault clear`:**

Read status as above, then:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/vault.py" clear \
  --expected-generation [GENERATION] \
  --expected-hash [STATE_HASH]
```

The store checks the active policy before clearing. If that policy requires trusted operator confirmation, bulk clear is refused because this version has no authenticated confirmation provider. A shell permission prompt or agent-supplied flag is not sufficient. Do not lower the policy or substitute a sequence of unloads to work around a refusal.

Confirm how many documents were cleared.

**On `/vault list` or `/vault active`:**

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/governance.py" vault_list
```

## Where loaded documents go

Documents are stored in the governance store and survive restarts. The MCP tool `govern_assemble_context` returns their full text under `vault_context` (`govern_get_status` shows it too). They are not added to prompts automatically: call `govern_assemble_context` when a task should follow them.

The MCP server offers `vault_load`, `vault_list` and `vault_clear` with the same rules; it has no unload tool.
