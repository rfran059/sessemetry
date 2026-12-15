"""Sessemetry dashboard API — aggregates the append-only ledger on request."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

router = APIRouter()

def _hermes_home():
    """The Hermes home this process serves — mirrors the recorder's"""
    try:
        from hermes_constants import get_hermes_home
    except ModuleNotFoundError as exc:
        if exc.name != "hermes_constants":
            raise
        get_hermes_home = None
    if get_hermes_home is not None:
        return get_hermes_home()
    env = os.environ.get("HERMES_HOME", "").strip()
    if env:
        return Path(os.path.expanduser(os.path.expandvars(env)))
    suffix = os.environ.get("HERMES_DATA_DIR_SUFFIX", "")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip() \
            or str(Path.home() / "AppData" / "Local")
        return Path(base) / ("hermes" + suffix)
    return Path.home() / (".hermes" + suffix)


def _legacy_home():
    """The legacy-home root — mirrors __init__.py (test-only"""
    override = os.environ.get("SESSEMETRY_LEGACY_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(os.path.expandvars(override)))
    return Path.home() / ".hermes"


def _marker_snapshot_text(legacy_home: Path):
    """Newest marker generation's text (generations: `.upgrade-authorized`"""
    base = legacy_home / "plugin-data" / "sessemetry"
    try:
        names = sorted(p.name for p in base.glob(".upgrade-authorized*")
                       if p.is_file())
    except OSError:
        return None
    gens = []
    for name in names:
        if name == ".upgrade-authorized":
            gens.append((0, base / name))
        elif name.startswith(".upgrade-authorized."):
            suffix = name[len(".upgrade-authorized."):]
            # Canonical grammar (mirrors __init__.py): exactly six ASCII
            if len(suffix) == 6 and all("0" <= ch <= "9" for ch in suffix):
                gens.append((int(suffix), base / name))
    counts = {}
    for gen, _path in gens:
        counts[gen] = counts.get(gen, 0) + 1
    if any(c > 1 for c in counts.values()):
        return None  # ambiguous generations: fail closed
    if not gens:
        return None
    gens.sort(key=lambda g: g[0])
    try:
        named = gens[-1][1].read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return named or None


def _marker_authorizes(legacy_home: Path, home: Path) -> bool:
    """Trusted upgrade authorization, bound to one migration transaction —"""
    named = _marker_snapshot_text(legacy_home)
    if not named:
        return False
    parts = named.splitlines()
    want = str(home).rstrip("/\\")
    named_home = parts[0].strip().rstrip("/\\")
    if os.name == "nt":
        if named_home.lower() != want.lower():
            return False
    elif named_home != want:
        return False
    legacy = legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    if len(parts) < 2:
        return False
    try:
        st = legacy.stat()
    except OSError:
        return False
    return parts[1].strip() == f"{st.st_dev}:{st.st_ino}"


def _open_authorized_ledger(home: Path):
    """Open the CURRENT profile's ledger as one identity-checked snapshot."""
    destination = home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    try:
        return destination.open("rb"), destination
    except FileNotFoundError:
        pass  # genuinely absent NOW: legacy fallback below is legitimate
    except OSError as exc:
        raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc
    if os.name != "nt":
        return None, destination
    legacy_home = _legacy_home()
    _fh, _path, _ok = _try_authorized_legacy(legacy_home, home, destination)
    if _fh is not None:
        return _fh, _path

    # Cutover race: a migration may have published the destination AND
    try:
        return destination.open("rb"), destination
    except FileNotFoundError:
        if _ok == "io-error":
            # Marker authorized us, legacy inspection failed on I/O, and
            raise HTTPException(status_code=500, detail="tool ledger unavailable")
        return None, destination
    except OSError as exc:
        raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc


def _try_authorized_ledger_legacy(legacy_home, home, destination):
    """(handle, path, status) for the legacy ledger under the newest"""
    named = _marker_snapshot_text(legacy_home)
    if not named:
        return None, destination, False
    parts = named.splitlines()
    want = str(home).rstrip("/\\")
    named_home = parts[0].strip().rstrip("/\\") if parts else ""
    if os.name == "nt":
        if named_home.lower() != want.lower():
            return None, destination, False
    elif named_home != want:
        return None, destination, False
    if len(parts) < 2:
        return None, destination, False
    legacy = legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    try:
        fh = legacy.open("rb")
    except FileNotFoundError:
        return None, destination, False  # genuinely absent: denial
    except OSError:
        return None, destination, "io-error"
    try:
        st = os.fstat(fh.fileno())
        if parts[1].strip() != f"{st.st_dev}:{st.st_ino}":
            fh.close()
            return None, destination, False
    except OSError:
        fh.close()
        return None, destination, "io-error"
    return fh, legacy, True


def _try_authorized_legacy(legacy_home, home, destination):  # alias, mirror name
    return _try_authorized_ledger_legacy(legacy_home, home, destination)


def _retry_open_destination(destination: Path):
    """One freshness retry of the destination open after a full miss."""
    try:
        return destination.open("rb")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc


def _ledger_path():
    """Path form of _open_authorized_ledger's selection (kept for callers"""
    home = _hermes_home()
    fh, path = _open_authorized_ledger(home)
    if fh is not None:
        fh.close()
    return path

# Mirrors the recorder's ingestion contract exactly (MAX_SESSION_CHARS,
MAX_SESSION_CHARS = 512
VALID_STATUS = frozenset({"ok", "error", "blocked", "cancelled", "timeout", "other"})
MAX_DURATION_MS = 86_400_000


def safe_duration(value: Any) -> int:
    try:
        ms = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if ms < 0 or ms > MAX_DURATION_MS:
        return 0
    return ms


def _normalise_session(session: str) -> str:
    cleaned = (session or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="session must not be blank")
    if len(cleaned) > MAX_SESSION_CHARS:
        raise HTTPException(status_code=400, detail="session id too long")
    return cleaned


@router.get("/summary")
def summary(session: str = Query(..., min_length=1)) -> dict[str, Any]:
    wanted = _normalise_session(session)
    home = _hermes_home()

    total = 0
    ok = 0
    counts: dict[str, int] = defaultdict(int)
    tool_ok: dict[str, int] = defaultdict(int)
    tool_bad: dict[str, int] = defaultdict(int)
    ms_sum: dict[str, int] = defaultdict(int)
    ms_total = 0
    fh, _path = _open_authorized_ledger(home)
    if fh is None:
        # Coherent empty snapshot: _open_authorized_ledger's LAST action
        destination = home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
        fh = _retry_open_destination(destination)
    if fh is not None:
        try:
            # Aggregate from the ONE identity-checked handle: rows are
            raw = fh.read()
        except OSError as exc:
            raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc
        finally:
            fh.close()
        for chunk in raw.split(b"\n"):
            if chunk.endswith(b"\r"):
                chunk = chunk[:-1]
            line = chunk.decode("utf-8", errors="replace")
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if str(row.get("session") or "") != wanted:
                continue
            status = row.get("status")
            if not isinstance(status, str) or status not in VALID_STATUS:
                continue                       # never infer success
            ms = safe_duration(row.get("ms"))
            name = str(row.get("tool") or "unknown")
            total += 1
            counts[status] += 1
            ms_sum[name] += ms
            ms_total += ms
            if status == "ok":
                ok += 1
                tool_ok[name] += 1
            else:
                tool_bad[name] += 1

    top = sorted(
        (
            {
                "tool": name,
                "ok": tool_ok[name],
                "failed": tool_bad[name],
                "avg_ms": round(ms_sum[name] / max(1, tool_ok[name] + tool_bad[name])),
            }
            for name in set(tool_ok) | set(tool_bad)
        ),
        key=lambda r: (-r["failed"], -(r["failed"] + r["ok"])),
    )[:8]

    return {
        "session": wanted,
        "total": total,
        "ok": ok,
        "failed": total - ok,
        "by_status": dict(counts),
        "success_pct": round(100 * ok / total, 1) if total else None,
        "avg_ms": round(ms_total / total) if total else None,
        "top_tools": top,
    }
