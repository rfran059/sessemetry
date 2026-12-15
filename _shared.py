"""Shared trust helpers for the Sessemetry plugin.

Both halves of the plugin need the same answers: the agent-side recorder
(__init__.py) and the dashboard API (dashboard/plugin_api.py) must resolve the
Hermes home identically and must accept the same legacy-ledger upgrade markers.
Keeping that logic in one module prevents the two copies from drifting apart on
security-relevant checks.
"""
from __future__ import annotations

import os
from pathlib import Path


def hermes_home():
    """The Hermes home this process serves.

    Prefers Hermes' own resolver; otherwise honours HERMES_HOME, the data-dir
    suffix, and the platform default home (mirrors hermes_constants).
    """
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


def legacy_home():
    """The legacy-home root for migration.

    SESSEMETRY_LEGACY_HOME overrides the default ~/.hermes location.
    """
    override = os.environ.get("SESSEMETRY_LEGACY_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(os.path.expandvars(override)))
    return Path.home() / ".hermes"


def home_matches(named_home: str, home: Path) -> bool:
    """True when a marker's named home matches this process's Hermes home."""
    want = str(home).rstrip("/\\")
    got = named_home.rstrip("/\\")
    if os.name == "nt":
        return got.lower() == want.lower()
    return got == want


def marker_candidates(legacy_home: Path):
    """All canonical marker generation files, greatest generation last.

    Canonical generation format: the bare marker name is generation 0, and
    suffixed generations are exactly six ASCII digits after the dot. Anything
    else is ignored; duplicate generations fail closed by returning no
    candidates.
    """
    base = legacy_home / "plugin-data" / "sessemetry"
    try:
        names = [p.name for p in base.glob(".upgrade-authorized*")
                 if p.is_file()]
    except OSError:
        return []
    gens = []
    for name in names:
        if name == ".upgrade-authorized":
            gens.append((0, base / name))
        elif name.startswith(".upgrade-authorized."):
            suffix = name[len(".upgrade-authorized."):]
            # ONE canonical grammar: exactly six ASCII digits. Unpadded forms
            # and other suffixes are never treated as generations.
            if len(suffix) == 6 and all("0" <= ch <= "9" for ch in suffix):
                gens.append((int(suffix), base / name))
    counts = {}
    for gen, _path in gens:
        counts[gen] = counts.get(gen, 0) + 1
    if any(c > 1 for c in counts.values()):
        return []  # ambiguous generations: fail closed, never guess
    gens.sort(key=lambda g: g[0])
    return [g[1] for g in gens]


def marker_snapshot(legacy_home: Path):
    """ONE read of the newest marker generation.

    Returns (named_home, bound_identity, full_text, marker_path), or None when
    no valid generation exists, the text is unreadable, or it does not carry
    the two-line home + identity form.
    """
    candidates = marker_candidates(legacy_home)
    if not candidates:
        return None
    marker = candidates[-1]
    try:
        named = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    if not named:
        return None
    parts = named.splitlines()
    if len(parts) < 2:
        return None
    return parts[0].strip(), parts[1].strip(), named, marker


def marker_snapshot_text(legacy_home: Path):
    """Stripped text of the newest valid marker generation, or None."""
    candidates = marker_candidates(legacy_home)
    if not candidates:
        return None
    try:
        named = candidates[-1].read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return named or None


def open_authorized_ledger(legacy_home: Path, home: Path, snapshot=None):
    """Open the legacy ledger bound to the newest marker's authorized identity.

    Returns (handle, legacy_path, (dev, ino), True) when the marker authorizes
    this home and the opened file's fstat identity matches the bound one.
    Returns (None, legacy_path, None, "io-error") when authorization matched
    but opening or stating the ledger raised OSError, and
    (None, legacy_path, None, False) when denied, absent, or not on Windows.
    """
    legacy = legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    if os.name != "nt":
        return None, legacy, None, False
    if snapshot is None:
        snapshot = marker_snapshot(legacy_home)
    if snapshot is None or not home_matches(snapshot[0], home):
        return None, legacy, None, False
    bound_identity = snapshot[1]
    try:
        fh = legacy.open("rb")
    except FileNotFoundError:
        return None, legacy, None, False
    except OSError:
        return None, legacy, None, "io-error"
    try:
        st = os.fstat(fh.fileno())
        if bound_identity != f"{st.st_dev}:{st.st_ino}":
            fh.close()
            return None, legacy, None, False
    except OSError:
        fh.close()
        return None, legacy, None, "io-error"
    return fh, legacy, (st.st_dev, st.st_ino), True
