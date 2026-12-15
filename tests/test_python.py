"""Sessemetry recorder + API tests. Stdlib only (unittest), temp HERMES_HOME."""
import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _HomeMixin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sessemetry-")
        self._old = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self.tmp

    def tearDown(self):
        if self._old is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._old


class RecorderTest(_HomeMixin):
    def setUp(self):
        super().setUp()
        self.rec = _load("sessemetry_rec", ROOT / "__init__.py")
        self.led = Path(self.tmp) / "plugin-data/sessemetry/tool_calls.jsonl"

    def rows(self):
        # Byte-based oracle: split raw bytes on LF, so neither universal-
        raw = self.led.read_bytes()
        return [json.loads(p.decode("utf-8"))
                for p in raw.split(b"\n") if p.strip()]

    def test_register_hook(self):
        seen = {}

        class Ctx:
            def register_hook(self, name, fn):
                seen[name] = fn

        self.rec.register(Ctx())
        self.assertIn("post_tool_call", seen)

    def test_row_shape_has_no_error_text(self):
        self.rec.on_post_tool_call(tool_name="terminal", status="error", session_id="s1",
                                   duration_ms=5,
                                   error_message="authentication failed: password=demo123!")
        rows = self.rows()
        self.assertEqual(set(rows[0]), {"ts", "tool", "status", "ms", "session"})
        blob = json.dumps(rows)
        self.assertNotIn("demo123", blob, "error text must never be persisted")
        self.assertNotIn("password", blob)
        self.assertNotIn("authentication", blob)

    def test_invalid_duration_does_not_discard_the_outcome(self):
        self.rec.on_post_tool_call(tool_name="terminal", status="error", session_id="s1",
                                   duration_ms="not-a-number")
        rows = self.rows()
        self.assertEqual(len(rows), 1, "the failed call must still be recorded")
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[0]["ms"], 0)

    def test_status_is_allowlisted(self):
        self.rec.on_post_tool_call(tool_name="t", status="ok", session_id="s1")
        self.rec.on_post_tool_call(tool_name="t", status="weird", session_id="s1")
        self.assertEqual([r["status"] for r in self.rows()], ["ok", "other"])

    def test_blank_and_overlong_sessions_are_not_recorded(self):
        for sid in ("", "   ", None, "s" * 513):
            self.rec.on_post_tool_call(tool_name="t", status="ok", session_id=sid)
        self.assertFalse(self.led.exists())

    def test_session_id_is_trimmed_once(self):
        self.rec.on_post_tool_call(tool_name="t", status="ok", session_id="  A  ")
        self.assertEqual(self.rows()[0]["session"], "A")

    def test_fail_open_on_garbage(self):
        self.rec.on_post_tool_call()
        self.rec.on_post_tool_call(status=None, tool_name=None, duration_ms=None, session_id="x")

    def test_structured_identifiers_are_not_coerced(self):
        # A mapping in session_id or tool_name must not be stringified into the
        self.rec.on_post_tool_call(tool_name="t", status="ok",
                                   session_id={"token": "sk-secret-123"})
        self.rec.on_post_tool_call(tool_name={"secret": "sk-secret-123"}, status="ok",
                                   session_id="s1")
        if self.led.exists():
            blob = self.led.read_text(encoding="utf-8")
            self.assertNotIn("sk-secret-123", blob)
        rows = self.rows() if self.led.exists() else []
        self.assertEqual([r["session"] for r in rows], ["s1"], "only the string id survives")
        self.assertEqual(rows[0]["tool"], "unknown", "a non-string tool name is not coerced")

    def test_retention_is_byte_bounded_not_only_row_bounded(self):
        # Wide rows that stay under the row cap must still be trimmed to the byte
        self.rec.MAX_BYTES = 64 * 1024
        self.rec.TRIM_HEADROOM_BYTES = 8 * 1024
        self.led.parent.mkdir(parents=True, exist_ok=True)
        row = json.dumps({"ts": 1, "tool": "t", "status": "ok", "ms": 1,
                          "session": "s", "pad": "x" * 900})
        self.led.write_text((row + "\n") * 200, encoding="utf-8")
        self.assertGreater(self.led.stat().st_size, self.rec.MAX_BYTES)
        self.rec.on_post_tool_call(tool_name="fresh", status="ok", session_id="s")
        self.assertLessEqual(self.led.stat().st_size, self.rec.MAX_BYTES,
                             "the trimmed ledger must fit the byte budget")
        self.assertLess(len(self.rows()), 200)

    def test_absent_or_blank_status_is_not_success(self):
        for status in (None, "", "   "):
            self.rec.on_post_tool_call(tool_name="t", status=status, session_id="s1")
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["other", "other", "other"],
                         "an absent status must never be recorded as ok")

    def test_retention_keeps_newest(self):
        self.led.parent.mkdir(parents=True, exist_ok=True)
        self.led.write_text(
            "".join(json.dumps({"ts": i, "tool": "t", "status": "ok", "ms": 1,
                                "session": "s", "pad": "x" * 200}) + "\n"
                    for i in range(30_000)),
            encoding="utf-8")
        self.rec.on_post_tool_call(tool_name="fresh", status="ok", session_id="s")
        rows = self.rows()
        self.assertLessEqual(len(rows), self.rec.MAX_LINES)
        self.assertEqual(rows[-1]["tool"], "fresh")
        self.assertGreater(rows[-1]["ts"], 1_000_000)

    def test_row_cap_is_enforced_for_compact_rows(self):
        # Compact rows stay well under MAX_BYTES, so only the row bound can trim.
        self.led.parent.mkdir(parents=True, exist_ok=True)
        self.led.write_text(
            "".join(json.dumps({"ts": i, "tool": "t", "status": "ok", "ms": 1,
                                "session": "s"}) + "\n" for i in range(25_000)),
            encoding="utf-8")
        self.assertLess(self.led.stat().st_size, self.rec.MAX_BYTES, "fixture must stay under the byte bound")
        self.rec.on_post_tool_call(tool_name="fresh", status="ok", session_id="s")
        rows = self.rows()
        self.assertLessEqual(len(rows), self.rec.MAX_LINES)
        self.assertEqual(rows[-1]["tool"], "fresh")

    def test_truncated_tail_does_not_swallow_the_next_append(self):
        self.led.parent.mkdir(parents=True, exist_ok=True)
        good = json.dumps({"ts": 1, "tool": "before", "status": "ok", "ms": 1, "session": "s"})
        self.led.write_text(good + "\n" + '{"ts": 2, "tool": "cut"', encoding="utf-8")
        self.rec.on_post_tool_call(tool_name="after", status="ok", session_id="s")
        # The new outcome must be its own parseable line.
        parsed = []
        for line in self.led.read_text(encoding="utf-8").splitlines():
            try:
                parsed.append(json.loads(line))
            except ValueError:
                continue
        self.assertIn("after", [r.get("tool") for r in parsed])
        api = _load("sessemetry_api_tail", ROOT / "dashboard/plugin_api.py")
        self.assertEqual(api.summary(session="s")["total"], 2)

    def test_os_lock_acquires_and_releases_nonempty_lockfile(self):
        _home, data, _ledger, lockfile = self.rec._paths()
        data.mkdir(parents=True, exist_ok=True)
        lockfile.write_bytes(b"x")
        lock = self.rec._OsLock(lockfile, 1.0)
        self.assertTrue(lock.__enter__(), "acquisition must seek to byte 0 before locking")
        contender = self.rec._OsLock(lockfile, 0.05)
        self.assertFalse(contender.__enter__(), "a second handle must not acquire the held byte")
        lock.__exit__(None, None, None)
        contender2 = self.rec._OsLock(lockfile, 1.0)
        self.assertTrue(contender2.__enter__(), "release at byte 0 must free the lock")
        contender2.__exit__(None, None, None)

    def test_os_lock_probes_eof_independently(self):
        # Independent Windows probe at END of file (the previous
        if os.name != "nt":
            self.skipTest("Windows msvcrt probe")
        import msvcrt

        _home, data, _ledger, lockfile = self.rec._paths()
        data.mkdir(parents=True, exist_ok=True)
        lockfile.write_bytes(b"x")
        lock = self.rec._OsLock(lockfile, 1.0)
        self.assertTrue(lock.__enter__())
        probe = open(lockfile, "a+b")
        try:
            probe.seek(0, 2)
            with self.assertRaises(OSError):
                msvcrt.locking(probe.fileno(), msvcrt.LK_NBLCK, 1)
        finally:
            lock.__exit__(None, None, None)
        try:
            probe.seek(0, 2)
            msvcrt.locking(probe.fileno(), msvcrt.LK_NBLCK, 1)
            probe.seek(0, 2)
            msvcrt.locking(probe.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            probe.close()

    def test_trim_preserves_standalone_cr_inside_records(self):
        # A bare CR is legal JSON whitespace between members. Universal-newline
        cr = bytes([13])
        self.led.parent.mkdir(parents=True, exist_ok=True)
        rows_in = []
        for i in range(200):
            record = ('{"ts": ' + str(i) + ',' + chr(13) + '"tool": "t' + str(i)
                      + '", "status": "ok", "ms": 1, "session": "s", "pad": "'
                      + ("x" * 900) + '"}')
            rows_in.append(record.encode("utf-8"))
        payload = b"\n".join(rows_in) + b"\n"
        self.assertNotIn(b"\r\n", payload)  # bare CRs only, no CRLF endings
        self.led.write_bytes(payload)
        old_max = self.rec.MAX_BYTES
        self.rec.MAX_BYTES = 64 * 1024
        try:
            self.assertTrue(self.rec._trim(self.led))
            kept = self.rows()
            self.assertTrue(kept, "trim must retain records")
            self.assertEqual(kept[-1]["ts"], 199)
            self.assertTrue(all(isinstance(r.get("ts"), int) for r in kept))
        finally:
            self.rec.MAX_BYTES = old_max

    def test_trim_preserves_unicode_separators_inside_records(self):
        # U+2028/U+0085 are legal inside JSON strings. LF-only splitting must
        self.led.parent.mkdir(parents=True, exist_ok=True)
        sep = "\u2028\u0085"


        rows_in = []
        for i in range(200):
            rows_in.append(json.dumps(
                {"ts": i, "tool": f"t{i}{sep}", "status": "ok", "ms": 1,
                 "session": f"s{sep}", "pad": "x" * 900}, ensure_ascii=False))
        self.led.write_text("".join(r + "\n" for r in rows_in), encoding="utf-8")
        old_max = self.rec.MAX_BYTES
        self.rec.MAX_BYTES = 64 * 1024
        try:
            self.assertTrue(self.rec._trim(self.led))
            kept = self.rows()
            self.assertTrue(kept, "trim must retain records")
            for row in kept:
                self.assertIn(sep, row["tool"])
                self.assertIn(sep, row["session"])
            self.assertEqual(kept[-1]["ts"], 199)
        finally:
            self.rec.MAX_BYTES = old_max

    def test_trim_counts_compact_legacy_rows_below_fast_path_bytes(self):
        # 20,001 compact legacy rows occupy ~600KB (< 40*MAX_LINES) yet exceed
        self.led.parent.mkdir(parents=True, exist_ok=True)
        compact = '{"session":"s","status":"ok"}'
        self.led.write_text((compact + "\n") * (self.rec.MAX_LINES + 1), encoding="utf-8")
        self.assertLess(self.led.stat().st_size, 40 * self.rec.MAX_LINES)
        self.assertTrue(self.rec._trim(self.led), "compact over-cap ledger must still trim")
        self.assertLessEqual(len(self.rows()), self.rec.MAX_LINES)

        # Same over-cap file WITHOUT a trailing newline: the final record must
        self.led.write_text("\n".join([compact] * (self.rec.MAX_LINES + 1)), encoding="utf-8")
        self.assertEqual(self.rec._count_newlines(self.led), self.rec.MAX_LINES + 1)
        self.assertTrue(self.rec._trim(self.led), "unterminated final record must still count")
        self.assertLessEqual(len(self.rows()), self.rec.MAX_LINES)

    def test_trim_early_out_and_replace_failure_recovery(self):
        self.led.parent.mkdir(parents=True, exist_ok=True)
        calls = []
        reads = []
        real_count = self.rec._count_newlines
        real_read_records = self.rec._read_records

        def counting(path):
            calls.append(path)
            return real_count(path)

        def spying_read_records(path):
            reads.append(path)
            return real_read_records(path)

        self.rec._count_newlines = counting
        self.rec._read_records = spying_read_records
        try:
            self.led.write_text('{"ts":1,"tool":"old","status":"ok","ms":1,"session":"s"}\n', encoding="utf-8")
            self.assertFalse(self.rec._trim(self.led), "small ledger must take the early-out")
            self.assertEqual(len(calls), 1, "small ledger is counted in chunks")
            self.assertEqual(reads, [], "early-out must not decode records at all")
        finally:
            self.rec._count_newlines = real_count
            self.rec._read_records = real_read_records

        # Large-but-under-cap ledger (>1 chunk, >800KB): chunked counting alone
        wide_rows = [json.dumps({"ts": i, "tool": "t", "status": "ok", "ms": 1,
                                  "session": "s", "pad": "x" * 3000}) for i in range(400)]
        self.led.write_text("".join(r + "\n" for r in wide_rows), encoding="utf-8")
        self.assertGreater(self.led.stat().st_size, 40 * self.rec.MAX_LINES)
        self.assertLess(self.led.stat().st_size, self.rec.MAX_BYTES)
        del reads[:]
        self.rec._read_records = spying_read_records
        try:
            self.assertFalse(self.rec._trim(self.led), "large under-cap ledger needs no trim")
            self.assertEqual(reads, [], "large under-cap ledger must not be decoded")
        finally:
            self.rec._read_records = real_read_records

        def numbered(i, pad="x" * 900):
            return json.dumps({"ts": i, "tool": f"t{i}", "status": "ok", "ms": 1,
                               "session": "s", "pad": pad})

        fixture = [numbered(i) for i in range(200)]
        self.led.write_text("".join(line + "\n" for line in fixture), encoding="utf-8")
        old_max = self.rec.MAX_BYTES
        budget = 64 * 1024
        self.rec.MAX_BYTES = budget
        try:
            # Independently compute the expected newest suffix under both budgets.
            byte_budget = budget - self.rec.TRIM_HEADROOM_BYTES
            row_cap = self.rec.MAX_LINES - self.rec.TRIM_HEADROOM
            expected = []
            used = 0
            for line in reversed(fixture):
                width = len(line.encode("utf-8")) + 1
                if expected and (used + width > byte_budget or len(expected) >= row_cap):
                    break
                expected.append(line)
                used += width
            expected.reverse()
            # The recorder always keeps at least the newest row.
            if not expected:
                expected = fixture[-1:]

            self.assertTrue(self.rec._trim(self.led), "oversized ledger must trim")
            self.assertLessEqual(self.led.stat().st_size, budget,
                                 "trimmed ledger must fit the ACTIVE byte budget")
            self.assertEqual(self.led.read_text(encoding="utf-8"),
                             "".join(line + "\n" for line in expected),
                             "retained ledger must be exactly the newest suffix")
            kept = self.rows()
            self.assertEqual([r["ts"] for r in kept],
                             [json.loads(line)["ts"] for line in expected])

            original = "".join(numbered(10_000 + i) + "\n" for i in range(200))
            self.led.write_text(original, encoding="utf-8")
            real_move = self.rec._durable_move
            reached = {"commit": False, "restore": False}

            def failing_move(src, dst, replace_existing):
                # Real replacement happens, then the commit reports
                if dst == self.led and ".pretrim-recovery" not in str(src):
                    reached["commit"] = True
                    real_move(src, dst, replace_existing)
                    return False
                if dst == self.led and ".pretrim-recovery" in str(src):
                    reached["restore"] = True
                return real_move(src, dst, replace_existing)

            self.rec._durable_move = failing_move
            try:
                self.assertFalse(self.rec._trim(self.led), "failed commit must be reported")
                self.assertTrue(reached["commit"], "the trim commit boundary must be reached")
                self.assertTrue(reached["restore"], "the restore boundary must be reached")
                self.assertEqual(self.led.read_text(encoding="utf-8"), original,
                                 "failed commit must leave the original ledger intact")
                leftovers = [p.name for p in self.led.parent.iterdir() if p.name.endswith(".tmp")]
                self.assertEqual(leftovers, [], "failed trim must remove its temp copy")
                # Append while replace is STILL failing: prior rows and the new
                self.rec.on_post_tool_call(tool_name="after-failure", status="ok", session_id="s")
                rows_after = self.rows()
                self.assertEqual(rows_after[-1]["tool"], "after-failure")
                numbered_after = [r for r in rows_after if isinstance(r.get("ts"), int) and 10_000 <= r["ts"] <= 10_199]
                self.assertEqual(len(numbered_after), 200,
                                 "all prior rows must survive an append during failed trim")
            finally:
                self.rec._durable_move = real_move
            self.assertTrue(self.rec._trim(self.led), "trim must recover once commit works again")
            recovered = self.rows()
            self.assertEqual(recovered[-1]["tool"], "after-failure",
                             "recovered ledger must retain the appended record")
            self.assertLessEqual(self.led.stat().st_size, budget)
            # Exact recovery suffix: recompute from the pre-append fixture plus
            pre_append = [numbered(10_000 + i) for i in range(200)]
            # The append during failure added one record (its ts is a float).
            appended = [r for r in recovered if r["tool"] == "after-failure"]
            self.assertEqual(len(appended), 1)
            expected_recovered = []
            used = 0
            for line in reversed(pre_append):
                width = len(line.encode("utf-8")) + 1
                if expected_recovered and (used + width > byte_budget or len(expected_recovered) >= row_cap - 1):
                    break
                expected_recovered.append(line)
                used += width
            expected_recovered.reverse()
            # Account for the appended row's own width in the byte budget.
            append_width = len(json.dumps(appended[0], separators=(",", ":"))) + 1
            while expected_recovered and used + append_width > byte_budget:
                used -= len(expected_recovered.pop(0).encode("utf-8")) + 1
            self.assertEqual([r["ts"] for r in recovered[:-1]],
                             [json.loads(line)["ts"] for line in expected_recovered],
                             "recovered ledger must equal the exact expected suffix plus append")
            self.assertEqual(len(recovered), len(expected_recovered) + 1)
        finally:
            self.rec.MAX_BYTES = old_max

    def test_append_reports_lock_failure_instead_of_writing_blind(self):
        _home, data, _ledger, lockfile = self.rec._paths()
        data.mkdir(parents=True, exist_ok=True)
        # A zero timeout with the lock already held must not fall through to an
        holder = self.rec._OsLock(lockfile, 1.0)
        self.assertTrue(holder.__enter__(), "test harness must acquire the lock")
        try:
            wrote = self.rec._append({"ts": 1, "tool": "x", "status": "ok",
                                      "ms": 1, "session": "s"}, timeout=0.05)
            self.assertFalse(wrote, "no write may happen without ownership")
            self.assertFalse(self.led.exists(), "a failed append must leave the ledger untouched")
        finally:
            holder.__exit__(None, None, None)
        # After release the same append succeeds.
        self.assertTrue(self.rec._append({"ts": 2, "tool": "y", "status": "ok",
                                         "ms": 1, "session": "s"}, timeout=1.0))
        self.assertEqual([r["tool"] for r in self.rows()], ["y"])


class SummaryTest(_HomeMixin):
    def setUp(self):
        super().setUp()
        self.api = _load("sessemetry_api", ROOT / "dashboard/plugin_api.py")
        self.data = Path(self.tmp) / "plugin-data/sessemetry"
        self.data.mkdir(parents=True)

    def write(self, rows):
        (self.data / "tool_calls.jsonl").write_text(
            "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows) + "\n",
            encoding="utf-8")

    def test_session_filter_and_counts(self):
        self.write([
            {"ts": 1, "tool": "terminal", "status": "ok", "ms": 100, "session": "A"},
            {"ts": 2, "tool": "terminal", "status": "error", "ms": 300, "session": "A"},
            {"ts": 3, "tool": "patch", "status": "ok", "ms": 200, "session": "A"},
            {"ts": 4, "tool": "patch", "status": "ok", "ms": 400, "session": "B"},
        ])
        s = self.api.summary(session="A")
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["ok"], 2)
        self.assertAlmostEqual(s["success_pct"], 66.7, places=1)
        self.assertEqual(s["avg_ms"], 200)
        self.assertEqual(s["top_tools"][0]["tool"], "terminal")
        self.assertNotIn("last_error", json.dumps(s), "no error text is exposed")

    def test_rows_without_a_valid_status_are_not_counted_as_success(self):
        self.write([
            {"ts": 1, "tool": "good", "status": "ok", "ms": 10, "session": "A"},
            {"ts": 2, "tool": "nostatus", "ms": 10, "session": "A"},
            {"ts": 3, "tool": "badstatus", "status": "banana", "ms": 10, "session": "A"},
        ])
        s = self.api.summary(session="A")
        self.assertEqual(s["total"], 1)
        self.assertEqual(s["ok"], 1)

    def test_long_prefix_ids_stay_distinct(self):
        prefix = "local-" + "a" * 100
        self.write([
            {"ts": 1, "tool": "t", "status": "ok", "ms": 1, "session": prefix + "-ONE"},
            {"ts": 2, "tool": "t", "status": "ok", "ms": 1, "session": prefix + "-TWO"},
        ])
        self.assertEqual(self.api.summary(session=prefix + "-ONE")["total"], 1)
        self.assertEqual(self.api.summary(session=prefix + "-TWO")["total"], 1)

    def test_malformed_rows_are_tolerated(self):
        self.write([
            {"ts": 1, "tool": "ok", "status": "ok", "ms": 100, "session": "A"},
            "null", "[]", '"str"',
            '{"tool": "bad", "status": "error", "ms": "nope", "session": "A"}',
            '{"tool": "inf", "status": "error", "ms": 1e999, "session": "A"}',
            '{"tool": "huge", "status": "error", "ms": 999999999999999999999999, "session": "A"}',
            '{"tool": "neg", "status": "error", "ms": -5, "session": "A"}',
            '{"tool": "cut", "status": "ok"',
        ])
        s = self.api.summary(session="A")
        self.assertEqual(s["total"], 5)
        self.assertIsNotNone(s["avg_ms"])
        self.assertLessEqual(s["avg_ms"], self.api.MAX_DURATION_MS)

    def test_whitespace_id_round_trips(self):
        self.write([{"ts": 1, "tool": "t", "status": "ok", "ms": 1, "session": "A"}])
        self.assertEqual(self.api.summary(session=" A ")["total"], 1)

    def test_blank_and_overlong_ids_rejected(self):
        self.write([{"ts": 1, "tool": "t", "status": "ok", "ms": 1, "session": "A"}])
        for bad in ("", "   ", "\t\n", "s" * 513):
            with self.assertRaises(Exception):
                self.api.summary(session=bad)

    def test_unreadable_ledger_is_an_error_not_zero(self):
        (self.data / "tool_calls.jsonl").mkdir()
        with self.assertRaises(Exception) as ctx:
            self.api.summary(session="A")
        self.assertIn("500", str(ctx.exception) + type(ctx.exception).__name__)

    def test_missing_ledger_is_zero(self):
        s = self.api.summary(session="A")
        self.assertEqual(s["total"], 0)
        self.assertIsNone(s["success_pct"])
        self.assertEqual(s["top_tools"], [])


