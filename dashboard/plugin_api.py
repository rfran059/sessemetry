"""Sessemetry dashboard API — aggregates the append-only ledger on request."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

router = APIRouter()


def _load_shared():
    """Load the shared trust helpers regardless of how this module was imported."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "sessemetry_shared", Path(__file__).resolve().parents[1] / "_shared.py")
    if spec is None or spec.loader is None:
        raise ImportError
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_SHARED = _load_shared()
_hermes_home = _SHARED.hermes_home
_legacy_home = _SHARED.legacy_home
_marker_snapshot_text = _SHARED.marker_snapshot_text


def _open_authorized_ledger(home: Path):
    """Open the CURRENT profile's ledger as one identity-checked snapshot.

    Returns (handle, path) with an open binary handle, or (None, destination)
    when the ledger is genuinely absent. A legacy ledger under an authorized
    marker is read only while the destination is absent; after a cutover race
    the destination is retried once before giving up.
    """
    destination = home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    try:
        return destination.open("rb"), destination
    except FileNotFoundError:
        pass  # genuinely absent NOW: the legacy fallback below is legitimate
    except OSError as exc:
        raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc
    if os.name != "nt":
        return None, destination
    legacy_home = _legacy_home()
    _fh, _path, _ok = _try_authorized_legacy(legacy_home, home, destination)
    if _fh is not None:
        return _fh, _path

    # Cutover race: a migration may have published the destination after the
    # first open attempt and before the legacy lookup ran. Retry the
    # destination once; only a still-absent destination under an io-error
    # authorization is reported as unavailable.
    try:
        return destination.open("rb"), destination
    except FileNotFoundError:
        if _ok == "io-error":
            # The marker authorized us, legacy inspection failed on I/O, and
            # the destination is still missing: report unavailable, not zero.
            raise HTTPException(status_code=500, detail="tool ledger unavailable")
        return None, destination
    except OSError as exc:
        raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc


def _try_authorized_ledger_legacy(legacy_home, home, destination):
    """Try the legacy ledger under the newest authorized marker.

    Returns (handle, legacy_path, True) on success,
    (None, destination, False) when denied or absent, and
    (None, destination, "io-error") when the marker authorized the transaction
    but opening or stating the ledger raised OSError.
    """
    fh, legacy, _identity, status = _SHARED.open_authorized_ledger(
        legacy_home, home)
    if fh is not None:
        return fh, legacy, True
    return None, destination, status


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


# Mirrors the recorder's ingestion contract exactly:
# MAX_SESSION_CHARS, VALID_STATUS, and MAX_DURATION_MS agree with __init__.py.
MAX_SESSION_CHARS = 512
VALID_STATUS = frozenset({"ok", "error", "blocked", "cancelled", "timeout", "other"})
MAX_DURATION_MS = 86_400_000


def safe_duration(value: Any) -> int:
    """Bounded millisecond count; never raises, never discards the outcome."""
    try:
        ms = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    if ms < 0 or ms > MAX_DURATION_MS:
        return 0
    return ms


def _normalise_session(session: str) -> str:
    """Strip a session id and reject blank or overlong values."""
    cleaned = (session or "").strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="session must not be blank")
    if len(cleaned) > MAX_SESSION_CHARS:
        raise HTTPException(status_code=400, detail="session id too long")
    return cleaned


@router.get("/summary")
def summary(session: str = Query(..., min_length=1)) -> dict[str, Any]:
    """Aggregate one focused session's tool outcomes from the ledger."""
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
        # Coherent empty snapshot: the open above reported confirmed absence,
        # so one freshness retry decides whether the ledger exists now.
        destination = home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
        fh = _retry_open_destination(destination)
    if fh is not None:
        try:
            # Aggregate from the ONE identity-checked handle: rows are read
            # once, then the handle is closed before parsing.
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
