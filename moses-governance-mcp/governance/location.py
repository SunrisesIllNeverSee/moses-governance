"""Where governance state lives, and the one-time move to that place.

State, audit ledger and proposals live in one folder outside the plugin,
``${MOSES_GOVERNANCE_HOME:-~/.moses-governance}/data``, because a plugin
update installs into a new folder. The hooks, the CLI scripts and the MCP
server all resolve it here.

Earlier versions kept state inside the plugin folder. The first time the shared
folder has no store, that state is COPIED in (sources are never changed). If
something says governance was on but no usable copy of it can be found, nothing
is carried over and protected actions stay blocked.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

STATE_NAME = "governance_state.json"
_BLOCKED = "migration-blocked.json"
_DONE = "migrated.json"
_DECLINED = "no-migration"
NOTICE_NAME = "migration-notice.txt"

# State files that earlier releases shipped inside the repository. A file that
# is byte-for-byte one of these was never chosen by a user.
SHIPPED_STATE_SHA256 = frozenset({
    "286a62a5f60fe12fd87127b40d2ebf6b29a308cf124b35046712ff6c674638c2",
    "1d30cea89b188dfaf60848dbce2f00e25bf5e6a52c6fa0df3dbc8f30fc41cc3b",
    "74eab75967e6524b883f90af260dd9b45a1e5ed196b16843e9dcaf96a5ae34db",
    "04ff76262cd195356a4abe3d30fd33fb0c19dba68831f66c2cdf182c63d051e1",
})


def plugin_root() -> Path:
    return Path(__file__).resolve().parents[2]


def governance_home() -> Path:
    return Path(os.path.expanduser(os.environ.get("MOSES_GOVERNANCE_HOME") or "~/.moses-governance")).resolve()


def stable_state_path() -> Path:
    return governance_home() / "data" / STATE_NAME


def recovery_command() -> str:
    script = plugin_root() / "scripts" / "governance_store.py"
    return f'python3 "{script}" deactivate --operator-confirmed'


def blocked_reason() -> str | None:
    try:
        return json.loads((governance_home() / _BLOCKED).read_text(encoding="utf-8"))["reason"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def missing_state_message() -> str:
    why = blocked_reason() or "its state is missing (moved or deleted)"
    return (f"MO§ES governance was turned on, but {why}. Protected actions are blocked. "
            f"Restore the state, or the operator can turn governance off with: {recovery_command()}")


def decline_migration() -> None:
    """Operator deactivation: never pull an older copy in afterwards."""
    home = governance_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / _DECLINED).write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()))
    (home / _BLOCKED).unlink(missing_ok=True)


def _db(state: Path) -> Path:
    return state.with_suffix(state.suffix + ".sqlite3")


def _has_store(state: Path) -> bool:
    return state.exists() or _db(state).exists()


def ensure_stable_store() -> Path:
    """Return the shared state path, first carrying over an earlier store if
    this is the first run that looks for one. Never creates a new store."""
    from .store import is_marked_active

    home = governance_home()
    state = stable_state_path()

    def settled() -> bool:
        if _has_store(state) or (home / _DONE).exists() or (home / _DECLINED).exists():
            return True
        # Marked active with no store means it was lost: stay blocked rather
        # than refill it from an older, possibly looser copy.
        return is_marked_active(state) and not (home / _BLOCKED).exists()

    if settled() or not (any(_tiers(state)) or (home / _BLOCKED).exists()):
        return state
    home.mkdir(parents=True, exist_ok=True)
    with (home / ".migrate.lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            if not settled():
                try:
                    _migrate(home, state)
                except Exception as exc:  # never fall back to "not set up"
                    _block(home, state, f"its earlier state could not be copied ({type(exc).__name__}: {exc})")
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return state


# -- finding earlier stores ---------------------------------------------------

def _record_paths(state: Path) -> list[Path]:
    """State paths that earlier versions recorded as active. Only a plugin's own
    default location counts; custom and test paths are left alone."""
    found = []
    for marker in sorted(governance_home().glob("active-*")):
        try:
            path = Path(marker.read_text(encoding="utf-8").strip())
        except (OSError, UnicodeDecodeError):
            continue
        if path != state and path.parts[-3:] == ("moses-governance-mcp", "data", STATE_NAME):
            found.append(path)
    return found


def _sibling_roots() -> list[Path]:
    """Other installed versions: <...>/plugins/cache/<marketplace>/<plugin>/<version>."""
    root = plugin_root()
    if len(root.parents) < 4 or root.parents[2].name != "cache" or root.parents[3].name != "plugins":
        return []
    return [p for p in sorted(root.parent.iterdir()) if p.is_dir() and p != root]


def _mcp_state(root: Path) -> Path:
    return root / "moses-governance-mcp" / "data" / STATE_NAME


def _legacy_state(root: Path) -> Path:
    return root / "data" / STATE_NAME


def _is_shipped(path: Path) -> bool:
    try:
        raw = path.read_bytes().replace(b"\r\n", b"\n")
    except OSError:
        return False
    return hashlib.sha256(raw).hexdigest() in SHIPPED_STATE_SHA256


def _is_pristine(state: Path) -> bool:
    """A store that was created but never written by anyone: all defaults, no
    history, never recorded as active."""
    from .store import _DEFAULT_STATE, is_marked_active

    if is_marked_active(state):
        return False
    try:
        con = sqlite3.connect(_db(state).as_uri() + "?mode=ro", uri=True, timeout=15.0)
        try:
            row = con.execute("SELECT generation,state_json FROM governance_state WHERE singleton=1").fetchone()
            history = con.execute("SELECT COUNT(*) FROM transitions").fetchone()[0]
        finally:
            con.close()
        return bool(row) and row[0] == 0 and history == 0 and json.loads(row[1]) == _DEFAULT_STATE
    except (sqlite3.Error, ValueError):
        return False  # unreadable is not "untouched"


def _chosen_by_user(state: Path) -> bool:
    if _db(state).exists():
        return not _is_pristine(state)
    return state.is_file() and not _is_shipped(state)


def _pick_in_root(root: Path) -> Path | None:
    mcp, legacy = _mcp_state(root), _legacy_state(root)
    if _db(mcp).exists() and _chosen_by_user(mcp):
        return mcp
    if _chosen_by_user(legacy):  # pre-1.2 hooks enforced this one
        return legacy
    return mcp if _chosen_by_user(mcp) else None


def _tiers(state: Path):
    """Candidate stores, best source first. Lazy, so callers can stop early."""
    root = plugin_root()
    own = _mcp_state(root)
    yield [own] if _db(own).exists() and _chosen_by_user(own) else []
    yield _record_paths(state)
    yield [p for p in map(_pick_in_root, _sibling_roots()) if p]
    yield [p for p in (_legacy_state(root), own) if _chosen_by_user(p)][:1]


# -- copying ------------------------------------------------------------------

def _copy_tree(source: Path, target: Path, skip=lambda name: False) -> None:
    if not source.is_dir():
        return
    for path in sorted(source.rglob("*")):
        rel = path.relative_to(source)
        name = path.name
        if path.is_symlink() or not path.is_file() or skip(name):
            continue
        if name in {".gitkeep", "hook_errors.log"} or name.startswith(f".{STATE_NAME}") \
                or name.startswith(STATE_NAME + ".sqlite3") or name.endswith(".lock"):
            continue
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target / rel)


def _stage(source: Path, stage: Path) -> tuple[float, str | None]:
    """Copy one store into ``stage`` and verify the copy.
    Returns (time it last changed, problem or None)."""
    from .audit import _ledger_lock
    from .store import GovernanceStore

    changed = source.stat().st_mtime if source.exists() else 0.0
    try:
        if not _has_store(source):
            return changed, "its recorded state is missing"
        stage.mkdir(parents=True)
        legacy = source.parent.name == "data" and source.parent.parent.name != "moses-governance-mcp"
        lock_file = source.parent / "audit_ledger.jsonl.lock"
        lock = _ledger_lock(source.parent / "audit_ledger.jsonl") if lock_file.exists() else None
        try:
            if lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if legacy:  # constitution and proposals sat with the MCP server
                _copy_tree(source.parent.parent / "moses-governance-mcp" / "data", stage,
                           skip=lambda n: n == STATE_NAME or n.startswith("audit_ledger"))
            _copy_tree(source.parent, stage)
            staged = stage / STATE_NAME
            if _db(source).exists():
                changed = _db(source).stat().st_mtime
                src = sqlite3.connect(_db(source).as_uri() + "?mode=ro", uri=True, timeout=15.0)
                dst = sqlite3.connect(_db(staged))
                try:
                    src.backup(dst)
                    last = src.execute("SELECT record_json FROM transitions ORDER BY generation DESC LIMIT 1").fetchone()
                finally:
                    dst.close()
                    src.close()
                if last:
                    changed = float(json.loads(last[0])["timestamp"])
        finally:
            if lock:
                lock.close()
        store = GovernanceStore(staged)
        if _db(staged).exists():
            report = store.verify()
            if not report.get("valid"):
                return changed, f"its state does not verify ({report.get('reason')})"
            store.export()  # make the JSON view match the database
        else:
            store._read_legacy_state()
        return changed, None
    except Exception as exc:
        return changed, f"its state cannot be read ({type(exc).__name__}: {exc})"


def _block(home: Path, state: Path, reason: str) -> None:
    from .store import mark_active

    (home / _BLOCKED).write_text(json.dumps({"reason": reason}), encoding="utf-8")
    mark_active(state)
    print(f"MO§ES governance: {reason}.", file=sys.stderr)


def _migrate(home: Path, state: Path) -> None:
    from .store import mark_active

    with tempfile.TemporaryDirectory(prefix=".staging-", dir=home) as work:
        chosen = None
        dangling: list[str] = []
        others: list[str] = []
        count = 0
        for tier_number, tier in enumerate(_tiers(state)):
            good, bad = [], []
            for source in dict.fromkeys(tier):
                count += 1
                stage = Path(work) / str(count)
                changed, problem = _stage(source, stage)
                if problem is None:
                    good.append((changed, source, stage))
                elif tier_number == 1 and not _has_store(source):
                    dangling.append(str(source))
                else:
                    bad.append((changed, source, problem))
            if good:
                good.sort(key=lambda item: item[0], reverse=True)
                newer_bad = [b for b in bad if b[0] > good[0][0]]
                if newer_bad:
                    _, source, problem = newer_bad[0]
                    return _block(home, state, f"the newest earlier state is unusable: {problem} ({source})")
                chosen = good[0]
                others = [str(item[1]) for item in good[1:]] + [str(b[1]) for b in bad]
                break
            if bad:
                _, source, problem = bad[0]
                return _block(home, state, f"{problem} ({source})")
            if dangling:
                return _block(home, state, f"its recorded state is missing ({dangling[0]})")
        if chosen is None:
            if (home / _BLOCKED).exists():
                print(f"MO§ES governance: {blocked_reason()}.", file=sys.stderr)
            return
        _, source, stage = chosen
        data = state.parent
        if data.exists():  # holds no store (e.g. only a ledger of read-only calls): keep it aside
            aside = data.with_name(f"data.before-migration-{time.time_ns()}")
            os.rename(data, aside)
        os.rename(stage, data)
        # Every earlier store was enforced simply by existing, so a later loss
        # of this copy must block rather than switch governance off.
        mark_active(state)
        notice = f"MO§ES governance: carried your existing state over from {source.parent}."
        if others or dangling:
            notice += (" Other earlier copies were found; the most recently changed usable one was used. Not used: "
                       + ", ".join(others + dangling) + ". Check /status.")
        (home / _DONE).write_text(json.dumps({"source": str(source), "not_used": others + dangling}), encoding="utf-8")
        (home / NOTICE_NAME).write_text(notice + "\n", encoding="utf-8")
        (home / _BLOCKED).unlink(missing_ok=True)
        print(notice, file=sys.stderr)
