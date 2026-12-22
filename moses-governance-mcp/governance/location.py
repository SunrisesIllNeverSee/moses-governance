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


# Audit ledgers that early releases shipped inside the repository.
SHIPPED_LEDGER_SHA256 = frozenset({
    "01ba4719c80b6fe911b091a7c05124b64eeece964e09c058ef8f9805daca546b",
    "364671d64cdd8c0b2b83c157d36da534d410dd3e978840d59aaa1d2aa987fe99",
    "5e6d446c932e4f6eee4eb26a328d3c531223d2383257da77f17d9bf6bfd74348",
})


def plugin_root() -> Path:
    return Path(__file__).resolve().parents[2]


def governance_home_as_named() -> Path:
    """The home folder as configured, symlinks not followed. A relative
    MOSES_GOVERNANCE_HOME is relative to the user's home folder, never to the
    working directory, so every process finds the same folder
    (hooks/pre-execute.sh does the same)."""
    value = os.environ.get("MOSES_GOVERNANCE_HOME") or "~/.moses-governance"
    if value == "~" or value.startswith("~/"):
        value = value[2:]
    elif os.path.isabs(value):
        return Path(value)
    return Path.home() / value


def governance_home() -> Path:
    return governance_home_as_named().resolve()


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


def _dangling(path: Path) -> bool:
    return path.is_symlink() and not path.exists()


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

    if settled() or not (_candidates(state) or (home / _BLOCKED).exists()):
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

def _relative_home() -> str | None:
    """MOSES_GOVERNANCE_HOME if it is set to a relative path."""
    value = os.environ.get("MOSES_GOVERNANCE_HOME") or ""
    if not value or os.path.isabs(value) or value == "~" or value.startswith("~/"):
        return None
    return value


def unlocated_records_message(state: Path) -> str | None:
    """With a relative MOSES_GOVERNANCE_HOME, earlier versions kept their
    records inside whichever folder they started in. If none are found here they
    may be in another project, so "nothing found" must not mean "turned off".
    Returns why writes are blocked, or None.
    (hooks/pre-execute.sh applies the same rule when python3 cannot run.)"""
    from .store import is_marked_active

    value, home = _relative_home(), governance_home()
    if (not value or _has_store(state) or is_marked_active(state) or (home / _DONE).exists()
            or (home / _DECLINED).exists() or _candidates(state)):
        return None
    return (f'MO§ES governance cannot tell whether it was turned on: MOSES_GOVERNANCE_HOME is the relative path '
            f'"{value}" and no settings were found for it. Before 1.2.3 it meant a folder inside whichever project '
            f'Claude Code started in, so your settings may be in another project. Protected actions are blocked. '
            f'To recover, edit MOSES_GOVERNANCE_HOME yourself (shell profile or the "env" block of Claude Code '
            f'settings.json) to a full path, then restart Claude Code. Use the folder that holds your earlier '
            f'active-* files; if you never turned governance on, any full path will do, for example '
            f'"{Path.home() / ".moses-governance"}".')


def _record_homes() -> list[Path]:
    """Where activation records may be. Before 1.2.3 a relative
    MOSES_GOVERNANCE_HOME meant the working directory, so look there too."""
    homes = [governance_home()]
    value = _relative_home()
    if value:
        homes.append((Path.cwd() / value).resolve())
    return list(dict.fromkeys(homes))


def _records(state: Path) -> dict[Path, float]:
    """State paths that earlier versions recorded as active. Only a plugin's own
    default location counts; custom and test paths are left alone. The value is
    when the record was last written: the last time that store is known to
    have existed."""
    found: dict[Path, float] = {}
    for marker in (m for home in _record_homes() for m in sorted(home.glob("active-*"))):
        try:
            path = Path(marker.read_text(encoding="utf-8").strip())
            written = marker.stat().st_mtime
        except (OSError, UnicodeDecodeError):
            continue
        if path != state and path.parts[-3:] == ("moses-governance-mcp", "data", STATE_NAME):
            found[path] = max(written, found.get(path, 0.0))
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
    if _dangling(_db(state)) or _dangling(state) or _dangling(state.parent):
        return True  # a broken link is a problem to report, not an empty folder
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


