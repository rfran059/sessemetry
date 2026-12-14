"""Sessemetry dashboard API — aggregates the append-only ledger on request.

Whole-session aggregate: no time window, so a long session is never clipped by
the query itself.

Error contract: a missing ledger is an empty ledger (zeros), but any other
storage failure is a 500 rather than a misleading "nothing recorded" reading.
Only rows carrying a recognised status are counted; an unrecognised status is
never inferred as success.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

router = APIRouter()

_HOME = Path(os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes"))
_LEDGER = _HOME / "plugin-data" / "sessemetry" / "tool_calls.jsonl"

# Mirrors the recorder's ingestion contract exactly.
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

    total = 0
    counts: dict[str, int] = defaultdict(int)
    tool_ok: dict[str, int] = defaultdict(int)
    tool_bad: dict[str, int] = defaultdict(int)
    ms_sum: dict[str, int] = defaultdict(int)
    ms_total = 0
    try:
        with _LEDGER.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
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
                    tool_ok[name] += 1
                else:
                    tool_bad[name] += 1
    except FileNotFoundError:
        pass                      # no ledger yet: legitimately empty
    except OSError as exc:        # permission denied, I/O error: do not pretend empty
        raise HTTPException(status_code=500, detail="tool ledger unavailable") from exc

    ok = counts.get("ok", 0)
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
