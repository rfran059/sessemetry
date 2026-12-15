"""Sessemetry recorder — append-only tool-outcome ledger."""
from __future__ import annotations

import json
import os
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

def _hermes_home():
    """The Hermes home this process serves. Prefers Hermes' own resolver"""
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


def _platform_default_home():
    """Hermes' native platform-default home (no env, no override, no"""
    suffix = os.environ.get("HERMES_DATA_DIR_SUFFIX", "")
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA", "").strip() \
            or str(Path.home() / "AppData" / "Local")
        return Path(base) / ("hermes" + suffix)
    return Path.home() / (".hermes" + suffix)


def _legacy_home():
    """The legacy-home root for migration. SESSEMETRY_LEGACY_HOME overrides"""
    override = os.environ.get("SESSEMETRY_LEGACY_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(os.path.expandvars(override)))
    return Path.home() / ".hermes"


def _marker_candidates(legacy_home: Path):
    """All marker generation files, greatest generation last."""
    base = legacy_home / "plugin-data" / "sessemetry"
    try:
        names = [p.name for p in base.glob(".upgrade-authorized*")
                 if p.is_file()]
    except OSError:
        return []
    # Canonical generation format: bare name = generation 0; suffixed
    gens = []
    for name in names:
        if name == ".upgrade-authorized":
            gens.append((0, base / name))
        elif name.startswith(".upgrade-authorized."):
            suffix = name[len(".upgrade-authorized."):]
            # ONE canonical grammar: exactly six ASCII digits. Unpadded
            if len(suffix) == 6 and all("0" <= ch <= "9" for ch in suffix):
                gens.append((int(suffix), base / name))
    counts = {}
    for gen, _path in gens:
        counts[gen] = counts.get(gen, 0) + 1
    if any(c > 1 for c in counts.values()):
        return []  # ambiguous generations: fail closed, never guess
    gens.sort(key=lambda g: g[0])
    return [g[1] for g in gens]


def _marker_snapshot(legacy_home: Path):
    """ONE read of the newest marker generation: (named_home,"""
    candidates = _marker_candidates(legacy_home)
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


def _home_matches(named_home: str, home: Path) -> bool:
    want = str(home).rstrip("/\\")
    got = named_home.rstrip("/\\")
    if os.name == "nt":
        return got.lower() == want.lower()
    return got == want


def _marker_authorizes(legacy_home: Path, home: Path, snapshot=None) -> bool:
    """Trusted upgrade authorization bound to ONE migration transaction."""
    if snapshot is None:
        snapshot = _marker_snapshot(legacy_home)
    if snapshot is None:
        return False
    named_home, bound_identity = snapshot[0], snapshot[1]
    if not _home_matches(named_home, home):
        return False
    legacy = legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    try:
        st = legacy.stat()
    except OSError:
        return False
    return bound_identity == f"{st.st_dev}:{st.st_ino}"


def _open_authorized_source(legacy_home: Path, home: Path, snapshot=None):
    """Open the legacy ledger bound to its authorized identity."""
    if os.name != "nt":
        return None
    if snapshot is None:
        snapshot = _marker_snapshot(legacy_home)
    if snapshot is None or not _home_matches(snapshot[0], home):
        return None
    bound_identity = snapshot[1]
    legacy = legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    try:
        fh = legacy.open("rb")
    except OSError:
        return None
    try:
        st = os.fstat(fh.fileno())
        if bound_identity != f"{st.st_dev}:{st.st_ino}":
            fh.close()
            return None
    except OSError:
        fh.close()
        return None
    return fh, legacy, (st.st_dev, st.st_ino)


def _read_handle_records(fh) -> list[str]:
    """Records read from an OPEN handle, split on LF bytes with only CRLF"""
    fh.seek(0)
    raw = fh.read()
    rows = []
    for chunk in raw.split(b"\n"):
        if chunk.endswith(b"\r"):
            chunk = chunk[:-1]
        line = chunk.decode("utf-8", errors="replace")
        if line.strip():
            rows.append(line)
    return rows


def _path_identity_matches(path: Path, identity) -> bool:
    """True when `path` still names the authorized file identity."""
    try:
        st = path.stat()
    except OSError:
        return False
    return (st.st_dev, st.st_ino) == identity


def _retire_marker(legacy_home: Path, snapshot=None) -> None:
    """Retire the transaction marker generation this transaction acted on."""
    if snapshot is not None and len(snapshot) >= 4:
        marker = snapshot[3]
        try:
            current = marker.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return
        if current != snapshot[2]:
            return
    else:
        marker = legacy_home / "plugin-data" / "sessemetry" / ".upgrade-authorized"
    try:
        marker.unlink()
    except OSError:
        pass


def _same_file(a: Path, b: Path) -> bool:
    try:
        sa, sb = a.stat(), b.stat()
    except OSError:
        return False
    return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)


def _append_rows_lf_safe(destination: Path, rows) -> bool:
    """Append rows to `destination` LF-safely. Returns True only when the"""
    if not rows:
        return True
    try:
        needs_sep = False
        try:
            with destination.open("rb") as dfh:
                dfh.seek(-1, 2)
                needs_sep = dfh.read(1) != b"\n"
        except FileNotFoundError:
            needs_sep = False  # absent ledger: the append open creates it
        except (OSError, ValueError):
            # Empty file (seek before start) is fine without a separator;
            try:
                if destination.stat().st_size == 0:
                    needs_sep = False
                else:
                    return False
            except OSError:
                return False
        with destination.open("a", encoding="utf-8", newline="") as dfh:
            if needs_sep:
                dfh.write("\n")
            for ln in rows:
                dfh.write(ln + "\n")
    except OSError:
        return False
    return True