def _candidates(state: Path) -> dict[Path, float | None]:
    """Every earlier store from every source, with the time of its activation
    record if it has one. The order only breaks ties."""
    records = _records(state)
    found: dict[Path, float | None] = {}
    for path in (_pick_in_root(plugin_root()), *records, *map(_pick_in_root, _sibling_roots())):
        if path is not None:
            found.setdefault(path, records.get(path))
    return found


# -- copying ------------------------------------------------------------------

_GOVERNANCE_FILES = frozenset({STATE_NAME, "constitution.json", "core_principles.json",
                               "amendments.jsonl", "lineage.json", "audit_default.jsonl"})


def _copy_tree(source: Path, target: Path, skip=lambda name: False, relative: Path = Path()) -> None:
    """Copy a data folder. A link to a governance file is copied as its
    contents; a broken or unreadable one stops the copy. Other links are left."""
    if not (source / relative).is_dir():
        return
    for path in sorted((source / relative).iterdir()):
        rel, name = relative / path.name, path.name
        if name in {".gitkeep", "hook_errors.log"} or name.startswith(f".{STATE_NAME}") \
                or name.startswith(STATE_NAME + ".sqlite3") or name.endswith(".lock") or skip(name):
            continue
        known = rel.parts[0] == "proposals" or name in _GOVERNANCE_FILES or name.startswith("audit_ledger")
        if path.is_symlink() and not known:
            continue
        if path.is_dir():
            _copy_tree(source, target, skip, rel)
        elif path.is_file():
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target / rel)
        elif known:
            raise OSError(f"{rel} is a broken link or not a regular file")


def _changed_on_disk(source: Path) -> float:
    db = _db(source)
    times = [0.0]
    for path in (db, db.with_name(db.name + "-wal"), source):
        for stat in (path.lstat, path.stat):  # a link and what it points to: the later change counts
            try:
                times.append(stat().st_mtime)
            except OSError:
                pass
    return max(times)


def _stage(source: Path, stage: Path) -> tuple[float, str | None, str | None]:
    """Copy one store into ``stage`` and verify the copy.
    Returns (time it last changed, problem or None, note or None)."""
    from .audit import AuditLedger, _ledger_lock
    from .store import GovernanceStore

    touched = _changed_on_disk(source)
    recorded = None  # time of the last committed transition
    note = None
    try:
        for link in (_db(source), source, source.parent):
            if _dangling(link):
                return max(touched, link.lstat().st_mtime), f"{link.name} is a broken link", None
        if not _has_store(source):
            return touched, "its recorded state is missing", None
        stage.mkdir(parents=True)
        legacy = source.parent.name == "data" and source.parent.parent.name != "moses-governance-mcp"
        ledger = source.parent / "audit_ledger.jsonl"
        lock = _ledger_lock(ledger) if (source.parent / "audit_ledger.jsonl.lock").exists() else None
        try:
            if lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if _db(source).exists():
                src = sqlite3.connect(_db(source).as_uri() + "?mode=ro", uri=True, timeout=15.0)
                dst = sqlite3.connect(_db(stage / STATE_NAME))
                try:
                    src.backup(dst)
                    last = src.execute("SELECT record_json FROM transitions ORDER BY generation DESC LIMIT 1").fetchone()
                finally:
                    dst.close()
                    src.close()
                if last:
                    recorded = float(json.loads(last[0])["timestamp"])
            if legacy:  # constitution and proposals sat with the MCP server
                _copy_tree(source.parent.parent / "moses-governance-mcp" / "data", stage,
                           skip=lambda n: n == STATE_NAME or n.startswith("audit_ledger"))
            _copy_tree(source.parent, stage)
            if ledger.exists():
                copy = stage / ledger.name
                if copy.read_bytes() != ledger.read_bytes():
                    raise OSError("the audit ledger did not copy intact")
                if not AuditLedger(copy).verify_integrity().get("valid"):
                    note = (f"The audit ledger from {source.parent} already failed verification; "
                            "it was carried over unchanged (see /audit).")
        finally:
            if lock:
                lock.close()
        staged = stage / STATE_NAME
        store = GovernanceStore(staged)
        if _db(staged).exists():
            report = store.verify()
            if not report.get("valid"):
                return max(touched, recorded or 0.0), f"its state does not verify ({report.get('reason')})", None
            store.export()  # make the JSON view match the database
        else:
            store._read_legacy_state()
        return recorded or touched, None, note
    except Exception as exc:
        return max(touched, recorded or 0.0), f"its state cannot be read ({type(exc).__name__}: {exc})", None


