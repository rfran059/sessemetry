"""Sessemetry recorder + API tests. Stdlib only (unittest), temp HERMES_HOME.

Run: python tests/test_python.py
"""
import importlib.util
import json
import os
import tempfile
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
        return [json.loads(l) for l in self.led.read_text(encoding="utf-8").splitlines() if l.strip()]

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
        # ledger: its contents would be persisted verbatim.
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
        # budget, or every later append rewrites an oversized file.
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

    def test_append_reports_lock_failure_instead_of_writing_blind(self):
        self.rec._DATA.mkdir(parents=True, exist_ok=True)
        # A zero timeout with the lock already held must not fall through to an
        # unlocked write; it reports failure and leaves the ledger untouched.
        holder = self.rec._OsLock(self.rec._LOCKFILE, 1.0)
        self.assertTrue(holder.__enter__(), "test harness must acquire the lock")
        try:
            wrote = self.rec._append({"ts": 1, "tool": "x", "status": "ok",
                                      "ms": 1, "session": "s"}, timeout=0.05)
            self.assertFalse(wrote, "no write may happen without ownership")
            self.assertFalse(self.led.exists() or not self.led.exists() and False)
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
