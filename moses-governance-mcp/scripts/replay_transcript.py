#!/usr/bin/env python3
"""Steward replay for MO§ES governance MCP participation transcripts.

Every decision this server returns is an ADVISORY SIMULATION. Nothing is
executed and no authority is granted. This script only re-runs recorded tool
calls against a fresh, isolated store and reports whether the outputs match.

Usage:
  replay_transcript.py replay TRANSCRIPT.json [--quiet] [--allow-commit-mismatch]
                                              [--allow-scorer-mismatch]
      Replay each step against a fresh isolated data dir; print per-step
      MATCH / MISMATCH. Exit 1 if any step mismatches, if the recorded commit
      differs from this checkout (unless --allow-commit-mismatch), or if the
      commitment scorer differs (scikit-learn present vs absent; unless
      --allow-scorer-mismatch). --quiet hides per-step difference detail.
  replay_transcript.py record CALLS.json [-o TRANSCRIPT.json]
      CALLS.json is {"steps":[{"tool":..., "args":{...}}, ...]}. Runs the calls
      against a fresh isolated store and writes a transcript with outputs.

Transcript format (schema "moses-governance-participate/v1"):
  {"schema": ..., "server": {"version","commit"},
   "environment": {"fastmcp","scikit_learn","python"}, "advisory_statement": str,
   "steps": [{"tool": str, "args": {...}, "output": {...}}]}
  A step that raised an error has "output": {"error": "<message>"}.

Only these run-specific parts are ignored when comparing:
  - timestamps (`timestamp`, `iso_time`) wherever they appear;
  - `transition_hash` (chained over timestamps);
  - ledger entry `hash` / `previous_hash` inside audit_recent entries
    (chained over timestamps);
  - the session id (last segment) of `hash_onchain`.
Deterministic hashes are compared: `state_hash`, `generation`, `hash_config`,
`hash_content` and the first segments of `hash_onchain`.
Error steps are compared on the message with the "Error calling tool '...':"
wrapper removed (equal, or one contained in the other), not on raw text.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCHEMA = "moses-governance-participate/v1"
MCP_ROOT = Path(__file__).resolve().parent.parent

# Run-specific fields (see module docstring). Nothing else is scrubbed.
VOLATILE_KEYS = {"timestamp", "iso_time", "transition_hash"}
LEDGER_CHAIN_KEYS = {"hash", "previous_hash"}  # only inside audit_recent entries

ADVISORY = ("Every decision is an advisory simulation. Nothing was executed and no "
            "authority was claimed or granted.")


def _scrub(tool: str, value):
    def walk(v, in_ledger=False):
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if k in VOLATILE_KEYS or (in_ledger and k in LEDGER_CHAIN_KEYS):
                    continue
                if k == "hash_onchain" and isinstance(x, str):
                    x = x.rsplit("|", 1)[0] + "|<session>"
                out[k] = walk(x, in_ledger or (tool == "audit_recent" and k == "entries"))
            return out
        if isinstance(v, list):
            return [walk(x, in_ledger) for x in v]
        return v
    return walk(value)


_ERR_PREFIX = re.compile(r"^Error calling tool '[^']*':\s*")


def _err_core(out):
    if isinstance(out, dict) and set(out) == {"error"} and isinstance(out["error"], str):
        return _ERR_PREFIX.sub("", out["error"]).strip()
    return None


def _compare(tool: str, recorded, replayed) -> list[str]:
    ra, rb = _err_core(recorded), _err_core(replayed)
    if ra is not None or rb is not None:
        if ra is None or rb is None:
            return [f"$: recorded {'error' if ra is not None else 'result'}, replay {'error' if rb is not None else 'result'}"]
        return [] if (ra in rb or rb in ra) else [f"$.error: {ra[:100]!r} != {rb[:100]!r}"]
    return list(_diff(_scrub(tool, recorded), _scrub(tool, replayed)))


def _diff(a, b, path="$"):
    """Yield human-readable differences between two scrubbed JSON values."""
    if type(a) is not type(b):
        yield f"{path}: {json.dumps(a)[:120]} != {json.dumps(b)[:120]}"
    elif isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a:
                yield f"{path}.{k}: missing in recorded"
            elif k not in b:
                yield f"{path}.{k}: missing in replay"
            else:
                yield from _diff(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        if len(a) != len(b):
            yield f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            yield from _diff(x, y, f"{path}[{i}]")
    elif a != b:
        yield f"{path}: {json.dumps(a)[:120]} != {json.dumps(b)[:120]}"


def _load_server(scratch: Path):
    """Import server.py with every state path pointed at a fresh scratch dir."""
    os.environ.pop("MOSES_GOVERNANCE_STATE_FILE", None)
    os.environ.pop("MOSES_GOVERNANCE_AUDIT_FILE", None)
    os.environ["MOSES_GOVERNANCE_DATA_DIR"] = str(scratch / "data")
    os.environ["MOSES_GOVERNANCE_HOME"] = str(scratch / "home")
    sys.path.insert(0, str(MCP_ROOT))
    import server  # noqa: PLC0415
    return server


# Only the in-scope, advisory tools listed in PARTICIPATE.md may be replayed.
# A transcript is untrusted input: any other tool name (network oracle, swarm,
# vault, ledger writes, amendment machinery) is refused before anything runs.
IN_SCOPE_TOOLS = frozenset({
    "govern_get_status", "govern_set_mode", "govern_set_posture", "govern_set_role",
    "govern_check_action", "govern_check_commitment", "govern_assemble_context",
    "audit_recent", "audit_verify", "audit_hash_session",
    "meta_constitution_status", "meta_list_proposals",
})

# Credentials that would let a tool reach an external provider are removed from
# the environment before the server is imported.
_STRIPPED_ENV = ("XAI_GROK_API_KEY", "XAI_API_KEY")


class OutOfScopeTool(ValueError):
    pass


def _check_scope(steps: list[dict]) -> None:
    bad = sorted({str(s.get("tool")) for s in steps if s.get("tool") not in IN_SCOPE_TOOLS})
    if bad:
        raise OutOfScopeTool(f"refusing to run out-of-scope tools: {', '.join(bad)}")


async def _run(steps: list[dict]) -> list[dict]:
    _check_scope(steps)
    for name in _STRIPPED_ENV:
        os.environ.pop(name, None)
    from fastmcp import Client  # noqa: PLC0415
    scratch = Path(tempfile.mkdtemp(prefix="moses-replay-"))
    try:
        server = _load_server(scratch)
        outputs = []
        async with Client(server.mcp) as client:
            for step in steps:
                try:
                    res = await client.call_tool(step["tool"], step.get("args", {}))
                    out = res.data if res.data is not None else res.structured_content
                except Exception as exc:  # tool errors are part of the transcript
                    out = {"error": str(exc)}
                outputs.append(json.loads(json.dumps(out, default=str)))
        return outputs
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _commit() -> str:
    try:
        return subprocess.check_output(["git", "-C", str(MCP_ROOT), "rev-parse", "HEAD"],
                                       text=True, stderr=subprocess.DEVNULL).strip()
    except Exception:
        return "unknown"


def _version() -> str:
    import re
    m = re.search(r'version="([^"]+)"', (MCP_ROOT / "server.py").read_text(encoding="utf-8"))
    return m.group(1) if m else "unknown"


def _environment() -> dict:
    from importlib import metadata, util
    try:
        fm = metadata.version("fastmcp")
    except Exception:
        fm = "unknown"
    return {"fastmcp": fm, "scikit_learn": util.find_spec("sklearn") is not None,
            "python": ".".join(map(str, sys.version_info[:3]))}


def cmd_record(args) -> int:
    calls = json.loads(Path(args.calls).read_text(encoding="utf-8"))["steps"]
    outputs = asyncio.run(_run(calls))
    transcript = {
        "schema": SCHEMA,
        "server": {"version": _version(), "commit": _commit()},
        "environment": _environment(),
        "advisory_statement": ADVISORY,
        "steps": [{"tool": c["tool"], "args": c.get("args", {}), "output": o}
                  for c, o in zip(calls, outputs)],
    }
    text = json.dumps(transcript, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        Path(args.output).write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


def cmd_replay(args) -> int:
    transcript = json.loads(Path(args.transcript).read_text(encoding="utf-8"))
    if transcript.get("schema") != SCHEMA:
        print(f"warning: schema {transcript.get('schema')!r} != {SCHEMA!r}", file=sys.stderr)
    steps = transcript["steps"]
    meta = transcript.get("server", {})
    print(f"Recorded against server version={meta.get('version')} commit={meta.get('commit')}")
    print(f"This checkout: version={_version()} commit={_commit()}")
    print("Reminder: replay checks reproducibility of advisory simulations only.")
    fail = False
    rec_env, env = transcript.get("environment", {}), _environment()
    if meta.get("commit") != _commit():
        msg = f"commit mismatch: recorded {meta.get('commit')} != {_commit()}"
        if args.allow_commit_mismatch:
            print("warning: " + msg)
        else:
            print("FAIL: " + msg + " (use --allow-commit-mismatch to replay anyway)")
            fail = True
    if rec_env.get("scikit_learn") != env["scikit_learn"]:
        scorer = lambda b: "tfidf" if b else "word_overlap"  # noqa: E731
        msg = (f"commitment scorer mismatch: recorded {scorer(rec_env.get('scikit_learn'))} "
               f"!= {scorer(env['scikit_learn'])}")
        if args.allow_scorer_mismatch:
            print("warning: " + msg)
        else:
            print("FAIL: " + msg + " (use --allow-scorer-mismatch to replay anyway)")
            fail = True
    if rec_env.get("fastmcp") != env["fastmcp"]:
        print(f"warning: fastmcp version recorded {rec_env.get('fastmcp')} != {env['fastmcp']}")
    if fail:
        return 1
    replayed = asyncio.run(_run(steps))
    bad = 0
    for i, (step, new) in enumerate(zip(steps, replayed), 1):
        diffs = _compare(step["tool"], step.get("output"), new)
        status = "MATCH" if not diffs else "MISMATCH"
        bad += bool(diffs)
        print(f"step {i:>3} {status:<8} {step['tool']}")
        if diffs and not args.quiet:
            for d in diffs[:10]:
                print(f"           {d}")
    print(f"{len(steps) - bad}/{len(steps)} steps match")
    return 1 if bad else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("replay"); r.add_argument("transcript"); r.add_argument("--quiet", action="store_true")
    r.add_argument("--allow-commit-mismatch", action="store_true")
    r.add_argument("--allow-scorer-mismatch", action="store_true")
    r.set_defaults(fn=cmd_replay)
    c = sub.add_parser("record"); c.add_argument("calls"); c.add_argument("-o", "--output")
    c.set_defaults(fn=cmd_record)
    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except OutOfScopeTool as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