class HermesHomeResolutionTest(_HomeMixin):
    """_hermes_home: Hermes' resolver wins; only an unavailable import"""

    def setUp(self):
        super().setUp()
        self.rec = _load("sessemetry_home_rec", ROOT / "__init__.py")

    def test_env_home_used_without_hermes_constants(self):
        # hermes_constants is importable in the test env (its resolver
        self.assertEqual(self.rec._hermes_home(), Path(self.tmp))

    def test_suffix_appended_on_platform_default(self):
        old_suffix = os.environ.get("HERMES_DATA_DIR_SUFFIX")
        old_home = os.environ.pop("HERMES_HOME", None)
        try:
            os.environ["HERMES_DATA_DIR_SUFFIX"] = "-test"
            def _no_home():
                raise ImportError("blocked for test")
            import builtins
            real_import = builtins.__import__
            def fake_import(name, *a, **kw):
                if name == "hermes_constants":
                    raise ModuleNotFoundError("blocked for test", name="hermes_constants")
                return real_import(name, *a, **kw)
            builtins.__import__ = fake_import
            try:
                home = self.rec._hermes_home()
            finally:
                builtins.__import__ = real_import
            if os.name == "nt":
                base = os.environ.get("LOCALAPPDATA", "").strip() \
                    or str(Path.home() / "AppData" / "Local")
                self.assertEqual(home, Path(base) / "hermes-test")
            else:
                self.assertEqual(home, Path.home() / ".hermes-test")
        finally:
            if old_home is not None:
                os.environ["HERMES_HOME"] = old_home
            if old_suffix is None:
                os.environ.pop("HERMES_DATA_DIR_SUFFIX", None)
            else:
                os.environ["HERMES_DATA_DIR_SUFFIX"] = old_suffix

    def test_resolver_failure_propagates_not_redirects(self):
        import sys, types
        fake = types.ModuleType("hermes_constants")
        def boom():
            raise RuntimeError("profile resolution exploded")
        fake.get_hermes_home = boom
        saved = sys.modules.get("hermes_constants")
        sys.modules["hermes_constants"] = fake
        try:
            with self.assertRaises(RuntimeError):
                self.rec._hermes_home()
        finally:
            if saved is None:
                sys.modules.pop("hermes_constants", None)
            else:
                sys.modules["hermes_constants"] = saved

    def test_recorder_and_dashboard_agree_on_shared_trust_helpers(self):
        """Both halves resolve home and read the newest marker identically."""
        api = _load("sessemetry_api_shared", ROOT / "dashboard/plugin_api.py")
        self.assertEqual(self.rec._hermes_home(), api._hermes_home())
        self.assertEqual(self.rec._legacy_home(), api._legacy_home())
        legacy_td = tempfile.TemporaryDirectory(prefix="sessemetry-legacy-")
        self.addCleanup(legacy_td.cleanup)
        legacy = Path(legacy_td.name)
        base = legacy / "plugin-data" / "sessemetry"
        base.mkdir(parents=True, exist_ok=True)
        (base / ".upgrade-authorized.000002").write_text(
            f"{self.tmp}\n1:2\n", encoding="utf-8")
        snap = self.rec._marker_snapshot(legacy)
        self.assertIsNotNone(snap)
        self.assertEqual(snap[2], api._marker_snapshot_text(legacy))
        if os.name == "nt":
            # Live authorization paths agree on a matching and a mismatched
            # file identity: both accept the authorized legacy ledger and
            # both deny a marker bound to another inode.
            legacy_root, localappdata, legacy_file, saved_env = self._migration_sandbox()
            try:
                legacy_file.write_text(
                    '{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                    encoding="utf-8")
                home = localappdata / "hermes"
                self._authorize(legacy_root, legacy_file, home)
                snap = self.rec._marker_snapshot(legacy_root)
                self.assertTrue(self.rec._marker_authorizes(legacy_root, home, snap))
                opened = self.rec._open_authorized_source(legacy_root, home, snap)
                self.assertIsNotNone(opened, "recorder accepts a matching identity")
                opened[0].close()
                dest = home / "plugin-data/sessemetry/tool_calls.jsonl"
                fh, path, granted = api._try_authorized_legacy(legacy_root, home, dest)
                self.assertIsNotNone(fh, "dashboard accepts a matching identity")
                self.assertTrue(granted)
                self.assertEqual(path, legacy_file)
                fh.close()
                st = legacy_file.stat()
                (legacy_root / "plugin-data/sessemetry/.upgrade-authorized").write_text(
                    f"{home}\n{st.st_dev}:{st.st_ino + 1}\n", encoding="utf-8")
                snap = self.rec._marker_snapshot(legacy_root)
                self.assertFalse(self.rec._marker_authorizes(legacy_root, home, snap))
                self.assertIsNone(self.rec._open_authorized_source(legacy_root, home, snap))
                fh, _path, granted = api._try_authorized_legacy(legacy_root, home, dest)
                self.assertIsNone(fh, "dashboard denies a mismatched identity")
                self.assertFalse(granted)
            finally:
                self._restore_env(saved_env)

    def test_operations_follow_profile_switch_without_reload(self):
        # The module stays loaded; only the authoritative resolver changes
        other = tempfile.mkdtemp(prefix="sessemetry-other-")
        try:
            self.rec.on_post_tool_call(tool_name="a", status="ok", session_id="s1")
            self.rec.on_post_tool_call(tool_name="a", status="ok", session_id="s1")
            self.assertEqual(len(self.rec_rows_in(self.tmp)), 2)
            os.environ["HERMES_HOME"] = other
            self.rec.on_post_tool_call(tool_name="b", status="error", session_id="s2")
            self.assertEqual(len(self.rec_rows_in(self.tmp)), 2,
                             "first profile ledger must not gain the second profile's row")
            self.assertEqual(len(self.rec_rows_in(other)), 1)
            api = _load("sessemetry_api_switch", ROOT / "dashboard/plugin_api.py")
            self.assertEqual(api.summary(session="s2")["total"], 1,
                             "summary must read the CURRENT profile's ledger")
            self.assertEqual(api.summary(session="s1")["total"], 0,
                             "second profile must not see the first profile's session")
            os.environ["HERMES_HOME"] = self.tmp
            self.assertEqual(api.summary(session="s1")["total"], 2)
            self.assertEqual(api.summary(session="s2")["total"], 0)
            self.assertEqual(len(self.rec_rows_in(other)), 1)
        finally:
            os.environ["HERMES_HOME"] = self.tmp

    def test_broken_resolver_import_propagates_not_fallback(self):
        # hermes_constants exists but its import raises a dependency error:
        import builtins
        real_import = builtins.__import__
        def fake_import(name, *a, **kw):
            if name == "hermes_constants":
                raise ModuleNotFoundError("No module named 'some_dependency'", name="some_dependency")
            return real_import(name, *a, **kw)
        builtins.__import__ = fake_import
        try:
            with self.assertRaises(ModuleNotFoundError):
                self.rec._hermes_home()
        finally:
            builtins.__import__ = real_import

    def _migration_sandbox(self):
        """(legacy_root, localappdata, legacy_path, saved_env) in temp roots."""
        legacy_root = Path(tempfile.mkdtemp(prefix="sessemetry-legacy-"))
        localappdata = Path(tempfile.mkdtemp(prefix="sessemetry-localappdata-"))
        legacy = legacy_root / "plugin-data/sessemetry/tool_calls.jsonl"
        legacy.parent.mkdir(parents=True)
        saved_env = {k: os.environ.get(k) for k in
                     ("HERMES_HOME", "LOCALAPPDATA", "SESSEMETRY_LEGACY_HOME",
                      "HERMES_DATA_DIR_SUFFIX")}
        os.environ.pop("HERMES_HOME", None)
        os.environ.pop("HERMES_DATA_DIR_SUFFIX", None)
        os.environ["LOCALAPPDATA"] = str(localappdata)
        os.environ["SESSEMETRY_LEGACY_HOME"] = str(legacy_root)
        return legacy_root, localappdata, legacy, saved_env

    def _restore_env(self, saved_env):
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _authorize(self, legacy_root, legacy, home):
        """Write a transaction marker binding home + source file identity."""
        st = legacy.stat()
        (legacy_root / "plugin-data/sessemetry/.upgrade-authorized").write_text(
            f"{home}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")

    def test_legacy_windows_ledger_migrates_on_upgrade(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Fully sandboxed. An authorized upgrade (operator transaction
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        sentinel = '{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n'
        legacy.write_text(sentinel, encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        try:
            self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
            self.assertTrue(dest.exists(), "authorized ledger must migrate into the native home")
            rows = [json.loads(p) for p in dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual([r["tool"] for r in rows], ["legacy", "new"])
            self.assertFalse(legacy.exists(), "migration moves, never copies")
            self.assertFalse(marker.exists(), "marker retires on cutover")
            # Wrong-marker authorization: a marker naming ANOTHER home must
            legacy.write_text(sentinel, encoding="utf-8")
            (legacy_root / "plugin-data/sessemetry/.upgrade-authorized").write_text(
                "C:/some/other/home\n0:0\n", encoding="utf-8")
            dest.unlink()
            self.rec.on_post_tool_call(tool_name="y", status="ok", session_id="s1")
            self.assertTrue(legacy.exists(), "marker for another home must not move the ledger")
            dest_rows = [json.loads(p) for p in dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual([r["tool"] for r in dest_rows], ["y"])
            api = _load("sessemetry_api_legacy", ROOT / "dashboard/plugin_api.py")
            self.assertEqual(api.summary(session="s1")["total"], 1,
                             "unauthorized legacy totals must never be exposed")
        finally:
            self._restore_env(saved_env)

    def test_unrelated_legacy_ledger_never_migrates(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # No marker at all: the legacy ledger is another profile's history
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        sentinel = '{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n'
        legacy.write_text(sentinel, encoding="utf-8")
        try:
            native = localappdata / "hermes"
            os.environ["HERMES_HOME"] = str(native)
            self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            self.assertTrue(legacy.exists(), "unmarked legacy ledger must not move")
            dest = native / "plugin-data/sessemetry/tool_calls.jsonl"
            rows = [json.loads(p) for p in dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual([r["tool"] for r in rows], ["new"])
            api = _load("sessemetry_api_legacy2", ROOT / "dashboard/plugin_api.py")
            self.assertEqual(api.summary(session="s1")["total"], 1)
        finally:
            self._restore_env(saved_env)

    def test_malformed_marker_is_denied_not_fatal(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        (legacy_root / "plugin-data/sessemetry/.upgrade-authorized").write_bytes(
            b"\xff\xfe\x00garbage")
        try:
            self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            self.assertTrue(legacy.exists(), "malformed marker must leave the ledger untouched")
            dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
            rows = [json.loads(p)["tool"] for p in
                    dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(rows, ["new"], "destination recording proceeds normally")
            api = _load("sessemetry_api_badmarker", ROOT / "dashboard/plugin_api.py")
            self.assertEqual(api.summary(session="s1")["total"], 1)
            dest.unlink()
            self.assertEqual(api.summary(session="s1")["total"], 0,
                             "malformed marker must not break or leak summaries")
        finally:
            self._restore_env(saved_env)

    def test_replacement_between_authorization_and_use_is_ignored(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # The legacy writer replaces its ledger AFTER the operator
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"authorized","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            legacy.unlink()
            legacy.write_text('{"ts":9,"tool":"replacement","status":"ok","ms":1,"session":"s1"}\n',
                              encoding="utf-8")
            self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            self.assertTrue(legacy.exists(), "replacement must never be unlinked")
            rows = [json.loads(p)["tool"] for p in
                    dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(rows, ["new"], "replacement rows must never be merged")
            api = _load("sessemetry_api_swap", ROOT / "dashboard/plugin_api.py")
            self.assertEqual(api.summary(session="s1")["total"], 1)
        finally:
            self._restore_env(saved_env)

    def test_failed_unlink_keeps_transaction_recoverable(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Retirement fails after successful publication (trash unlink
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        try:
            real_unlink = Path.unlink
            def denied_trash_unlink(self_path, *a, **kw):
                if ".retire" in self_path.name:
                    raise PermissionError("injected retirement failure")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denied_trash_unlink
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(legacy.exists(), "failed retirement keeps the source in place")
            self.assertTrue(marker.exists(), "marker retained for retry")
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            self.assertFalse(legacy.exists(), "retry completes retirement")
            self.assertFalse(marker.exists(), "marker retires after successful retirement")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools, ["legacy", "new", "later"],
                             "published snapshot must appear exactly once across the retry")
        finally:
            self._restore_env(saved_env)

    def test_link_refused_publication_falls_back_atomically(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # os.link refused at publication (e.g. cross-device tmp): under
        # BOTH locks the destination is still absent, so the write-through
        # replace fallback is atomic and cannot clobber anything. Rows
        # land exactly once.
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            real_move = self.rec._durable_move
            calls = {"n": 0}
            def link_refused(src, dst, replace_existing):
                if dst == dest and not replace_existing and calls["n"] == 0:
                    calls["n"] += 1
                    return False  # clobber-refusing publication refused
                return real_move(src, dst, replace_existing) if replace_existing \
                    else False
            self.rec._durable_move = link_refused
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                self.rec._durable_move = real_move
            rows = [json.loads(p)["tool"] for p in
                    dest.read_text(encoding="utf-8").splitlines()
                    if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(rows, ["legacy", "new"], "no rows lost or duplicated")
            self.assertFalse(legacy.exists(), "source retired after verified fallback")
        finally:
            self._restore_env(saved_env)

    def test_dashboard_swap_during_single_summary_never_exposed(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Replacement injected DURING one summary() call, at the exact
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"authorized","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        self.assertFalse(dest.exists(), "no destination ledger: legacy is the only source")
        try:
            api = _load("sessemetry_api_inflight", ROOT / "dashboard/plugin_api.py")
            real_open = Path.open
            state = {"swapped": False, "legacy_opens": 0, "injecting": False}
            def swapping_open(self_path, *a, **kw):
                if self_path == legacy and not state["injecting"]:
                    state["legacy_opens"] += 1
                    if not state["swapped"]:
                        state["swapped"] = True
                        state["injecting"] = True
                        try:
                            legacy.unlink()
                            legacy.write_text(
                                '{"ts":2,"tool":"replacement","status":"ok","ms":1,"session":"s1"}\n'
                                '{"ts":3,"tool":"replacement2","status":"ok","ms":1,"session":"s1"}\n',
                                encoding="utf-8")
                        finally:
                            state["injecting"] = False
                return real_open(self_path, *a, **kw)
            Path.open = swapping_open
            try:
                result = api.summary(session="s1")
            finally:
                Path.open = real_open
            self.assertEqual(result["total"], 0,
                             "replacement opened after validation must be denied, never returned")
            self.assertEqual(state["legacy_opens"], 1,
                             "summary must open the ledger exactly once, never reopen by path")
            # Sanity: with no injection, a fresh authorized call still
            self.assertEqual(api.summary(session="s1")["total"], 0,
                             "replaced legacy ledger must never be exposed")
        finally:
            self._restore_env(saved_env)

    def test_destination_permission_denied_is_500_not_legacy(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Destination exists but cannot be opened (PermissionError at the
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        dest = home / "plugin-data/sessemetry/tool_calls.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('{"ts":1,"tool":"dest","status":"ok","ms":1,"session":"s1"}\n',
                        encoding="utf-8")
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, home)
        try:
            api = _load("sessemetry_api_perm", ROOT / "dashboard/plugin_api.py")
            real_open = Path.open
            def denying_open(self_path, *a, **kw):
                if self_path == dest:
                    raise PermissionError("injected denial")
                return real_open(self_path, *a, **kw)
            Path.open = denying_open
            try:
                with self.assertRaises(api.HTTPException) as ctx:
                    api.summary(session="s1")
                self.assertEqual(ctx.exception.status_code, 500)
            finally:
                Path.open = real_open
            # And with the denial gone, the destination (not legacy) is read.
            self.assertEqual(api.summary(session="s1")["total"], 1)
        finally:
            self._restore_env(saved_env)

    def test_marker_rewrite_during_open_denied(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Marker rewritten BETWEEN the snapshot and the open: one
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        legacy.write_text('{"ts":1,"tool":"authorized","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        self._authorize(legacy_root, legacy, home)
        try:
            snap_a = self.rec._marker_snapshot(legacy_root)
            self.assertIsNotNone(snap_a)
            # Rewrite the marker to a WRONG identity after the snapshot:
            marker.write_text(f"{home}\n0:0\n", encoding="utf-8")
            opened = self.rec._open_authorized_source(legacy_root, home, snap_a)
            self.assertIsNotNone(opened,
                                 "snapshot identity must govern, not a later marker read")
            fh, _path, _ident = opened
            fh.close()
            # And the reverse mix must deny: restore the VALID marker,
            marker.write_text(snap_a[2] + "\n", encoding="utf-8")
            bogus_snap = (str(home), "0:0", f"{home}\n0:0")
            self.assertIsNone(self.rec._open_authorized_source(legacy_root, home, bogus_snap),
                              "home from one read + identity from another must never authorize")
        finally:
            self._restore_env(saved_env)

    def test_merge_late_append_into_unterminated_destination(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Destination already holds the snapshot rows and ends with a
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        src_row = '{"ts":1,"tool":"src","status":"ok","ms":1,"session":"s1"}'
        late_row = '{"ts":2,"tool":"late","status":"ok","ms":1,"session":"s1"}'
        dest_only = '{"ts":3,"tool":"destonly","status":"ok","ms":1,"session":"s1"}'
        legacy.write_text(src_row + "\n", encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        # Destination-only unterminated tail (baseline); the late source
        dest.write_text(dest_only, encoding="utf-8")
        try:
            real_read_handle = self.rec._read_handle_records
            appended = {"done": False}
            def appending_read(fh):
                rows = real_read_handle(fh)
                if not appended["done"]:
                    appended["done"] = True
                    with legacy.open("a", encoding="utf-8", newline="") as out:
                        out.write(late_row + "\n")
                return rows
            self.rec._read_handle_records = appending_read
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                self.rec._read_handle_records = real_read_handle
            rows = [json.loads(p) for p in
                    dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(sorted(r["tool"] for r in rows),
                             ["destonly", "late", "new", "src"],
                             "unterminated destination row and late append both survive unfused")
            self.assertEqual([r["ts"] for r in rows], [1, 2, 3, rows[-1]["ts"]],
                             "rows are chronological after the merge")
            self.assertFalse(legacy.exists())
        finally:
            self._restore_env(saved_env)

    def test_merge_chronological_survives_retention_cap(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Near-cap regression: OLDER legacy rows merge into a destination
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy_rows = "".join(
            json.dumps({"ts": i, "tool": f"old{i}", "status": "ok",
                        "ms": 1, "session": "s1"}) + "\n" for i in range(1, 51))
        legacy.write_text(legacy_rows, encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest_rows = "".join(
            json.dumps({"ts": 1000 + i, "tool": f"new{i}", "status": "ok",
                        "ms": 1, "session": "s1"}) + "\n" for i in range(30))
        dest.write_text(dest_rows, encoding="utf-8")
        try:
            real_max_lines = self.rec.MAX_LINES
            self.rec.MAX_LINES = 60  # cap below merged count (80)
            try:
                self.rec.on_post_tool_call(tool_name="trigger", status="ok", session_id="s1")
            finally:
                self.rec.MAX_LINES = real_max_lines
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertIn("trigger", tools)
            self.assertTrue(all(t.startswith("new") or t == "trigger" for t in tools),
                            "newest destination rows must survive; older legacy trimmed first")
            self.assertEqual(tools[-1], "trigger")
            self.assertLessEqual(len(tools), 60)
        finally:
            self._restore_env(saved_env)

    def test_same_home_append_never_double_locks(self):
        # When the legacy home IS the destination home, the legacy
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        data = home / "plugin-data/sessemetry"
        ledger = data / "tool_calls.jsonl"
        # Legacy home == destination home for this case.
        os.environ["SESSEMETRY_LEGACY_HOME"] = str(home)
        try:
            acquired = {"n": 0}
            real_enter = self.rec._OsLock.__enter__
            def counting_enter(lock):
                acquired["n"] += 1
                return real_enter(lock)
            self.rec._OsLock.__enter__ = counting_enter
            try:
                self.rec._migrate_legacy_ledger(home, data, ledger)
                self.assertEqual(acquired["n"], 0,
                                 "equivalent lockpaths: migration must not re-acquire")
                self.assertFalse(ledger.exists(),
                                 "same-home migration is a no-op: nothing published")
            finally:
                self.rec._OsLock.__enter__ = real_enter
        finally:
            self._restore_env(saved_env)

    def test_append_refuses_uninspectable_tail(self):
        # Normal append: tail inspection fails (PermissionError on the
        home, data, ledger, _lock = self.rec._paths()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_bytes(
            b'{"ts":1,"tool":"prior","status":"ok","ms":1,"session":"s1"}')  # unterminated
        before = ledger.read_bytes()
        real_open = Path.open
        def blocking_open(self_path, *a, **kw):
            if self_path == ledger and "b" in (a[0] if a else kw.get("mode", "r")):
                raise PermissionError("injected tail denial")
            return real_open(self_path, *a, **kw)
        Path.open = blocking_open
        try:
            ok = self.rec._append({"ts": 2, "tool": "new", "status": "ok",
                                    "ms": 1, "session": "s1"})
        finally:
            Path.open = real_open
        self.assertFalse(ok, "uninspectable tail must refuse the append")
        self.assertEqual(ledger.read_bytes(), before, "ledger untouched on refusal")

    def test_mixed_version_lock_exclusion_nonempty_lockfile(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Mixed-version exclusion in a SEPARATE PROCESS: the previous
        import subprocess
        import sys as _sys
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        legacy_lock = legacy_root / "plugin-data/sessemetry/.ledger.lock"
        legacy_lock.write_bytes(b"previous-version-writer-was-here")
        holder_script = legacy_lock.parent / "prev_holder.py"
        ready = legacy_lock.parent / "holder.ready"
        holder_script.write_text(
            "import msvcrt, sys, time\n"
            "from pathlib import Path\n"
            "fh = open(sys.argv[1], 'a+b')\n"
            "msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)\n"
            "Path(sys.argv[2]).write_text('ready', encoding='utf-8')\n"
            "time.sleep(30)\n", encoding="utf-8")
        proc = subprocess.Popen(
            [_sys.executable, str(holder_script), str(legacy_lock), str(ready)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if ready.exists():
                    break
                time.sleep(0.05)
            self.assertTrue(ready.exists(), "previous-version holder must lock")
            self.rec.on_post_tool_call(tool_name="blocked", status="ok", session_id="s1")
            self.assertTrue(legacy.exists(),
                            "migration must be excluded by the previous version's lock")
            self.assertIn('"legacy"', legacy.read_text(encoding="utf-8"))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.rec.on_post_tool_call(tool_name="after", status="ok", session_id="s1")
        self.assertFalse(legacy.exists(), "migration completes after holder exits")
        tools = [json.loads(p)["tool"] for p in
                 dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
        self.assertEqual(sorted(tools), ["after", "blocked", "legacy"])
        self._restore_env(saved_env)

    def test_publication_boundary_never_partial(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Atomic publication: DURING the copy (tmp write injected slow),
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"a","status":"ok","ms":1,"session":"s1"}\n'
                          '{"ts":2,"tool":"b","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            api = _load("sessemetry_api_pub", ROOT / "dashboard/plugin_api.py")
            seen = {}
            real_read_records = self.rec._read_records
            def observing_read_records(path):
                rows = real_read_records(path)
                if str(path).endswith(".tmp"):
                    seen["dest_exists_during_copy"] = dest.exists()
                    seen["summary_during_copy"] = api.summary(session="s1")["total"]
                return rows
            self.rec._read_records = observing_read_records
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                self.rec._read_records = real_read_records
            self.assertEqual(seen.get("dest_exists_during_copy"), False,
                             "destination must appear only complete, never partial")
            self.assertEqual(seen.get("summary_during_copy"), 2,
                             "concurrent summary reads the authorized legacy, complete")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools, ["a", "b", "new"])
        finally:
            self._restore_env(saved_env)

    def test_marker_generation_survives_retirement_boundary(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Generation protocol at the ACTUAL unlink boundary: while the
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        base = legacy_root / "plugin-data/sessemetry"
        gen1 = base / ".upgrade-authorized.000001"
        gen2 = base / ".upgrade-authorized.000002"
        # Authorize as generation 1 (the documented operator procedure:
        _st = legacy.stat()
        gen1.write_text(f"{home}\n{_st.st_dev}:{_st.st_ino}\n", encoding="utf-8")
        try:
            dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
            real_unlink = Path.unlink
            injected = {"done": False}
            def unlinking(self_path, *a, **kw):
                if self_path == gen1 and not injected["done"]:
                    injected["done"] = True
                    gen2.write_text(f"{home}\n999:999\n", encoding="utf-8")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = unlinking
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(injected["done"], "migration must retire gen-1")
            self.assertFalse(gen1.exists(), "gen-1 retired")
            self.assertTrue(gen2.exists(), "newer generation must survive retirement")
            self.assertIn("999:999", gen2.read_text(encoding="utf-8"))
            snap = self.rec._marker_snapshot(legacy_root)
            self.assertIsNotNone(snap)
            self.assertEqual(snap[3].name, ".upgrade-authorized.000002",
                             "later snapshots read the surviving newest generation")
            self.assertFalse(legacy.exists(), "source retired after verified publication")
            self.assertTrue(dest.exists())
        finally:
            self._restore_env(saved_env)

    def test_fsync_failure_blocks_publication_and_retirement(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Durability gate: os.fsync failure during publication must
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        try:
            real_fsync = os.fsync
            def failing_fsync(fd):
                raise OSError("injected sync failure")
            os.fsync = failing_fsync
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                os.fsync = real_fsync
            self.assertTrue(legacy.exists(), "source must survive a failed sync")
            self.assertTrue(marker.exists(), "marker retained after failed sync")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertNotIn("legacy", tools,
                             "unconfirmed publication must not appear durable")
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            self.assertFalse(legacy.exists(), "retry publishes and retires after sync recovers")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(sorted(tools), ["later", "legacy", "new"])
        finally:
            self._restore_env(saved_env)

    def test_replacement_after_close_survives_retirement(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Identity-bound retirement: the authorized source is replaced
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            real_rename = Path.rename
            swapped = {"done": False}
            def swapping_rename(self_path, target, *a, **kw):
                if self_path == legacy and ".retire" in target.name and not swapped["done"]:
                    swapped["done"] = True
                    legacy.unlink()
                    legacy.write_text(
                        '{"ts":99,"tool":"replacement","status":"ok","ms":1,"session":"s1"}\n',
                        encoding="utf-8")
                return real_rename(self_path, target, *a, **kw)
            Path.rename = swapping_rename
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.rename = real_rename
            self.assertTrue(swapped["done"], "retirement rename boundary must be reached")
            self.assertTrue(legacy.exists(), "replacement must survive retirement")
            self.assertIn('"replacement"', legacy.read_text(encoding="utf-8"))
            self.assertFalse(any(".retire" in p.name for p in legacy.parent.iterdir()),
                             "no trash file may be left behind")
        finally:
            self._restore_env(saved_env)

    def test_replacement_never_reopened_by_path_after_validation(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # TOCTOU: after the handle is identity-validated, the source must
        # never be read or reopened by path. A second open would hand back a
        # different file whose rows would merge under the authorized identity.
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        base = legacy_root / "plugin-data/sessemetry"
        try:
            real_unlink = Path.unlink
            def denied(self_path, *a, **kw):
                if ".retire" in self_path.name:
                    raise PermissionError("injected retirement failure")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denied
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            legacy.unlink()
            legacy.write_text('{"ts":5,"tool":"replacement","status":"ok","ms":1,"session":"s1"}\n',
                              encoding="utf-8")
            st = legacy.stat()
            (base / ".upgrade-authorized.000002").write_text(
                f"{localappdata / 'hermes'}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
            unauthorized = legacy_root / "unauthorized.jsonl"
            unauthorized.write_text(
                '{"ts":7,"tool":"unauthorized","status":"ok","ms":1,"session":"s1"}\n',
                encoding="utf-8")
            real_open = Path.open
            opens = {"n": 0}
            def racing_open(self_path, *a, **kw):
                if self_path == legacy:
                    opens["n"] += 1
                    if opens["n"] == 2:
                        return real_open(unauthorized, "rb")
                return real_open(self_path, *a, **kw)
            real_read = self.rec._read_records
            def guarding_read(path):
                if Path(path) == legacy:
                    raise AssertionError("source rows must never be read by path")
                return real_read(path)
            Path.open = racing_open
            self.rec._read_records = guarding_read
            try:
                self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            finally:
                Path.open = real_open
                self.rec._read_records = real_read
            self.assertEqual(opens["n"], 1,
                             "the identity-validated handle must never be reopened")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertNotIn("unauthorized", tools, "no unauthorized rows merge")
            self.assertIn("replacement", tools)
            self.assertIn("later", tools)
        finally:
            self._restore_env(saved_env)

    def test_hostile_header_marker_never_unlinked(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Header text is data, not a path: a traversal marker must never be
        # joined and unlinked, and a malformed sidecar must not block appends.
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        victim = legacy_root / "victim.txt"
        victim.write_text("keep me", encoding="utf-8")
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        identity = "12:34"
        marker.write_text(f"{localappdata / 'hermes'}\n{identity}\n", encoding="utf-8")
        header = {"sessemetry_gen": 1, "sessemetry_src": identity,
                  "sessemetry_covered": "x", "sessemetry_marker": "../../victim.txt"}
        dest.write_text(json.dumps(header) + "\n"
                        + json.dumps({"ts": 1, "tool": "old", "status": "ok", "ms": 1,
                                      "session": "s1"}) + "\n", encoding="utf-8")
        snap = (marker.parent, identity, marker.read_text(encoding="utf-8").strip(), marker)
        try:
            self.rec._cleanup_completed_transaction(legacy_root, dest, snap)
            self.assertTrue(victim.exists(), "a path from header text is never unlinked")
            # Malformed sidecar with no legacy source: append still records.
            sidecar = dest.parent / ".upgrade-provenance.json"
            bad = json.dumps({"source": identity, "covered": {"row": "not-a-count"},
                              "marker": "../../victim.txt"})
            sidecar.write_text(bad, encoding="utf-8")
            self.rec._cleanup_completed_transaction(legacy_root, dest, snap)
            self.assertEqual(sidecar.read_text(encoding="utf-8"), bad,
                             "malformed sidecar is preserved")
            self.assertTrue(victim.exists())
            self.rec.on_post_tool_call(tool_name="after", status="ok", session_id="s1")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertIn("after", tools, "malformed state never blocks recording")
        finally:
            self._restore_env(saved_env)

    def test_generation_ordering_numeric_padded(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Canonical generations order NUMERICALLY: 000010 supersedes
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home_a = localappdata / "hermes-a"
        home_b = localappdata / "hermes-b"
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        base = legacy_root / "plugin-data/sessemetry"
        st = legacy.stat()
        (base / ".upgrade-authorized.000009").write_text(
            f"{home_a}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
        (base / ".upgrade-authorized.000010").write_text(
            f"{home_b}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
        (base / ".upgrade-authorized.notanumber").write_text(
            f"{home_a}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
        try:
            snap = self.rec._marker_snapshot(legacy_root)
            self.assertIsNotNone(snap)
            self.assertEqual(snap[3].name, ".upgrade-authorized.000010",
                             "generation 10 supersedes 9 numerically")
            self.assertTrue(self.rec._marker_authorizes(legacy_root, home_b, snap))
            self.assertFalse(self.rec._marker_authorizes(legacy_root, home_a, snap))
            api = _load("sessemetry_api_gen", ROOT / "dashboard/plugin_api.py")
            self.assertEqual(api._marker_snapshot_text(legacy_root),
                             f"{home_b}\n{st.st_dev}:{st.st_ino}")
        finally:
            self._restore_env(saved_env)

    def test_dashboard_cutover_race_reads_new_destination(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Cutover race: summary misses the destination, then migration
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, home)
        dest = home / "plugin-data/sessemetry/tool_calls.jsonl"
        try:
            api = _load("sessemetry_api_cutover", ROOT / "dashboard/plugin_api.py")
            real_try = api._try_authorized_legacy
            state = {"done": False}
            def racing_try(legacy_home, home_arg, destination):
                if not state["done"]:
                    state["done"] = True
                    # Migration completes BEFORE the legacy lookup runs:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(
                        '{"ts":5,"tool":"published","status":"ok","ms":1,"session":"s1"}\n'
                        '{"ts":6,"tool":"published2","status":"ok","ms":1,"session":"s1"}\n',
                        encoding="utf-8")
                    legacy.unlink()
                return real_try(legacy_home, home_arg, destination)
            api._try_authorized_legacy = racing_try
            try:
                result = api.summary(session="s1")
            finally:
                api._try_authorized_legacy = real_try
            self.assertEqual(result["total"], 2,
                             "cutover mid-summary must read the published destination")
        finally:
            self._restore_env(saved_env)

    def test_staged_sync_failures_block_each_commit(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Separate fault injection per commit stage: provenance store,
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        try:
            real_move = self.rec._durable_move
            real_fsync_file = self.rec._fsync_file
            # Stage 1: provenance fsync fails.
            def no_fsync(fh):
                return False
            self.rec._fsync_file = no_fsync
            try:
                self.rec.on_post_tool_call(tool_name="s1", status="ok", session_id="s1")
            finally:
                self.rec._fsync_file = real_fsync_file
            self.assertTrue(legacy.exists(), "stage1: source intact")
            self.assertTrue(marker.exists(), "stage1: marker intact")
            # Stage 2: ONLY the destination commit fails (provenance now
            reached = {"merge_commit": False}
            def no_move(src, dst, replace_existing):
                if dst == dest:
                    reached["merge_commit"] = True
                    return False
                return real_move(src, dst, replace_existing)
            self.rec._durable_move = no_move
            try:
                self.rec.on_post_tool_call(tool_name="s2", status="ok", session_id="s1")
            finally:
                self.rec._durable_move = real_move
            self.assertTrue(reached["merge_commit"],
                            "stage2: the destination commit boundary must be reached")
            self.assertTrue(legacy.exists(), "stage2: source intact")
            self.assertTrue(marker.exists(), "stage2: marker intact")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertNotIn("legacy", tools, "stage2: nothing durable published")
            # Recovery: one clean append completes the transaction once.
            self.rec.on_post_tool_call(tool_name="s3", status="ok", session_id="s1")
            self.assertFalse(legacy.exists(), "recovery retires the source")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools.count("legacy"), 1,
                             "legacy row exactly once after staged failures")
        finally:
            self._restore_env(saved_env)

    def test_post_baseline_identical_row_not_mistaken_for_copy(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Provenance commit-state regression: provenance prepared +
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        row = '{"ts":1,"tool":"dup","status":"ok","ms":1,"session":"s1"}'
        legacy.write_text(row + "\n", encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            real_move = self.rec._durable_move
            def no_move(src, dst, replace_existing):
                return False
            self.rec._durable_move = no_move
            try:
                self.rec.on_post_tool_call(tool_name="dup", status="ok", session_id="s1")
            finally:
                self.rec._durable_move = real_move
            # NOTE: the "dup" append above wrote a row with a CURRENT ts,
            dest.parent.mkdir(parents=True, exist_ok=True)
            seeded = [p for p in dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            twin = json.loads(row)
            dest.write_text(row + "\n" + "".join(
                json.dumps(json.loads(p)) + "\n" for p in seeded), encoding="utf-8")
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            rows = [json.loads(p) for p in
                    dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            dups = [r for r in rows if r["tool"] == "dup" and r["ts"] == 1]
            self.assertEqual(len(dups), 2,
                             "independent identical + legacy copy must both survive")
            self.assertFalse(legacy.exists())
        finally:
            self._restore_env(saved_env)

    def test_unmarked_append_touches_no_legacy_tree(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Unmarked fast path: NO marker generation present -> append
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        dest = home / "plugin-data/sessemetry/tool_calls.jsonl"
        legacy_dir = legacy_root / "plugin-data/sessemetry"
        try:
            legacy_lock = legacy_dir / ".ledger.lock"
            legacy_dir.mkdir(parents=True, exist_ok=True)
            with self.rec._OsLock(legacy_lock, 3.0) as owned:
                self.assertTrue(owned)
                started = time.monotonic()
                self.rec.on_post_tool_call(tool_name="fast", status="ok", session_id="s1")
                elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.5,
                            "unmarked append must not wait on the legacy lock")
            self.assertTrue(dest.exists(), "row recorded in destination")
            self.assertFalse(legacy.exists(), "no legacy ledger created/read")
        finally:
            self._restore_env(saved_env)

    def test_ambiguous_generations_fail_closed(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Canonical grammar: unpadded alias + padded same-number file =
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        base = legacy_root / "plugin-data/sessemetry"
        st = legacy.stat()
        (base / ".upgrade-authorized.000010").write_text(
            f"{home}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
        (base / ".upgrade-authorized.10").write_text(
            f"{home}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
        # Canonical grammar: ".10" (unpadded) is REJECTED outright; the
        snap = self.rec._marker_snapshot(legacy_root)
        self.assertIsNotNone(snap, "unpadded alias ignored, canonical generation selects")
        self.assertEqual(snap[3].name, ".upgrade-authorized.000010")
        # Non-canonical suffixes (incl. superscript digits, which int()
        (base / ".upgrade-authorized.0000¹0").write_text(
            f"{home}\n{st.st_dev}:{st.st_ino}\n", encoding="utf-8")
        snap = self.rec._marker_snapshot(legacy_root)
        self.assertIsNotNone(snap)
        self.assertEqual(snap[3].name, ".upgrade-authorized.000010")

    def test_dashboard_final_open_boundary_no_spurious_500(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Final-open boundary: destination appears immediately AFTER the
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        dest = home / "plugin-data/sessemetry/tool_calls.jsonl"
        try:
            api = _load("sessemetry_api_finalopen", ROOT / "dashboard/plugin_api.py")
            real_retry = api._retry_open_destination
            state = {"done": False}
            def publishing_retry(destination):
                if not state["done"]:
                    state["done"] = True
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_text(
                        '{"ts":7,"tool":"boundary","status":"ok","ms":1,"session":"s1"}\n',
                        encoding="utf-8")
                return real_retry(destination)
            api._retry_open_destination = publishing_retry
            try:
                result = api.summary(session="s1")
            finally:
                api._retry_open_destination = real_retry
            self.assertEqual(result["total"], 1,
                             "publication at the final boundary must read, not 500")
        finally:
            self._restore_env(saved_env)

    def test_retirement_failure_then_dual_identical_appends(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Retirement fails; THEN both recorders append one byte-identical
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        twin = '{"ts":50,"tool":"twin","status":"ok","ms":7,"session":"s1"}'
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            real_unlink = Path.unlink
            def denied_trash_unlink(self_path, *a, **kw):
                if ".retire" in self_path.name:
                    raise PermissionError("injected retirement failure")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denied_trash_unlink
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(legacy.exists())
            # Independent identical appends on both sides (prev-version
            with legacy.open("a", encoding="utf-8", newline="") as fh:
                fh.write(twin + "\n")
            with dest.open("a", encoding="utf-8", newline="") as fh:
                fh.write(twin + "\n")
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            rows = [json.loads(p) for p in
                    dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            twins = [r for r in rows if r["tool"] == "twin"]
            self.assertEqual(len(twins), 2,
                             "both independent identical events must survive")
            self.assertFalse(legacy.exists(), "retry retires after dual-tail merge")
        finally:
            self._restore_env(saved_env)

    def test_repeated_trim_failures_no_accumulation(self):
        # Repeated commit failures must not pile up tmp/backup copies:
        _home, _data, ledger, _lock = self.rec._paths()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        rows_text = "".join(
            json.dumps({"ts": i, "tool": "t", "status": "ok", "ms": 1,
                        "session": "s", "pad": "x" * 900}) + "\n"
            for i in range(200))
        ledger.write_bytes(rows_text.encode("utf-8"))
        real_move = self.rec._durable_move
        def no_move(src, dst, replace_existing):
            return False
        self.rec._durable_move = no_move
        try:
            old_max = self.rec.MAX_BYTES
            self.rec.MAX_BYTES = 64 * 1024
            try:
                for _ in range(3):
                    self.assertFalse(self.rec._trim(ledger))
            finally:
                self.rec.MAX_BYTES = old_max
        finally:
            self.rec._durable_move = real_move
        leftovers = [p.name for p in ledger.parent.iterdir()
                     if ".tmp" in p.name or "pretrim" in p.name]
        self.assertLessEqual(len(leftovers), 1,
                             f"at most the stable recovery copy may remain: {leftovers}")
        self.assertEqual(ledger.read_text(encoding="utf-8"), rows_text,
                         "ledger intact after repeated failed trims")
        self.assertTrue(self.rec._trim(ledger) or ledger.exists())

    def test_sidecar_committed_publication_fails_identical_append_survives(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A1 (first failure shape): provenance (baseline+covered) commits,
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        twin = '{"ts":1,"tool":"dup","status":"ok","ms":1,"session":"s1"}'
        legacy.write_text(twin + "\n", encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            real_move = self.rec._durable_move
            def failing_move(src, dst, replace_existing):
                # Let the provenance store commit (its dst is the sidecar);
                if dst.name == "tool_calls.jsonl" and ".publish." in src.name:
                    return False
                return real_move(src, dst, replace_existing)
            self.rec._durable_move = failing_move
            try:
                self.rec.on_post_tool_call(tool_name="first", status="ok", session_id="s1")
            finally:
                self.rec._durable_move = real_move
            self.assertTrue(legacy.exists(), "failed publication: source intact")
            # Independent identical destination event (same bytes).
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("a", encoding="utf-8", newline="") as fh:
                fh.write(twin + "\n")
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            rows = [json.loads(p) for p in
                    dest.read_text(encoding="utf-8").splitlines()
                    if p.strip() and "sessemetry_gen" not in p]
            dups = [r for r in rows if r["tool"] == "dup"]
            self.assertEqual(len(dups), 2,
                             "independent twin + migration copy must both survive")
            self.assertFalse(legacy.exists())
        finally:
            self._restore_env(saved_env)

    def test_retirement_fails_twice_after_source_tail_published(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A1 (second failure shape): generation 1 commits (covered);
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        try:
            real_unlink = Path.unlink
            def denied_trash_unlink(self_path, *a, **kw):
                if ".retire" in self_path.name:
                    raise PermissionError("injected retirement failure")
                return real_unlink(self_path, *a, **kw)
            # Attempt 1: publish gen1, retirement fails.
            Path.unlink = denied_trash_unlink
            try:
                self.rec.on_post_tool_call(tool_name="n1", status="ok", session_id="s1")
                # Legacy writer appends a tail row after gen1 committed.
                with legacy.open("a", encoding="utf-8", newline="") as fh:
                    fh.write('{"ts":2,"tool":"tail","status":"ok","ms":1,"session":"s1"}\n')
                # Attempt 2: publish gen2 (covered+tail), retirement fails.
                self.rec.on_post_tool_call(tool_name="n2", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(legacy.exists())
            # Attempt 3: clean retry — tail exactly once.
            self.rec.on_post_tool_call(tool_name="n3", status="ok", session_id="s1")
            self.assertFalse(legacy.exists())
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools.count("tail"), 1,
                             "published source tail must appear exactly once")
            self.assertEqual(tools.count("legacy"), 1)
        finally:
            self._restore_env(saved_env)

    def test_crash_after_rename_aside_restart_cleanup(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A3: process dies AFTER rename-aside, BEFORE unlink (simulated
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        trash = legacy.with_name(".tool_calls.jsonl.retire")
        try:
            real_unlink = Path.unlink
            real_rename = Path.rename
            state = {"unlink_fail": True, "renameback_fail": True}
            def flaky_unlink(self_path, *a, **kw):
                if state["unlink_fail"] and self_path == trash:
                    raise PermissionError("injected crash-window unlink failure")
                return real_unlink(self_path, *a, **kw)
            def flaky_rename(self_path, target, *a, **kw):
                if state["renameback_fail"] and self_path == trash \
                        and ".retire" not in str(target):
                    raise PermissionError("injected rename-back failure")
                return real_rename(self_path, target, *a, **kw)
            Path.unlink = flaky_unlink
            Path.rename = flaky_rename
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
                Path.rename = real_rename
            self.assertTrue(trash.exists(), "stranded at the stable trash name")
            self.assertFalse(legacy.exists(), "source name moved aside")
            # Restart: clean append discovers + finishes cleanup.
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            self.assertFalse(trash.exists(), "restart pre-clean removes verified trash")
            self.assertFalse(legacy.exists())
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(sorted(tools), ["later", "legacy", "new"],
                             "no reimport, no loss after restart cleanup")
        finally:
            self._restore_env(saved_env)

    def test_legacy_io_error_is_500_not_zeros(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # Marker authorizes this profile, but opening the legacy ledger
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home = localappdata / "hermes"
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, home)
        try:
            api = _load("sessemetry_api_ioerr", ROOT / "dashboard/plugin_api.py")
            real_open = Path.open
            def denying_open(self_path, *a, **kw):
                if self_path == legacy:
                    raise PermissionError("injected legacy I/O error")
                return real_open(self_path, *a, **kw)
            Path.open = denying_open
            try:
                with self.assertRaises(api.HTTPException) as ctx:
                    api.summary(session="s1")
                self.assertEqual(ctx.exception.status_code, 500)
            finally:
                Path.open = real_open
        finally:
            self._restore_env(saved_env)

    def test_trim_counts_header_in_byte_budget(self):
        # An ACTIVE generation header (matching provenance sidecar, so it
        _home, _data, ledger, _lock = self.rec._paths()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        identity = (1, 2)
        tail = {f'{{"ts":1,"tool":"t{i}","status":"ok","ms":1,"session":"s"}}': 1
                for i in range(300)}
        header = self.rec._gen_header_line(identity, {}, tail)
        rows = [json.dumps({"ts": 100 + i, "tool": "r", "status": "ok",
                            "ms": 1, "session": "s", "pad": "y" * 800})
                for i in range(300)]
        ledger.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        prov = ledger.parent / ".upgrade-provenance.json"
        prov.write_text(json.dumps({
            "source": f"{identity[0]}:{identity[1]}",
            "baseline": {}, "covered": {},
        }), encoding="utf-8")
        old_max = self.rec.MAX_BYTES
        self.rec.MAX_BYTES = 128 * 1024
        try:
            self.assertTrue(self.rec._trim(ledger))
            self.assertLessEqual(ledger.stat().st_size, 128 * 1024,
                                 "header bytes must count against the budget")
            first = json.loads(ledger.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(first.get("sessemetry_tail"), tail,
                             "active header metadata must be preserved while trimming")
            # Oversized ACTIVE header: cannot fit at all -> explicit
            before = ledger.read_bytes()
            huge_tail = {f'{{"ts":9,"tool":"h{i}","status":"ok","ms":1,"session":"s"}}': 1
                         for i in range(4000)}
            huge = self.rec._gen_header_line(identity, {}, huge_tail)
            ledger.write_text(huge + "\n" + rows[0] + "\n", encoding="utf-8")
            before = ledger.read_bytes()
            self.assertFalse(self.rec._trim(ledger),
                             "an active header that cannot fit must be rejected")
            self.assertEqual(ledger.read_bytes(), before, "ledger untouched on rejection")
        finally:
            self.rec.MAX_BYTES = old_max
            try:
                prov.unlink()
            except OSError:
                pass

    def test_trim_reconciles_backup_with_unique_rows_both_sides(self):
        # Reconciliation: the retained recovery copy has OLD rows the live
        _home, _data, ledger, _lock = self.rec._paths()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        old_rows = [json.dumps({"ts": i, "tool": f"old{i}", "status": "ok",
                                "ms": 1, "session": "s"}) for i in range(5)]
        new_rows = [json.dumps({"ts": 100 + i, "tool": f"new{i}", "status": "ok",
                                "ms": 1, "session": "s"}) for i in range(3)]
        shared = json.dumps({"ts": 50, "tool": "shared", "status": "ok",
                             "ms": 1, "session": "s"})
        backup = ledger.with_name("." + ledger.name + ".pretrim-recovery")
        backup.write_text("\n".join(old_rows + [shared]) + "\n", encoding="utf-8")
        ledger.write_text("\n".join(new_rows + [shared]) + "\n", encoding="utf-8")
        self.assertTrue(self.rec._reconcile_recovery(ledger, backup))
        self.assertFalse(backup.exists(), "recovery copy consumed after union")
        rows = [json.loads(p) for p in
                ledger.read_text(encoding="utf-8").splitlines() if p.strip()]
        tools = sorted(r["tool"] for r in rows)
        self.assertEqual(tools, sorted([f"old{i}" for i in range(5)]
                                       + [f"new{i}" for i in range(3)]
                                       + ["shared"]),
                         "union keeps old-only, new-only, and shared exactly once "
                         "(same event, max multiplicity)")

    def test_cleanup_retries_when_sidecar_unlink_denied(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A2: sidecar unlink denial after a NORMAL retirement must not lose
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        sidecar = localappdata / "hermes/plugin-data/sessemetry/.upgrade-provenance.json"
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        try:
            real_unlink = Path.unlink
            denied = {"once": True}
            def denying_unlink(self_path, *a, **kw):
                if denied["once"] and self_path == sidecar:
                    denied["once"] = False
                    raise PermissionError("injected sidecar denial")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denying_unlink
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertFalse(legacy.exists(), "source retired")
            self.assertTrue(sidecar.exists(), "denied sidecar stays discoverable")
            self.assertTrue(marker.exists(), "marker kept until sidecar is confirmed gone")
            self.rec.on_post_tool_call(tool_name="later", status="ok", session_id="s1")
            self.assertFalse(sidecar.exists(), "later append finishes sidecar cleanup")
            self.assertFalse(marker.exists(), "marker retires after confirmed cleanup")
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(sorted(tools), ["later", "legacy", "new"],
                             "cleanup must not reimport retired rows")
        finally:
            self._restore_env(saved_env)

    def test_unreadable_provenance_defers_trim(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A3/B4: after a published source tail with failed retirement, an
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        sidecar = localappdata / "hermes/plugin-data/sessemetry/.upgrade-provenance.json"
        try:
            real_unlink = Path.unlink
            def denied_trash_unlink(self_path, *a, **kw):
                if ".retire" in self_path.name:
                    raise PermissionError("injected retirement failure")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denied_trash_unlink
            try:
                self.rec.on_post_tool_call(tool_name="n1", status="ok", session_id="s1")
                with legacy.open("a", encoding="utf-8", newline="") as fh:
                    fh.write('{"ts":2,"tool":"tail","status":"ok","ms":1,"session":"s1"}\n')
                self.rec.on_post_tool_call(tool_name="n2", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(sidecar.exists())
            backup = dest.with_name("." + dest.name + ".pretrim-recovery")
            backup.write_text("backup-only-row\n", encoding="utf-8")
            ledger_before = dest.read_bytes()
            backup_before = backup.read_bytes()
            attempted = {"denied": False}
            real_read = Path.read_text
            def denying_read(self_path, *a, **kw):
                if self_path == sidecar:
                    attempted["denied"] = True
                    raise PermissionError("injected unreadable sidecar")
                return real_read(self_path, *a, **kw)
            old_max = self.rec.MAX_LINES
            self.rec.MAX_LINES = 1  # force the ledger over a trim limit
            Path.read_text = denying_read
            try:
                self.assertFalse(self.rec._trim(dest),
                                 "unreadable provenance must defer trim")
            finally:
                Path.read_text = real_read
                self.rec.MAX_LINES = old_max
            self.assertTrue(attempted["denied"], "the provenance read must be attempted")
            self.assertEqual(dest.read_bytes(), ledger_before,
                             "ledger untouched while deferred")
            self.assertEqual(backup.read_bytes(), backup_before,
                             "recovery backup untouched while deferred")
            backup.unlink()
            self.rec.on_post_tool_call(tool_name="n3", status="ok", session_id="s1")
            self.assertFalse(legacy.exists())
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools.count("tail"), 1,
                             "published source tail exactly once after recovery")
        finally:
            self._restore_env(saved_env)

    def test_unreadable_sidecar_in_append_defers_then_clean(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A1 append-path regression: deny the sidecar read (but allow
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        sidecar = localappdata / "hermes/plugin-data/sessemetry/.upgrade-provenance.json"
        try:
            real_unlink = Path.unlink
            def denied_trash_unlink(self_path, *a, **kw):
                if ".retire" in self_path.name:
                    raise PermissionError("injected retirement failure")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denied_trash_unlink
            try:
                self.rec.on_post_tool_call(tool_name="n1", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(sidecar.exists())
            content_before = sidecar.read_text(encoding="utf-8")
            real_read = Path.read_text
            def denying_read(self_path, *a, **kw):
                if self_path == sidecar:
                    raise PermissionError("injected unreadable sidecar")
                return real_read(self_path, *a, **kw)
            Path.read_text = denying_read
            try:
                self.rec.on_post_tool_call(tool_name="n2", status="ok", session_id="s1")
            finally:
                Path.read_text = real_read
            self.assertEqual(sidecar.read_text(encoding="utf-8"), content_before,
                             "uncertain sidecar must never be overwritten")
            self.rec.on_post_tool_call(tool_name="n3", status="ok", session_id="s1")
            self.assertFalse(legacy.exists())
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(sorted(tools), ["legacy", "n1", "n2", "n3"],
                             "each event exactly once after the deferred attempt")
        finally:
            self._restore_env(saved_env)

    def test_other_profile_marker_never_mutated(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A1: profile A holds a stranded retirement trash for the shared
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        home_a = localappdata / "hermes"
        home_b = localappdata / "hermes-b"
        dest_a = home_a / "plugin-data/sessemetry/tool_calls.jsonl"
        dest_a.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        st = legacy.stat()
        identity = (st.st_dev, st.st_ino)
        # A's stranded trash + A's committed generation + A's sidecar.
        trash = legacy.with_name(".tool_calls.jsonl.retire")
        legacy.rename(trash)
        header = self.rec._gen_header_line(identity, {}, {})
        dest_a.write_text(header + "\n", encoding="utf-8")
        (dest_a.parent / ".upgrade-provenance.json").write_text(json.dumps({
            "source": f"{identity[0]}:{identity[1]}", "baseline": {}, "covered": {},
            "marker": ".upgrade-authorized"}), encoding="utf-8")
        # NEWER marker for B, same source identity.
        marker = legacy_root / "plugin-data/sessemetry/.upgrade-authorized"
        marker.write_text(f"{home_b}\n{identity[0]}:{identity[1]}\n", encoding="utf-8")
        try:
            self.rec.on_post_tool_call(tool_name="a-row", status="ok", session_id="s1")
            self.assertTrue(trash.exists(), "B's retirement trash must survive A's append")
            self.assertTrue(marker.exists(), "B's marker must survive A's append")
            self.assertTrue((dest_a.parent / ".upgrade-provenance.json").exists(),
                            "A's sidecar must not be consumed by a wrong-profile marker")
            self.assertIn('"marker": ".upgrade-authorized"',
                          (dest_a.parent / ".upgrade-provenance.json").read_text(encoding="utf-8"))
        finally:
            self._restore_env(saved_env)

    def test_marker_only_cleanup_respects_newer_generation(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # B3: interrupt between sidecar deletion and marker deletion;
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        base = legacy_root / "plugin-data/sessemetry"
        marker_a = base / ".upgrade-authorized"
        try:
            real_unlink = Path.unlink
            denied = {"once": True}
            def denying_marker_unlink(self_path, *a, **kw):
                if denied["once"] and self_path == marker_a:
                    denied["once"] = False
                    raise PermissionError("injected marker denial")
                return real_unlink(self_path, *a, **kw)
            Path.unlink = denying_marker_unlink
            try:
                self.rec.on_post_tool_call(tool_name="n1", status="ok", session_id="s1")
            finally:
                Path.unlink = real_unlink
            self.assertTrue(marker_a.exists(), "generation A retained after denial")
            self.assertFalse(
                (localappdata / "hermes/plugin-data/sessemetry/.upgrade-provenance.json").exists())
            # Publish a NEWER generation for the same home+identity.
            st_text = marker_a.read_text(encoding="utf-8")
            marker_b = base / ".upgrade-authorized.000002"
            marker_b.write_text(st_text, encoding="utf-8")
            self.rec.on_post_tool_call(tool_name="n2", status="ok", session_id="s1")
            self.assertTrue(marker_b.exists(), "newest marker must survive")
            self.assertFalse(marker_a.exists(),
                             "only the superseded recorded generation is retired")
        finally:
            self._restore_env(saved_env)

    def test_trim_survives_unsupported_hardlinks(self):
        # Filesystem without hard links: the recovery generation falls back
        _home, _data, ledger, _lock = self.rec._paths()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        rows = "".join(json.dumps({"ts": i, "tool": "t", "status": "ok",
                                   "ms": 1, "session": "s", "pad": "x" * 900}) + "\n"
                       for i in range(200))
        ledger.write_text(rows, encoding="utf-8")
        real_link = os.link
        def no_link(*a, **kw):
            raise OSError("hard links unsupported (injected)")
        os.link = no_link
        old_max = self.rec.MAX_BYTES
        self.rec.MAX_BYTES = 64 * 1024
        try:
            self.assertTrue(self.rec._trim(ledger),
                            "trim must succeed via the copy fallback")
            self.assertLessEqual(ledger.stat().st_size, 64 * 1024)
        finally:
            self.rec.MAX_BYTES = old_max
            os.link = real_link

    def test_trim_copy_interruption_leaves_no_fake_recovery(self):
        # Interrupted fallback-copy creation: the copy is written to a TEMP
        _home, _data, ledger, _lock = self.rec._paths()
        ledger.parent.mkdir(parents=True, exist_ok=True)
        rows = "".join(json.dumps({"ts": i, "tool": "t", "status": "ok",
                                   "ms": 1, "session": "s", "pad": "x" * 900}) + "\n"
                       for i in range(200))
        ledger.write_text(rows, encoding="utf-8")
        before = ledger.read_bytes()
        backup = ledger.with_name("." + ledger.name + ".pretrim-recovery")
        real_link = os.link
        real_fsync_file = self.rec._fsync_file
        def no_link(*a, **kw):
            raise OSError("hard links unsupported (injected)")
        reached = {"copy": False}
        def failing_sync(fh):
            # Fail ONLY the recovery copy's own temp file, AFTER the
            # hard-link attempt failed (the copy fallback is running).
            if "pretrim-recovery" in str(getattr(fh, "name", ""))                 and str(getattr(fh, "name", "")).endswith(".tmp"):
                reached["copy"] = True
                return False
            return real_fsync_file(fh)
        os.link = no_link
        self.rec._fsync_file = failing_sync
        old_max = self.rec.MAX_BYTES
        self.rec.MAX_BYTES = 64 * 1024
        try:
            self.assertFalse(self.rec._trim(ledger),
                             "interrupted recovery copy must abort the trim")
            self.assertTrue(reached["copy"],
                            "the recovery-copy sync boundary must be reached")
            self.assertFalse(backup.exists(),
                             "no incomplete recovery file may be published")
            self.assertEqual(ledger.read_bytes(), before,
                             "ledger untouched when recovery cannot be established")
            self.rec._fsync_file = real_fsync_file
            self.assertTrue(self.rec._trim(ledger), "retry succeeds once sync works")
        finally:
            self.rec.MAX_BYTES = old_max
            self.rec._fsync_file = real_fsync_file
            os.link = real_link

    def test_malformed_sidecar_never_overwritten_or_suppressing(self):
        # Strict shared parser: a sidecar that is valid JSON but has bad
        # counts or a non-canonical marker is UNCERTAIN state: untouched by
        # migration, and ordinary recording still succeeds.
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"legacy","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        sidecar = localappdata / "hermes/plugin-data/sessemetry/.upgrade-provenance.json"
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        st = legacy.stat()
        bad = json.dumps({
            "source": f"{st.st_dev}:{st.st_ino}",
            "baseline": {"row": "not-a-count"},
            "covered": {},
            "marker": "not-a-marker",
        })
        sidecar.write_text(bad, encoding="utf-8")
        try:
            self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            self.assertEqual(sidecar.read_text(encoding="utf-8"), bad,
                             "malformed sidecar must stay untouched")
            dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines()
                     if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools, ["new"], "ordinary recording is not suppressed")
        finally:
            self._restore_env(saved_env)

    def test_legacy_append_during_merge_survives(self):
        if os.name != "nt":
            self.skipTest("Windows legacy migration")
        # A legacy writer appends to the authorized source AFTER the
        legacy_root, localappdata, legacy, saved_env = self._migration_sandbox()
        legacy.write_text('{"ts":1,"tool":"first","status":"ok","ms":1,"session":"s1"}\n',
                          encoding="utf-8")
        self._authorize(legacy_root, legacy, localappdata / "hermes")
        dest = localappdata / "hermes/plugin-data/sessemetry/tool_calls.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text('{"ts":0,"tool":"prior","status":"ok","ms":1,"session":"s1"}\n',
                        encoding="utf-8")
        try:
            real_read_records = self.rec._read_records
            appended = {"done": False}
            def appending_read_records(path):
                rows = real_read_records(path)
                if not appended["done"] and Path(path) == dest:
                    appended["done"] = True
                    with legacy.open("a", encoding="utf-8", newline="") as fh:
                        fh.write('{"ts":2,"tool":"late","status":"ok","ms":1,"session":"s1"}\n')
                return rows
            self.rec._read_records = appending_read_records
            try:
                self.rec.on_post_tool_call(tool_name="new", status="ok", session_id="s1")
            finally:
                self.rec._read_records = real_read_records
            tools = [json.loads(p)["tool"] for p in
                     dest.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]
            self.assertEqual(tools, ["prior", "first", "late", "new"],
                             "late legacy append must survive the merge")
            self.assertFalse(legacy.exists())
        finally:
            self._restore_env(saved_env)

    def test_summary_counts_bare_cr_records_without_splitting(self):
        # Bare CR is legal JSON whitespace between members; the ledger is
        api = _load("sessemetry_api_cr", ROOT / "dashboard/plugin_api.py")
        data = Path(self.tmp) / "plugin-data/sessemetry"
        data.mkdir(parents=True, exist_ok=True)
        rec1 = '{"ts":1,\r"tool":"a","status":"ok","ms":5,"session":"A"}'
        rec2 = '{"ts":2,"tool":"b","status":"error","ms":7,"session":"A"}'
        (data / "tool_calls.jsonl").write_bytes(
            (rec1 + "\n" + rec2 + "\n").encode("utf-8"))
        s = api.summary(session="A")
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["ok"], 1)
        # CRLF ledger and unterminated final record still read correctly.
        (data / "tool_calls.jsonl").write_bytes(
            (rec1 + "\r\n" + rec2).encode("utf-8"))
        s2 = api.summary(session="A")
        self.assertEqual(s2["total"], 2)

    def rec_rows_in(self, home):
        led = Path(home) / "plugin-data/sessemetry/tool_calls.jsonl"
        if not led.exists():
            return []
        return [json.loads(p) for p in led.read_text(encoding="utf-8").splitlines() if p.strip() and "sessemetry_gen" not in p]


if __name__ == "__main__":
    unittest.main(verbosity=2)