def _same_path(a: Path, b: Path) -> bool:
    """Path equivalence for lock/ledger comparison: resolved equality, and"""
    try:
        if a.resolve(strict=False) == b.resolve(strict=False):
            return True
    except (OSError, RuntimeError):
        pass
    if os.name == "nt":
        return str(a).lower() == str(b).lower()
    return False


def _durable_move(src: Path, dst: Path, replace_existing: bool) -> bool:
    """Durable name commit via MoveFileExW(MOVEFILE_WRITE_THROUGH) — the"""
    if os.name != "nt":
        try:
            if replace_existing:
                os.replace(src, dst)
            else:
                os.link(src, dst)
                try:
                    src.unlink()
                except OSError:
                    pass
            dfd = os.open(str(dst.parent), os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
            return True
        except OSError:
            return False
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.MoveFileExW.restype = ctypes.c_int
        flags = 0x00000008  # MOVEFILE_WRITE_THROUGH
        if replace_existing:
            flags |= 0x00000001  # MOVEFILE_REPLACE_EXISTING
        return bool(kernel32.MoveFileExW(str(src), str(dst), flags))
    except (OSError, AttributeError, ValueError):
        return False


def _fsync_file(fh) -> bool:
    """Durable sync or failure. Publication/merge/commit paths REQUIRE"""
    try:
        fh.flush()
        os.fsync(fh.fileno())
        return True
    except (OSError, ValueError):
        return False


_PROV_NAME = ".upgrade-provenance.json"


def _provenance_path(destination: Path) -> Path:
    return destination.parent / _PROV_NAME


def _canonical_marker_name(name) -> bool:
    """Only the two legal generation names: the base marker, or exactly
    six ASCII digits after a dot. Anything else (paths, separators,
    extra dots) is never a name we may join to a directory."""
    if not isinstance(name, str):
        return False
    if name == ".upgrade-authorized":
        return True
    prefix = ".upgrade-authorized."
    return name.startswith(prefix) and len(name) == len(prefix) + 6 \
        and name[len(prefix):].isdigit() and name[len(prefix):].isascii()


def _valid_provenance(data) -> bool:
    """ONE validated provenance shape shared by publication, merge,
    recovery, cleanup, and trim: a dict with a parseable 'dev:ino'
    source, a canonical-or-absent marker generation name, and
    non-negative integer counts in every multiset field."""
    if not isinstance(data, dict):
        return False
    try:
        dev, ino = str(data.get("source")).split(":", 1)
        int(dev), int(ino)
    except (ValueError, TypeError):
        return False
    marker = data.get("marker")
    if marker is not None and not _canonical_marker_name(marker):
        return False
    for field in ("baseline", "covered", "carried"):
        counts = data.get(field)
        if counts is None:
            continue
        if not isinstance(counts, dict) or not all(
                isinstance(k, str) and isinstance(v, int)
                and not isinstance(v, bool) and v >= 0
                for k, v in counts.items()):
            return False
    return True


def _provenance_state(destination: Path):
    """'absent' | 'unreadable' | parsed sidecar dict. Confirmed absence"""
    path = _provenance_path(destination)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "absent"
    except (OSError, UnicodeDecodeError):
        return "unreadable"
    try:
        data = json.loads(raw)
    except ValueError:
        return "unreadable"
    if not _valid_provenance(data):
        return "unreadable"
    return data


def _load_provenance(destination: Path, source_identity):
    """Provenance for THIS (source identity) transaction, or None."""
    data = _provenance_state(destination)
    if not isinstance(data, dict):
        return None
    if data.get("source") != f"{source_identity[0]}:{source_identity[1]}":
        return None
    return data


def _cleanup_completed_transaction(legacy_home, destination, marker_snapshot) -> None:
    """Finish cleanup of a transaction that committed but did not finish.
    Every state read goes through the strict shared parser, and no path is
    ever unlinked from unvalidated header text; any parse/type error means
    'state not understood: clean nothing' so ordinary appends proceed."""
    try:
        state = _provenance_state(destination)
        if not isinstance(state, dict):
            # Sidecar absent (marker retirement may remain) or unreadable
            # (uncertain: preserve it and touch nothing).
            if state != "absent" or not marker_snapshot or len(marker_snapshot) < 4:
                return
            try:
                dev, ino = str(marker_snapshot[1]).split(":", 1)
                marker_identity = (int(dev), int(ino))
            except (ValueError, TypeError):
                return
            header, _rows = _split_gen_header(_read_records(destination))
            if header is None or header.get("sessemetry_src") != \
                    f"{marker_identity[0]}:{marker_identity[1]}":
                return
            recorded = header.get("sessemetry_marker")
            if not _canonical_marker_name(recorded):
                return  # never join unvalidated header text to a directory
            if recorded == marker_snapshot[3].name:
                # Generation-bound: the header records the EXACT marker
                # generation that committed it.
                _retire_marker(legacy_home, marker_snapshot)
            else:
                # A NEWER generation supersedes the recorded one: retire
                # only the superseded file by its validated exact name;
                # the newest marker is never touched.
                try:
                    (legacy_home / "plugin-data" / "sessemetry"
                     / recorded).unlink()
                except OSError:
                    pass
            return
        identity = identity_of_text(state.get("source"))
        covered = state.get("covered")
        if not isinstance(covered, dict):
            return
        committed, _tail = _gen_committed(destination, identity, covered)
        if not committed:
            return
        if not _drop_provenance(destination):
            return  # denial: retry on the next append
        _retire_marker(legacy_home, marker_snapshot)
    except (OSError, ValueError, TypeError, UnicodeDecodeError):
        return  # state not understood: clean nothing

def _marker_gen_number(name):
    if not name or not name.startswith(".upgrade-authorized"):
        return None
    suffix = name[len(".upgrade-authorized"):].lstrip(".")
    if not suffix:
        return 0
    return int(suffix) if suffix.isdigit() else None


def _finish_replacement(destination, legacy_path, identity, marker_snapshot,
                        fh) -> bool:
    """Complete a recorded replacement transaction: recompute the target
    from the persisted record, rewrite durably, verify, retire the bound
    source via the identity-checked rename-aside protocol, then drop the
    sidecar and marker generation. Source rows are read ONLY from the
    opened identity-validated handle; retirement revalidates the same
    identity. Idempotent across crashes: a retry accounts for the source
    tail already committed in the generation header before adding new
    rows, so late appends merge once and independent identical
    destination rows survive as their own events. `fh` is the caller's
    fstat-validated handle: rows are read from it and it is closed here,
    never reopened by path."""
    rec = _load_provenance(destination, identity)
    if rec is None or "carried" not in rec:
        try:
            fh.close()
        except OSError:
            pass
        return False
    baseline = rec.get("baseline") or {}
    covered = rec.get("covered") or {}
    carried = rec.get("carried") or {}
    _hdr, prior = _split_gen_header(_read_records(destination))
    committed_tail = {}
    if _hdr is not None and _hdr.get("sessemetry_src") == \
            f"{identity[0]}:{identity[1]}" \
            and _hdr.get("sessemetry_covered") == _gen_digest(covered):
        _ht = _hdr.get("sessemetry_tail")
        if isinstance(_ht, dict):
            committed_tail = {r: c for r, c in _ht.items()
                              if isinstance(c, int) and c > 0}
    try:
        src_rows = _read_handle_records(fh) if fh is not None else []
        pool = Counter(covered) + Counter(carried) + Counter(committed_tail)
        source_tail = []
        for row in src_rows:
            if pool.get(row, 0) > 0:
                pool[row] -= 1
            else:
                source_tail.append(row)
        accounted = Counter(baseline) + Counter(covered) + Counter(committed_tail)
        dest_tail = []
        for row in prior:
            if accounted.get(row, 0) > 0:
                accounted[row] -= 1
            else:
                dest_tail.append(row)
        target = list(Counter(baseline).elements()) \
            + list(Counter(covered).elements()) \
            + list(Counter(committed_tail).elements()) + source_tail + dest_tail
        header_line = _gen_header_line(identity, covered,
                                       dict(Counter(committed_tail)
                                            + Counter(source_tail)),
                                       marker_snapshot[3].name)
        if Counter(prior) != Counter(target):
            if not _rewrite_merged(destination, target, header_line):
                return True  # pending; retry later
        verified = Counter(_split_gen_header(_read_records(destination))[1])
        if not all(verified.get(row, 0) >= c for row, c in Counter(target).items()):
            return True
        if fh is not None and _retire_source_name(fh, legacy_path, identity):
            fh = None
            if _drop_provenance(destination):
                _retire_marker(_legacy_home(), marker_snapshot)
        return True
    except OSError:
        return True
    finally:
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass


def _recover_replaced_source(legacy_home, legacy_path, destination, marker_snapshot) -> bool:
    """Recover a committed transaction whose source was REPLACED and then
    re-authorized for the replacement. Authorization is bound to the
    replacement's OPENED identity: the marker must name that identity and
    be a NEWER generation than the one recorded in the destination header
    (a stale marker leaves the replacement untouched). Rows carried from
    the recorded generation are accounted, never reimported; rows beyond
    them are merged once via a persisted replacement record. Returns True
    when the caller must stop."""
    if not destination.exists():
        return False  # nothing has been committed here yet
    try:
        fh = legacy_path.open("rb")
    except OSError:
        return False
    try:
        st = os.fstat(fh.fileno())
        identity = (st.st_dev, st.st_ino)
        if marker_snapshot is None or len(marker_snapshot) < 4                 or marker_snapshot[1] != f"{identity[0]}:{identity[1]}":
            return False  # marker does not name the replacement: untouched
        header, _rows = _split_gen_header(_read_records(destination))
        committed_gen = _marker_gen_number(
            (header or {}).get("sessemetry_marker"))             if header is not None else None
        new_gen = _marker_gen_number(marker_snapshot[3].name)
        prov = _provenance_state(destination)
        if isinstance(prov, dict) and prov.get("source") == f"{identity[0]}:{identity[1]}"                 and "carried" in prov:
            return _finish_replacement(destination, legacy_path, identity,
                                       marker_snapshot, fh)
        if not isinstance(prov, dict) or header is None:
            return False  # no old transaction to account for
        try:
            old_identity = identity_of_text(header.get("sessemetry_src"))
        except (ValueError, TypeError):
            return False
        if prov.get("source") != f"{old_identity[0]}:{old_identity[1]}":
            return False
        if committed_gen is None or new_gen is None or new_gen <= committed_gen:
            return False  # stale/equal marker: replacement untouched
        covered_old = prov.get("covered") or {}
        committed, tail_old = _gen_committed(destination, old_identity, covered_old)
        if not committed:
            return False
        carried = Counter(covered_old) + Counter(tail_old)
        pool = Counter(carried)
        netted = []
        for row in _read_handle_records(fh):
            if pool.get(row, 0) > 0:
                pool[row] -= 1
            else:
                netted.append(row)
        _hdr2, dest_rows = _split_gen_header(_read_records(destination))
        if not _store_replacement_record(destination, identity, dest_rows,
                                         netted, carried, marker_snapshot[3].name):
            return True
        return _finish_replacement(destination, legacy_path, identity,
                                   marker_snapshot, fh)
    except OSError:
        return False  # nothing recorded: proceed with the normal flow
    finally:
        try:
            fh.close()
        except OSError:
            pass


def identity_of_text(text_value):
    dev, ino = str(text_value).split(":", 1)
    return (int(dev), int(ino))


def _store_replacement_record(destination, identity, baseline_rows, netted_rows,
                              carried_counts, marker_name) -> bool:
    payload = json.dumps({
        "source": f"{identity[0]}:{identity[1]}",
        "baseline": dict(Counter(baseline_rows)),
        "covered": dict(Counter(netted_rows)),
        "carried": {r: c for r, c in carried_counts.items() if c > 0},
        "marker": marker_name,
    }, separators=(",", ":"))
    path = _provenance_path(destination)
    tmp = path.with_name(f".{_PROV_NAME}.{os.getpid()}.{time.time_ns()}.tmp")
    committed = False
    try:
        with tmp.open("x", encoding="utf-8", newline="") as fh:
            fh.write(payload)
            if not _fsync_file(fh):
                return False
        committed = _durable_move(tmp, path, replace_existing=True)
        return committed
    except OSError:
        return False
    finally:
        if not committed:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass


def _current_marker_name():
    """Name of the newest marker generation right now (None when none)."""
    cands = _marker_candidates(_legacy_home())
    return cands[-1].name if cands else None


def _store_provenance(destination: Path, source_identity, baseline_counts,
                      covered_counts, marker_name=None) -> bool:
    """Persist provenance (atomically: tmp + fsync + write-through move)"""
    payload = json.dumps({
        "source": f"{source_identity[0]}:{source_identity[1]}",
        "baseline": {row: c for row, c in baseline_counts.items() if c > 0},
        "covered": {row: c for row, c in covered_counts.items() if c > 0},
        "marker": marker_name if marker_name is not None else _current_marker_name(),
    }, separators=(",", ":"))
    path = _provenance_path(destination)
    tmp = path.with_name(f".{_PROV_NAME}.{os.getpid()}.{time.time_ns()}.tmp")
    committed = False
    try:
        with tmp.open("x", encoding="utf-8", newline="") as fh:
            fh.write(payload)
            if not _fsync_file(fh):
                return False
        committed = _durable_move(tmp, path, replace_existing=True)
        return committed
    except OSError:
        return False
    finally:
        # Cleanup AFTER the handle has closed (Windows cannot unlink an
        if not committed:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass


def _drop_provenance(destination: Path) -> bool:
    """Remove the provenance sidecar. Returns True only when the sidecar is"""
    try:
        _provenance_path(destination).unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _stable_trash(legacy_path: Path) -> Path:
    """The ONE discoverable retirement name. A crash after rename-aside"""
    return legacy_path.with_name("." + legacy_path.name + ".retire")


def _retire_source_name(fh, legacy_path: Path, identity) -> bool:
    """Retire the legacy NAME bound to the authorized identity. The"""
    try:
        fh.close()
    except OSError:
        pass
    trash = _stable_trash(legacy_path)
    try:
        legacy_path.rename(trash)
    except OSError:
        return False
    if not _path_identity_matches(trash, identity):
        try:
            trash.rename(legacy_path)
        except OSError:
            pass  # stable trash: next attempt restores or cleans up
        return False
    try:
        trash.unlink()
        return True
    except OSError:
        # Best effort: put the verified file back where it was. If even
        try:
            trash.rename(legacy_path)
        except OSError:
            pass
        return False


def _preclean_retirement(legacy_home, legacy_path: Path, identity,
                         destination, marker_snapshot) -> str:
    """Finish or undo an interrupted retirement (caller holds BOTH"""
    trash = _stable_trash(legacy_path)
    if not trash.exists():
        return "proceed"
    if marker_snapshot is None or len(marker_snapshot) < 2:
        return "retry"
    if not _path_identity_matches(trash, identity):
        if not legacy_path.exists():
            try:
                trash.rename(legacy_path)
                return "proceed"
            except OSError:
                return "retry"
        return "retry"  # foreign trash + present source: hands off
    # Identity matches. Require the committed generation proof before
    prov = _load_provenance(destination, identity)
    if prov is None:
        return "retry"  # cannot prove the generation committed
    # Bind to the EXACT authorization generation that committed the
    if prov.get("marker") and marker_snapshot[3].name != prov.get("marker"):
        return "retry"
    committed, _tail = _gen_committed(
        destination, identity, prov.get("covered") or {})
    if not committed:
        return "retry"
    try:
        trash.unlink()
    except OSError:
        return "retry"  # marker/provenance KEPT for the next attempt
    return "done"

def _gen_digest(counts) -> str:
    """Canonical digest of a row multiset (for generation headers)."""
    import hashlib
    h = hashlib.sha256()
    for row in sorted(counts):
        h.update(row.encode("utf-8"))
        h.update(bytes([0]))
        h.update(str(int(counts[row])).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()[:16]


def _gen_header_line(identity, covered_counts, tail_counts, marker_name=None) -> str:
    return json.dumps({
        "sessemetry_gen": 1,
        "sessemetry_src": f"{identity[0]}:{identity[1]}",
        "sessemetry_covered": _gen_digest(covered_counts),
        "sessemetry_tail": {r: c for r, c in tail_counts.items() if c > 0},
        "sessemetry_marker": marker_name,
    }, separators=(",", ":"))


def _header_identity(header):
    """(dev, ino) parsed from a generation header's source identity, or"""
    try:
        src = header.get("sessemetry_src") if isinstance(header, dict) else None
        dev, ino = str(src).split(":", 1)
        return (int(dev), int(ino))
    except (ValueError, TypeError, AttributeError):
        return None


def _split_gen_header(rows):
    """(header_dict|None, data_rows): a generation header is a leading"""
    if rows:
        try:
            first = json.loads(rows[0])
        except ValueError:
            return None, rows
        if isinstance(first, dict) and "sessemetry_gen" in first:
            return first, rows[1:]
    return None, rows


def _gen_committed(destination: Path, identity, covered_counts):
    """(committed, included_tail_counts): the destination's own header"""
    try:
        rows = _read_records(destination)
    except OSError:
        return False, {}
    header, _data = _split_gen_header(rows)
    if header is None:
        return False, {}
    if header.get("sessemetry_src") != f"{identity[0]}:{identity[1]}":
        return False, {}
    if header.get("sessemetry_covered") != _gen_digest(covered_counts):
        return False, {}
    tail = header.get("sessemetry_tail")
    if not isinstance(tail, dict):
        tail = {}
    return True, {r: int(c) for r, c in tail.items()
                  if isinstance(c, int) and c > 0}

def _row_ts(line: str):
    """Numeric ts of a ledger row for chronological ordering; rows whose"""
    try:
        row = json.loads(line)
        ts = row.get("ts") if isinstance(row, dict) else None
        if isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return 0.0
        return float(ts)
    except (ValueError, TypeError):
        return 0.0


def _rewrite_merged(destination: Path, merged_rows, header_line=None) -> bool:
    """Atomically rewrite `destination` to [header?]+rows in chronological"""
    merged = sorted(merged_rows, key=_row_ts)  # stable within equal ts
    lines = ([header_line] if header_line else []) + merged
    tmp = destination.with_name(f".{destination.name}.{os.getpid()}.{time.time_ns()}.tmp")
    committed = False
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
            if not _fsync_file(fh):
                return False
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        committed = _durable_move(tmp, destination, replace_existing=True)
        return committed
    except OSError:
        return False
    finally:
        # After-close cleanup: Windows cannot unlink an open tmp; the
        if not committed:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass


def _merged_target(baseline_counts, covered_counts, included_tail,
                   source_rows, current_rows, committed):
    """Deterministic merge target for one transaction, recomputed"""
    baseline = Counter({r: c for r, c in baseline_counts.items() if c > 0})
    covered = Counter({r: c for r, c in covered_counts.items() if c > 0})
    included_tail = Counter({r: c for r, c in (included_tail or {}).items()
                             if isinstance(c, int) and c > 0})
    included = (covered + included_tail) if committed else Counter()
    accounted = baseline + included
    dest_tail = []
    for row in current_rows:
        if accounted.get(row, 0) > 0:
            accounted[row] -= 1
        else:
            dest_tail.append(row)
    # Source side: rows already included in a committed generation are
    source_pool = Counter(included) if committed else Counter(covered)
    source_tail = []
    for row in source_rows:
        if source_pool.get(row, 0) > 0:
            source_pool[row] -= 1
        else:
            source_tail.append(row)
    new_tail = Counter(included_tail) if committed else Counter()
    for row in source_tail:
        new_tail[row] += 1
    if not committed:
        # Nothing published yet: covered rows join from the source side
        add_back = list(covered.elements())
        return (list(baseline.elements()) + add_back + source_tail
                + dest_tail), dict(new_tail)
    target = (list(baseline.elements()) + list(included.elements())
              + source_tail + dest_tail)
    return target, dict(new_tail)

def _migrate_legacy_ledger(home: Path, data: Path, ledger: Path) -> None:
    """Authorized one-time upgrade migration, called with the DESTINATION"""
    if os.name != "nt":
        return  # unsupported platform: never touch the legacy tree
    legacy_home = _legacy_home()
    legacy = legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl"
    legacy_lock_path = legacy_home / "plugin-data" / "sessemetry" / ".ledger.lock"
    # Same ledger or same lockfile: nothing to migrate, and acquiring the
    if _same_path(legacy, ledger) or _same_path(legacy_lock_path, data / ".ledger.lock"):
        return
    # Unmarked fast path: with NO marker generation present there is no
    if not _marker_candidates(legacy_home):
        return
    try:
        legacy.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    with _OsLock(legacy_lock_path, LOCK_TIMEOUT_S) as legacy_owned:
        if not legacy_owned:
            return  # legacy side busy: retry on a later append
        # ONE marker snapshot governs home authorization, source identity,
        snapshot = _marker_snapshot(legacy_home)
        if snapshot is None:
            return
        # Finish/undo an interrupted retirement BEFORE opening anew,
        _trash = _stable_trash(legacy_home / "plugin-data" / "sessemetry" / "tool_calls.jsonl")
        if _trash.exists():
            _sid = None
            try:
                _tst = _trash.stat()
                _sid = (_tst.st_dev, _tst.st_ino)
            except OSError:
                _sid = None
            _bound = snapshot[1] if snapshot else None
            # Destination-home authorization FIRST: a marker naming a
            if snapshot and _home_matches(snapshot[0], home):
                if _sid is not None and _bound == f"{_sid[0]}:{_sid[1]}":
                    _state = _preclean_retirement(
                        legacy_home, legacy, _sid, ledger, snapshot)
                    if _state == "done":
                        # Marker retires ONLY after the sidecar is
                        if _drop_provenance(ledger):
                            _retire_marker(legacy_home, snapshot)
                        return
                    if _state == "retry":
                        return  # marker + provenance retained; retry later
                elif not legacy.exists():
                    try:
                        _trash.rename(legacy)
                    except OSError:
                        pass
        # Restart-safe terminal cleanup: a transaction that COMMITTED but
        if not legacy.exists() and not _trash.exists() and snapshot \
                and _home_matches(snapshot[0], home):
            _cleanup_completed_transaction(legacy_home, ledger, snapshot)
        # A committed transaction whose SOURCE was then replaced (e.g. a
        # previous-version trim-by-replace) and re-authorized by a newer
        # marker: the old sidecar is foreign to the new identity, so
        # without this path every later append would defer forever.
        if snapshot and _home_matches(snapshot[0], home) \
                and _recover_replaced_source(legacy_home, legacy, ledger, snapshot):
            return
        opened = _open_authorized_source(legacy_home, home, snapshot)
        if opened is None:
            return
        fh, legacy_path, identity = opened
        destination = ledger
        try:
            try:
                data.mkdir(parents=True, exist_ok=True)
            except OSError:
                return
            try:
                rows_snapshot = _read_handle_records(fh)
            except OSError:
                return
            if destination.exists():
                _merge_source_into_destination(
                    fh, legacy_path, identity, destination,
                    rows_snapshot, snapshot)
                return
            # ONE provenance-state decision for publication and merge:
            # create the sidecar only on confirmed absence; an unreadable,
            # invalid, or foreign sidecar defers without mutation (it may
            # be the only record of an already-committed generation).
            _prov = _load_provenance(destination, identity)
            if _prov is None:
                if _provenance_state(destination) != "absent":
                    return  # uncertain state: never overwrite, retry later
                if not _store_provenance(
                        destination, identity, {}, dict(Counter(rows_snapshot)),
                        snapshot[3].name):
                    return  # provenance is a prerequisite for publication
                _prov = _load_provenance(destination, identity)
                if _prov is None:
                    return
            _covered = Counter(_prov.get("covered") or {})
            _pool = Counter(_covered)
            _tail = []
            for _r in rows_snapshot:
                if _pool.get(_r, 0) > 0:
                    _pool[_r] -= 1
                else:
                    _tail.append(_r)
            _publish_rows = list(Counter(_prov.get("baseline") or {}).elements()) \
                + list(_covered.elements()) + _tail
            _publish_header = _gen_header_line(
                identity, dict(_covered), dict(Counter(_tail)),
                snapshot[3].name)
            published = False
            tmp = destination.with_name(
                "." + destination.name + ".publish." + str(os.getpid()) + "." + str(time.time_ns()) + ".tmp")
            try:
                with tmp.open("x", encoding="utf-8", newline="") as dfh:
                    dfh.write(_publish_header + "\n")
                    for ln in _publish_rows:
                        dfh.write(ln + "\n")
                    if not _fsync_file(dfh):
                        raise OSError("publication sync failed")
                _thdr, verified_rows = _split_gen_header(_read_records(tmp))
                verified_tmp = Counter(verified_rows)
                if _thdr is not None and all(
                        verified_tmp.get(ln, 0) >= c
                        for ln, c in Counter(_publish_rows).items()):
                    # Atomic no-clobber durable publication: write-through
                    published = _durable_move(tmp, destination,
                                              replace_existing=False)
                    if not published and not destination.exists():
                        # No-clobber refused but the destination is STILL
                        # absent under BOTH locks: a write-through replace
                        # cannot overwrite anything a locked writer owns.
                        published = _durable_move(tmp, destination,
                                                  replace_existing=True)
                try:
                    tmp.unlink()
                except OSError:
                    pass
            except OSError:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass
                if destination.exists():
                    _merge_source_into_destination(
                        fh, legacy_path, identity, destination,
                        rows_snapshot, snapshot)
                    return
                return
            if not published:
                if destination.exists():
                    _merge_source_into_destination(
                        fh, legacy_path, identity, destination,
                        rows_snapshot, snapshot)
                return
            # Tail re-read: rows a legacy writer appended before
            if not _merge_tail_and_retire(
                    fh, legacy_path, identity, destination, snapshot):
                return  # source intact; next append retries
        finally:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass


def _merge_tail_and_retire(fh, legacy_path, identity, destination, marker_snapshot) -> bool:
    """Re-read the bound source handle; compute the v3 target from the"""
    legacy_home = _legacy_home()
    try:
        tail = _read_handle_records(fh)
        prior_all = _read_records(destination)
        _hdr, prior = _split_gen_header(prior_all)
        prov = _load_provenance(destination, identity)
        if prov is None:
            if _provenance_state(destination) != "absent":
                # Unreadable, invalid, or foreign sidecar: replacing it
                return False
            baseline = dict(Counter(prior))
            if not _store_provenance(destination, identity, baseline,
                                     dict(Counter(tail)),
                                     marker_snapshot[3].name):
                return False
            prov = _load_provenance(destination, identity)
            if prov is None:
                return False
        baseline = prov.get("baseline") or {}
        covered = prov.get("covered") or {}
        committed, included_tail = _gen_committed(
            destination, identity, covered)
        target, new_tail = _merged_target(
            baseline, covered, included_tail, tail, prior, committed)
        header_line = _gen_header_line(identity, covered, new_tail,
                                       marker_snapshot[3].name)
        already = (_hdr is not None and committed
                   and Counter(prior) == Counter(target)
                   and [_row_ts(r) for r in prior]
                       == sorted(_row_ts(r) for r in prior)
                   and _hdr.get("sessemetry_tail") == {
                       r: c for r, c in new_tail.items() if c > 0})
        if not already:
            if not _rewrite_merged(destination, target, header_line):
                return False  # destination untouched; retry later
        verified_all = _read_records(destination)
        _vhdr, verified_rows = _split_gen_header(verified_all)
        if _vhdr is None or _vhdr.get("sessemetry_src") != \
                f"{identity[0]}:{identity[1]}" or \
                _vhdr.get("sessemetry_covered") != _gen_digest(covered):
            return False  # generation did not commit as written; retry
        verified = Counter(verified_rows)
        if not all(verified.get(ln, 0) >= c for ln, c in Counter(target).items()):
            return False  # source intact; retry later
        if not _retire_source_name(fh, legacy_path, identity):
            return False  # replacement (if any) restored; source intact
        if not _drop_provenance(destination):
            return False  # sidecar denial: marker kept, cleanup retries
        _retire_marker(legacy_home, marker_snapshot)
        return True
    except OSError:
        return False  # source intact; next locked append retries

def _merge_source_into_destination(fh, legacy_path, identity, destination,
                                   rows_snapshot, marker_snapshot) -> None:
    """Generation-bound merge of the bound source handle into an existing"""
    try:
        _hdr, prior = _split_gen_header(_read_records(destination))
        if _load_provenance(destination, identity) is None:
            if _provenance_state(destination) != "absent":
                return  # uncertain state: never overwrite, retry later
            baseline = dict(Counter(prior))
            if not _store_provenance(destination, identity, baseline,
                                     dict(Counter(rows_snapshot)),
                                     marker_snapshot[3].name):
                return  # cannot prove provenance: source intact, retry
        _merge_tail_and_retire(fh, legacy_path, identity, destination, marker_snapshot)
    except OSError:
        pass  # source intact; next locked append retries

def _paths():
    """(home, data_dir, ledger, lockfile) resolved fresh for THIS operation."""
    home = _hermes_home()
    data = home / "plugin-data" / "sessemetry"
    ledger = data / "tool_calls.jsonl"
    return home, data, ledger, data / ".ledger.lock"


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
    """Crash-safe interprocess lock on a dedicated lock file."""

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
        # Lock at END of file, NOT byte zero: the previous recorder locked
        self._fh.seek(0, 2)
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
                self._fh.seek(0, 2)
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


def _count_newlines(path: Path) -> int:
    """Count JSONL rows without decoding or retaining the whole ledger."""
    count = 0
    last_byte = None
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            count += chunk.count(b"\n")
            last_byte = chunk[-1:]
    if last_byte not in (None, b"\n"):
        count += 1
    return count


def _read_records(path: Path) -> list[str]:
    """Read JSONL records split on LF only, in bytes before decoding."""
    raw = path.read_bytes()
    if not raw:
        return []
    parts = raw.split(b"\n")
    if parts and parts[-1] == b"":
        parts.pop()
    records = []
    for part in parts:
        if part.endswith(b"\r"):
            part = part[:-1]
        records.append(part.decode("utf-8", errors="replace"))
    return records


def _trim(ledger) -> bool:
    """Trim the oldest rows once the ledger is over its row or byte bound."""
    backup = ledger.with_name("." + ledger.name + ".pretrim-recovery")
    try:
        if not ledger.exists():
            return False
        # --- reconcile first: never restore OVER newer acknowledged rows
        if backup.exists():
            if _provenance_state(ledger) == "unreadable":
                # Transaction state uncertain: do not reconcile (a rewrite
                return False
            if not _reconcile_recovery(ledger, backup):
                return False  # live ledger intact; retry next append
        size = ledger.stat().st_size
        if size <= MAX_BYTES and _count_newlines(ledger) <= MAX_LINES:
            return False
        lines = _read_records(ledger)
        if size <= MAX_BYTES and len(lines) <= MAX_LINES:
            return False
        # Keep the newest rows that fit BOTH budgets. The generation
        header, lines = _split_gen_header(lines)
        header_bytes = 0
        if header is not None:
            # Post-retirement strip: once provenance is gone, the tail
            hid = _header_identity(header)
            if hid is not None:
                _pstate = _provenance_state(ledger)
                if _pstate == "unreadable":
                    # Transaction state uncertain: defer the rewrite
                    return False
                if _pstate == "absent":
                    header = {**header, "sessemetry_tail": {}}
            header_bytes = len(json.dumps(
                header, separators=(",", ":"), sort_keys=True).encode("utf-8")) + 1
            if header_bytes >= MAX_BYTES - TRIM_HEADROOM_BYTES:
                # Active metadata alone does not fit: reject explicitly
                return False
        budget = MAX_BYTES - TRIM_HEADROOM_BYTES - header_bytes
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
        return _commit_trim(ledger, backup, header, kept)
    except Exception:
        return False


def _reconcile_recovery(ledger: Path, backup: Path) -> bool:
    """Union-merge the stable recovery copy into the live ledger and"""
    try:
        current_all = _read_records(ledger)
        header, current = _split_gen_header(current_all)
        _bhdr, saved = _split_gen_header(_read_records(backup))
        have = Counter(current)
        extra = []
        for row in saved:
            if have.get(row, 0) > 0:
                have[row] -= 1
            else:
                extra.append(row)
        if not extra and _bhdr is None:
            # Backup is a subset: nothing to merge; consume it. Failure
            try:
                backup.unlink()
                return True
            except OSError:
                return False
        merged = current + extra
        header_line = current_all[0] if header is not None else None
        if _rewrite_merged(ledger, merged, header_line):
            try:
                backup.unlink()
            except OSError:
                return False  # ledger unioned, but backup unresolved
            return True
        return False
    except OSError:
        return False


def _commit_trim(ledger: Path, backup: Path, header, kept) -> bool:
    """Durable trim commit with recoverable-copy protocol: hardlink the"""
    lines = ([json.dumps(header, separators=(",", ":"), sort_keys=True)]
             if header is not None else []) + kept
    tmp = ledger.with_name(f".{ledger.name}.{os.getpid()}.{time.time_ns()}.tmp")
    have_backup = False
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
            if not _fsync_file(fh):
                try:
                    tmp.unlink()
                except OSError:
                    pass
                return False
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        try:
            os.link(ledger, backup)
            have_backup = True
        except FileExistsError:
            # Recovery name still occupied: reconciliation did not
            return False
        except OSError:
            # Hard links unsupported on this filesystem: fall back to a
            # durable byte COPY as the recovery generation (writes and
            # replacement still work here, so refusing forever would let
            # the ledger grow past both retention limits). The copy is
            # written to a TEMP name, synced, verified by read-back, and
            # only then published atomically at the recovery name — an
            # interrupted copy can never masquerade as a complete
            # recovery generation.
            _ctmp = backup.with_name(
                "." + backup.name + "." + str(os.getpid()) + "." + str(time.time_ns()) + ".tmp")
            try:
                original_bytes = ledger.read_bytes()
                with _ctmp.open("xb") as _bfh:
                    _bfh.write(original_bytes)
                    if not _fsync_file(_bfh):
                        raise OSError("recovery copy sync failed")
                if _ctmp.read_bytes() != original_bytes:
                    raise OSError("recovery copy verification failed")
                os.replace(_ctmp, backup)
                have_backup = True
            except OSError:
                try:
                    if _ctmp.exists():
                        _ctmp.unlink()
                except OSError:
                    pass
                return False
        durable = _durable_move(tmp, ledger, replace_existing=True)
        if not durable:
            if _durable_move(backup, ledger, replace_existing=True):
                return False  # restored; trim did not commit
            return False  # stable recovery copy retained deliberately
        try:
            backup.unlink()
        except OSError:
            pass
        return True
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _append(row: dict[str, Any], *, timeout: float = LOCK_TIMEOUT_S) -> bool:
    """Append under the interprocess lock. False when the lock could not be taken."""
    try:
        _home, data, ledger, lockfile = _paths()
        data.mkdir(parents=True, exist_ok=True)
        with _OsLock(lockfile, timeout) as owned:
            if not owned:
                return False        # never mutate without ownership
            _migrate_legacy_ledger(_home, data, ledger)
            _trim(ledger)
            # LF-safe append via the shared helper: an unreadable nonempty
            created = not ledger.exists()
            if not _append_rows_lf_safe(
                    ledger, [json.dumps(row, separators=(",", ":"))]):
                return False
            if created:
                try:
                    os.chmod(ledger, 0o600)     # profile-private telemetry
                except OSError:
                    pass
        return True
    except Exception:
        return False


def on_post_tool_call(**kwargs: Any) -> None:
    """Hermes calls plugin hooks with keyword arguments."""
    try:
        # Only an explicit, recognised success counts as ok: an absent, blank or
        raw_status = kwargs.get("status")
        status = raw_status.strip().lower() if isinstance(raw_status, str) else ""
        if status not in VALID_STATUS:
            status = "other"
        # One session-id contract at ingestion, mirrored by the summary endpoint.
        raw_session = kwargs.get("session_id")
        if not isinstance(raw_session, str):
            return
        session = raw_session.strip()
        if not session or len(session) > MAX_SESSION_CHARS:
            return
        raw_tool = kwargs.get("tool_name")
        tool = raw_tool.strip()[:120] if isinstance(raw_tool, str) and raw_tool.strip() else "unknown"
        row = {
            "ts": round(time.time(), 3),
            "tool": tool,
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
