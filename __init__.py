"""Sessemetry recorder — append-only tool-outcome ledger.

Runs in the agent/gateway process. Records ONLY: timestamp, tool name, hook
status, duration and session id. No arguments, no tool results, no prompt text,
and NO error text — a provider error can echo a credential or the prompt, so it
is never persisted. Every hook is fail-open: a storage error never affects a
tool call.

Retention: the ledger is trimmed to the newest MAX_LINES rows once it passes
MAX_BYTES. The check runs on every append (so short-lived CLI processes cannot
grow it forever). A real OS-level advisory lock serialises trim+append across
processes; the OS releases it if a writer dies, so a crashed process cannot
wedge the ledger. When the lock cannot be taken the row is dropped rather than
written into a race — losing one sample is better than losing acknowledged rows.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

_HOME = Path(os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"))
_DATA = _HOME / "plugin-data" / "sessemetry"
_LEDGER = _DATA / "tool_calls.jsonl"
_LOCKFILE = _DATA / ".ledger.lock"
_LOCK = threading.Lock()

MAX_LINES = 20_000
TRIM_HEADROOM = 1_000
MAX_BYTES = 4 * 1024 * 1024
TRIM_HEADROOM_BYTES = 8 * 1024
MAX_SESSION_CHARS = 512
MAX_DURATION_MS = 86_400_000
LOCK_TIMEOUT_S = 3.0

VALID_STATUS = frozenset({"ok", "error", "blocked", "cancelled", "timeout", "other"})


def safe_duration(value: Any) -> int:
    """Bounded millisecond count; never raises, never discards the outcome."""
    try:
        ms = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if ms < 0 or ms > MAX_DURATION_MS:
        return 0
    return ms


class _OsLock:
    """Crash-safe interprocess lock on a dedicated lock file.

    Uses msvcrt on Windows and fcntl elsewhere. The OS drops the lock when the
    holding process exits, so a crashed writer needs no recovery step.
    """

    def __init__(self, path: Path, timeout: float = LOCK_TIMEOUT_S):
        self.path = path
        self.timeout = timeout
        self._fh = None

    def __enter__(self) -> bool:
        try:
            self._fh = open(self.path, "a+b")
        except OSError:
            return False
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self._acquire()
                return True
            except (OSError, ValueError):
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.01)

    def _acquire(self) -> None:
        assert self._fh is not None
        try:
            import msvcrt                                   # Windows
            msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
        except ImportError:
            import fcntl                                    # POSIX
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def __exit__(self, *exc: Any) -> None:
        if self._fh is None:
            return None
        try:
            try:
                import msvcrt
                self._fh.seek(0)
                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            except ImportError:
                import fcntl
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except (OSError, ValueError):
            pass
        finally:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
        return None


def _trim() -> None:
    """Drop the oldest rows once the ledger is over its row or byte bound.

    Caller must hold the interprocess lock. The row bound is checked from the
    ledger itself (not from a cached counter), so it holds for compact rows that
    stay under MAX_BYTES.
    """
    try:
        if not _LEDGER.exists():
            return
        size = _LEDGER.stat().st_size
        lines = _LEDGER.read_text(encoding="utf-8", errors="replace").splitlines()
        if size <= MAX_BYTES and len(lines) <= MAX_LINES:
            return
        # Keep the newest rows that fit BOTH budgets. A row cap alone can retain a
        # suffix far larger than MAX_BYTES, which would make every later append
        # rewrite an oversized file.
        budget = MAX_BYTES - TRIM_HEADROOM_BYTES
        row_cap = MAX_LINES - TRIM_HEADROOM
        kept: list[str] = []
        used = 0
        for line in reversed(lines):
            width = len(line.encode("utf-8")) + 1
            if kept and (used + width > budget or len(kept) >= row_cap):
                break
            kept.append(line)
            used += width
        kept.reverse()
        tmp = _LEDGER.with_name(f".{_LEDGER.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, _LEDGER)
        finally:
            # A failed replace must not leave a copy of telemetry outside the
            # ledger's retention policy.
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _append(row: dict[str, Any], *, timeout: float = LOCK_TIMEOUT_S) -> bool:
    """Append under the interprocess lock. False when the lock could not be taken."""
    try:
        _DATA.mkdir(parents=True, exist_ok=True)
        with _OsLock(_LOCKFILE, timeout) as owned:
            if not owned:
                return False        # never mutate without ownership
            _trim()
            # A crash can leave a truncated final record. Sep it from the new row
            # so this append is not swallowed into one malformed line.
            needs_sep = False
            if _LEDGER.exists():
                try:
                    with _LEDGER.open("rb") as fh:
                        fh.seek(-1, 2)
                        needs_sep = fh.read(1) != b"\n"
                except OSError:
                    needs_sep = False
            created = not _LEDGER.exists()
            with _LEDGER.open("a", encoding="utf-8") as fh:
                if needs_sep:
                    fh.write("\n")
                fh.write(json.dumps(row, separators=(",", ":")) + "\n")
            if created:
                try:
                    os.chmod(_LEDGER, 0o600)     # profile-private telemetry
                except OSError:
                    pass
        return True
    except Exception:
        return False


def on_post_tool_call(**kwargs: Any) -> None:
    """Hermes calls plugin hooks with keyword arguments."""
    try:
        # Only an explicit, recognised success counts as ok: an absent, blank or
        # unknown status is "other", never an inferred success.
        raw_status = kwargs.get("status")
        status = raw_status.strip().lower() if isinstance(raw_status, str) else ""
        if status not in VALID_STATUS:
            status = "other"
        # One session-id contract at ingestion, mirrored by the summary endpoint.
        # Only a canonical string identifier is accepted: coercing a mapping (or
        # any other object) to text could persist its contents verbatim.
        raw_session = kwargs.get("session_id")
        if not isinstance(raw_session, str):
            return
        session = raw_session.strip()
        if not session or len(session) > MAX_SESSION_CHARS:
            return
        row = {
            "ts": round(time.time(), 3),
            "tool": raw_tool.strip()[:120] if isinstance(raw_tool := kwargs.get("tool_name"), str) and raw_tool.strip() else "unknown",
            "status": status,
            "ms": safe_duration(kwargs.get("duration_ms")),
            "session": session,
        }
        with _LOCK:
            _append(row)
    except Exception:
        pass


def register(ctx: Any) -> None:
    ctx.register_hook("post_tool_call", on_post_tool_call)
