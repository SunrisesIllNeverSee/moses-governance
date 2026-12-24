---
name: vault
description: Manages the governance document vault — load, list, unload and clear constitutional documents, which are returned in the assembled governance context.
---

# MO§ES™ Vault Skill

The vault is the document layer of constitutional governance. Loaded documents are returned under `vault_context` by the MCP tool `govern_assemble_context`. They are not added to prompts automatically: call it when a task should follow them.

## Activation

This skill activates automatically when:
- `/vault load` is called
- A vault document is referenced in the session
- `govern_assemble_context()` is invoked (MCP v1.1)

## Document Categories

| Category | Purpose |
|----------|---------|
| `protocol` | Operational rules and procedures |
| `persona` | Role definition and behavioral constraints |
| `prompt` | Constitutional instructions for agent behavior |
| `personal` | Operator-specific preferences and context |
| `professional` | Domain expertise, role context, credentials |
| `business` | Org-level policies, compliance frameworks, SLAs |
| `general` | Catch-all for ungrouped governance documents |

## Behavior

**On `/vault load [name]`:**
1. Read the named document into the active vault
2. Set category (default: `general`)
3. Confirm load: `Vault: [name] loaded (category: [cat]). Vault count: N.`
4. Log to audit trail: `vault_load — [name]`

**On every governed action:**
- Call `govern_assemble_context`; its payload carries all vault documents under `vault_context`
- That payload provides them alongside `constitutional_governance` and `role_assignment`
- Vault content is treated as constitutional — it constrains behavior, not just informs it

**On `/vault list`:**
- Return all currently loaded documents with name and category
- If vault is empty: `Vault is empty. Use /vault load [name] to add governance documents.`

**On `/vault unload [name]`:**
- Remove named document from active vault
- Confirm: `Vault: [name] unloaded. Vault count: N.`
- Log to audit trail: `vault_unload — [name]`

**On `/vault clear`:**
- Read the current policy and snapshot. The store permits bulk clear only where the active policy does not require trusted operator confirmation.
- If it is refused, report the restriction. Do not lower governance, pass a self-approved flag, or use sequential unloads as a substitute.

## Integration with Governance Engine

The vault plugs directly into `assemble_context()` in `scripts/governance.py`:

```python
"vault_context": [
    {"name": doc["name"], "category": doc["category"], "content": doc["content"]}
    for doc in governance.vault_documents
]
```

Every document in the vault is part of the payload that call returns. This is why vault documents must be governance-grade — they operate at the same authority level as the mode, posture, and role.

## Audit Logging

All vault operations are logged to the audit trail:
- `vault_load` — document name, category, timestamp, hash
- `vault_unload` — document name, timestamp
- `vault_clear` — count cleared, timestamp

## State Persistence

Vault contents are stored in the governance store (`~/.moses-governance/data/` by default) under `vault_documents`. They persist across commands, sessions and restarts. The `SessionStart` hook reports mode, posture and role, not the documents.

---

© 2026 Ello Cello LLC. Patent Pending: Serial No. 63/877,177
