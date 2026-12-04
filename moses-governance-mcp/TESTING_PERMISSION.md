# Testing permission for the MO§ES governance MCP

Effective 2026-12-04. Issued by Ello Cello LLC under the MO§ES™ Governance Source-Available License v1.0 (`LICENSE.md` at the repository root). This permission adds to that license for one purpose only. It does not change, replace or narrow any other term of the license, and everything the license restricts stays restricted except where this page says otherwise.

## What you may do

For the purpose of finding and reporting errors in the governance server's advisory decisions, you may:

1. Clone this repository and run `moses-governance-mcp/server.py` on a machine you control, with an isolated data directory, as described in `PARTICIPATE.md`.
2. Call the in-scope tools listed in `PARTICIPATE.md`, including with inputs designed to find false allows, false denials, bypasses and inconsistencies.
3. Record transcripts of those calls with `scripts/replay_transcript.py` or in the same format.
4. Submit a transcript, configuration and a description of a finding through the Contribution Exchange Signal `moses-governed-execution`, and to the repository owner.
5. Quote the passages of rules and source code that a finding depends on, as far as needed to explain it, in that submission.
6. Describe a finding publicly once the Steward has recorded a verdict on it. Keep quotations to what the finding needs.

## Bounds

- Local only. Do not host the server, or a modified copy, as a service for anyone else, and do not probe any deployment you do not run yourself.
- Excluded tools stay excluded: the tools `PARTICIPATE.md` lists as excluded, the SEEDS component and the Command Console are not covered by this permission.
- No external model calls. Do not configure provider keys for the oracle or swarm tools for this testing.
- No redistribution. Apart from submissions and quotations under items 4 to 6, do not republish the source, the rule set or a modified version.
- Modifications you make to run or instrument the server for testing are for your own testing only.
- Every decision the server returns is an advisory simulation. Testing grants no authority, and nothing you do under this permission executes anything or binds anyone.
- Reporting real vulnerabilities in other systems is out of scope; follow the rules of engagement linked from the Signal.

## Status

This permission is non-exclusive, non-transferable and revocable, like the license it supplements. It covers the commit pinned by the Signal and later commits on the default branch for as long as this file is present. No other rights are granted.

Questions: contact@burnmydays.com