def _block(home: Path, state: Path, reason: str) -> None:
    from .store import mark_active

    (home / _BLOCKED).write_text(json.dumps({"reason": reason}), encoding="utf-8")
    mark_active(state)
    print(f"MO§ES governance: {reason}.", file=sys.stderr)


def _migrate(home: Path, state: Path) -> None:
    """Carry over the most recently changed usable store, unless a missing or
    unusable one is newer still (then block: it may have been stricter)."""
    from .store import mark_active

    with tempfile.TemporaryDirectory(prefix=".staging-", dir=home) as work:
        usable, broken = [], []
        for order, (source, record_time) in enumerate(_candidates(state).items()):
            if record_time is not None and not _chosen_by_user(source):
                broken.append((record_time, source, "its recorded state is missing"))
                continue
            stage = Path(work) / str(order)
            changed, problem, note = _stage(source, stage)
            if problem is None:
                usable.append((changed, order, source, stage, note))
            else:
                broken.append((max(changed, record_time or 0.0), source, problem))
        usable.sort(key=lambda item: (-item[0], item[1]))
        newer = [b for b in broken if not usable or b[0] > usable[0][0]]
        if newer:
            _, source, problem = max(newer, key=lambda item: item[0])
            return _block(home, state, f"the newest earlier state is unusable: {problem} ({source})")
        if not usable:
            if (home / _BLOCKED).exists():
                print(f"MO§ES governance: {blocked_reason()}.", file=sys.stderr)
            return
        _, _, source, stage, ledger_note = usable[0]
        others = [str(item[2]) for item in usable[1:]] + [str(item[1]) for item in broken]
        data = state.parent
        if data.exists():  # holds no store (e.g. only a ledger of read-only calls): keep it aside
            aside = data.with_name(f"data.before-migration-{time.time_ns()}")
            os.rename(data, aside)
        os.rename(stage, data)
        # Every earlier store was enforced simply by existing, so a later loss
        # of this copy must block rather than switch governance off.
        mark_active(state)
        notice = f"MO§ES governance: carried your existing state over from {source.parent}."
        if others:
            notice += (" Other earlier copies were found; the most recently changed usable one was used. Not used: "
                       + ", ".join(others) + ". Check /status.")
        if ledger_note:
            notice += " " + ledger_note
        (home / _DONE).write_text(json.dumps({"source": str(source), "not_used": others}), encoding="utf-8")
        (home / NOTICE_NAME).write_text(notice + "\n", encoding="utf-8")
        (home / _BLOCKED).unlink(missing_ok=True)
        print(notice, file=sys.stderr)


# -- the second ledger of a custom state file ---------------------------------

def _earlier_ledgers(state: Path) -> list[Path]:
    """Ledgers inside this install, installs recorded as active and sibling versions."""
    roots = [plugin_root(), *(path.parents[2] for path in _records(state)), *_sibling_roots()]
    return list(dict.fromkeys(of(root).with_name("audit_ledger.jsonl")
                              for root in roots for of in (_mcp_state, _legacy_state)))


def _bytes(path: Path) -> bytes | None:
    """The contents of a regular, readable file; otherwise None."""
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _has_entries(ledger: Path) -> bool:
    if not os.path.lexists(ledger):
        return False
    raw = _bytes(ledger)
    if raw is None:
        return True  # a problem to report
    raw = raw.replace(b"\r\n", b"\n")
    return bool(raw.strip()) and hashlib.sha256(raw).hexdigest() not in SHIPPED_LEDGER_SHA256


def _read_locked(ledger: Path) -> bytes | None:
    from .audit import _ledger_lock

    try:
        if not ledger.with_suffix(ledger.suffix + ".lock").exists():
            return _bytes(ledger)
        with _ledger_lock(ledger) as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            return _bytes(ledger)
    except OSError:
        return None


def _write_new(target: Path, data: bytes) -> None:
    """Create ``target`` whole or not at all; an existing file is never replaced."""
    handle, partial = tempfile.mkstemp(prefix=".copying-", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        try:
            os.link(partial, target)
        except FileExistsError:
            raise
        except OSError:  # no hard links on this disk; the caller holds the lock
            os.rename(partial, target)
    finally:
        if os.path.lexists(partial):
            os.unlink(partial)
    if target.read_bytes() != data:
        raise OSError(f"{target.name} did not copy intact")


def adopt_earlier_ledgers(state: Path, ledger: Path) -> None:
    """In 1.2.2 a custom state file had two audit ledgers: the MCP server's
    beside it (still the active one) and the hooks' and command-line scripts'
    inside the plugin. Bring the second along, once per source: as the active
    ledger if there is none, otherwise as a preserved file beside it. A copy that
    fails verification blocks until the operator uses the archive command.
    Originals are never changed."""
    from .audit import AuditLedger, _ledger_lock, earlier_record, prepare_ledger, save_earlier_record

    def waiting() -> list[Path]:
        record = earlier_record(ledger)
        if record.get("damaged"):
            return []  # blocked until the operator archives; see audit._release_held
        done, own = set(record["sources"]), os.path.realpath(ledger)
        return [p for p in _earlier_ledgers(state)
                if str(p) not in done and os.path.realpath(p) != own and _has_entries(p)]

    if not waiting():
        return
    prepare_ledger(ledger)  # strict from here on, so a damaged copy is not set aside by itself
    notes = []
    with _ledger_lock(ledger) as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        record = earlier_record(ledger)
        for source in sorted(waiting(), key=_changed_on_disk, reverse=True):
            data = _read_locked(source)
            held = None
            if data is None:
                held = f"{source} cannot be read (it is left where it is; fix its permissions to keep a copy)"
                note = f"MO§ES governance: the earlier audit ledger {source} cannot be read and was not copied."
            elif not os.path.lexists(ledger) or _bytes(ledger) == data:
                if not os.path.lexists(ledger):
                    _write_new(ledger, data)
                note = (f"MO§ES governance: the hook and command-line audit ledger from {source.parent} "
                        f"is now the audit ledger, {ledger}.")
            else:
                stem = f"audit_ledger.earlier-{hashlib.sha256(data).hexdigest()[:16]}"
                kept, number, wrong = ledger.with_name(f"{stem}.jsonl"), 0, []
                while os.path.lexists(kept) and _bytes(kept) != data:  # never replaced
                    wrong.append(kept.name)
                    number += 1
                    kept = ledger.with_name(f"{stem}-{number}.jsonl")
                if not os.path.lexists(kept):
                    _write_new(kept, data)
                note = (f"MO§ES governance: the hook and command-line audit ledger from {source.parent} is preserved "
                        f"as {kept}. The ledger beside your state file stays active.")
                if wrong:
                    held = f"{', '.join(wrong)} is damaged (a good copy is {kept.name})"
                elif not AuditLedger(kept).verify_integrity().get("valid"):
                    held = f"{kept.name} (from {source.parent}) is damaged"
            if held and not record.get("accepted"):
                record["held"].append(held)
                note += " It failed verification: protected actions are blocked until the operator runs /audit archive."
            record["sources"].append(str(source))
            notes.append(note)
        record.pop("accepted", None)
        save_earlier_record(ledger, record)
    if notes:
        home = governance_home()
        home.mkdir(parents=True, exist_ok=True)
        with (home / NOTICE_NAME).open("a", encoding="utf-8") as out:
            out.write("".join(note + "\n" for note in notes))
        print("\n".join(notes), file=sys.stderr)
