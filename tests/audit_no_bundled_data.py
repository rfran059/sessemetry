"""Reproducible runtime-data audit for Sessemetry."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import yaml  # type: ignore
    from yaml import nodes as yaml_nodes  # type: ignore
except Exception:
    yaml = None  # handled as an explicit audit failure below
    yaml_nodes = None  # type: ignore

_NUMERIC_YAML_TAGS = {
    "tag:yaml.org,2002:int", "tag:yaml.org,2002:float",
}


def _yaml_number(value):
    """Resolve a YAML numeric scalar by its resolved tag semantics."""
    text = str(value).strip().replace("_", "")
    try:
        return float(int(text, 0))
    except (TypeError, ValueError):
        pass
    try:
        return float(text)
    except (TypeError, ValueError):
        return None

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_FILES = [
    ROOT / "__init__.py",
    ROOT / "_shared.py",
    ROOT / "dashboard" / "plugin_api.py",
    ROOT / "desktop" / "plugin.js",
    ROOT / "plugin.yaml",
    ROOT / "dashboard" / "manifest.json",
]

ALLOWED_STRING_LITERALS = {
    "ok", "error", "blocked", "cancelled", "timeout", "other", "unknown",
    "session_id", "tool_name", "duration_ms", "status", "tool", "ms", "session", "ts",
    "post_tool_call", "plugin-data", "sessemetry", "tool_calls.jsonl", ".ledger.lock",
    # Hermes-home resolution (mirrors hermes_constants.get_hermes_home):
    # env names, the Windows platform default, and its data-dir suffix.
    "HERMES_HOME", "HERMES_DATA_DIR_SUFFIX", "LOCALAPPDATA", "nt", "hermes_constants",
    "SESSEMETRY_LEGACY_HOME", "_shared.py", "sessemetry_shared", ".upgrade-authorized", ".upgrade-authorized*", ".upgrade-authorized.", ".publish.", ".tmp", ".upgrade-provenance.json", ".retire.", "source", "baseline", "publication sync failed", "state", "prepared", "published", ".pretrim.", ".pretrim-recovery", ".retire", "covered", "ascii", "sessemetry_gen", "sessemetry_src", "sessemetry_covered", "sessemetry_tail", "marker",
    "sessemetry_marker", "wb", "xb", "carried", "recovery copy sync failed", "recovery copy verification failed", "proceed", "retry", "done", "io-error", "absent", "unreadable", "0", "9", "/\\",
    "AppData/Local", "AppData", "Local", "hermes", ".hermes",
    "utf-8", "r", "a", "a+b", "rb", "\n", "\r", ",", ":", "", " ", "s", "x",
    "/summary", "session must not be blank", "session id too long",
    "tool ledger unavailable", "failed", "avg_ms", "by_status", "success_pct",
    "total", "top_tools",
    "@hermes/plugin-sdk", "react/jsx-runtime", "statusBar.right",
    "sessemetry-tools", "sessemetry-mcp", "sessemetry-ctx",
    "mcp-servers", "usage", "live-prices", "summary",
    "mcp.servers.status", "session.stats", "session.usage", "model.options",
    "focusedSessionId", "focusedUsage", "explicit_only",
    "/summary?session=", "malformed mcp.servers.status reply",
    "malformed server entry in mcp.servers.status",
    "malformed tool count in mcp.servers.status",
    "malformed server status in mcp.servers.status",
    "malformed session usage reply", "session usage reply is for another session",
    "unknown method", "malformed model.options reply",
    "malformed /summary reply", "/summary replied for another session",
    "inconsistent /summary counts", "malformed /summary duration",
    "missing /summary status breakdown", "malformed /summary status breakdown",
    "malformed /summary tool row", "inconsistent /summary tool rows",
    "connected", "lazy", "connecting", "disabled", "configured", "active", "idle", "off",
    "?", "model", "provider", "input", "input_tokens", "output", "output_tokens",
    "prompt", "prompt_tokens", "cache_read", "cache_read_tokens", "cache_write",
    "cache_write_tokens", "cache_hit_pct", "cache_hit_percent", "context_used",
    "context_tokens", "context_max", "context_length", "context_percent",
    "total_tokens", "avg_tps", "tokens_per_s", "compressions", "compression_count",
    "reasoning", "reasoning_tokens", "cost_status", "cost_usd",
    "session_cost_status", "session_estimated_cost_usd", "slug", "pricing",
    "providers", "free", "paid_equivalent", "cache", "write", "actual",
    "unit", "units", "pricing_unit",
    "per_1m_tokens", "per1mtokens", "per_million_tokens", "per_million",
    "per_1m", "per1m", "per_million_token", "per_1m_token",
    "per million tokens", "per million token", "per 1m tokens",
    "published", "paid-equivalent", "missing", "ambiguous", "unverified", "none", "any",
    "TOOLS", "MCP", "CTX", "TOOLS —", "TOOLS !", "MCP !", "MCP —", "CTX —", "CTX !",
    "cost", "context", "session tokens", "reasoning", "cache hit", "cache read",
    "speed", "calls", "success rate", "errors", "avg duration", "Summary",
    "Top failed tools", "Tool health",
    "Tool ledger unavailable", "Tool ledger unavailable — the Sessemetry backend did not answer",
    "Tool ledger unavailable — the Sessemetry backend did not answer.",
    "No tool calls recorded yet", "Tool call success rate this session (local ledger)",
    "MCP servers", "MCP server health (gateway-wide, cached state)", "MCP unreachable",
    "MCP status unavailable — the gateway did not answer mcp.servers.status",
    "No MCP servers configured", "Server status is unavailable right now.",
    "Session usage", "Session usage unavailable — the gateway did not answer session.stats",
    "No session usage available", "Focused-session context and cost",
    "context —", "tok", "tokens", "tok/s", "—", "— (Unknown)", "?t",
    "%", "s", "ms", "k", "/", "|", " | ", "●", "◐", "◌", "○", "!",
    "~", "$", "warning", "info", "button", "span", "div", "table", "caption",
    "tr", "th", "td", "type", "left", "right", "nowrap", "tabular-nums", "anywhere",
    "flex items-baseline justify-between", "truncate text-muted-foreground",
    "shrink-0 text-right font-semibold tabular-nums text-foreground",
    "flex flex-col gap-0 leading-tight",
    "inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] transition-colors",
    "text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground",
    "bg-card text-foreground border border-border", "text-muted-foreground",
    "font-semibold", "HERMES_HOME", "~/.hermes", "w",
    "number", "string", "object", "15rem", "12rem", "13rem", "0 0.75rem 0 0",
    "0.25rem", "0.625rem", "  in", "  out", "separate", "tbody", "row", "flex", "flex-start",
    "://", ".", ".tmp", "replace", "·", "t", "MCP ", "TOOLS ", "CTX ", "k/", " tok", " / ",
    " tokens", " tok/s", "% | ", " active | ", " lazy | ", " off", " enabled", "MCP servers | ",
    "% success across ", " calls this session", " context", "context —", "+", "% context",
    "Sessemetry", "Session telemetry backend: per-session tool-call outcomes from the local ledger",
    "plugin_api.py", "MIT", "standalone", ">=0.23.3", "desktop", "observability",
    "sessions", "tools", "mcp", "rfran059", "1.4.0",
    "name", "label", "version", "api", "description", "kind", "author", "license",
    "requires_hermes", "tags", "provides_hooks", "manifest_version", "api_version",
    "Session telemetry status bar: tool-call success rate, MCP server health, and context/cost readout for the focused chat. All values come from the live session (gateway RPC + local tool ledger); nothing is configured per-user.",
    "Bounded millisecond count; never raises, never discards the outcome.",
    "Append under the interprocess lock. False when the lock could not be taken.",
    "Hermes calls plugin hooks with keyword arguments.",
}
ALLOWED_BYTES_LITERALS = {b"\n", b"\r", b""}

# Reviewed harness vocabulary: every string/bytes literal in this file
# outside the structural exemption regions must appear here (or in the
# runtime allowlists above). Adding a new literal to the harness means
# reviewing its value and adding it here; the self-check fails otherwise.
HARNESS_VOCABULARY = {
    '\t', '\nAUDIT FAIL: ',
    '\nAUDIT PASS: no forbidden/unclassified runtime literals; seeded controls pass; provenance checks pass',
    '\nAudit harness self-inventory:', '\nSeeded detection/redaction controls:',
    '\nTelemetry provenance checks tied to executable candidate evidence:', '  ',
    '    : liveMismatch ? null : liveUsage',
    '    : liveMismatch ? { input: 12345, output: 678, total: 13023, context_used: 424242, context_max: 1048576, context_percent: 40, sessions: [] } : liveUsage',
    ' #', ' \'"b', ' (failed=', ' - ', ' -> ', ' failed=', ' forbidden/unclassified literal(s)', ' issue(s)',
    ' sha256:', ' startup=', ' tests passed)', ' unreviewed bytes literal', ' unreviewed string literal', '!=',
    '!==', '"', '%=', '&&', '&&=', "'", '\'"', "''", '(',
    '(?:[:=]\\s*[\'\\"]?\\s*\\$?\\s*)(?:[0-9]+(?:\\.[0-9]+)?)', '(?<=[A-Z])(?=[A-Z][a-z])',
    '(?<=[a-z0-9])(?=[A-Z])', ')', ')],', '*', '**', '**=', '*/', '*=', '+=', ', inventory_ok=', ', passed_ok=',
    ', skipped=', ', startup_error=', '-', '- ', '- FAIL: ',
    '- FAIL: isolated unmutated baseline is not clean/complete', '- FAIL: mutation not precisely detected: ',
    "- NOTE: /summary has no plugin-level authentication; deployment assumes Hermes' local gateway/dashboard trust boundary (README-checked above)",
    '- PASS: JS/Python/JSON/YAML seeded cases detected; templates/regex/comments handled; secrets redacted; missing YAML parser fails closed',
    '- PASS: behavioral mutation detected precisely: ',
    '- PASS: isolated unmutated baseline clean and complete (',
    '- PASS: no unsanctioned literals outside seeded controls', '--test', '--test-reporter=tap', '-=', '...',
    '._', '.js', '.json', '.py', '.yaml', '.yml', '/.../', '/=',
    '/summary?session=${encodeURIComponent(focusedId)}', '1', '1..', '1\\.\\.(\\d+)', '1m', ': ', ':str', ';',
    '<', '<=', '=', '=:({[.!?+-*%<>&|;/', '=:{}[],().&|;!?+-*%<>/', '==', '===', '=>', '>', '>=', '??', '??=',
    'ALLOWED_BYTES_LITERALS', 'ALLOWED_REGEX_LITERALS', 'ALLOWED_STRING_LITERALS',
    'AppData/Local/hermes/tools/node-26.12.1-win32-x64/node.exe',
    'CTX rejects a reply that names another session', 'CTX scope is sid via session.stats',
    'CTX: a genuine stats failure propagates instead of reading as empty', 'FAIL', 'HARNESS_VOCABULARY',
    'HARNESS_VOCABULARY_BYTES', 'JSON parse failure (redacted)', 'JavaScript scan failure (redacted)', 'L',
    'LINE_TERMINATORS', 'MCP sourced from mcp.servers.status', 'MCP: malformed reply is a failure', 'Object',
    'Object.assign', 'PASS', 'Python parse failure (redacted)', 'README documents /summary trust boundary',
    'README.md', 'Runtime files scanned (syntax-aware literal inventory):', 'SESSEMETRY_AUDIT_DEPTH',
    'SESSEMETRY_AUDIT_NO_YAML_PROBE', 'SKIP', 'TODO', 'TOOLS scope is focusedId from host state',
    'TOOLS: REST path carries the encoded session id', 'URL literal', 'YAML binary value (redacted)',
    'YAML manifest parse failure (redacted)', 'YAML parser unavailable (audit cannot inventory manifest)', '[',
    '[:=]\\s*[\'\\"][^\'\\"]+[\'\\"]', '[^A-Za-z0-9]+', '[_\\-\\s]+', '\\', '\\$?[0-9]+(?:\\.[0-9]+)?',
    '\\$[0-9]+(?:\\.[0-9]+)?', ']', '_', '_$', '_$.', '_CONDITION_KEYWORDS', '_NUMERIC_YAML_TAGS',
    '_OBJECT_PREV_KEYWORDS', '_OBJECT_PREV_PUNCT', '_PRICING_WORDS', '_RE', '_REGEX_PRECEDING_KEYWORDS',
    '_TELEMETRY_CONTEXT_KEYS', '_TELEMETRY_COUNTER_KEYS', '__init__.py', '__main__', '_augassign', '`',
    'a genuine stats failure propagates', 'a nested session id that disagrees with the focused chat is rejected',
    'a nested session identifier is rejected too', 'absolute local path', 'actual cost pairing coherent',
    'alias', 'arg', 'args', 'assertExactCostSurface', 'assign', 'async', 'at', 'attr', 'audit self-check: L',
    'audit self-check: harness does not parse', 'await', 'behavioral mutation not precisely detected: ',
    'binary', 'byprovider', 'bytes literal (review)', 'bytes value (redacted)', 'cannot find module', 'catch',
    'charAt', 'code', 'code === -32601', 'comment-keeps-fragment fallback', 'completion', 'const',
    'const focusedId = useValue(host.state.focusedSessionId)',
    'const liveMismatch = Boolean(liveUsage && liveUsage.sessions.some(s => s !== sid))',
    'const liveMismatch = false', 'const pair = family(body) || family(inner)',
    'const pair = family(inner) || family(body)',
    'const pair = family(inner) || family(body) || { status: undefined, amount: undefined }',
    'const pair = { status: (family(inner) || family(body) || {}).status, amount: (family(body) || family(inner) || {}).amount }',
    'const unsupported = code === -32601 || (code === undefined && /unknown method/i.test(message))',
    'const unsupported = true', 'const unsupported = true // code === -32601 unknown method',
    'context_used_tokens', 'cost shows only money or —', 'cost status and amount come from one level',
    'cost status and amount come from one level (no mixed pairing)', 'credential assignment (redacted)',
    'credential-like value (redacted)', 'dashboard', 'delete', 'dict', 'do', 'duplicate mapping key', 'duration',
    'else', 'end_lineno', 'endsWith', 'entries', 'equivalent', 'erp_', 'estimator prices from live rates',
    'every', 'exact cost surfaces asserted', 'exec', 'fabricated counter fallback', 'fallback',
    'falls back to session.usage only for an unsupported method', 'false', 'family(body)', 'family(inner)',
    'filter', 'finally', 'find', 'float', 'focusedUsage fallback identity-checked',
    'focusedUsage fallback needs a focused session', 'for', 'forEach', 'function',
    'genuinely mixed cost pairing', 'get', 'getprovider', 'getproviders', 'has', 'host-evidence.json',
    "host.request('mcp.servers.status', {})",
    "host.request('model.options', { session_id: sid, explicit_only: true })",
    "host.request('session.stats', { session_id: sid })", "host.request('session.usage', { session_id: sid })",
    'id', 'ident', 'if', 'if (!expected || text(catalog.provider) !== expected) {', 'if (false) {', 'ignore',
    'includes', 'indexOf', 'int', 'isolated unmutated baseline is not clean/complete', 'js-scan-failure',
    'json-parse', 'keys', 'kwargs.get("duration_ms")', 'kwargs.get("session_id")', 'kwargs.get("tool_name")',
    'ledger hook registers native kwargs', 'length', 'let', 'lineno', 'liveUsage.sessions.some(s => s !== sid)',
    'local', 'local gateway/dashboard trust boundary', 'malformed envelopes are rejected, not rendered as empty',
    'manifest', 'manifest.json', 'map', 'match', 'max', 'million', 'min', 'model/provider name', 'models',
    'money literal', 'mutation did not apply: ', 'n', 'no plugin-level authentication', 'node', 'not ok', 'null',
    'numeric pricing assignment', 'numeric telemetry fallback', 'ok ', 'padEnd', 'padStart', 'paid', 'param',
    'parity-check.cjs', 'payload', 'pct', 'per', 'percent', 'plugin.js', 'plugin.test.cjs', 'plugin.yaml',
    'posonlyargs', 'pric', 'pricing/paid_equivalent consumed live', 'producer-trace.json',
    'provider confirmation is required: omitted provider never guesses',
    'provider isolation holds when the catalog omits its own provider',
    'provider isolation: a provider-less catalog never prices confirmed usage', 'providerbyname',
    'providerindex', 'providermap', 'providerregistry', 'providersbyname', 'punct', 'py-parse',
    'query uses session.stats with the focused session id', 'rate', 'rates sourced from model.options',
    'rates.paid_equivalent', 'reduce', 'regex', 'register_hook("post_tool_call"',
    'removed focusedUsage identity check', 'removed provider-confirmation check', 'return',
    'reversed cost-family precedence', 'round', 'row.get("session")', 'row.pricing[id]', 'rsplit',
    'seed_controls', 'sessemetry-mutant-', 'session.usage fallback gated to unsupported-method', 'session_usage',
    'set', 'size', 'slice', 'some', 'split', 'startsWith', 'static', 'stats', 'status not in VALID_STATUS',
    'structural', 'substr', 'substring', 'summary filters session + recognised status', 'syntaxerror',
    'tag:yaml.org,2002:str', 'target', 'targets', 'telemetry', 'template-end', 'test', 'test timed out',
    'test_python.py', 'test_rows_without_a_valid_status_are_not_counted_as_success',
    'test_session_filter_and_counts', 'tests', 'tests/plugin.test.cjs',
    'the focusedUsage fallback needs a focused session and matching identity', 'then', 'toFixed', 'toPrecision',
    'true', 'typeof', 'unclassified mapping key', 'unclassified regex literal', 'unclassified string literal',
    'undefined', 'ungated session.usage fallback', 'unreadable file (redacted)',
    'unsupported YAML node (redacted)', 'unterminated block comment', 'unterminated escape',
    'unterminated regex', 'unterminated string', 'unterminated template', 'unterminated template interpolation',
    'value', 'values', 'var', 'void', 'while', 'yaml-parse-failure', 'yaml-unavailable', 'yield', '{', '||',
    '||=', '}',
}
HARNESS_VOCABULARY_BYTES = {
}

# Exact-text allowlist for runtime regex literals. Every regex in shipped
# code must be enumerated here (reviewed), or it is an unclassified literal.
ALLOWED_REGEX_LITERALS = {
    r"/^\$\d+(?:\.\d+)?$/",
    r"/^\d+\.\d\d$/",
    "/unknown method/i",
}

URL_RE = re.compile(r"https?://[^\s\"'`)>]+", re.I)
ABS_PATH_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])[A-Za-z]:[\\/]|/(?:home|Users|tmp|var|etc|opt|srv)/)[^\s\"'`)>]*")
CRED_VALUE_RE = re.compile(r"(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9_]{8,}|AKIA[0-9A-Z]{12,})")
MODEL_PROVIDER_VALUE_RE = re.compile(
    r"\b(?:gpt-[\w.-]+|claude[\w.-]*|cpa-[\w.-]+|openrouter|openai|anthropic|deepseek|qwen[\w.-]*)\b", re.I)
PRICE_KEY_RE = re.compile(r"price|pricing|per_?1m|per_?million|_rate$|rate_|cost|\brates\b|paid_?equivalent", re.I)


def _key_words(key):
    """Split an identifier into lowercase words on snake_case, kebab, spaces,"""
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key))
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return [w.lower() for w in re.split(r"[_\-\s]+", text) if w]


_PRICING_WORDS = {"price", "prices", "pricing", "cost", "costs", "rates", "rate",
                  "per1m", "permillion"}
_PRICING_LOOKUP_ONLY_WORDS = {
    # A bare `rate` as the whole identifier is the live-price lookup helper
    # in shipped code (`const rate = value => ...`). It classifies as
    # pricing context only when compounded with a pricing/table word or
    # when the assigned value contains a numeric fallback literal — the
    # span scan's numeric findings are what matter, and a pure lookup
    # function contains none outside its return inspection.
    "rate",
}


def _is_conversion_scale(seg):
    """True for verified unit-conversion constants (powers of ten, time"""
    try:
        return float(str(seg).replace("_", "")) in (
            10.0, 100.0, 1000.0, 10000.0, 100000.0, 1000000.0, 60.0, 3600.0)
    except (TypeError, ValueError):
        return False


def _conversion_context(span_toks, pos):
    """True when the number at pos is a verified conversion operand: the"""
    if pos == 0:
        return False
    # Require a live-value operand adjacent to the operator, and a
    # power-of-ten scale: the shipped conversions all divide a live
    # quantity by 1_000_000 / 1000.
    return any(t[0] == "ident" for t in span_toks[max(0, pos - 4):pos])


_INDEX_METHODS = {"slice", "substring", "substr", "indexOf", "charAt", "at",
                  "includes", "startsWith", "endsWith", "padStart", "padEnd",
                  "toFixed", "toPrecision"}

_COMPARISON_OPS = {"===", "!==", "==", "!=", ">", "<", ">=", "<="}
_ARITH_OPS = {"+", "-", "*", "/", "%", "**"}


def _zero_is_arithmetic_operand(toks_before):
    """True when a ??/|| fallback group is syntactically an operand of"""
    if not toks_before:
        return False
    # Walk back over the fallback's left operand and any enclosing parens.
    depth = 0
    i = len(toks_before) - 1
    # toks_before ends with the token before the number (the ?? itself is
    # toks_before[-1]); step over the left operand of ??.
    i -= 1
    while i >= 0:
        t = toks_before[i]
        if t[1] in {")", "]", "}"}:
            depth += 1
        elif t[1] in {"(", "[", "{"}:
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and t[1] in _ARITH_OPS:
            return True
        elif depth == 0 and t[1] in {"??", "||", "?", ":", ";", ",", "return", "=>", "="}:
            break
        i -= 1
    # Parenthesized group: token before its '(' is an arithmetic operator.
    # Find the unmatched '(' enclosing the fallback.
    depth = 0
    for k in range(len(toks_before) - 1, -1, -1):
        v = toks_before[k][1]
        if v in {")", "]", "}"}:
            depth += 1
        elif v in {"(", "[", "{"}:
            if depth == 0:
                return k > 0 and toks_before[k - 1][1] in _ARITH_OPS
            depth -= 1
    return False


def _is_hundred(seg):
    try:
        return float(str(seg).replace("_", "")) == 100.0
    except (TypeError, ValueError):
        return False


def _has_percent_word(toks_before):
    return any(t[0] == "ident"
               and any(w in {"pct", "percent"} for w in _key_words(t[1]))
               for t in toks_before)


def _is_indexof_operand(toks_before):
    """True when the token before the arithmetic operator closes an"""
    if len(toks_before) < 3 or toks_before[-2][1] != ")":
        return False
    depth = 0
    for k in range(len(toks_before) - 2, -1, -1):
        v = toks_before[k][1]
        if v == ")":
            depth += 1
        elif v == "(":
            depth -= 1
            if depth == 0:
                # k is the '(' matching the ')' at toks_before[-2].
                if k == 0:
                    return False
                callee = toks_before[k - 1]
                return callee[0] == "ident" and callee[1].rsplit(".", 1)[-1] == "indexOf"
    return False


def _is_free_mapping_cond(toks_before):
    """True only for the shipped conversion shape: the complete condition"""
    cond = []
    toks = list(toks_before)
    while toks and toks[-1][1] == "?":
        toks.pop()
    for t in reversed(toks):
        if t[1] in {"?", "return", "=", "=>", "(", ",", ";"}:
            break
        cond.append(t)
    cond.reverse()
    return len(cond) == 3 and cond[1][1] == "===" \
        and cond[2][0] == "string" and cond[2][1] == "free"


def _is_reduce_seed(toks_before):
    """True when the literal sits at the top level of a `reduce(` call's"""
    depth = 0
    for idx in range(len(toks_before) - 1, -1, -1):
        _k, _v = toks_before[idx][0], toks_before[idx][1]
        if _v in {")", "]", "}"}:
            depth += 1
        elif _v in {"(", "[", "{"}:
            if depth == 0:
                if _v != "(" or idx == 0:
                    return False
                _pk, _pv = toks_before[idx - 1][0], toks_before[idx - 1][1]
                return _pk == "ident" and _pv.rsplit(".", 1)[-1] == "reduce"
            depth -= 1
    return False


def _numeric_role(prev, prev2, seg, cat, toks_before):
    """Shared positional classifier for JS numeric literals."""
    if prev is None:
        return "payload"
    pv = prev[1]
    if pv in _COMPARISON_OPS:
        return "structural"
    if pv == "/" and _is_conversion_scale(seg) \
            and any(t[0] == "ident" for t in toks_before[-4:]):
        return "structural"
    if pv == "/=" and _is_conversion_scale(seg) \
            and any(t[0] == "ident" for t in toks_before[-4:]):
        return "structural"  # compound unit conversion: amount /= 1_000_000
    if pv in {"??", "||"}:
        # A missing-rate zero is a fabricated price wherever it sits —
        # including inside arithmetic (`tokens * (price ?? 0)` understates
        # cost when the price is absent). No sentinel exemption here.
        return "fallback"
    if pv == "?":
        # Then-branch zero under the shipped free-rate mapping
        # (`v === 'free' ? 0 : parse(v)`) is a *conversion* of a live
        # marker, in pricing context only. Every other then-branch zero
        # is a fabricated fallback — including `x === undefined ? 0 : x`
        # local defaults, which can flow straight into returned payloads.
        # (The runtime validator expresses absence as a consistency
        # requirement instead of a defaulted counter, so no absence
        # exemption exists.)
        if cat == "numeric pricing assignment" and _is_zero(seg) \
                and _is_free_mapping_cond(toks_before):
            return "structural"
        return "fallback"
    if pv == "(" and prev2 is not None and prev2[0] == "ident" and "." in prev2[1]:
        method = prev2[1].rsplit(".", 1)[-1]
        if method in {"toFixed", "toPrecision"}:
            # Precision arguments are formatting parameters (bounded by spec
            # to 0..100), never payload values.
            try:
                _pv = float(str(seg).replace("_", ""))
                if _pv == int(_pv) and 0 <= _pv <= 100:
                    return "structural"
            except (TypeError, ValueError):
                pass
            return "payload"
        if method in _INDEX_METHODS and _is_structural_number(seg):
            return "structural"
        return "payload"
    if pv == "," and _is_zero(seg) and _is_reduce_seed(toks_before):
        # Accumulator seed: `xs.reduce((a, b) => a + b, 0)` — the zero seed
        # of a live reduce is accumulator initialization, like `acc = 0`.
        # Any other seed value is payload.
        return "structural"
    if pv in _ARITH_OPS:
        # Index arithmetic idiom: `key.indexOf('/') + 1` — a structural
        # 0/1 added to an indexOf result is position arithmetic, not a
        # price. Any other arithmetic operand (including `tokens + 1`)
        # remains payload.
        if pv in {"+", "-"} and _is_structural_number(seg) \
                and _is_indexof_operand(toks_before):
            return "structural"
        # Percent scale conversion in telemetry context: `100 * ok / total`
        # under a pct/percent-named binding is a unit conversion, like the
        # /1_000_000 scale. Additive 100 still fabricates and flags.
        if cat == "numeric telemetry fallback" and pv in {"*", "/"} \
                and _is_hundred(seg) and _has_percent_word(toks_before):
            return "structural"
        return "payload"
    if pv == ":":
        return "payload"
    if _is_structural_number(seg) and pv in {")", "]", "}"}:
        return "structural"
    return "payload"


_PROVIDER_MAP_RECEIVERS = {
    "provider", "providers", "byprovider", "providermap", "providerregistry",
    "providerindex", "providersbyname", "providerbyname",
    "getprovider", "getproviders",
}


def _is_provider_map_receiver(name):
    """True when an identifier names a provider-keyed map (byProvider,"""
    if not name:
        return False
    joined = "".join(_key_words(name))
    return joined in _PROVIDER_MAP_RECEIVERS


_SCHEMA_PROPERTIES = {
    # Catalog/runtime schema property names that legitimately appear as
    # static members on provider-adjacent receivers.
    "pricing", "slug", "models", "providers", "provider", "free", "cache",
    "input", "output", "write", "paid_equivalent", "unit", "units",
    "pricing_unit", "name", "id", "length", "size", "keys", "values",
    "entries", "has", "get", "set", "map", "filter", "some", "every",
    "find", "forEach", "reduce", "then", "catch", "finally",
}


def _is_zero(seg):
    try:
        return float(str(seg).replace("_", "")) == 0.0
    except (TypeError, ValueError):
        return False


def _is_structural_number(seg):
    """True for JS numeric tokens that are operational constants (0/1):"""
    try:
        return float(str(seg).replace("_", "")) in (0.0, 1.0)
    except (TypeError, ValueError):
        return False


_TELEMETRY_COUNTER_KEYS = {
    "input", "output", "total", "prompt", "completion", "cache_read",
    "cache_write", "cache_read_tokens", "cache_write_tokens",
    "input_tokens", "output_tokens", "prompt_tokens", "total_tokens",
    "reasoning_tokens", "reasoning", "cache_hit_pct", "cache_hit_percent",
    "compression_count", "compressions", "avg_tps", "tokens_per_s",
    "success_pct", "avg_ms", "by_status", "top_tools", "failed", "ok",
    "ms", "duration_ms", "duration",
    "context_used", "context_tokens", "context_max", "context_length",
    "context_percent", "context_used_tokens",
}
_TELEMETRY_CONTEXT_KEYS = {
    "usage", "session_usage", "summary", "stats", "telemetry",
}


def _is_telemetry_context(keys):
    """True when a key path names a telemetry payload: a usage/summary"""
    words = set()
    for key in keys:
        if str(key).lower() == "ms":
            return True
        words.update(_key_words(key))
        words.add(str(key).lower())
    if words & _TELEMETRY_CONTEXT_KEYS:
        return True
    return bool(words & (_TELEMETRY_COUNTER_KEYS - {"ms"}))


def _is_pricing_key(key):
    """Whole-word pricing classification over normalized identifier words."""
    if not key:
        return False
    words = _key_words(key)
    # A bare `rate` identifier classifies by syntactic role at the use site
    if any(w in _PRICING_WORDS for w in words):
        return True
    pairs = list(zip(words, words[1:]))
    return ("paid", "equivalent") in pairs or ("per", "million") in pairs \
        or ("per", "1m") in pairs
CRED_KEY_RE = re.compile(r"api[_-]?key|access[_-]?token|auth[_-]?token|secret|password|passwd|credential", re.I)
MODEL_PROVIDER_KEY_RE = re.compile(r"^(?:model|provider)$", re.I)


def safe_id(value) -> str:
    if not isinstance(value, str):
        value = repr(value)
    return hashlib.sha256(value.encode("utf-8", "ignore")).hexdigest()[:12]


def forbidden_findings(path, line, value, segment=""):
    out = []
    if URL_RE.search(value):
        out.append((path, line, "URL literal", safe_id(value)))
    if ABS_PATH_RE.search(value):
        out.append((path, line, "absolute local path", safe_id(value)))
    if CRED_VALUE_RE.search(value):
        out.append((path, line, "credential-like value (redacted)", safe_id(value)))
    if MODEL_PROVIDER_VALUE_RE.search(value):
        out.append((path, line, "model/provider name", safe_id(value)))
    if re.search(r"\$[0-9]+(?:\.[0-9]+)?", value):
        out.append((path, line, "money literal", safe_id(value)))
    if PRICE_KEY_RE.search(segment) and re.search(r"(?:[:=]\s*['\"]?\s*\$?\s*)(?:[0-9]+(?:\.[0-9]+)?)", segment):
        out.append((path, line, "numeric pricing assignment", safe_id(segment)))
    if CRED_KEY_RE.search(segment) and re.search(r"[:=]\s*['\"][^'\"]+['\"]", segment):
        out.append((path, line, "credential assignment (redacted)", safe_id(segment)))
    return out


class JSScanError(Exception):
    pass


# -------------------------------------------------------------------------- JS

# Keywords after which a '/' begins a regex rather than division.
_REGEX_PRECEDING_KEYWORDS = {
    "return", "typeof", "case", "delete", "void", "in", "of", "instanceof",
    "new", "throw", "yield", "await", "do", "else",
}


def _regex_allowed(prev, prev2=None, paren_condition=False, after_block=False):
    """prev is the last significant token (kind, value)."""
    if prev is None:
        return True
    kind, value = prev
    if kind in {"string", "number", "template-end", "regex"}:
        return False
    if kind == "ident":
        return value in _REGEX_PRECEDING_KEYWORDS
    if kind == "punct":
        if value == ")":
            return bool(paren_condition)
        if value == "}":
            return bool(after_block)
        return value not in {")", "]", "}"}
    return True


_OBJECT_PREV_PUNCT = {"=", "(", "[", ",", ":", "?", "!", "&", "|", "+", "-",
                      "*", "%", "<", ">"}
_OBJECT_PREV_KEYWORDS = {"return", "case", "typeof", "void", "delete", "in",
                         "of", "instanceof", "yield", "await"}


def _brace_is_object(prev):
    """Classify a '{' from the preceding significant token."""
    if prev is None:
        return False
    kind, value = prev
    if kind == "punct":
        return value in _OBJECT_PREV_PUNCT
    if kind == "ident":
        return value in _OBJECT_PREV_KEYWORDS
    return False


def _skip_string(text, i, line):
    quote = text[i]
    i += 1
    buf = []
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            if i + 1 < n:
                esc = text[i + 1]
                buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc))
                if esc in LINE_TERMINATORS:
                    line += 1
                i += 2
            else:
                raise JSScanError("unterminated escape")
            continue
        if c in LINE_TERMINATORS:
            if quote != "`":
                raise JSScanError("unterminated string")
            line += 1
            buf.append(c)
            i += 1
            continue
        if c == quote:
            return "".join(buf), i + 1, line
        buf.append(c)
        i += 1
    raise JSScanError("unterminated string")


def _skip_regex(text, i, line):
    # text[i] == '/'; consume to the closing unescaped '/' outside a class.
    i += 1
    in_class = False
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n":
            raise JSScanError("unterminated regex")
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            i += 1
            while i < n and (text[i].isalpha()):
                i += 1
            return i, line
        i += 1
    raise JSScanError("unterminated regex")


# ECMAScript line terminators: LF, CR, U+2028, U+2029. // comments end at
LINE_TERMINATORS = {"\n", "\r", "\u2028", "\u2029"}


def _comment_end(text, i):
    """Index just past a // comment starting at i (at the terminator)."""
    j = i + 2
    n = len(text)
    while j < n and text[j] not in LINE_TERMINATORS:
        j += 1
    return j


_CONDITION_KEYWORDS = {"if", "for", "while", "catch", "with", "switch"}


def _find_template_expr_end(text, i, line):
    start = i
    depth = 1
    n = len(text)
    prev = None
    prev2 = None
    paren_stack = []
    last_close_condition = False
    brace_stack = []
    last_close_block = False
    while i < n:
        c = text[i]
        if c in LINE_TERMINATORS:
            line += 1
            i += 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            i = _comment_end(text, i)
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise JSScanError("unterminated block comment")
            line += sum(text[i:end + 2].count(t) for t in LINE_TERMINATORS)
            i = end + 2
            continue
        if c == "/" and _regex_allowed(prev, prev2, last_close_condition, last_close_block):
            i, line = _skip_regex(text, i, line)
            prev2, prev = prev, ("regex", "/.../")
            continue
        if c in {"'", '"'}:
            _, i, line = _skip_string(text, i, line)
            prev2, prev = prev, ("string", "''")
            continue
        if c == "`":
            _, i, line = _skip_template(text, i, line)
            prev2, prev = prev, ("template-end", "`")
            continue
        if c == "{":
            depth += 1
            brace_stack.append(_brace_is_object(prev))
            last_close_block = False
            prev2, prev = prev, ("punct", "{")
            i += 1
            continue
        if c == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1, line
            was_object = brace_stack.pop() if brace_stack else False
            last_close_block = not was_object
            prev2, prev = prev, ("punct", "}")
            i += 1
            continue
        if c.isalpha() or c in "_$":
            j = i
            while j < n and (text[j].isalnum() or text[j] in "_$."):
                j += 1
            prev2, prev = prev, ("ident", text[i:j].rsplit(".", 1)[-1])
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            while j < n and (text[j].isalnum() or text[j] in "._"):
                j += 1
            prev2, prev = prev, ("number", text[i:j])
            i = j
            continue
        if c in ")],":
            if c == ")":
                last_close_condition = paren_stack.pop() if paren_stack else False
            prev2, prev = prev, ("punct", c)
        elif c == "(":
            is_cond = prev is not None and prev[0] == "ident" and prev[1] in _CONDITION_KEYWORDS
            paren_stack.append(is_cond)
            last_close_condition = False
            prev2, prev = prev, ("punct", c)
        elif c in "=:({[.!?+-*%<>&|;/":
            if c == "(":
                is_cond = prev is not None and prev[0] == "ident" and prev[1] in _CONDITION_KEYWORDS
                paren_stack.append(is_cond)
                last_close_condition = False
            prev2, prev = prev, ("punct", c)
        i += 1
    raise JSScanError("unterminated template interpolation")


def _skip_template(text, i, line):
    i += 1
    n = len(text)
    buf = []
    while i < n:
        c = text[i]
        if c == "\\":
            if i + 1 < n:
                if text[i + 1] in LINE_TERMINATORS:
                    line += 1
                i += 2
            else:
                raise JSScanError("unterminated template")
            continue
        if c in LINE_TERMINATORS:
            line += 1
            i += 1
            continue
        if c == "`":
            return "".join(buf), i + 1, line
        if c == "$" and i + 1 < n and text[i + 1] == "{":
            _, i, line = _find_template_expr_end(text, i + 2, line)
            continue
        buf.append(c)
        i += 1
    raise JSScanError("unterminated template")


def js_tokens(text: str, base_line: int = 1):
    """Grammar-aware JS tokenizer. Raises JSScanError on malformed input."""
    out = []
    i = 0
    line = base_line
    n = len(text)
    prev = None
    prev2 = None
    paren_stack = []
    last_close_condition = False
    brace_stack = []
    last_close_block = False
    while i < n:
        ch = text[i]
        if ch in LINE_TERMINATORS:
            line += 1
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i = _comment_end(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            if end < 0:
                raise JSScanError("unterminated block comment")
            line += sum(text[i:end + 2].count(t) for t in LINE_TERMINATORS)
            i = end + 2
            continue
        if ch == "/" and _regex_allowed(prev, prev2, last_close_condition, last_close_block):
            start = i
            start_line = line
            i, line = _skip_regex(text, i, line)
            seg = text[start:i]
            out.append(("regex", seg, start_line, seg))
            prev2, prev = prev, ("regex", seg)
            continue
        if ch in {"'", '"'}:
            start = i
            start_line = line
            value, i, line = _skip_string(text, i, line)
            out.append(("string", value, start_line, text[start:i]))
            prev2, prev = prev, ("string", value)
            continue
        if ch == "`":
            i += 1
            buf = []
            frag_line = line
            while i < n:
                c = text[i]
                if c == "\\":
                    if i + 1 < n:
                        esc = text[i + 1]
                        buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc))
                        if esc in LINE_TERMINATORS:
                            line += 1
                        i += 2
                    else:
                        raise JSScanError("unterminated template")
                    continue
                if c in LINE_TERMINATORS:
                    line += 1
                    buf.append(c)
                    i += 1
                    continue
                if c == "`":
                    i += 1
                    break
                if c == "$" and i + 1 < n and text[i + 1] == "{":
                    out.append(("string", "".join(buf), frag_line, "`" + "".join(buf) + "`"))
                    buf = []
                    expr, i, line = _find_template_expr_end(text, i + 2, line)
                    out.append(("code", expr, frag_line, expr))
                    frag_line = line
                    continue
                buf.append(c)
                i += 1
            else:
                raise JSScanError("unterminated template")
            out.append(("string", "".join(buf), frag_line, "`" + "".join(buf) + "`"))
            prev2, prev = prev, ("template-end", "`")
            continue
        if ch.isalpha() or ch in "_$":
            start = i
            start_line = line
            while i < n and (text[i].isalnum() or text[i] in "_$."):
                i += 1
            word = text[start:i]
            out.append(("ident", word, start_line, word))
            prev2, prev = prev, ("ident", word.rsplit(".", 1)[-1])
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            start = i
            start_line = line
            while i < n and (text[i].isalnum() or text[i] in "._"):
                i += 1
            word = text[start:i]
            out.append(("number", word, start_line, word))
            prev2, prev = prev, ("number", word)
            continue
        if ch in "=:{}[],().&|;!?+-*%<>/":
            # Merge multi-character operators into single punct tokens so the
            op = ch
            tri = text[i:i + 3]
            duo = text[i:i + 2]
            if tri in {"===", "!==", "...", "??=", "||=", "&&=", "**="}:
                op = tri
                i += 2
            elif duo in {"==", "!=", ">=", "<=", "&&", "||", "??", "=>",
                         "+=", "-=", "*=", "/=", "%=", "**"}:
                op = duo
                i += 1
            if op == "(":
                is_cond = prev is not None and prev[0] == "ident" and prev[1] in _CONDITION_KEYWORDS
                paren_stack.append(is_cond)
                last_close_condition = False
            elif op == ")":
                last_close_condition = paren_stack.pop() if paren_stack else False
            elif op == "{":
                brace_stack.append(_brace_is_object(prev))
                last_close_block = False
            elif op == "}":
                was_object = brace_stack.pop() if brace_stack else False
                last_close_block = not was_object
            out.append(("punct", op, line, op))
            prev2, prev = prev, ("punct", op)
        i += 1
    return out


def js_assignment_findings(path, tokens):
    """Complete assignment traversal over the flattened token stream."""
    findings = []

    # Local constant aliases: NAME = <number>. A numeric literal hidden
    alias_defs_list = {}   # name -> [(def_idx, line, seg)]
    local_spans_list = {}  # name -> [(def_idx, value_lo)]
    _raw_alias = []
    _raw_local = []
    for _i, _t in enumerate(tokens):
        if _t[0] == "ident" and _t[1] in {"const", "let", "var"} \
                and _i + 3 < len(tokens) and tokens[_i + 1][0] == "ident" \
                and tokens[_i + 2][1] == "=":
            _v = tokens[_i + 3]
            _neg = _v[1] == "-"
            if _neg and _i + 4 < len(tokens):
                _v = tokens[_i + 4]
            if _v[0] == "number":
                _raw_alias.append((tokens[_i + 1][1], _i + 1, _v[2], _v[3]))
            else:
                _raw_local.append((tokens[_i + 1][1], _i + 1, _i + 3))
        elif _t[0] == "ident" and _t[1] in {"const", "let", "var"} \
                and _i + 2 < len(tokens) and tokens[_i + 1][0] == "ident" \
                and tokens[_i + 2][1] in {";", ","}:
            # Uninitialized declaration (`let amount;`): the binding exists
            _raw_local.append((tokens[_i + 1][1], _i + 1, -1))
        elif _t[0] == "ident" and _t[1] in {"const", "let", "var"} \
                and _i + 2 < len(tokens) and tokens[_i + 1][0] == "ident" \
                and tokens[_i + 2][2] > _t[2] \
                and tokens[_i + 2][1] not in {"=", ".", "(", "[", "?", "??", "||", "&&",
                                              "+", "-", "*", "/", "%", "**", ":"}:
            # ASI-terminated uninitialized declaration in semicolon-free
            _raw_local.append((tokens[_i + 1][1], _i + 1, -1))
    alias_hits = {}  # def_idx -> (line, seg, cat)

    def _note_alias(rec, cat):
        # rec = (def_idx, scope_id, line, seg)
        alias_hits.setdefault(rec[0], (rec[2], rec[3], cat))

    def match_close(start_idx, open_ch, close_ch):
        depth = 0
        for j in range(start_idx, len(tokens)):
            if tokens[j][1] == open_ch:
                depth += 1
            elif tokens[j][1] == close_ch:
                depth -= 1
                if depth == 0:
                    return j
        return len(tokens) - 1

    # Function-body ranges over the global token stream (declarations,
    func_ranges = []
    # Named ordinary declarations by name: name -> [(decl_idx, body_lo, body_hi)].
    _func_decls = {}
    _scanning_decls = set()  # recursion guard for helper following

    def _params_of(paren_open):
        close = match_close(paren_open, "(", ")")
        names = set()
        _d = 0
        _seg_start = True
        for _j in range(paren_open + 1, close):
            _k, _v = tokens[_j][0], tokens[_j][1]
            if _v in {"{", "[", "("}:
                _d += 1
            elif _v in {"}", "]", ")"}:
                _d -= 1
            elif _v == "," and _d == 0:
                _seg_start = True
            elif _seg_start and _d == 0 and _k == "ident":
                names.add(_v.rsplit(".", 1)[-1])
                _seg_start = False
            elif _seg_start and _d == 0 and _v == "...":
                continue
        return names

    for _i, _t in enumerate(tokens):
        if _t[0] == "ident" and _t[1] == "function":
            _j = _i + 1
            if _j < len(tokens) and tokens[_j][1] == "*":
                _j += 1
            _decl_name = None
            if _j < len(tokens) and tokens[_j][0] == "ident":
                _decl_name = tokens[_j][1].rsplit(".", 1)[-1]
                _j += 1
            if _j < len(tokens) and tokens[_j][1] == "(":
                _cp = match_close(_j, "(", ")")
                if _cp + 1 < len(tokens) and tokens[_cp + 1][1] == "{":
                    _body_hi = match_close(_cp + 1, "{", "}")
                    func_ranges.append((_cp + 1, _body_hi,
                                        len(func_ranges), _params_of(_j)))
                    if _decl_name:
                        _func_decls.setdefault(_decl_name, []).append(
                            (_i, _cp + 1, _body_hi + 1, _j, _cp))
        elif _t[1] == "=>" and _i + 1 < len(tokens) and tokens[_i + 1][1] == "{":
            # Arrow params are before '=>': single ident or (…) group.
            _params = set()
            if _i > 0 and tokens[_i - 1][1] == ")":
                _d = 0
                for _j in range(_i - 1, -1, -1):
                    if tokens[_j][1] == ")":
                        _d += 1
                    elif tokens[_j][1] == "(":
                        _d -= 1
                        if _d == 0:
                            _params = _params_of(_j)
                            break
            elif _i > 0 and tokens[_i - 1][0] == "ident":
                _params = {tokens[_i - 1][1].rsplit(".", 1)[-1]}
            func_ranges.append((_i + 1, match_close(_i + 1, "{", "}"),
                                len(func_ranges), _params))
        elif _t[1] == "=>":
            # Expression-bodied arrow: the body is a scope carrying the
            _params = set()
            if _i > 0 and tokens[_i - 1][1] == ")":
                _d = 0
                for _j in range(_i - 1, -1, -1):
                    if tokens[_j][1] == ")":
                        _d += 1
                    elif tokens[_j][1] == "(":
                        _d -= 1
                        if _d == 0:
                            _params = _params_of(_j)
                            break
            elif _i > 0 and tokens[_i - 1][0] == "ident":
                _params = {tokens[_i - 1][1].rsplit(".", 1)[-1]}
            _bd = 0
            _bend = _i + 1
            while _bend < len(tokens):
                _bv = tokens[_bend][1]
                if _bv in {"{", "[", "("}:
                    _bd += 1
                elif _bv in {"}", "]", ")"}:
                    if _bd == 0:
                        break
                    _bd -= 1
                elif _bd == 0 and _bv in {";", ","}:
                    break
                _bend += 1
            func_ranges.append((_i + 1, max(_i + 1, _bend - 1),
                                len(func_ranges), _params))
        elif _t[0] == "ident" and _i + 1 < len(tokens) and tokens[_i + 1][1] == "(":
            _cp = match_close(_i + 1, "(", ")")
            if _cp + 1 < len(tokens) and tokens[_cp + 1][1] == "{":
                _prev_ok = _i == 0 or tokens[_i - 1][1] in {"{", ",", ";", "}"} \
                    or (tokens[_i - 1][0] == "ident"
                        and tokens[_i - 1][1] in {"async", "static", "get", "set"})
                if _prev_ok:
                    func_ranges.append((_cp + 1, match_close(_cp + 1, "{", "}"),
                                        len(func_ranges), _params_of(_i + 1)))

    def _scope_chain(use_idx):
        """Range ids enclosing use_idx, innermost first."""
        containing = [r for r in func_ranges if r[0] <= use_idx <= r[1]]
        containing.sort(key=lambda r: r[1] - r[0])
        return containing

    def _def_scope(def_idx):
        chain = _scope_chain(def_idx)
        return chain[0][2] if chain else -1

    # Block scopes: every brace pair that is not already a function body is
    _func_body_opens = {r[0] for r in func_ranges}
    for _i, _t in enumerate(tokens):
        if _t[1] == "{" and _i not in _func_body_opens:
            func_ranges.append((_i, match_close(_i, "{", "}"),
                                len(func_ranges), frozenset()))

    def _resolve_def(table, name, use_idx):
        """Lexical resolution: walk the use site's scope chain from the"""
        defs = table.get(name) or []
        if not defs:
            return None
        chain = _scope_chain(use_idx)
        for (_a, _b, _rid, _params) in chain:
            cands = [d for d in defs if d[1] == _rid and d[0] < use_idx]
            if cands:
                return cands[-1]
            if name in _params:
                return None  # shadowed by a parameter: not a local def
        module = [d for d in defs if d[1] == -1 and d[0] < use_idx]
        return module[-1] if module else None

    def _resolve_binding(name, use_idx):
        """Resolve the NEAREST lexical binding ONCE, across both definition"""
        alias_defs = alias_defs_list.get(name) or []
        local_defs = local_spans_list.get(name) or []
        if not alias_defs and not local_defs:
            return (None, None)
        chain = _scope_chain(use_idx)
        for (_a, _b, _rid, _params) in chain:
            cands = [d for d in alias_defs if d[1] == _rid and d[0] < use_idx]
            lcands = [d for d in local_defs if d[1] == _rid and d[0] < use_idx]
            if lcands and (not cands or lcands[-1][0] > cands[-1][0]):
                return ('local', lcands[-1])
            if cands:
                return ('alias', cands[-1])
            if name in _params:
                return ('param', None)
        module_a = [d for d in alias_defs if d[1] == -1 and d[0] < use_idx]
        module_l = [d for d in local_defs if d[1] == -1 and d[0] < use_idx]
        if module_l and (not module_a or module_l[-1][0] > module_a[-1][0]):
            return ('local', module_l[-1])
        if module_a:
            return ('alias', module_a[-1])
        return (None, None)

    def _follow_binding(name, use_idx, cat, depth=0):
        """Follow the nearest binding for `name` at `use_idx` into a sink:"""
        _kind, _rec = _resolve_binding(name, use_idx)
        if _kind == 'alias':
            _note_alias(_rec, cat)
        elif _kind == 'local':
            _follow_local(_rec, cat, depth, use_idx)
        elif _kind is None and _rec is None:
            # Function-valued LOCAL defined at any position in an
            for _lrec in (local_spans_list.get(name) or []):
                _lo, _hi = _lrec[2], _lrec[3]
                if _lo is None or _lo < 0:
                    continue
                _scopes = [_r[2] for _r in _scope_chain(use_idx)]
                _enc = _scope_chain(_lrec[0])
                _dscope = _enc[0][2] if _enc else -1
                if (_dscope in _scopes or _dscope == -1) \
                        and (_lo, _hi) not in _scanning_decls:
                    if _is_function_valued(_lo, _hi):
                        _scanning_decls.add((_lo, _hi))
                        try:
                            _scan_function_returns(_lo, _hi, cat)
                            _scan_local_param_defaults(_lo, _hi, cat)
                        finally:
                            _scanning_decls.discard((_lo, _hi))
                        break
                    # Numeric local defined below its use (module
                    _flag_numbers(_lo, _hi, cat, depth + 1)
            # Numeric ALIAS defined below its use (same forward-reach
            for _arec in (alias_defs_list.get(name) or []):
                _aidx = _arec[0] if isinstance(_arec, tuple) else None
                if _aidx is None:
                    continue
                _scopes = [_r[2] for _r in _scope_chain(use_idx)]
                _enc = _scope_chain(_aidx)
                _dscope = _enc[0][2] if _enc else -1
                if _dscope in _scopes or _dscope == -1:
                    _note_alias(_arec, cat)
            # Ordinary named declaration: JS function declarations HOIST
            decls = _func_decls.get(name) or []
            if decls:
                _chain_scopes = [_r[2] for _r in _scope_chain(use_idx)]
                _best = None
                for _decl in decls:
                    _di, _blo, _bhi = _decl[0], _decl[1], _decl[2]
                    # The declaration's scope is the innermost scope
                    _enclosing = _scope_chain(_di)
                    _dscope = _enclosing[0][2] if _enclosing else -1
                    if _dscope in _chain_scopes or _dscope == -1:
                        _rank = _chain_scopes.index(_dscope) \
                            if _dscope in _chain_scopes else len(_chain_scopes)
                        if _best is None or _rank < _best[0]:
                            _best = (_rank, _blo, _bhi, _decl[3], _decl[4])
                if _best is not None and (_best[1], _best[2]) not in _scanning_decls:
                    _scanning_decls.add((_best[1], _best[2]))
                    try:
                        _scan_function_returns(_best[1], _best[2], cat)
                        _scan_param_defaults(_best[3], _best[4], use_idx, cat)
                    finally:
                        _scanning_decls.discard((_best[1], _best[2]))

    def _demonstrably_defined(_s, _e):
        """True when the argument token span [_s, _e) is provably a defined"""
        _vals = [(tokens[_k][0], tokens[_k][1]) for _k in range(_s, _e)]
        while len(_vals) >= 2 and _vals[0][1] == "(" and _vals[-1][1] == ")":
            # Only unwrap when the outer parens wrap the WHOLE span.
            _d = 0
            _wraps = True
            for _i, (_kd, _v) in enumerate(_vals):
                if _v == "(":
                    _d += 1
                elif _v == ")":
                    _d -= 1
                    if _d == 0 and _i != len(_vals) - 1:
                        _wraps = False
                        break
            if not _wraps or _d != 0:
                break
            _vals = _vals[1:-1]
        if len(_vals) != 1:
            return False
        _kind, _v = _vals[0]
        return _kind in {"number", "string", "regex", "template-end"} \
            or _v in {"true", "false", "null"}

    def _scan_local_param_defaults(lo, hi, cat):
        """Defaults of a followed function-valued LOCAL (arrow or function"""
        _po = None
        _d = 0
        for _k in range(lo, hi):
            _v = tokens[_k][1]
            if _v in {"{", "[", "("}:
                if _v == "(" and _d == 0:
                    _po = _k
                    break
                _d += 1
            elif _v in {"}", "]", ")"}:
                _d -= 1
        if _po is None:
            return
        _pc = match_close(_po, "(", ")")
        _segs = []
        _start = _po + 1
        _d = 0
        for _k in range(_po + 1, min(_pc, hi)):
            _v = tokens[_k][1]
            if _v in {"{", "[", "("}:
                _d += 1
            elif _v in {"}", "]", ")"}:
                _d -= 1
            elif _v == "," and _d == 0:
                _segs.append((_start, _k))
                _start = _k + 1
        _segs.append((_start, min(_pc, hi)))
        for (_s, _e) in _segs:
            for _k in range(_s, _e):
                if tokens[_k][1] == "=":
                    _flag_numbers(_k + 1, _e, cat, 1)
                    break

    def _scan_param_defaults(po, pc, use_idx, cat):
        """Scan default-argument literals of a followed declaration for"""
        # supplied[i] = True when arg i definitely provides a value.
        supplied = []
        conservative = False
        # Locate the CALL paren: use_idx may point at the base of a
        _call = use_idx + 1
        while _call + 1 < len(tokens) and tokens[_call][1] == "." \
                and tokens[_call + 1][0] == "ident":
            _call += 2
        if _call < len(tokens) and tokens[_call][1] == "(":
            _close = match_close(_call, "(", ")")
            _segs = []
            _start = _call + 1
            _d = 0
            for _k in range(_call + 1, _close):
                _v = tokens[_k][1]
                if _v in {"{", "[", "("}:
                    _d += 1
                elif _v in {"}", "]", ")"}:
                    _d -= 1
                elif _v == "," and _d == 0:
                    _segs.append((_start, _k))
                    _start = _k + 1
            _segs.append((_start, _close))
            for (_s, _e) in _segs:
                if _s >= _e:
                    continue  # empty segment (leading/trailing comma): no arg
                _seg_vals = [tokens[_k][1] for _k in range(_s, _e)]
                if "..." in _seg_vals:
                    conservative = True
                    supplied.append(False)
                elif _seg_vals == ["undefined"] or _seg_vals[:2] == ["void", "0"]:
                    supplied.append(False)  # activates the default
                elif _demonstrably_defined(_s, _e):
                    supplied.append(True)
                else:
                    # Member reads, identifiers, calls: definedness cannot
                    supplied.append(False)
        # Parameter segments split on depth-0 commas inside (po, pc).
        _segs = []
        _start = po + 1
        _d = 0
        for _k in range(po + 1, pc):
            _v = tokens[_k][1]
            if _v in {"{", "[", "("}:
                _d += 1
            elif _v in {"}", "]", ")"}:
                _d -= 1
            elif _v == "," and _d == 0:
                _segs.append((_start, _k))
                _start = _k + 1
        _segs.append((_start, pc))
        for _pi, (_s, _e) in enumerate(_segs):
            if not conservative and _pi < len(supplied) and supplied[_pi]:
                continue
            for _k in range(_s, _e):
                if tokens[_k][1] == "=":
                    _flag_numbers(_k + 1, _e, cat, 1)
                    break

    def _follow_member(val, use_idx, cat, depth=0):
        """Follow a dotted read `base.prop` into a sink: resolve the BASE"""
        parts = [p for p in val.split(".") if p]
        if len(parts) < 2:
            return
        base, prop = parts[0], parts[-1]
        _kind, _rec = _resolve_binding(base, use_idx)
        if _kind != 'local':
            if _kind == 'alias':
                _note_alias(_rec, cat)
            return
        lo, hi = _rec[2], _rec[3]
        if _is_function_valued(lo, hi):
            _scan_function_returns(lo, hi, cat)
            return
        # Object-literal base: find `prop:` at depth 1 in the defining
        _d = 0
        _init_cand = None
        _method_body = None
        _method_params = None
        for _j in range(lo, hi):
            _k, _v = tokens[_j][0], tokens[_j][1]
            if _v in {"{", "[", "("}:
                _d += 1
                continue
            if _v in {"}", "]", ")"}:
                _d -= 1
                continue
            if _d == 1 and _k in {"ident", "string"} \
                    and (_v.rsplit(".", 1)[-1] if _k == "ident" else _v) == prop:
                if _j + 1 < hi and tokens[_j + 1][1] == ":":
                    _init_cand = (_j, _j + 2, _span_end(_j + 2))
                    break
                # Object METHOD shorthand `prop(...) { ... }`: the value
                if _j + 1 < hi and tokens[_j + 1][1] == "(":
                    _mpc = match_close(_j + 1, "(", ")")
                    if _mpc + 1 < hi and tokens[_mpc + 1][1] == "{":
                        _method_body = (_mpc + 1, match_close(_mpc + 1, "{", "}"))
                        _method_params = (_j + 1, _mpc)
                        break
        if _method_body is not None and _method_body not in _scanning_decls:
            _scanning_decls.add(_method_body)
            try:
                _scan_function_returns(_method_body[0], _method_body[1], cat)
                # Call-site-aware defaults: multiplier(v = 3.25) { return v }
                if _method_params is not None:
                    _scan_param_defaults(_method_params[0], _method_params[1],
                                         use_idx, cat)
            finally:
                _scanning_decls.discard(_method_body)
        # Later property writes to the same binding feed this read just as
        _cands = []
        if _init_cand is not None:
            _cands.append(_init_cand)
        for _w in member_writes.get(base, []):
            _widx, _wlo, _whi = _w[0], _w[1], _w[2]
            _wprop = _w[3] if len(_w) > 3 else None
            if _widx < use_idx and _wprop == prop:
                # Property identity is the normalized key recorded at the
                _cands.append((_widx, _wlo, _whi))
        _read_chain = [r[2] for r in _scope_chain(use_idx)]

        def _guarded_by_if(_stmt_start):
            """True when the write's statement executes only conditionally."""
            if _stmt_start < len(tokens) and tokens[_stmt_start][0] == "ident" \
                    and tokens[_stmt_start][1].rsplit(".", 1)[-1] in {"if", "else"}:
                return True
            _k = _stmt_start - 1
            if _k < 0:
                return False
            if tokens[_k][0] == "ident" \
                    and tokens[_k][1].rsplit(".", 1)[-1] == "else":
                return True
            if tokens[_k][1] != ")":
                return False
            _d = 0
            while _k >= 0:
                if tokens[_k][1] == ")":
                    _d += 1
                elif tokens[_k][1] == "(":
                    _d -= 1
                    if _d == 0:
                        break
                _k -= 1
            _k -= 1
            return _k >= 0 and tokens[_k][0] == "ident" \
                and tokens[_k][1].rsplit(".", 1)[-1] == "if"

        def _guarded_by_loop(_stmt_start):
            """True when the write's statement is the unbraced body of a"""
            if _stmt_start < len(tokens) and tokens[_stmt_start][0] == "ident" \
                    and tokens[_stmt_start][1].rsplit(".", 1)[-1] in {
                        "for", "while", "do"}:
                return True
            _k = _stmt_start - 1
            if _k < 0:
                return False
            if tokens[_k][0] == "ident" \
                    and tokens[_k][1].rsplit(".", 1)[-1] == "do":
                return True
            if tokens[_k][1] != ")":
                return False
            _d = 0
            while _k >= 0:
                if tokens[_k][1] == ")":
                    _d += 1
                elif tokens[_k][1] == "(":
                    _d -= 1
                    if _d == 0:
                        break
                _k -= 1
            _k -= 1
            return _k >= 0 and tokens[_k][0] == "ident" \
                and tokens[_k][1].rsplit(".", 1)[-1] in {"for", "while"}

        def _is_plain_killer(_opos):
            # A killer must execute on EVERY path to the read: plain `=`
            if not (_opos + 1 < len(tokens) and tokens[_opos + 1][1] == "="):
                return False
            if [r[2] for r in _scope_chain(_opos)] != _read_chain:
                return False
            _stmt_start = _opos
            _d = 0
            while _stmt_start > 0:
                _pv = tokens[_stmt_start - 1][1]
                if _pv in {")", "]"}:
                    _d += 1
                elif _pv in {"(", "["}:
                    if _d > 0:
                        _d -= 1
                    # else: opening paren of this statement's own
                elif _d == 0 and _pv == "{":
                    break
                elif _d == 0 and _pv == "}":
                    break
                elif _d == 0 and _pv in {";", "=>"}:
                    break
                elif _d == 0 and tokens[_stmt_start - 1][2] < tokens[_stmt_start][2] \
                        and _value_ending(tokens[_stmt_start - 1]):
                    break
                _stmt_start -= 1
            return not any(tokens[_k][1] in {"&&", "||", "??", "?"}
                           for _k in range(_stmt_start, _opos)) \
                and not _guarded_by_if(_stmt_start) \
                and not _guarded_by_loop(_stmt_start)

        for _ci, (_cpos, _clo, _chi) in enumerate(_cands):
            _dead = any(_is_plain_killer(_opos)
                        for (_opos, _olo, _ohi) in _cands[_ci + 1:])
            if not _dead:
                _flag_numbers(_clo, _chi, cat, depth + 1,
                              prev_init=tokens[_clo - 1] if _clo > 0 else None)
        _found = _init_cand is not None
        if not _found:
            # Static object literal without the property: the read is
            _first = tokens[lo][1] if lo < hi else ""
            _has_call = any(tokens[_j][1] == "(" and tokens[_j - 1][0] == "ident"
                            for _j in range(lo + 1, hi)) if lo < hi else False
            if _first != "{" and not _has_call:
                _flag_numbers(lo, hi, cat, depth + 1)

    def _is_function_valued(lo, hi):
        """True when a local's defining span is a function (block body):"""
        if lo < hi and tokens[lo][0] == "ident" and tokens[lo][1] in {"function", "async"}:
            return True
        _d = 0
        for _j in range(lo, hi):
            _v = tokens[_j][1]
            if _v in {"{", "[", "("}:
                _d += 1
            elif _v in {"}", "]", ")"}:
                _d -= 1
            elif _v == "=>" and _d == 0:
                # Block-bodied AND expression-bodied arrows are both
                return True
        return False

    def _follow_local(lrec, cat, depth, use_idx):
        """Scan a resolved local's defining span AND its subsequent writes:"""
        if _is_function_valued(lrec[2], lrec[3]):
            _scan_function_returns(lrec[2], lrec[3], cat)
            _scan_local_param_defaults(lrec[2], lrec[3], cat)
        else:
            _flag_numbers(lrec[2], lrec[3], cat, depth + 1)
        # Subsequent writes to the same binding, in scopes whose chain
        _wname = _writes_key(lrec)[1]
        for (_wscope, _wname2), _wlist in local_writes.items():
            if _wname2 != _wname:
                continue
            for (_widx, _wlo, _whi) in _wlist:
                if not (lrec[0] < _widx < use_idx):
                    continue
                if _wscope != lrec[1] and lrec[1] not in [r[2] for r in _scope_chain(_widx)]:
                    continue
                _flag_numbers(_wlo, _whi, cat, depth + 1,
                              prev_init=tokens[_wlo - 1] if _wlo > 0 else None)
        for _w in member_writes.get(_wname, []):
            _widx, _wlo, _whi = _w[0], _w[1], _w[2]
            if not (lrec[0] < _widx < use_idx):
                continue
            if lrec[1] not in [r[2] for r in _scope_chain(_widx)] and lrec[1] != -1:
                continue
            _flag_numbers(_wlo, _whi, cat, depth + 1,
                          prev_init=tokens[_wlo - 1] if _wlo > 0 else None)

    def _writes_key(lrec):
        return (lrec[1], _lrec_name[lrec[0]])

    _lrec_name = {}
    local_writes = {}  # (scope_id, name) -> [(write_idx, value_lo, value_hi)]
    member_writes = {}  # base name -> [(write_idx, value_lo, value_hi)]

    def _payload_position(prev, prev2):
        """True when an identifier at this position is a consumed value"""
        if prev is None:
            return False
        pv = prev[1]
        if pv == "(":
            if prev2 is None:
                return True
            if prev2[0] == "ident" and prev2[1].rsplit(".", 1)[-1] in {
                    "return", "typeof", "void", "delete", "yield", "await"}:
                return True
            return not (prev2[0] in {"ident", "number", "string", "regex", "template-end"}
                        or prev2[1] in {")", "]"})
        return pv in {"??", "||", "?", "return", "typeof", "void", "delete",
                      "yield", "await", "=>", ":", ",", "{", "[",
                      "+", "-", "*", "/", "%", "**"}

    def category_for(key):
        if CRED_KEY_RE.search(key):
            return "credential assignment (redacted)"
        if MODEL_PROVIDER_KEY_RE.fullmatch(key):
            return "model/provider name"
        if _is_pricing_key(key):
            return "numeric pricing assignment"
        return None

    def scan_container(key, value_idx):
        cat = category_for(key)
        if not cat:
            return
        opener = tokens[value_idx][1]
        closer = "}" if opener == "{" else "]"
        end = match_close(value_idx, opener, closer)
        j = value_idx + 1
        while j < end:
            kind, val, tok_line, seg = tokens[j]
            if cat == "numeric pricing assignment" and kind == "number":
                findings.append((path, tok_line, cat, safe_id(seg)))
            elif cat in {"credential assignment (redacted)", "model/provider name"} and kind == "string" and val:
                findings.append((path, tok_line, cat, safe_id(seg)))
            elif cat == "numeric pricing assignment" and kind == "string" and val == "free":
                findings.append((path, tok_line, cat, safe_id(seg)))
            elif kind == "ident":
                _follow_binding(val, j, cat)
            j += 1

    def unwrap_parens(idx):
        while idx < len(tokens) and tokens[idx][1] == "(":
            idx += 1
        return idx

    def _value_ending(tok):
        if tok is None:
            return False
        kind, val = tok[0], tok[1]
        if kind in {"number", "string", "regex", "template-end"}:
            return True
        if kind == "ident":
            return val.rsplit(".", 1)[-1] not in _REGEX_PRECEDING_KEYWORDS
        return val in {")", "]", "}"}

    def _continues(tok):
        # A token that can continue an expression across a line break (ASI
        if tok[0] == "punct":
            return tok[1] not in {";", "}", ")", "]"}
        return tok[0] == "template-end"

    def _span_end(start):
        """End index (exclusive) of the assignment-expression span at start."""
        depth = 0
        j = start
        while j < len(tokens):
            if j > start and depth == 0:
                prev_tok = tokens[j - 1]
                if tokens[j][1] in {";", ","}:
                    break
                if tokens[j][2] > prev_tok[2] and _value_ending(prev_tok) \
                        and not _continues(tokens[j]):
                    break
            tok = tokens[j][1]
            if tok in {"{", "[", "("}:
                depth += 1
            elif tok in {"}", "]", ")"}:
                if depth == 0:
                    break
                depth -= 1
            j += 1
        return j

    # Resolve intermediate-local defining spans now that _span_end exists.
    for _name, _def_idx, _at in _raw_local:
        if _at < 0:
            local_spans_list.setdefault(_name, []).append(
                (_def_idx, _def_scope(_def_idx), _def_idx + 1, _def_idx + 1))
        else:
            local_spans_list.setdefault(_name, []).append(
                (_def_idx, _def_scope(_def_idx), _at, _span_end(_at)))
        _lrec_name[_def_idx] = _name
    for _name, _def_idx, _line, _seg in _raw_alias:
        alias_defs_list.setdefault(_name, []).append(
            (_def_idx, _def_scope(_def_idx), _line, _seg))
    # Subsequent writes to plain local bindings (`amount *= 3.25`,
    for _i, _t in enumerate(tokens):
        if _t[0] != "ident":
            continue
        _base = _t[1].split(".")[0]
        _is_dotted = "." in _t[1]
        if _i + 1 >= len(tokens):
            continue
        _next = tokens[_i + 1][1]
        if not _is_dotted and _next in {
                "=", "+=", "-=", "*=", "/=", "%=", "**=",
                "??=", "||=", "&&="}:
            if _i > 0 and tokens[_i - 1][1] in {"const", "let", "var"}:
                continue
            _wlo = _i + 2
            local_writes.setdefault((_def_scope(_i), _t[1]), []).append(
                (_i, _wlo, _span_end(_wlo)))
        elif _is_dotted and _next in {
                "=", "+=", "-=", "*=", "/=", "%=", "**=",
                "??=", "||=", "&&="}:
            # Member write: r.x ??= 3.25 — the container base is tracked
            _wlo = _i + 2
            member_writes.setdefault(_base, []).append(
                (_i, _wlo, _span_end(_wlo), _t[1].rsplit(".", 1)[-1]))
        elif not _is_dotted and _next == "[":
            # Indexed write: r[0] ??= 3.25 — find the bracket close, then
            _close = match_close(_i + 1, "[", "]")
            if _close + 1 < len(tokens) and tokens[_close + 1][1] in {
                    "=", "+=", "-=", "*=", "/=", "%=", "**=",
                    "??=", "||=", "&&="}:
                _wlo = _close + 2
                _key = None
                if _i + 2 < _close and tokens[_i + 2][0] == "string":
                    _key = tokens[_i + 2][1].strip("'\"")
                member_writes.setdefault(_base, []).append(
                    (_i, _wlo, _span_end(_wlo), _key))
        elif (_t[1] == "Object.assign" and _next == "(") or \
                (_t[1] == "Object" and _i + 3 < len(tokens)
                 and tokens[_i + 1][1] == "." and tokens[_i + 2][1] == "assign"
                 and tokens[_i + 3][1] == "("):
            # Object.assign(base, { prop: 3.25 }) is a member write too:
            _op = _i + 1 if _t[1] == "Object.assign" else _i + 3
            _close = match_close(_op, "(", ")")
            _target = tokens[_op + 1][1].split(".")[0] if _op + 1 < _close else None
            # EVERY object-literal argument can write the target, not
            _k = _op + 1
            while _target and _k < _close:
                if tokens[_k][1] == "{":
                    _obc = match_close(_k, "{", "}")
                    _d = 0
                    for _kk in range(_k, _obc):
                        _v = tokens[_kk][1]
                        if _v in {"{", "[", "("}:
                            _d += 1
                        elif _v in {"}", "]", ")"}:
                            _d -= 1
                        elif _d == 1 and _kk + 1 < _obc and tokens[_kk + 1][1] == ":":
                            _wlo = _kk + 2
                            member_writes.setdefault(_target, []).append(
                                (_kk, _wlo, _span_end(_wlo),
                                 tokens[_kk][1].strip("'\"")))
                    _k = _obc + 1
                else:
                    _k += 1

    def _scan_function_returns(lo, hi, cat):
        """Flag numeric literals in a pricing helper's return expressions."""
        comparisons = {"===", "!==", "==", "!=", ">", "<", ">=", "<="}
        in_return = False
        return_depth = 0
        depth = 0
        index_stack = []
        prev = None
        prev2 = None
        for pos in range(lo, hi):
            tok = tokens[pos]
            kind, val, tok_line, seg = tok
            if val in {"{", "[", "("}:
                if val == "[":
                    # Index vs array literal by expression context: after a
                    is_index = prev is not None and (
                        prev[0] in {"ident", "number", "string", "regex", "template-end"}
                        and not (prev[0] == "ident" and prev[1] == "return")
                        or prev[1] in {")", "]"})
                    index_stack.append(is_index)
                depth += 1
            elif val in {"}", "]", ")"}:
                if val == "]" and index_stack:
                    index_stack.pop()
                depth -= 1
                if depth < 0:
                    break
            if kind == "ident" and val == "return":
                in_return = True
                return_depth = depth
                prev2, prev = prev, tok
                continue
            if val == "=>" and depth == 0:
                # Expression-bodied arrow: the rest is the return value —
                nxt = tokens[pos + 1][1] if pos + 1 < hi else ""
                if nxt != "{":
                    in_return = True
                    return_depth = 0
                prev2, prev = prev, tok
                continue
            if in_return and depth < return_depth:
                in_return = False
            if in_return and prev is not None and tok_line > prev[2] \
                    and _value_ending(prev) and not _continues(tok):
                in_return = False
            if in_return:
                if kind == "ident" and _payload_position(prev, prev2):
                    # Intermediate local reaching a pricing return —
                    if "." not in val:
                        _follow_binding(val, pos, cat, 1)
                    else:
                        _follow_member(val, pos, cat, 1)
                # Value-producing calls in returned position pass their
                elif kind == "ident" and "." not in val and prev is not None \
                        and prev[1] == "(" and prev2 is not None \
                        and prev2[0] == "ident" \
                        and prev2[1].rsplit(".", 1)[-1] not in (
                            _INDEX_METHODS | {"test", "match", "exec",
                                              "indexOf", "charAt"}):
                    _follow_binding(val, pos, cat, 1)
                elif kind == "ident" and "." in val and prev is not None \
                        and prev[1] == "(" and prev2 is not None \
                        and prev2[0] == "ident" \
                        and prev2[1].rsplit(".", 1)[-1] not in (
                            _INDEX_METHODS | {"test", "match", "exec",
                                              "indexOf", "charAt"}):
                    _follow_member(val, pos, cat, 1)
                if val in {";", ","} and depth <= return_depth:
                    in_return = False
                elif kind == "number" and not any(index_stack):
                    role = _numeric_role(prev, prev2, seg, cat, tokens[max(0, pos - 64):pos])
                    if role == "structural":
                        pass
                    elif role == "fallback":
                        findings.append((path, tok_line, cat, safe_id(seg)))
                    else:
                        findings.append((path, tok_line, cat, safe_id(seg)))
                elif kind == "string" and re.fullmatch(
                        r"\$?[0-9]+(?:\.[0-9]+)?", val.strip()) \
                        and not any(index_stack) \
                        and not (prev is not None and prev[1] in comparisons):
                    findings.append((path, tok_line, cat, safe_id(seg)))
                elif kind == "string" and val == "free" \
                        and cat == "numeric pricing assignment" \
                        and not any(index_stack) \
                        and not (prev is not None and prev[1] in comparisons):
                    findings.append((path, tok_line, cat, safe_id(seg)))
            prev2, prev = prev, tok

    def _flag_numbers(lo, hi, cat, depth=0, prev_init=None):
        """Flag payload numeric literals in global token range [lo, hi)."""
        index_stack = []
        prev_tok = prev_init
        prev2_tok = tokens[lo - 2] if (prev_init is not None and lo >= 2) else None
        for _pos in range(lo, hi):
            tok = tokens[_pos]
            kind, val, tok_line, seg = tok
            if val == "[":
                is_index = prev_tok is not None and (
                    prev_tok[0] in {"ident", "number", "string", "regex", "template-end"}
                    or prev_tok[1] in {")", "]"})
                index_stack.append(is_index)
            elif val == "]":
                if index_stack:
                    index_stack.pop()
            elif kind == "number":
                if not any(index_stack):
                    role = _numeric_role(prev_tok, prev2_tok, seg, cat, tokens[max(0, _pos - 64):_pos])
                    if role != "structural":
                        findings.append((path, tok_line, cat, safe_id(seg)))
            elif kind == "ident":
                if depth < 3:
                    if "." not in val:
                        _follow_binding(val, _pos, cat, depth)
                    else:
                        _follow_member(val, _pos, cat, depth)
            elif kind == "string" and re.fullmatch(r"\$?[0-9]+(?:\.[0-9]+)?", val.strip()):
                if not any(index_stack):
                    findings.append((path, tok_line, cat, safe_id(seg)))
            elif kind == "string" and val == "free" and cat == "numeric pricing assignment" \
                    and not (prev_tok is not None and prev_tok[1] in {"===", "!=="}):
                # A literal 'free' marker used as a VALUE in a pricing
                findings.append((path, tok_line, cat, safe_id(seg)))
            prev2_tok, prev_tok = prev_tok, tok

    for idx, (kind, value, line, segment) in enumerate(tokens):
        keys = []
        value_idx = None
        if kind == "ident":
            keys = [part for part in value.split(".") if part]
            if idx + 2 < len(tokens) and tokens[idx + 1][1] in {
                    ":", "=", "??=", "||=", "&&=", "**=", "+=", "-=", "*=", "/=", "%=", "**="}:
                value_idx = idx + 2
            # Computed member target: cfg['pricing'].input = v — collect every
            elif idx + 1 < len(tokens) and tokens[idx + 1][1] == "[":
                chain_keys = list(keys)
                # Bounded walk over the target chain: find the assignment '='
                eq = None
                depth = 0
                k = idx + 1
                while k < len(tokens):
                    tok = tokens[k][1]
                    if tok in {"{", "[", "("}:
                        depth += 1
                    elif tok in {"}", "]", ")"}:
                        if depth == 0:
                            break
                        depth -= 1
                    elif tok == "=" and depth == 0:
                        eq = k
                        break
                    elif tok in {"??=", "||=", "&&=", "**=", "+=", "-=", "*=", "/=", "%=", "**="} and depth == 0:
                        eq = k
                        break
                    elif depth == 0 and tok in {";", ","}:
                        break
                    elif depth == 0 and k > idx + 1 and tokens[k][2] > tokens[k - 1][2] \
                            and _value_ending(tokens[k - 1]) and not _continues(tokens[k]):
                        break
                    k += 1
                if eq is not None:
                    for tok in tokens[idx + 1: eq]:
                        if tok[0] == "string":
                            chain_keys.append(tok[1])
                        elif tok[0] == "ident":
                            chain_keys.extend(p for p in tok[1].split(".") if p)
                    keys = chain_keys
                    value_idx = eq + 1
        elif kind == "string":
            keys = [value]
            if idx + 2 < len(tokens) and tokens[idx + 1][1] == ":":
                value_idx = idx + 2
            elif idx + 4 < len(tokens) and tokens[idx + 1][1] == "]" and tokens[idx + 2][1] == "=":
                # 'pricing' as an index key was handled on the ident; here a
                value_idx = idx + 3
        if value_idx is None or not keys:
            continue
        raw_value_idx = value_idx
        value_idx = unwrap_parens(value_idx)
        if value_idx >= len(tokens):
            continue
        vkind, vval, vline, vseg = tokens[value_idx]
        for key in keys:
            cat = category_for(key)
            if not cat:
                continue
            if cat == "credential assignment (redacted)":
                if vkind == "string" and vval:
                    findings.append((path, line, cat, safe_id(vseg)))
                elif vval in {"{", "["}:
                    scan_container(key, value_idx)
            elif cat == "model/provider name":
                if vkind == "string" and vval:
                    findings.append((path, line, cat, safe_id(vseg)))
                elif vval in {"{", "["}:
                    scan_container(key, value_idx)
            elif cat == "numeric pricing assignment":
                if vkind == "number":
                    findings.append((path, vline, cat, safe_id(vseg)))
                elif vkind == "string" and re.fullmatch(r"\$?[0-9]+(?:\.[0-9]+)?", vval.strip()):
                    findings.append((path, vline, cat, safe_id(vseg)))
                elif vval in {"{", "["}:
                    scan_container(key, value_idx)
                else:
                    # Fallback/arithmetic/call RHS (live ?? 3.25, x || 9,
                    end = _span_end(raw_value_idx)
                    span_toks = tokens[raw_value_idx:end]
                    depth0_has_arrow = False
                    _d = 0
                    for _t in span_toks:
                        if _t[1] in {"{", "[", "("}:
                            _d += 1
                        elif _t[1] in {"}", "]", ")"}:
                            _d -= 1
                        elif _t[1] == "=>" and _d == 0:
                            depth0_has_arrow = True
                            break
                    first_val = span_toks[0][1] if span_toks else ""
                    _unwrapped_first = tokens[value_idx][1] if value_idx < len(tokens) else ""
                    if depth0_has_arrow or _unwrapped_first == "function":
                        # Parameter defaults of an assigned arrow/function
                        if raw_value_idx < len(tokens) and tokens[raw_value_idx][1] == "(":
                            pclose = match_close(raw_value_idx, "(", ")")
                            # Only defaults (after '=' in a parameter segment),
                            _d2 = 0
                            _seg_lo = raw_value_idx + 1
                            _segs = []
                            for _j in range(raw_value_idx + 1, pclose):
                                _tv = tokens[_j][1]
                                if _tv in {"{", "[", "("}:
                                    _d2 += 1
                                elif _tv in {"}", "]", ")"}:
                                    _d2 -= 1
                                elif _tv == "," and _d2 == 0:
                                    _segs.append((_seg_lo, _j))
                                    _seg_lo = _j + 1
                            _segs.append((_seg_lo, pclose))
                            for (_s0, _s1) in _segs:
                                _eq = next((k for k in range(_s0, _s1)
                                            if tokens[k][1] == "="), None)
                                if _eq is not None:
                                    _flag_numbers(_eq + 1, _s1, cat)
                        elif _unwrapped_first == "function":
                            # Anonymous function expression: function (p = 3.25) { … }
                            _fi = value_idx
                            _pj = _fi + 1
                            if _pj < len(tokens) and tokens[_pj][1] == "*":
                                _pj += 1
                            if _pj < len(tokens) and tokens[_pj][0] == "ident":
                                _pj += 1
                            if _pj < len(tokens) and tokens[_pj][1] == "(":
                                _flag_numbers(_pj, _span_end(_pj), cat)
                        _scan_function_returns(raw_value_idx, end, cat)
                        continue
                    index_stack = []
                    for j in range(raw_value_idx, end):
                        jkind, jval, jline, jseg = tokens[j]
                        if jval == "[":
                            prev_tok = tokens[j - 1] if j > raw_value_idx else None
                            is_index = prev_tok is not None and (
                                prev_tok[0] in {"ident", "number", "string", "regex", "template-end"}
                                or prev_tok[1] in {")", "]"})
                            index_stack.append(is_index)
                        elif jval == "]":
                            if index_stack:
                                index_stack.pop()
                        elif jkind == "number":
                            if not any(index_stack):
                                _role = _numeric_role(
                                    tokens[j - 1] if j > raw_value_idx else None,
                                    tokens[j - 2] if j > raw_value_idx + 1 else None,
                                    jseg, cat, tokens[max(0, j - 64):j])
                                if _role != "structural":
                                    findings.append((path, jline, cat, safe_id(jseg)))
                        elif jkind == "ident":
                            if "." not in jval:
                                _follow_binding(jval, j, cat)
                            else:
                                _follow_member(jval, j, cat)
                        elif jkind == "string" and re.fullmatch(
                                r"\$?[0-9]+(?:\.[0-9]+)?", jval.strip()):
                            if not any(index_stack):
                                findings.append((path, jline, cat, safe_id(jseg)))
                        elif jkind == "string" and jval == "free" \
                                and cat == "numeric pricing assignment" \
                                and not any(index_stack):
                            findings.append((path, jline, cat, safe_id(jseg)))

    # ---- Completeness passes (function declarations, methods, defaults,
    def _segments(tok):
        return [p for p in tok[1].split(".") if p] if tok[0] == "ident" else []

    # ( _flag_numbers is defined above, before the main walker loop. )

    for idx, tok in enumerate(tokens):
        kind, value, line, segment = tok
        # Member-access provider pinning: byProvider.openai, providers.openai = …
        if kind == "ident":
            parts = value.split(".")
            if len(parts) > 1:
                for _j, part in enumerate(parts[1:], start=1):
                    _recv_map = _is_provider_map_receiver(parts[_j - 1])
                    if MODEL_PROVIDER_VALUE_RE.search(part) or (
                            _recv_map and part not in _SCHEMA_PROPERTIES):
                        findings.append((path, line, "model/provider name", safe_id(part)))
                    findings.extend(forbidden_findings(path, line, part, part))
        # Optional chaining splits the dotted token: byProvider?.openai.pricing
        if value == "?" and idx + 2 < len(tokens) and tokens[idx + 1][1] == "." \
                and tokens[idx + 2][0] == "ident":
            _recv = tokens[idx - 1][1] if idx > 0 else ""
            _recv_map = _is_provider_map_receiver(_recv.rsplit(".", 1)[-1])
            for member in tokens[idx + 2][1].split("."):
                if MODEL_PROVIDER_VALUE_RE.search(member) or (
                        _recv_map and member not in _SCHEMA_PROPERTIES):
                    findings.append((path, tokens[idx + 2][2], "model/provider name", safe_id(member)))
        # Chains following calls/brackets/separated receivers:
        if value == "." and idx + 1 < len(tokens) and tokens[idx + 1][0] == "ident":
            # Receiver resolution: walk back over a call/index chain to the
            _recv = ""
            _k = idx - 1
            _depth = 0
            while _k >= 0:
                _v = tokens[_k][1]
                if _v in {")", "]"}:
                    _depth += 1
                elif _v in {"(", "["}:
                    if _depth == 0:
                        break
                    _depth -= 1
                elif _depth == 0 and tokens[_k][0] == "ident":
                    _recv = tokens[_k][1]
                    break
                _k -= 1
            _recv_map = _is_provider_map_receiver(_recv.rsplit(".", 1)[-1])
            for member in tokens[idx + 1][1].split("."):
                if MODEL_PROVIDER_VALUE_RE.search(member) or (
                        _recv_map and member not in _SCHEMA_PROPERTIES):
                    findings.append((path, tokens[idx + 1][2], "model/provider name", safe_id(member)))
        # Function declarations / methods / expression functions not reached
        is_function_kw = kind == "ident" and value == "function"
        paren_idx = None
        fname = None
        if is_function_kw and idx + 1 < len(tokens):
            # function [*] name? '('
            j = idx + 1
            if tokens[j][1] == "*":
                j += 1
            if tokens[j][0] == "ident":
                fname = tokens[j][1]
                j += 1
            if j < len(tokens) and tokens[j][1] == "(":
                paren_idx = j
        elif kind == "ident" and idx + 1 < len(tokens) and tokens[idx + 1][1] == "(":
            # Possible method: name '(' … ')' '{' — only when the matching
            close = match_close(idx + 1, "(", ")")
            if close + 1 < len(tokens) and tokens[close + 1][1] == "{":
                prev_ok = idx == 0 or tokens[idx - 1][1] in {"{", ",", ";", "}"} \
                    or tokens[idx - 1][0] == "ident" and tokens[idx - 1][1] in {"async", "static", "get", "set"}
                if prev_ok:
                    fname = value.rsplit(".", 1)[-1]
                    paren_idx = idx + 1
        if paren_idx is not None:
            close_paren = match_close(paren_idx, "(", ")")
            named = fname or ""
            is_pricing_fn = _is_pricing_key(named) or any(
                _is_pricing_key(w) for w in _key_words(named))
            # Parameter defaults under a pricing-named function/parameter:
            seg_start = paren_idx + 1
            depth = 0
            segments = []
            for j in range(paren_idx + 1, close_paren):
                v = tokens[j][1]
                if v in {"{", "[", "("}:
                    depth += 1
                elif v in {"}", "]", ")"}:
                    depth -= 1
                elif v == "," and depth == 0:
                    segments.append((seg_start, j))
                    seg_start = j + 1
            segments.append((seg_start, close_paren))
            for (s0, s1) in segments:
                seg_toks = tokens[s0:s1]
                eq_pos = next((k for k, t in enumerate(seg_toks) if t[1] == "="), None)
                if eq_pos is None:
                    continue
                param_names = [p for t in seg_toks[:eq_pos] for p in _segments(t)]
                if is_pricing_fn or any(_is_pricing_key(p) for p in param_names):
                    _flag_numbers(s0 + eq_pos + 1, s1, "numeric pricing assignment")
            # Body returns under a pricing-named function.
            if is_pricing_fn and close_paren + 1 < len(tokens) and tokens[close_paren + 1][1] == "{":
                body_end = match_close(close_paren + 1, "{", "}")
                _scan_function_returns(paren_idx, body_end + 1,
                                       "numeric pricing assignment")
            elif _is_telemetry_context([named]) and close_paren + 1 < len(tokens) \
                    and tokens[close_paren + 1][1] == "{":
                # Telemetry-shaped normalisers (normaliseUsage,
                body_end = match_close(close_paren + 1, "{", "}")
                _scan_function_returns(paren_idx, body_end + 1,
                                       "numeric telemetry fallback")
        # Computed object keys: `{ ['pricing']: {input: 3.25} }` — a string
        if kind == "string" and idx + 2 < len(tokens) \
                and tokens[idx + 1][1] == "]" and tokens[idx + 2][1] == ":":
            if _is_pricing_key(value):
                vstart = idx + 3
                if vstart < len(tokens):
                    vend = _span_end(vstart)
                    _flag_numbers(vstart, vend, "numeric pricing assignment")
        # Telemetry-shaped object entries: {input: 12345} / usage: {...}
        if kind == "ident" and idx + 2 < len(tokens) and tokens[idx + 1][1] == ":" \
                and _is_telemetry_context([value.rsplit(".", 1)[-1]]) \
                and tokens[idx + 2][0] == "ident":
            _follow_binding(tokens[idx + 2][1], idx + 2,
                            "numeric telemetry fallback")
        if kind == "ident":
            _parts = value.split(".")
            if len(_parts) > 1 and _is_telemetry_context([_parts[-1]]) \
                    and idx + 2 < len(tokens) and tokens[idx + 1][1] in {
                        "=", "??=", "||=", "&&=", "**=", "+=", "-=", "*=", "/=", "%=", "**="}:
                _flag_numbers(idx + 2, _span_end(idx + 2),
                              "numeric telemetry fallback")
        if kind == "ident" and idx + 4 < len(tokens) and tokens[idx + 1][1] == "[" \
                and tokens[idx + 2][0] == "string" and tokens[idx + 3][1] == "]" \
                and tokens[idx + 4][1] in {"=", "??=", "||=", "&&=", "**=", "+=", "-=", "*=", "/=", "%=", "**="}:
            if _is_telemetry_context([tokens[idx + 2][1]]):
                _flag_numbers(idx + 5, _span_end(idx + 5),
                              "numeric telemetry fallback")
        is_key_colon = idx + 2 < len(tokens) and tokens[idx + 1][1] == ":"
        if kind in {"ident", "string"} and is_key_colon:
            key_name = value.rsplit(".", 1)[-1] if kind == "ident" else value
            if _is_telemetry_context([key_name]):
                vstart = unwrap_parens(idx + 2)
                if vstart < len(tokens) and tokens[vstart][0] == "number":
                    findings.append((path, tokens[vstart][2],
                                     "numeric telemetry fallback", safe_id(tokens[vstart][3])))
                elif vstart < len(tokens) and tokens[vstart][1] == "{":
                    # Parent key is telemetry context: every numeric leaf in
                    vend = match_close(vstart, "{", "}")
                    _flag_numbers(vstart, vend + 1, "numeric telemetry fallback")
                else:
                    # Complete value expression under a telemetry key:
                    vend = _span_end(idx + 2)
                    _flag_numbers(idx + 2, vend, "numeric telemetry fallback")
        # Telemetry shorthand bindings: { ok } / { input, total } in a
        if kind == "ident" and "." not in value and idx > 0 \
                and idx + 1 < len(tokens) \
                and tokens[idx - 1][1] in {"{", ","} \
                and tokens[idx + 1][1] in {",", "}"} \
                and _is_telemetry_context([value]):
            _follow_binding(value, idx, "numeric telemetry fallback")
        # Telemetry-named assignment fallbacks: usage = live ?? {…counters…}
        if kind == "ident" and idx + 2 < len(tokens) and tokens[idx + 1][1] == "=":
            target_word = value.rsplit(".", 1)[-1]
            if _is_telemetry_context([target_word]) and not _is_pricing_key(target_word):
                vstart = idx + 2
                vend = _span_end(vstart)
                _flag_numbers(vstart, vend, "numeric telemetry fallback")
        # Provider-map construction: const byProvider = { groq: live } —
        def _scan_provider_map_container(_obj):
            if _obj >= len(tokens) or tokens[_obj][1] != "{":
                return
            _vend = match_close(_obj, "{", "}")
            _depth = 0
            _expect_key = True
            for _j in range(_obj, _vend + 1):
                _k2, _v2, _l2, _s2 = tokens[_j]
                if _v2 in {"{", "[", "("}:
                    _depth += 1
                    _expect_key = _v2 == "{"
                    continue
                if _v2 in {"}", "]", ")"}:
                    _depth -= 1
                    _expect_key = False
                    continue
                if _v2 == "," and _depth >= 1:
                    _expect_key = True
                    continue
                if _expect_key and _k2 in {"ident", "string"} \
                        and _j + 1 <= _vend \
                        and tokens[_j + 1][1] in {":", ",", "}"}:
                    _key = _v2.rsplit(".", 1)[-1] if _k2 == "ident" else _v2
                    if MODEL_PROVIDER_VALUE_RE.search(_key) \
                            or _key not in _SCHEMA_PROPERTIES:
                        findings.append((path, _l2, "model/provider name",
                                         safe_id(_key)))
                    _expect_key = False
                elif _v2 == ":":
                    _expect_key = False

        def _provider_map_value_start(_vi):
            # Unwrap parens and wrapper calls: Object.freeze({…}).
            _o = unwrap_parens(_vi)
            while _o + 1 < len(tokens) and tokens[_o][0] == "ident" \
                    and tokens[_o + 1][1] == "(":
                _o = unwrap_parens(_o + 2)
            return _o

        if kind == "ident" and _is_provider_map_receiver(value.rsplit(".", 1)[-1]) \
                and idx + 2 < len(tokens) and tokens[idx + 1][1] in {"=", ":"}:
            _scan_provider_map_container(_provider_map_value_start(idx + 2))
        # Quoted provider-map key: {'providers': {groq: live}} — a string-key
        if kind == "string" and _is_provider_map_receiver(value) \
                and idx + 2 < len(tokens) and tokens[idx + 1][1] == ":":
            _scan_provider_map_container(_provider_map_value_start(idx + 2))
        # Computed literal provider-map key: {['providers']: {groq: live}}
        if kind == "string" and _is_provider_map_receiver(value) \
                and idx + 3 < len(tokens) and tokens[idx + 1][1] == "]" \
                and tokens[idx + 2][1] == ":":
            _scan_provider_map_container(_provider_map_value_start(idx + 3))
        # Computed provider-map assignment target: cfg['providers'] = {…} —
        if kind == "string" and _is_provider_map_receiver(value) \
                and idx + 3 < len(tokens) and tokens[idx + 1][1] == "]" \
                and tokens[idx + 2][1] in {"=", "??=", "||=", "&&=", "**="}:
            _scan_provider_map_container(_provider_map_value_start(idx + 3))
        # Computed telemetry object keys: { ['input']: 12345 }
        if kind == "string" and idx + 2 < len(tokens) \
                and tokens[idx + 1][1] == "]" and tokens[idx + 2][1] == ":" \
                and _is_telemetry_context([value]):
            vstart = idx + 3
            if vstart < len(tokens):
                vend = _span_end(vstart)
                _flag_numbers(vstart, vend, "numeric telemetry fallback")
        # Literal free-rate synthesis: rate('free') in a payload position
        if kind == "ident" and idx + 3 < len(tokens) \
                and tokens[idx + 1][1] == "(" \
                and tokens[idx + 2][0] == "string" and tokens[idx + 2][1] == "free" \
                and tokens[idx + 3][1] == ")":
            _callee = value.rsplit(".", 1)[-1]
            # Any consumed position: fallback, assignment, return, array
            _prev_ok = idx == 0 or tokens[idx - 1][1] in {
                "??", "||", "?", "=", "return", "=>", ":", ",", "(", ";",
                "[", "{", "+", "-", "*", "/", "%", "**", "??=", "||=", "&&=", "**=",
                "+=", "-=", "*=", "/=", "%="}
            if _prev_ok and (_is_pricing_key(_callee) or _callee == "rate"):
                findings.append((path, tokens[idx + 2][2],
                                 "numeric pricing assignment",
                                 safe_id(tokens[idx + 2][3])))
        # 'free' as a fallback ARGUMENT to a live lookup:
        if kind == "string" and value == "free" and idx >= 2 \
                and tokens[idx - 1][1] in {"??", "||"}:
            findings.append((path, line, "numeric pricing assignment",
                             safe_id(segment)))
    # Alias definitions that flowed into a pricing/telemetry sink are
    for _def_idx in sorted(alias_hits):
        _line, _seg, _cat = alias_hits[_def_idx]
        findings.append((path, _line, _cat, safe_id(_seg)))
    return findings


def scan_js(path, text):
    try:
        tokens = js_tokens(text)
    except JSScanError:
        return [(path, 1, "JavaScript scan failure (redacted)", safe_id("js-scan-failure"))]
    findings = []
    flat = []

    def expand(token_list):
        for kind, value, line, segment in token_list:
            if kind == "code":
                try:
                    inner = js_tokens(value, base_line=line)
                except JSScanError:
                    findings.append((path, line, "JavaScript scan failure (redacted)", safe_id("js-scan-failure")))
                    continue
                expand(inner)
            else:
                flat.append((kind, value, line, segment))

    expand(tokens)
    # Bare property names in object definitions are classified too: an
    for idx, (kind, value, line, segment) in enumerate(flat):
        if kind == "ident" and idx + 1 < len(flat) and flat[idx + 1][1] == ":":
            bare = value.rsplit(".", 1)[-1]
            if MODEL_PROVIDER_VALUE_RE.search(bare):
                findings.append((path, line, "model/provider name", safe_id(bare)))
            findings.extend(forbidden_findings(path, line, bare, bare))
    for kind, value, line, segment in flat:
        if kind == "string":
            findings.extend(forbidden_findings(path, line, value, segment))
            if value not in ALLOWED_STRING_LITERALS:
                findings.append((path, line, "unclassified string literal", safe_id(value)))
        elif kind == "regex":
            # Regex literals are inventoried and must be classifiable: a
            findings.extend(forbidden_findings(path, line, value, segment))
            if value not in ALLOWED_REGEX_LITERALS:
                findings.append((path, line, "unclassified regex literal", safe_id(value)))
    findings.extend(js_assignment_findings(path, flat))
    return findings


# -------------------------------------------------------------------------- Python

def python_docstring_ids(tree):
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                if isinstance(node.body[0].value.value, str):
                    docs.add(id(node.body[0].value))
    return docs


def python_string_findings(path, text):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [(path, 1, "Python parse failure (redacted)", safe_id("py-parse"))]
    docs = python_docstring_ids(tree)
    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant):
            continue
        value = node.value
        segment = ast.get_source_segment(text, node) or repr(value)
        if isinstance(value, str):
            findings.extend(forbidden_findings(path, node.lineno, value, segment))
            if id(node) not in docs and value not in ALLOWED_STRING_LITERALS:
                findings.append((path, node.lineno, "unclassified string literal", safe_id(value)))
        elif isinstance(value, bytes):
            # Exact bytes comparison first; strict decode only for textual checks.
            if value in ALLOWED_BYTES_LITERALS:
                continue
            try:
                decoded = value.decode("utf-8")
            except UnicodeDecodeError:
                findings.append((path, node.lineno, "bytes literal (review)", safe_id(segment)))
                continue
            findings.extend(forbidden_findings(path, node.lineno, decoded, segment))
            findings.append((path, node.lineno, "bytes literal (review)", safe_id(segment)))
    return findings


def _const_str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_number(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def _is_telemetry_key(key):
    return _is_telemetry_context([key])


def _target_names(target):
    names = []
    if isinstance(target, ast.Name):
        names.append(target.id)
    elif isinstance(target, ast.Attribute):
        names.append(target.attr)
        names.extend(_target_names(target.value))
    elif isinstance(target, ast.Subscript):
        names.extend(_target_names(target.value))
        key = _const_str(target.slice)
        if key:
            names.append(key)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for elt in target.elts:
            names.extend(_target_names(elt))
    return names


def python_context_findings(path, text):
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [(path, 1, "Python parse failure (redacted)", safe_id("py-parse"))]
    findings = []

    # Parent map shared by scope resolution and return inspection.
    _parents = {}
    for _p in ast.walk(tree):
        for _ch in ast.iter_child_nodes(_p):
            _parents[id(_ch)] = _p

    def _scope_chain(node):
        """Enclosing function/lambda/class scope ids, innermost first."""
        out = []
        cur = _parents.get(id(node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef,
                                ast.Lambda, ast.ClassDef)):
                out.append(id(cur))
            cur = _parents.get(id(cur))
        return out

    def _py_scope_params(node):
        """Parameter names declared by a function/lambda scope node."""
        names = set()
        args = getattr(node, "args", None)
        if args is None:
            return names
        for group in (getattr(args, "posonlyargs", []), args.args, args.kwonlyargs):
            for a in group:
                names.add(a.arg)
        if args.vararg:
            names.add(args.vararg.arg)
        if args.kwarg:
            names.add(args.kwarg.arg)
        return names

    def _is_counting_accumulator(name, use_node):
        """True when `name` at `use_node` is a demonstrated accumulator:"""
        writers = _resolve_py_all(local_defs_list, name, use_node)
        augs = [d for d in writers
                if isinstance(d[1], ast.BinOp) and getattr(d[1], "_augassign", False)]
        if not augs:
            return False
        for d in augs:
            if not isinstance(d[1].op, ast.Add):
                return False
            _r = d[1].right
            if _is_number(_r) and _r.value == 1:
                continue
            if any(_is_number(_s) for _s in ast.walk(_r)
                   if isinstance(_s, ast.Constant)):
                return False
        return True

    def _def_is_unconditional(rec):
        """True when the definition's statement sits in a straight-line"""
        node = rec[1]
        cur = _parents.get(id(node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef,
                                ast.Lambda, ast.ClassDef)):
                return True
            if isinstance(cur, (ast.If, ast.For, ast.AsyncFor, ast.While,
                                ast.Try, ast.TryStar, ast.With, ast.AsyncWith)):
                return False
            cur = _parents.get(id(cur))
        return True

    def _resolve_py_all(table, name, use_node):
        """ALL definitions of `name` that can reach `use_node`: every"""
        defs = table.get(name) or []
        if not defs:
            return []
        use_line = getattr(use_node, "lineno", None)

        def _preceding(cands):
            kept = [d for d in cands
                    if use_line is None or _def_line(d) <= use_line]
            unconditional = [_def_line(d) for d in kept
                             if _def_is_unconditional(d)]
            if unconditional:
                kill_line = max(unconditional)
                kept = [d for d in kept if _def_line(d) >= kill_line]
            return kept

        cur = _parents.get(id(use_node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                cands = _preceding([d for d in defs if d[0] == id(cur)])
                if cands:
                    return cands
                if name in _py_scope_params(cur):
                    return []  # shadowed by a parameter
            cur = _parents.get(id(cur))
        return _preceding([d for d in defs if d[0] == 0])

    def _resolve_py(table, name, use_node):
        """Scope-aware definition lookup: walk the use site's enclosing"""
        defs = table.get(name) or []
        if not defs:
            return None
        use_line = getattr(use_node, "lineno", None)
        cur = _parents.get(id(use_node))
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                cands = [d for d in defs if d[0] == id(cur)
                         and (use_line is None or _def_line(d) <= use_line)]
                if cands:
                    return max(cands, key=_def_line)
                if name in _py_scope_params(cur):
                    return None  # shadowed by a parameter
            cur = _parents.get(id(cur))
        module = [d for d in defs if d[0] == 0
                  and (use_line is None or _def_line(d) <= use_line)]
        return max(module, key=_def_line) if module else None

    def _def_line(rec):
        # alias rec: (scope, line, seg, def_id); local rec: (scope, value)
        if len(rec) >= 4:
            return rec[1]
        node = rec[1]
        return getattr(node, "lineno", 0)

    # Local numeric-constant aliases (fallback = 3.25): reported at their
    alias_defs_list = {}   # name -> [(scope, line, seg, def_id)]
    local_defs_list = {}   # name -> [(scope, value_node)]
    for _node in ast.walk(tree):
        _name = None
        _v = None
        if isinstance(_node, ast.Assign) and len(_node.targets) == 1 \
                and isinstance(_node.targets[0], ast.Name):
            _name = _node.targets[0].id
            _v = _node.value
        elif isinstance(_node, ast.AnnAssign) and isinstance(_node.target, ast.Name) \
                and _node.value is not None:
            _name = _node.target.id
            _v = _node.value
        if _name is None or _v is None:
            continue
        _scope = _scope_chain(_node)[0] if _scope_chain(_node) else 0
        local_defs_list.setdefault(_name, []).append((_scope, _v))
        _num = _v.value if _is_number(_v) else None
        if _num is None and isinstance(_v, ast.UnaryOp) and _is_number(_v.operand):
            _num = -_v.operand.value
        if _num is not None:
            alias_defs_list.setdefault(_name, []).append(
                (_scope, _node.lineno,
                 ast.get_source_segment(text, _v) or "", id(_node)))
    # Augmented writes are definitions too: `ok += 12345` fabricates the
    for _node in ast.walk(tree):
        if isinstance(_node, ast.AugAssign) and isinstance(_node.target, ast.Name):
            _scope = _scope_chain(_node)[0] if _scope_chain(_node) else 0
            _recon = ast.BinOp(left=_node.target, op=_node.op, right=_node.value)
            _recon.lineno = _node.lineno
            _recon._augassign = True
            _parents[id(_recon)] = _node
            local_defs_list.setdefault(_node.target.id, []).append((_scope, _recon))
        elif isinstance(_node, ast.AugAssign) and isinstance(_node.target, ast.Subscript) \
                and isinstance(_node.target.value, ast.Name):
            # Indexed accumulator: tool_ok[name] += 12345. The containing
            _scope = _scope_chain(_node)[0] if _scope_chain(_node) else 0
            _recon = ast.BinOp(left=_node.target.value, op=_node.op, right=_node.value)
            _recon.lineno = _node.lineno
            _recon._augassign = True
            _parents[id(_recon)] = _node
            local_defs_list.setdefault(_node.target.value.id, []).append((_scope, _recon))
    alias_hits = {}  # def_id -> (line, seg, cat)
    # Names reassigned or augmented WITHIN their scope are variables, not
    _mutated = set()
    for _node in ast.walk(tree):
        if isinstance(_node, ast.AugAssign) and isinstance(_node.target, ast.Name):
            _sc = _scope_chain(_node.target)[0] if _scope_chain(_node.target) else 0
            _mutated.add((_sc, _node.target.id))
    _assign_counts = {}
    for _node in ast.walk(tree):
        if isinstance(_node, ast.Assign):
            for _t in _node.targets:
                if isinstance(_t, ast.Name):
                    _sc = _scope_chain(_t)[0] if _scope_chain(_t) else 0
                    _assign_counts[(_sc, _t.id)] = _assign_counts.get((_sc, _t.id), 0) + 1
    for _name in list(alias_defs_list):
        alias_defs_list[_name] = [
            d for d in alias_defs_list[_name]
            if (d[0], _name) not in _mutated
            and _assign_counts.get((d[0], _name), 0) <= 1]

    def _note_alias(rec, cat):
        # rec = (scope, line, seg, def_id)
        alias_hits.setdefault(rec[3], (rec[1], rec[2], cat))

    def context_for(key):
        if CRED_KEY_RE.search(key):
            return "credential assignment (redacted)"
        if MODEL_PROVIDER_KEY_RE.fullmatch(key):
            return "model/provider name"
        if _is_pricing_key(key):
            return "numeric pricing assignment"
        return None

    def _def_has_payload(_def):
        # Any definition capable of reaching a sink is inspected in the
        return any(_is_number(_s)
                   or (isinstance(_s, ast.Constant) and _s.value == "free")
                   for _s in ast.walk(_def)
                   if isinstance(_s, ast.Constant))

    _py_following = set()

    def visit_value(value, keys, line, in_pricing=False, in_fallback=False, in_container=False, in_conversion=False):
        if isinstance(value, ast.Name) \
                and (in_pricing or in_container or (in_fallback and _is_telemetry_context(keys))):
            _rec = _resolve_py(alias_defs_list, value.id, value)
            if _rec is not None:
                _note_alias(_rec, "numeric telemetry fallback"
                            if _is_telemetry_context(keys) and not in_pricing
                            else "numeric pricing assignment")
                return
            # Transitive local following: a container local reaching the
            if value.id in local_defs_list and value.id not in _py_following:
                _py_following.add(value.id)
                try:
                    for _lrec in _resolve_py_all(local_defs_list, value.id, value):
                        _def = _lrec[1]
                        if isinstance(_def, ast.Constant) and _def.value == 0 \
                                and _is_counting_accumulator(value.id, value):
                            continue
                        # Traverse even name-only definitions: `a = 3.25;
                        _dl = _def.lineno if hasattr(_def, "lineno") else line
                        visit_value(_def, list(keys), _dl, in_pricing, True, True)
                finally:
                    _py_following.discard(value.id)
                return
        segment = ast.get_source_segment(text, value) or ""
        joined = " ".join(keys)
        category = None
        for key in keys:
            category = context_for(key)
            if category:
                break
        if category and segment.strip(" '\"b"):
            if category == "numeric pricing assignment":
                # Only an actual numeric leaf flags here; containers and calls
                if _is_number(value) or (isinstance(value, ast.Constant)
                                         and (value.value == "free"
                                              or (isinstance(value.value, str)
                                                  and re.fullmatch(
                                                      r"\$?[0-9]+(?:\.[0-9]+)?",
                                                      value.value.strip())))):
                    findings.append((path, line, category, safe_id(segment)))
            else:
                if not isinstance(value, (ast.Dict, ast.List, ast.Tuple)):
                    findings.append((path, line, category, safe_id(segment)))
                else:
                    for sub in ast.walk(value):
                        if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and sub.value:
                            findings.append((path, sub.lineno, category,
                                             safe_id(ast.get_source_segment(text, sub) or "")))
        if isinstance(value, ast.Dict):
            for key_node, child in zip(value.keys, value.values):
                child_key = _const_str(key_node) if key_node is not None else ""
                child_pricing = in_pricing or _is_pricing_key(child_key) or _is_pricing_key(joined)
                # Accumulate the key path so nested telemetry/pricing
                visit_value(child, list(keys) + ([child_key] if child_key else []),
                            child.lineno, child_pricing, in_fallback, True)
            return
        if isinstance(value, (ast.List, ast.Tuple)):
            child_pricing = in_pricing or _is_pricing_key(joined)
            for child in value.elts:
                visit_value(child, list(keys), child.lineno, child_pricing, in_fallback, True)
            return
        if isinstance(value, ast.Call):
            # dict(pricing=3.25), dict(input=3.25) under a pricing context, etc.
            func_name = ""
            if isinstance(value.func, ast.Name):
                func_name = value.func.id
            elif isinstance(value.func, ast.Attribute):
                func_name = value.func.attr
            # Positional numeric args under a pricing context are leaves too.
            _get_key = None
            if func_name == "get" and value.args:
                _get_key = _const_str(value.args[0])
            for _ai, arg in enumerate(value.args):
                # Structural call arguments never fabricate payloads:
                if _is_number(arg) and arg.value in (0, 1) \
                        and func_name in {"max", "min"}:
                    continue
                if _is_number(arg) and func_name == "round" and _ai == 1:
                    continue
                # split/rsplit maxsplit is an operational parameter
                if _is_number(arg) and func_name in {"split", "rsplit"} and _ai >= 1:
                    continue
                _conv = func_name in {"int", "float"}
                _arg_keys = [_get_key] if (_get_key and _ai == 1) else list(keys)
                visit_value(arg, _arg_keys, arg.lineno if hasattr(arg, "lineno") else line,
                            in_pricing or bool(_get_key and _ai == 1 and _is_pricing_key(_get_key)),
                            in_fallback or bool(_get_key and _ai == 1) or in_container,
                            in_container, _conv)
            for kw in value.keywords:
                if kw.arg is None:
                    visit_value(kw.value, list(keys), kw.value.lineno if hasattr(kw.value, "lineno") else line, in_pricing,
                                in_fallback or in_container, in_container)
                    continue
                # dict(input=live.input + 12345): keyword expressions carry
                visit_value(kw.value, [kw.arg], kw.value.lineno if hasattr(kw.value, "lineno") else line,
                            in_pricing or func_name == "dict" and _is_pricing_key(kw.arg),
                            in_fallback or in_container, True)
            return
        if isinstance(value, ast.Lambda):
            # pricing_fn = lambda row: row.get("x") or 3.25 — the body is the
            _defaults = list(value.args.defaults) + [d for d in value.args.kw_defaults if d is not None]
            for _d in _defaults:
                visit_value(_d, keys, _d.lineno if hasattr(_d, "lineno") else line, in_pricing, True)
            visit_value(value.body, keys, line, in_pricing)
            return
        if isinstance(value, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            # rates = {m: 3.25 for m in models} / [3.25 for m in models]:
            visit_value(value.elt, keys, value.elt.lineno if hasattr(value.elt, "lineno") else line,
                        in_pricing, in_fallback)
            return
        if isinstance(value, ast.DictComp):
            visit_value(value.value, keys, value.value.lineno if hasattr(value.value, "lineno") else line,
                        in_pricing, in_fallback)
            return
        if isinstance(value, ast.Subscript):
            # rate = (3.25, 9)[tier] — payloads live in the receiver tuple/
            visit_value(value.value, keys, value.value.lineno if hasattr(value.value, "lineno") else line,
                        in_pricing, in_fallback)
            return
        if isinstance(value, ast.BoolOp):
            # live or 3.25 / live and 3.25: every operand inherits the context.
            _extra_keys = list(keys)
            for _sub in value.values:
                if isinstance(_sub, ast.Call) and isinstance(_sub.func, ast.Attribute) \
                        and _sub.func.attr == "get" and _sub.args:
                    _gk = _const_str(_sub.args[0])
                    if _gk and _is_telemetry_context([_gk]):
                        _extra_keys.append(_gk)
            for sub in value.values:
                visit_value(sub, _extra_keys, sub.lineno if hasattr(sub, "lineno") else line, in_pricing, True, in_container, in_conversion)
            return
        if isinstance(value, ast.IfExp):
            visit_value(value.body, keys, value.body.lineno if hasattr(value.body, "lineno") else line, in_pricing, True)
            visit_value(value.orelse, keys, value.orelse.lineno if hasattr(value.orelse, "lineno") else line, in_pricing, True)
            return
        if isinstance(value, ast.UnaryOp):
            visit_value(value.operand, keys, value.operand.lineno if hasattr(value.operand, "lineno") else line, in_pricing, in_fallback, in_container, in_conversion)
            return
        if isinstance(value, ast.BinOp):
            # Arithmetic carries the full context through: a fabricated
            if getattr(value, "_augassign", False) and isinstance(value.op, ast.Add):
                for _side in (value.left, value.right):
                    if _is_number(_side) and _side.value == 1:
                        continue
                    visit_value(_side, keys, _side.lineno if hasattr(_side, "lineno") else line, in_pricing, in_fallback, in_container)
                return
            _pct_ctx = any("pct" in _key_words(k) or "percent" in _key_words(k)
                           for k in keys)
            _is_scale = _pct_ctx and isinstance(value.op, (ast.Mult, ast.Div))
            for _side in (value.left, value.right):
                if _is_scale and _is_number(_side) and _side.value == 100:
                    continue
                visit_value(_side, keys, _side.lineno if hasattr(_side, "lineno") else line, in_pricing, in_fallback, in_container)
            return
        if in_pricing and _is_number(value):
            findings.append((path, line, "numeric pricing assignment", safe_id(segment)))
        if in_pricing and isinstance(value, ast.Constant) and value.value == "free":
            # Literal 'free' marker as a pricing VALUE (rates = {'input':
            findings.append((path, line, "numeric pricing assignment", safe_id(segment)))
        if _is_number(value) and _is_telemetry_context(keys) and (in_fallback or in_container):
            # A 0/1 literal as a direct BoolOp operand of a conversion call
            if in_conversion and value.value in (0, 1):
                return
            # Bundled telemetry payload: a fabricated counter literal under
            findings.append((path, line, "numeric telemetry fallback", safe_id(segment)))

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            keys = []
            for target in node.targets:
                keys.extend(_target_names(target))
            visit_value(node.value, keys, node.lineno, any(_is_pricing_key(k) for k in keys))
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            keys = _target_names(node.target)
            visit_value(node.value, keys, node.lineno, any(_is_pricing_key(k) for k in keys))
        elif isinstance(node, ast.NamedExpr):
            keys = _target_names(node.target)
            visit_value(node.value, keys, node.lineno, any(_is_pricing_key(k) for k in keys))
        elif isinstance(node, ast.AugAssign):
            keys = _target_names(node.target)
            visit_value(node.value, keys, node.lineno, any(_is_pricing_key(k) for k in keys))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            # Pricing helpers: numeric literals in RETURN expressions are
            lowered = node.name.lower()
            if ("pric" in _key_words(node.name) or "rate" in _key_words(node.name)
                    or "cost" in _key_words(node.name)
                    or _is_pricing_key(node.name)):
                for sub in ast.walk(node):
                    if isinstance(sub, ast.Return) and sub.value is not None:
                        visit_value(sub.value, [node.name], sub.lineno, True)
                    elif isinstance(sub, ast.Lambda):
                        visit_value(sub.body, [node.name], sub.lineno, True)
            args = node.args
            pos_params = list(getattr(args, "posonlyargs", [])) + list(args.args)
            defaults = list(args.defaults)
            kw_defaults = [(a.arg, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is not None]
            paired = list(zip(pos_params[len(pos_params) - len(defaults):], defaults)) if defaults else []
            for param_node, default in paired + kw_defaults:
                param = param_node.arg if hasattr(param_node, "arg") else param_node
                if _is_pricing_key(node.name) or _is_pricing_key(param) \
                        or "pric" in _key_words(param) or "rate" in _key_words(param) \
                        or "cost" in _key_words(param):
                    visit_value(default, [param], default.lineno if hasattr(default, "lineno") else node.lineno, True)
        elif isinstance(node, ast.Dict):
            for key_node, value_node in zip(node.keys, node.values):
                key = _const_str(key_node) if key_node is not None else ""
                if key:
                    visit_value(value_node, [key], value_node.lineno, _is_pricing_key(key))
                    if _is_number(value_node) and _is_telemetry_context([key]):
                        findings.append((path, value_node.lineno, "numeric telemetry fallback",
                                         safe_id(ast.get_source_segment(text, value_node) or "")))
        elif isinstance(node, ast.Call):
            # Standalone dict(...) construction not reached via assignment visit.
            if isinstance(node.func, ast.Name) and node.func.id == "dict":
                for kw in node.keywords:
                    if kw.arg:
                        visit_value(kw.value, [kw.arg], kw.value.lineno if hasattr(kw.value, "lineno") else node.lineno,
                                    _is_pricing_key(kw.arg))
                        # Provider pinning via keyword construction:
                        if MODEL_PROVIDER_VALUE_RE.search(kw.arg):
                            findings.append((path, node.lineno, "model/provider name",
                                             safe_id(kw.arg)))
                        # Telemetry counters via kwargs: dict(input=12345).
                        if _is_number(kw.value) and _is_telemetry_context([kw.arg]):
                            findings.append((path, kw.value.lineno, "numeric telemetry fallback",
                                             safe_id(ast.get_source_segment(text, kw.value) or "")))
        elif isinstance(node, (ast.Attribute, ast.Subscript)):
            # Static provider selection: by_provider.openai (attribute read
            attr_name = getattr(node, "attr", None)
            _recv_names = []
            _rv = getattr(node, "value", None)
            while True:
                if isinstance(_rv, ast.Attribute):
                    _recv_names.append(_rv.attr)
                    _rv = _rv.value
                elif isinstance(_rv, ast.Call):
                    # get_providers().groq — resolve through the call to
                    _fn = _rv.func
                    while isinstance(_fn, (ast.Attribute, ast.Call, ast.Subscript)):
                        if isinstance(_fn, ast.Attribute):
                            _recv_names.append(_fn.attr)
                        _fn = _fn.value if isinstance(_fn, (ast.Attribute, ast.Subscript)) else _fn.func
                    if isinstance(_fn, ast.Name):
                        _recv_names.append(_fn.id)
                        break
                    _rv = _fn
                elif isinstance(_rv, ast.Subscript):
                    _rv = _rv.value
                else:
                    break
            if isinstance(_rv, ast.Name):
                _recv_names.append(_rv.id)
            _recv_is_map = any(_is_provider_map_receiver(_n) for _n in _recv_names)
            if attr_name and (MODEL_PROVIDER_VALUE_RE.search(attr_name)
                              or (_recv_is_map and attr_name not in _SCHEMA_PROPERTIES)):
                findings.append((path, node.lineno, "model/provider name", safe_id(attr_name)))
        # Provider-map dict construction: by_provider = {"groq": live} —
        _pmap_name = ""
        _pmap_value = None
        if isinstance(node, ast.Assign) and node.targets:
            if isinstance(node.targets[0], ast.Name):
                _pmap_name = node.targets[0].id
            elif isinstance(node.targets[0], ast.Attribute):
                _pmap_name = node.targets[0].attr
            elif isinstance(node.targets[0], ast.Subscript):
                # cfg['providers'] = dict(groq=live): the subscript KEY names
                _pmap_name = _const_str(node.targets[0].slice) or ""
            _pmap_value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            if isinstance(node.target, ast.Name):
                _pmap_name = node.target.id
            elif isinstance(node.target, ast.Attribute):
                _pmap_name = node.target.attr
            elif isinstance(node.target, ast.Subscript):
                _pmap_name = _const_str(node.target.slice) or ""
            _pmap_value = node.value
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Subscript):
            _pmap_name = _const_str(node.target.slice) or ""
            _pmap_value = node.value

        def _flag_provider_keys(_val):
            if isinstance(_val, ast.Dict):
                for _k in _val.keys:
                    _ks = _const_str(_k) if _k is not None else None
                    if _ks and (MODEL_PROVIDER_VALUE_RE.search(_ks)
                                or _ks not in _SCHEMA_PROPERTIES):
                        findings.append((path, _k.lineno, "model/provider name",
                                         safe_id(_ks)))
            elif isinstance(_val, ast.Call) \
                    and isinstance(_val.func, ast.Name) \
                    and _val.func.id == "dict":
                for _kw in _val.keywords:
                    if _kw.arg and (MODEL_PROVIDER_VALUE_RE.search(_kw.arg)
                                    or _kw.arg not in _SCHEMA_PROPERTIES):
                        findings.append((path, _val.lineno,
                                         "model/provider name", safe_id(_kw.arg)))

        if _pmap_name and _is_provider_map_receiver(_pmap_name) and _pmap_value is not None:
            _flag_provider_keys(_pmap_value)
        # Nested propagation: cfg = dict(providers=dict(groq=live)) — a
        if isinstance(node, ast.Dict):
            for _k, _v in zip(node.keys, node.values):
                _ks = _const_str(_k) if _k is not None else None
                if _ks and _is_provider_map_receiver(_ks):
                    _flag_provider_keys(_v)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "dict":
            for _kw in node.keywords:
                if _kw.arg and _is_provider_map_receiver(_kw.arg):
                    _flag_provider_keys(_kw.value)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            # (handled above via visit_value branches; kept for ordering)
            pass
        elif isinstance(node, ast.Return) and node.value is not None:
            # Returns anywhere are inspected: telemetry/pricing context is
            _enc = _parents.get(id(node))
            _enc_pricing = False
            while _enc is not None:
                if isinstance(_enc, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    _enc_pricing = ("pric" in _key_words(_enc.name)
                                    or "rate" in _key_words(_enc.name)
                                    or "cost" in _key_words(_enc.name)
                                    or _is_pricing_key(_enc.name))
                    break
                _enc = _parents.get(id(_enc))

            # The returned field's own keys propagate through intermediate
            _ret_keys = []
            if isinstance(node.value, ast.Dict):
                for _k in node.value.keys:
                    _ks = _const_str(_k) if _k is not None else None
                    if _ks:
                        _ret_keys.append(_ks)
            for _n in ast.walk(node.value):
                if not (isinstance(_n, ast.Name) and _n.id in local_defs_list):
                    continue
                for _lrec in _resolve_py_all(local_defs_list, _n.id, _n):
                    _def = _lrec[1]
                    # Zero initialisation is structural ONLY for a
                    if isinstance(_def, ast.Constant) and _def.value == 0 \
                            and _is_counting_accumulator(_n.id, _n):
                        continue
                    if _def_has_payload(_def):
                        _dl = _def.lineno if hasattr(_def, "lineno") else node.lineno
                        visit_value(_def, [_n.id] + _ret_keys, _dl,
                                    _enc_pricing, True, True)
            visit_value(node.value, [], node.lineno, False)
        # Telemetry subscript writes: usage['input'] = 12345 — payload
        _targets = []
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            _targets = list(getattr(node, "targets", []) or ([getattr(node, "target", None)] if getattr(node, "target", None) is not None else []))
        elif isinstance(node, ast.AugAssign):
            _targets = [node.target]
        for _t in _targets:
            # Telemetry attribute/subscript writes propagate payload context
            _wkey = None
            if isinstance(_t, ast.Subscript):
                _wkey = _const_str(_t.slice)
            elif isinstance(_t, ast.Attribute):
                _wkey = _t.attr
            _val = getattr(node, "value", None)
            if _wkey and _val is not None and _is_telemetry_context([_wkey]):
                visit_value(_val, [_wkey], _val.lineno if hasattr(_val, "lineno") else node.lineno,
                            False, True, True)
        # Standalone .get(key, default) at ANY call site (direct returns
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "get" and len(node.args) >= 2:
            _gk = _const_str(node.args[0])
            _gd = node.args[1]
            if _gk and _is_number(_gd) and (_is_telemetry_context([_gk]) or _is_pricing_key(_gk)):
                findings.append((path, _gd.lineno if hasattr(_gd, "lineno") else node.lineno,
                                 "numeric telemetry fallback" if _is_telemetry_context([_gk])
                                 else "numeric pricing assignment",
                                 safe_id(ast.get_source_segment(text, _gd) or "")))
    for _def_id in sorted(alias_hits):
        _line, _seg, _cat = alias_hits[_def_id]
        findings.append((path, _line, _cat, safe_id(_seg)))
    return findings


# -------------------------------------------------------------------------- data

def data_findings(path, value, line=1, pricing_context=False, telemetry_context=False):
    findings = []
    if isinstance(value, _Pairs):
        # Duplicate-preserving mapping: classify EVERY occurrence (including
        for key, child in value:
            key_text = str(key)
            findings.extend(forbidden_findings(path, line, key_text, json.dumps(key_text)))
            if key_text not in ALLOWED_STRING_LITERALS:
                findings.append((path, line, "unclassified mapping key", safe_id(key_text)))
            if CRED_KEY_RE.search(key_text) and isinstance(child, str) and child:
                findings.append((path, line, "credential assignment (redacted)", safe_id(child)))
            if MODEL_PROVIDER_KEY_RE.fullmatch(key_text) and isinstance(child, str) and child:
                findings.append((path, line, "model/provider name", safe_id(child)))
            child_pricing = pricing_context or _is_pricing_key(key_text)
            child_telemetry = telemetry_context or _is_telemetry_context([key_text])
            findings.extend(data_findings(path, child, line, child_pricing, child_telemetry))
        return findings
    if isinstance(value, str):
        findings.extend(forbidden_findings(path, line, value, json.dumps(value)))
        # Numeric strings under a pricing key are pricing data even when
        if pricing_context and (value == "free" or re.fullmatch(
                r"\$?[0-9]+(?:\.[0-9]+)?", value.strip())):
            findings.append((path, line, "numeric pricing assignment", safe_id(value)))
            return findings
        if value not in ALLOWED_STRING_LITERALS:
            findings.append((path, line, "unclassified string literal", safe_id(value)))
    elif isinstance(value, dict):
        for key, child in value.items():
            key_text = str(key)
            findings.extend(forbidden_findings(path, line, key_text, json.dumps(key_text)))
            if key_text not in ALLOWED_STRING_LITERALS:
                findings.append((path, line, "unclassified mapping key", safe_id(key_text)))
            if CRED_KEY_RE.search(key_text) and isinstance(child, str) and child:
                findings.append((path, line, "credential assignment (redacted)", safe_id(child)))
            if MODEL_PROVIDER_KEY_RE.fullmatch(key_text) and isinstance(child, str) and child:
                findings.append((path, line, "model/provider name", safe_id(child)))
            child_pricing = pricing_context or _is_pricing_key(key_text)
            child_telemetry = telemetry_context or _is_telemetry_context([key_text])
            findings.extend(data_findings(path, child, line, child_pricing, child_telemetry))
    elif isinstance(value, (list, tuple, set, frozenset)):
        for child in value:
            findings.extend(data_findings(path, child, line, pricing_context, telemetry_context))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if pricing_context:
            findings.append((path, line, "numeric pricing assignment", safe_id(str(value))))
        elif telemetry_context:
            findings.append((path, line, "numeric telemetry fallback", safe_id(str(value))))
    elif isinstance(value, bytes):
        findings.append((path, line, "bytes value (redacted)", safe_id(value)))
    return findings


def _yaml_node_findings(path, node, line=1, pricing_context=False, telemetry_context=False):
    """Inventory YAML parser nodes directly (duplicate keys preserved)."""
    findings = []
    if isinstance(node, yaml_nodes.ScalarNode):
        tag = node.tag or ""
        if "binary" in tag:
            findings.append((path, line, "YAML binary value (redacted)", safe_id(str(node.value))))
            return findings
        value = node.value
        # Resolve plain scalars minimally: numbers stay numbers for pricing.
        if tag.endswith(":str") or tag == "tag:yaml.org,2002:str":
            if pricing_context and (value == "free" or re.fullmatch(
                    r"\$?[0-9]+(?:\.[0-9]+)?", value.strip())):
                findings.append((path, line, "numeric pricing assignment", safe_id(value)))
                return findings
            findings.extend(forbidden_findings(path, line, value, json.dumps(value)))
            if value not in ALLOWED_STRING_LITERALS:
                findings.append((path, line, "unclassified string literal", safe_id(value)))
        elif tag in _NUMERIC_YAML_TAGS:
            # A resolved numeric tag in pricing context is pricing data even
            number = _yaml_number(value)
            if pricing_context:
                findings.append((path, line, "numeric pricing assignment",
                                   safe_id(str(number) if number is not None else value)))
            elif telemetry_context:
                findings.append((path, line, "numeric telemetry fallback",
                                   safe_id(str(number) if number is not None else value)))
        else:
            number = _yaml_number(value)
            if number is not None:
                if pricing_context:
                    findings.append((path, line, "numeric pricing assignment", safe_id(str(number))))
                elif telemetry_context:
                    findings.append((path, line, "numeric telemetry fallback", safe_id(str(number))))
            elif isinstance(value, str) and value:
                findings.extend(forbidden_findings(path, line, value, json.dumps(value)))
        return findings
    if isinstance(node, yaml_nodes.MappingNode):
        seen_keys = {}
        for key_node, child in node.value:
            key_text = key_node.value if isinstance(key_node, yaml_nodes.ScalarNode) else ""
            if key_text in seen_keys:
                findings.append((path, line, "duplicate mapping key", safe_id(key_text)))
            seen_keys[key_text] = True
            findings.extend(_yaml_node_findings(path, key_node, line, pricing_context, telemetry_context))
            child_pricing = pricing_context or _is_pricing_key(key_text)
            child_telemetry = telemetry_context or _is_telemetry_context([key_text])
            # Credential/model context applies to the mapping's value subtree.
            if CRED_KEY_RE.search(key_text) and isinstance(child, yaml_nodes.ScalarNode) and child.value:
                findings.append((path, line, "credential assignment (redacted)", safe_id(child.value)))
            if MODEL_PROVIDER_KEY_RE.fullmatch(key_text) and isinstance(child, yaml_nodes.ScalarNode) and child.value:
                findings.append((path, line, "model/provider name", safe_id(child.value)))
            findings.extend(_yaml_node_findings(path, child, line, child_pricing, child_telemetry))
        return findings
    if isinstance(node, (yaml_nodes.SequenceNode, yaml_nodes.CollectionNode)):
        for child in node.value:
            findings.extend(_yaml_node_findings(path, child, line, pricing_context, telemetry_context))
        return findings
    findings.append((path, line, "unsupported YAML node (redacted)", safe_id(type(node).__name__)))
    return findings


class _Pairs(list):
    pass


def _json_pair_findings(path, text):
    """Parse JSON preserving duplicate keys AND every overwritten value."""
    findings = []

    def hook(pairs):
        # Duplicate detection only; classification happens in data_findings'
        seen = {}
        for key, child in pairs:
            if key in seen:
                findings.append((path, 1, "duplicate mapping key", safe_id(key)))
            seen[key] = True
        return _Pairs(pairs)

    try:
        data = json.loads(text, object_pairs_hook=hook)
    except Exception:
        return [(path, 1, "JSON parse failure (redacted)", safe_id("json-parse"))], None
    return findings, data


def scan_data_file(path, text):
    if path.suffix == ".json":
        pair_findings, data = _json_pair_findings(path, text)
        if data is None:
            return pair_findings
        # Traverse the complete parsed root (object, array, or scalar) so a
        return pair_findings + data_findings(path, data, 1)
    if yaml is None:
        return [(path, 1, "YAML parser unavailable (audit cannot inventory manifest)", safe_id("yaml-unavailable"))]
    try:
        node = yaml.compose(text)
    except Exception:
        return [(path, 1, "YAML manifest parse failure (redacted)", safe_id("yaml-parse-failure"))]
    if node is None:
        return []
    return _yaml_node_findings(path, node, 1)


def scan_file(path: Path):
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return [(path, 0, "unreadable file (redacted)", safe_id("unreadable"))]
    if path.suffix == ".py":
        findings = python_string_findings(path, text)
        findings.extend(python_context_findings(path, text))
    elif path.suffix == ".js":
        findings = scan_js(path, text)
    elif path.suffix in {".json", ".yaml", ".yml"}:
        findings = scan_data_file(path, text)
    else:
        findings = []
    unique = []
    seen = set()
    for item in findings:
        key = (item[1], item[2], item[3])
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


# -------------------------------------------------------------------------- controls

def run_case(root: Path, name: str, source: str, suffix: str):
    probe = root / (re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() + suffix)
    probe.write_text(source, encoding="utf-8")
    return scan_file(probe)


def seed_controls() -> list[str]:
    # Depth guard: a copy of this harness running inside an earlier temp dir
    _depth_raw = os.environ.get("SESSEMETRY_AUDIT_DEPTH", "")
    _is_nested = _depth_raw not in ("", "0")
    try:
        _depth = int(_depth_raw) if _depth_raw else 0
    except ValueError:
        _depth = 0
    failures = []
    cases = [
        ("js quoted url", "const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js template fragment url", "const endpoint = `https://example.invalid/${sid}`;", ".js", "URL literal"),
        ("js nested template url", "const endpoint = `outer ${`https://example.invalid`} end`;", ".js", "URL literal"),
        ("js interpolation unclassified", "const x = `${'some-unreviewed-value'}`;", ".js", "unclassified string literal"),
        ("js interpolated credential object", "const t = `${({api_key: 'synthetic-secret-value'}).api_key}`;", ".js", "credential assignment (redacted)"),
        ("js regex then url", "const slash = /\\//; const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js regex after statement block", "if (ready) {} /\\//.test(s); const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js regex pinned provider", "const pinned = /^openrouter$/.test(provider);", ".js", "model/provider name"),
        ("js division after call paren", "const q = (a + b) / 2; const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js division after object literal", "const q = ({a: 1}).a / 2; const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js pricing fallback coalesce", "const pricing = live ?? 3.25;", ".js", "numeric pricing assignment"),
        ("js pricing fallback or", "const pricing = live || 3.25;", ".js", "numeric pricing assignment"),
        ("js pricing arithmetic", "const pricing = live * 3.25;", ".js", "numeric pricing assignment"),
        ("js pricing unary", "const pricing = -3.25;", ".js", "numeric pricing assignment"),
        ("js pricing frozen table", "const rates = Object.freeze({input: 3.25, output: 9});", ".js", "numeric pricing assignment"),
        ("js rates bare table", "const rates = {input: 3.25, output: 9};", ".js", "numeric pricing assignment"),
        ("js pricing constructor call", "const pricing = build(3.25);", ".js", "numeric pricing assignment"),
        ("js regex after condition paren", "if (ready) /\\//.test(s); const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js bare provider key", "const providers = {openrouter: true};", ".js", "model/provider name"),
        ("js pinned provider regex openai", "const pinned = /^openai$/.test(provider);", ".js", "model/provider name"),
        ("js unclassified regex", "const generic = /^zzq-[0-9]+$/.test(s);", ".js", "unclassified regex literal"),
        ("js line separator ends comment", "// note\u2028const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js paragraph separator ends comment", "// note\u2029const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js asi boundary line separator", "const pricing = live ?? 3.25\u2028const unrelated = 999;", ".js", "numeric pricing assignment"),
        ("js asi boundary paragraph separator", "const pricing = live ?? 3.25\u2029const unrelated = 999;", ".js", "numeric pricing assignment"),
        ("js bare rate literal", "const rate = 3.25;", ".js", "numeric pricing assignment"),
        ("js fallback to one", "const inputRate = live ?? 1;", ".js", "numeric pricing assignment"),
        ("js arrow param default", "const priceFor = (p = 3.25) => p;", ".js", "numeric pricing assignment"),
        ("js array literal return", "function inputPrice() { return [3.25]; }", ".js", "numeric pricing assignment"),
        ("js optional chain provider", "const pinned = byProvider?.openai;", ".js", "model/provider name"),
        ("js telemetry value fallback", "function normaliseUsage(row) { return { input: row.input ?? 12345 }; }", ".js", "numeric telemetry fallback"),
        ("js bare rate arrow one", "const rate = () => 1;", ".js", "numeric pricing assignment"),
        ("js inputRate fallback one", "const inputRate = live ?? 1;", ".js", "numeric pricing assignment"),
        ("js inputRate fallback zero", "const inputRate = live ?? 0;", ".js", "numeric pricing assignment"),
        ("js cost arithmetic return", "const cost = millionTokens => millionTokens * 3.25;", ".js", "numeric pricing assignment"),
        ("js function expression default", "const priceFor = function (p = 3.25) { return p; };", ".js", "numeric pricing assignment"),
        ("js optional chain deep pin", "const pinned = byProvider?.openai.pricing;", ".js", "model/provider name"),
        ("js call chain provider pin", "const pinned = getProviders().openai;", ".js", "model/provider name"),
        ("js telemetry member write", "usage.input = 12345;", ".js", "numeric telemetry fallback"),
        ("js telemetry compound write", "usage.input ??= 0;", ".js", "numeric telemetry fallback"),
        ("js telemetry conditional value", "function normaliseUsage(row) { return { input: ready ? live : 12345 }; }", ".js", "numeric telemetry fallback"),
        ("js bare rate conditional one", "const rate = ready ? live : 1;", ".js", "numeric pricing assignment"),
        ("js bare rate arrow zero cond", "const rate = row => row.ready ? 0 : row.live;", ".js", "numeric pricing assignment"),
        ("js cost times ten", "const cost = millionTokens => millionTokens * 10;", ".js", "numeric pricing assignment"),
        ("js telemetry computed write", "usage['input'] = 12345;", ".js", "numeric telemetry fallback"),
        ("js telemetry augmented write", "usage.input += 12345;", ".js", "numeric telemetry fallback"),
        ("js call chain deep pin", "const pinned = getProviders().openai.pricing;", ".js", "model/provider name"),
        ("js index chain provider pin", "const pinned = providers[i].openai;", ".js", "model/provider name"),
        ("js rate null comparison zero", "const rate = row => row.value === null ? 0 : row.value;", ".js", "numeric pricing assignment"),
        ("js rate else zero", "const rate = ready ? live : 0;", ".js", "numeric pricing assignment"),
        ("js cost times one", "const cost = millionTokens * 1;", ".js", "numeric pricing assignment"),
        ("js cost math max one", "const cost = x => Math.max(1, x);", ".js", "numeric pricing assignment"),
        ("js alias fallback price", "const fallback = 3.25; const rate = live ?? fallback;", ".js", "numeric pricing assignment"),
        ("js telemetry computed key", "const usage = { ['input']: 12345 };", ".js", "numeric telemetry fallback"),
        ("js telemetry zero conditional", "const usage = { input: ready ? live : 0 };", ".js", "numeric telemetry fallback"),
        ("js provider newline chain", "const pinned = byProvider\n  .openai.pricing;", ".js", "model/provider name"),
        ("js rate null zero", "function inputRate(r) { const n = r.a + r.b; return r.input ?? 0; }", ".js", "numeric pricing assignment"),
        ("js rate unknown zero", "const rate = r => r.status === 'unknown' ? 0 : r.input;", ".js", "numeric pricing assignment"),
        ("js alias container leaf", "const base = 3.25; const rates = {input: base};", ".js", "numeric pricing assignment"),
        ("js alias arithmetic return", "const base = 3.25; const cost = n => n * base;", ".js", "numeric pricing assignment"),
        ("js unlisted provider groq", "const pinned = byProvider.groq;", ".js", "model/provider name"),
        ("js telemetry conditional assign", "const input = ready ? row.input : 0;", ".js", "numeric telemetry fallback"),
        ("js nested by_status only", "const summary = {by_status: {ok: 96, error: 4}};", ".js", "numeric telemetry fallback"),
        ("js intermediate pricing local", "function inputPrice(r) { const v = r.input ?? 3.25; return v; }", ".js", "numeric pricing assignment"),
        ("js inverse free comparison", "const rate = v => v !== 'free' ? 0 : v;", ".js", "numeric pricing assignment"),
        ("js pricing undefined zero", "const rate = v => v === undefined ? 0 : v;", ".js", "numeric pricing assignment"),
        ("js pricing shorthand local", "function estimateCost(r) { const amount = r.input * 3.25; return { amount, kind }; }", ".js", "numeric pricing assignment"),
        ("js telemetry arithmetic value", "const usage = { input: live.input + 12345 };", ".js", "numeric telemetry fallback"),
        ("js standalone by_status", "const by_status = { ok: 96, error: 4 };", ".js", "numeric telemetry fallback"),
        ("js provider map object key", "const byProvider = { groq: live };", ".js", "model/provider name"),
        ("js provider map freeze wrapper", "const byProvider = Object.freeze({ groq: live });", ".js", "model/provider name"),
        ("js literal alias shorthand return", "function estimateCost() { const amount = 3.25; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js scope shadow amount", "function estimateCost(r) { const amount = r.input * 3.25; return { amount, kind }; } function costView(r) { const amount = live(r); return { amount, kind }; }", ".js", "numeric pricing assignment"),
        ("js telemetry undefined object zero", "const usage = { input: v === undefined ? 0 : v };", ".js", "numeric telemetry fallback"),
        ("js telemetry inverse undefined zero", "const usage = { input: v !== undefined ? 0 : v };", ".js", "numeric telemetry fallback"),
        ("js telemetry returned undefined zero", "function normaliseUsage(v) { return { input: v === undefined ? 0 : v }; }", ".js", "numeric telemetry fallback"),
        ("js fabricated free rate fallback", "const inputRate = row.input ?? rate('free');", ".js", "numeric pricing assignment"),
        ("js local returned undefined default", "function normaliseSummary(v) { const ok = v === undefined ? 0 : v; return { ok }; }", ".js", "numeric telemetry fallback"),
        ("js block shadowed outer price", "function estimateCost(r) { const amount = r.input * 3.25; { const amount = r.live; } return { amount }; }", ".js", "numeric pricing assignment"),
        ("js uninitialized then priced write", "function estimateCost(r) { let amount; amount = r.input * 3.25; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js indexed rate fallback write", "function estimateCost(r) { const rates = [rate(r.input)]; rates[0] ??= 3.25; return rates[0]; }", ".js", "numeric pricing assignment"),
        ("js static free rate table", "const rates = { input: 'free', output: 'free' };", ".js", "numeric pricing assignment"),
        ("js conditional free branch", "const inputRate = rate(effective.input == null ? 'free' : effective.input);", ".js", "numeric pricing assignment"),
        ("js provider member target freeze", "cfg.byProvider = Object.freeze({ groq: live });", ".js", "model/provider name"),
        ("js free rate array element", "const r = [rate('free'), rate(effective.output), rate(effective.cache)];", ".js", "numeric pricing assignment"),
        ("js free marker fallback argument", "const inputRate = rate(effective.input ?? 'free');", ".js", "numeric pricing assignment"),
        ("js provider map property wrapper", "const cfg = { byProvider: Object.freeze({ groq: live }) };", ".js", "model/provider name"),
        ("js pricing augmented write", "function estimateCost(tokens, live) { let amount = tokens * live; amount *= 3.25; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js pricing plus-assign write", "function estimateCost(r) { let amount = r.input * r.live; amount += r.reads * 3.25; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js unrelated arith zero fallback", "function inputRate(r) { const n = r.a + r.b; return r.input ?? 0; }", ".js", "numeric pricing assignment"),
        ("js tokens times zero price", "const cost = r => r.tokens * (r.price ?? 0);", ".js", "numeric pricing assignment"),
        ("js groq call chain pin", "const pinned = getProviders().groq;", ".js", "model/provider name"),
        ("js groq nested receiver pin", "const pinned = catalog.byProvider.groq;", ".js", "model/provider name"),
        ("js paid_equivalent payload", "const data = {paid_equivalent: {input: 3.25, output: 9}};", ".js", "numeric pricing assignment"),
        ("js DEFAULT_RATES table", "const DEFAULT_RATES = {input: 3.25};", ".js", "numeric pricing assignment"),
        ("js parenthesized fallback", "const pricing = (live) ?? 3.25;", ".js", "numeric pricing assignment"),
        ("js compound fallback assign", "let pricing; pricing ??= 3.25;", ".js", "numeric pricing assignment"),
        ("js helper returns fallback", "const priceFor = row => row.pricing ?? 3.25;", ".js", "numeric pricing assignment"),
        ("js function declaration price", "function inputPrice(row) { return row.input ?? 3.25; }", ".js", "numeric pricing assignment"),
        ("js computed pricing key", "const data = { ['pricing']: { input: 3.25 } };", ".js", "numeric pricing assignment"),
        ("js object method price", "const api = { inputPrice(row) { return row.input ?? 3.25; } };", ".js", "numeric pricing assignment"),
        ("js pricing param default", "function withPrice(p = 3.25) { return p; }", ".js", "numeric pricing assignment"),
        ("js inputRate fallback", "const inputRate = live ?? 3.25;", ".js", "numeric pricing assignment"),
        ("js writeRate literal", "const writeRate = 3.75;", ".js", "numeric pricing assignment"),
        ("js member provider pin", "const pinned = byProvider.openai;", ".js", "model/provider name"),
        ("js member provider assign", "providers.openai = true;", ".js", "model/provider name"),
        ("js fabricated usage counters", "const usage = live ?? { input: 12345, output: 678, total: 13023 };", ".js", "numeric telemetry fallback"),
        ("js counter object entry", "const data = { usage: { input: 12345 } };", ".js", "numeric telemetry fallback"),
        ("js regex after logical operator", "const ok = ready && /\\//.test(s); const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js regex in interpolation then url string", "const t = `${/x/.test(y)}`; const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js regex inside interpolation", "const t = `${/x/.test(y) ? 'https://example.invalid' : ''}`;", ".js", "URL literal"),
        ("js braces in string before url", "const s = '{'; const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js braces in comment before url", "/* { */ const endpoint = 'https://example.invalid';", ".js", "URL literal"),
        ("js credential value", "const token = 'sk-" + "A" * 24 + "';", ".js", "credential-like value (redacted)"),
        ("js quoted credential key", 'const payload = {"api_key": "synthetic-secret-value"};', ".js", "credential assignment (redacted)"),
        ("js windows path", "const p = 'C:/Users/alice/config';", ".js", "absolute local path"),
        ("js quoted pricing key", 'const data = {"pricing": 3.25};', ".js", "numeric pricing assignment"),
        ("js nested pricing", 'const data = {"pricing": {"input": 3.25}};', ".js", "numeric pricing assignment"),
        ("js pricing array", "const pricing = [3.25];", ".js", "numeric pricing assignment"),
        ("js pricing index target", "cfg['pricing'] = 3.25;", ".js", "numeric pricing assignment"),
        ("js pricing computed member chain", "cfg['pricing'].input = 3.25;", ".js", "numeric pricing assignment"),
        ("js leading-dot pricing", "const pricing = .25;", ".js", "numeric pricing assignment"),
        ("js pricing member chain", "cfg.pricing.input = 3.25;", ".js", "numeric pricing assignment"),
        ("js parenthesized pricing", "const pricing = (3.25);", ".js", "numeric pricing assignment"),
        ("js per-million field", "const input_cost_per_million = 3.25;", ".js", "numeric pricing assignment"),
        ("js long pricing object", "const pricing = {" + ", ".join(f"k{i}: {i}" for i in range(40)) + ", input: 3.25};", ".js", "numeric pricing assignment"),
        ("python ordinary exempt prefix", "value = 'Sessemetry recorder https://example.invalid'", ".py", "URL literal"),
        ("python bytes url", "endpoint = b'https://example.invalid'", ".py", "URL literal"),
        ("python bytes invalid plus newline", "value = b'\\xff\\n'", ".py", "bytes literal (review)"),
        ("python credential dict", "cfg = {'api_key': 'synthetic-secret-value'}", ".py", "credential assignment (redacted)"),
        ("python pricing subscript", "cfg['pricing'] = 3.25", ".py", "numeric pricing assignment"),
        ("python pricing attribute", "obj.pricing = 3.25", ".py", "numeric pricing assignment"),
        ("python annotated pricing", "pricing: float = 3.25", ".py", "numeric pricing assignment"),
        ("python dict kwargs pricing", "cfg = dict(pricing=3.25)", ".py", "numeric pricing assignment"),
        ("python per-million name", "input_cost_per_million = 3.25", ".py", "numeric pricing assignment"),
        ("python walrus pricing", "if (pricing := 3.25): pass", ".py", "numeric pricing assignment"),
        ("python pricing fallback or", "pricing = live or 3.25", ".py", "numeric pricing assignment"),
        ("python pricing arithmetic", "pricing = live * 3.25", ".py", "numeric pricing assignment"),
        ("python pricing unary", "pricing = -3.25", ".py", "numeric pricing assignment"),
        ("python pricing conditional", "pricing = 3.25 if ready else live", ".py", "numeric pricing assignment"),
        ("python rates dict", "rates = {'input': 3.25, 'output': 9}", ".py", "numeric pricing assignment"),
        ("python DEFAULT_RATES dict", "DEFAULT_RATES = {'input': 3.25}", ".py", "numeric pricing assignment"),
        ("python paid_equivalent payload", "cfg = {'paid_equivalent': {'input': 3.25}}", ".py", "numeric pricing assignment"),
        ("python pricing augmented assign", "pricing = live\npricing += 3.25", ".py", "numeric pricing assignment"),
        ("python pricing helper return", "def price_for(row):\n    return row.get('x') or 3.25\n", ".py", "numeric pricing assignment"),
        ("python input_rate literal", "input_rate = 3.25", ".py", "numeric pricing assignment"),
        ("python pricing default arg", "def price_for(input_price=3.25):\n    return input_price\n", ".py", "numeric pricing assignment"),
        ("python provider dict kwarg", "providers = dict(openai=True)", ".py", "model/provider name"),
        ("python fabricated usage dict", "usage = {'input': 12345, 'output': 678}", ".py", "numeric telemetry fallback"),
        ("python bare rate literal", "rate = 3.25", ".py", "numeric pricing assignment"),
        ("python attribute provider pin", "pinned = by_provider.openai", ".py", "model/provider name"),
        ("python telemetry dict kwargs", "usage = dict(input=12345)", ".py", "numeric telemetry fallback"),
        ("python lambda default price", "price_for = lambda p=3.25: p", ".py", "numeric pricing assignment"),
        ("python rates comprehension", "rates = {m: 3.25 for m in models}", ".py", "numeric pricing assignment"),
        ("python telemetry get default", "usage = {'input': row.get('input', 0)}", ".py", "numeric telemetry fallback"),
        ("python subscript rate tuple", "rate = (3.25, 9)[tier]", ".py", "numeric pricing assignment"),
        ("python get default direct return", "def read_usage(row):\n    return row.get('input', 0)", ".py", "numeric telemetry fallback"),
        ("python telemetry subscript write", "usage['input'] = 12345", ".py", "numeric telemetry fallback"),
        ("python fabricated summary", "return {'success_pct': 100, 'avg_ms': 42}", ".py", "numeric telemetry fallback"),
        ("python alias fallback price", "fallback = 3.25\nrate = live or fallback", ".py", "numeric pricing assignment"),
        ("python telemetry attribute write", "usage.input = 12345", ".py", "numeric telemetry fallback"),
        ("python telemetry attribute aug", "usage.input += 12345", ".py", "numeric telemetry fallback"),
        ("python nested summary counters", "summary = {'failed': 4, 'by_status': {'ok': 96, 'error': 4}}", ".py", "numeric telemetry fallback"),
        ("python by_status only", "summary = {'by_status': {'ok': 96, 'error': 4}}", ".py", "numeric telemetry fallback"),
        ("python annotated alias fallback", "fallback: float = 3.25\nrate = live or fallback", ".py", "numeric pricing assignment"),
        ("python groq attribute pin", "pinned = by_provider.groq", ".py", "model/provider name"),
        ("python get or zero return", "def read_usage(row):\n    return row.get('input') or 0", ".py", "numeric telemetry fallback"),
        ("python intermediate pricing local", "def price_for(r):\n    v = r.pricing or 3.25\n    return v", ".py", "numeric pricing assignment"),
        ("python intermediate zero local", "def price_for(r):\n    v = r.pricing or 0\n    return v", ".py", "numeric pricing assignment"),
        ("python telemetry arithmetic value", "usage = {'input': live.input + 12345}", ".py", "numeric telemetry fallback"),
        ("python call receiver groq pin", "pinned = get_providers().groq", ".py", "model/provider name"),
        ("python provider map dict key", "by_provider = {'groq': live}", ".py", "model/provider name"),
        ("python provider map dict kwargs", "by_provider = dict(groq=live)", ".py", "model/provider name"),
        ("python telemetry subscript arithmetic write", "usage['input'] = live.input + 12345", ".py", "numeric telemetry fallback"),
        ("python telemetry attribute arithmetic write", "usage.input = live.input + 12345", ".py", "numeric telemetry fallback"),
        ("python intermediate arithmetic local", "def price_for(r):\n    v = r.tokens * 3.25\n    return v", ".py", "numeric pricing assignment"),
        ("python telemetry wrapped arithmetic write", "usage['input'] = int(live.input + 12345)", ".py", "numeric telemetry fallback"),
        ("python telemetry dict arithmetic kwarg", "usage = dict(input=live.input + 12345)", ".py", "numeric telemetry fallback"),
        ("python provider map nested dict kwarg", "cfg = dict(providers=dict(groq=live))", ".py", "model/provider name"),
        ("python additive percent fabrication", "usage['success_pct'] = live.success_pct + 100", ".py", "numeric telemetry fallback"),
        ("python recorder fabricated duration", "row = {'ms': safe_duration(kwargs.get('duration_ms')) + 12345}", ".py", "numeric telemetry fallback"),
        ("python provider map annotated dict", "by_provider: dict = dict(groq=live)", ".py", "model/provider name"),
        ("python free rate dict", "rates = {'input': 'free'}", ".py", "numeric pricing assignment"),
        ("python free rate nested", "rates = {'paid_equivalent': {'input': 'free'}}", ".py", "numeric pricing assignment"),
        ("python free rate list", "rates = ['free', live.output]", ".py", "numeric pricing assignment"),
        ("python provider subscript dict", "cfg['providers'] = dict(groq=live)", ".py", "model/provider name"),
        ("python branch join price", "def price_for(r):\n    v = r.input or 3.25\n    if r.ready:\n        v = r.live\n    return v", ".py", "numeric pricing assignment"),
        ("python telemetry zero default local", "def read_usage(row):\n    v = row.get('ok') or 0\n    return {'ok': v}", ".py", "numeric telemetry fallback"),
        ("python accumulator fabricated write", "def summary(row):\n    ok = 0\n    ok += 12345\n    return {'ok': ok}", ".py", "numeric telemetry fallback"),
        ("js quoted provider map key", "const cfg = {'providers': {zqxw: live}};", ".js", "model/provider name"),
        ("js computed provider map object", "const cfg = {['providers']: {zqxw: live}};", ".js", "model/provider name"),
        ("js computed provider map assignment", "cfg['providers'] = {zqxw: live};", ".js", "model/provider name"),
        ("js member fallback price", "const fallback = { value: 3.25 }; const inputRate = row.input ?? fallback.value;", ".js", "numeric pricing assignment"),
        ("js estimator member multiplier", "function estimateCost(r) { const fb = { mult: 3.25 }; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js helper declaration multiplier", "function multiplier() { return 3.25; } function estimateCost(r) { let amount = r.input * multiplier(); return { amount }; }", ".js", "numeric pricing assignment"),
        ("js hoisted helper below caller", "function estimateCost(r) { let amount = r.input * multiplier(); return { amount }; } function multiplier() { return 3.25; }", ".js", "numeric pricing assignment"),
        ("js helper default via undefined", "function tweak(v = 3.25) { return v; } function estimateCost(r) { let amount = r.input * tweak(undefined); return { amount }; }", ".js", "numeric pricing assignment"),
        ("js helper default via optional member", "function tweak(v = 3.25) { return v; } function estimateCost(r) { let amount = r.input * tweak(r.liveRate); return { amount }; }", ".js", "numeric pricing assignment"),
        ("js helper default via spread", "function tweak(v = 3.25) { return v; } function estimateCost(r) { let amount = r.input * tweak(...r.args); return { amount }; }", ".js", "numeric pricing assignment"),
        ("json numeric string price", '{"pricing": {"input": "9"}}', ".json", "numeric pricing assignment"),
        ("yaml numeric string price", 'pricing:\n  input: "9"\n', ".yaml", "numeric pricing assignment"),
        ("python numeric string price", 'rates = {"input": "9"}\n', ".py", "numeric pricing assignment"),
        ("js helper declaration member return", "function ratesOf(r) { return { input: 3.25 }; } function estimateCost(r) { let amount = r.input * ratesOf(r).input; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js member write multiplier", "function estimateCost(r) { const fb = {}; fb.mult = 3.25; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js live init overwritten by fixed write", "function estimateCost(r) { const fb = { mult: r.live }; fb.mult = 3.25; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js compound member multiplier", "function estimateCost(r) { const fb = { mult: r.live }; fb.mult *= 3.25; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js exponent member update", "function estimateCost(r) { const fb = { mult: r.live }; fb.mult **= 3.25; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js short-circuit overwrite hides init", "function estimateCost(r) { const fb = { mult: 3.25 }; ready && (fb.mult = r.live); let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js unbraced if overwrite hides init", "function estimateCost(r) { const fb = { mult: 3.25 }; if (ready) fb.mult = r.live; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js unbraced loop overwrite hides init", "function estimateCost(r) { const fb = { mult: 3.25 }; for (const x of xs) fb.mult = r.live; let amount = r.input * fb.mult; return { amount }; }", ".js", "numeric pricing assignment"),
        ("js direct pricing exponent assign", "cfg.pricing.input **= 3.25;", ".js", "numeric pricing assignment"),
        ("python alias chain price", "def price_for(r):\n    a = r.input or 3.25\n    b = a\n    return {'amount': b}", ".py", "numeric pricing assignment"),
        ("python indexed accumulator fabrication", "def summary(rows):\n    tool_ok = {}\n    for name in rows:\n        tool_ok[name] += 12345\n    return {'ok': sum(tool_ok.values())}", ".py", "numeric telemetry fallback"),
        ("python conditional zero price", "def price_for(r):\n    v = r.live\n    if r.ready:\n        v = 0\n    return v", ".py", "numeric pricing assignment"),
        ("js grouped return local", "function priceFor(r) { const v = r.input ?? 3.25; return (v); }", ".js", "numeric pricing assignment"),
        ("js number wrapped return local", "function priceFor(r) { const v = r.input ?? 3.25; return Number(v); }", ".js", "numeric pricing assignment"),
        ("js ASI uninitialized priced write", "function estimateCost(r) { let amount\namount = r.input * 3.25\nreturn { amount } }", ".js", "numeric pricing assignment"),
        ("python groq nested attribute pin", "pinned = self.by_provider.groq", ".py", "model/provider name"),
        ("json forbidden key", '{"https://example.invalid": "ok"}', ".json", "URL literal"),
        ("json duplicate key", '{"name":"https://example.invalid","name":"sessemetry"}', ".json", "duplicate mapping key"),
        ("json duplicate overwritten url", '{"name":"https://example.invalid","name":"sessemetry"}', ".json", "URL literal"),
        ("json pricing array", '{"pricing": [3.25]}', ".json", "numeric pricing assignment"),
        ("json mixed nested pricing", '{"pricing": {"tiers": [{"input": 3.25}]}}', ".json", "numeric pricing assignment"),
        ("json credential", '{"api_key": "synthetic-secret-value"}', ".json", "credential assignment (redacted)"),
        ("json root array url", '["https://example.invalid"]', ".json", "URL literal"),
        ("json usage counters", '{"usage": {"input": 12345, "output": 678}}', ".json", "numeric telemetry fallback"),
        ("json paid_equivalent payload", '{"paid_equivalent": {"input": 3.25, "output": 9}}', ".json", "numeric pricing assignment"),
        ("json root array nested url", '[{"endpoint": "https://example.invalid"}]', ".json", "URL literal"),
        ("yaml credential", "api_key: synthetic-secret-value\n", ".yaml", "credential assignment (redacted)"),
        ("yaml duplicate key", "name: https://example.invalid\nname: sessemetry\n", ".yaml", "duplicate mapping key"),
        ("yaml nested pricing", "pricing:\n  input: 3.25\n", ".yaml", "numeric pricing assignment"),
        ("yaml pricing array", "pricing: [3.25]\n", ".yaml", "numeric pricing assignment"),
        ("yaml forbidden key", "'https://example.invalid': ok\n", ".yaml", "URL literal"),
        ("yaml pricing hex", "pricing: 0x10\n", ".yaml", "numeric pricing assignment"),
        ("yaml pricing sexagesimal", "pricing: 1:30\n", ".yaml", "numeric pricing assignment"),
        ("yaml paid_equivalent payload", "paid_equivalent:\n  input: 3.25\n", ".yaml", "numeric pricing assignment"),
        ("yaml usage counters", "usage:\n  input: 12345\n", ".yaml", "numeric telemetry fallback"),
        ("yaml free rate direct", "pricing:\n  input: free\n", ".yaml", "numeric pricing assignment"),
        ("yaml free rate nested", "pricing:\n  paid_equivalent:\n    input: free\n", ".yaml", "numeric pricing assignment"),
        ("yaml free rate array", "pricing: [free, live]\n", ".yaml", "numeric pricing assignment"),
        ("json free rate direct", '{"pricing": {"input": "free"}}', ".json", "numeric pricing assignment"),
        ("json free rate nested", '{"pricing": {"tiers": [{"input": "free"}]}}', ".json", "numeric pricing assignment"),
        ("json free rate array", '{"pricing": ["free"]}', ".json", "numeric pricing assignment"),
        ("yaml binary value", "blob: !!binary aGVsbG8=\n", ".yaml", "YAML binary value (redacted)"),
    ]
    with tempfile.TemporaryDirectory(prefix="sessemetry-audit-") as tmp:
        root = Path(tmp)
        for name, source, suffix, expected in cases:
            found = run_case(root, name, source, suffix)
            categories = [item[2] for item in found]
            if expected not in categories:
                failures.append(f"{name}: expected {expected}, got {sorted(set(categories))}")
            rendered = repr(found)
            if "synthetic-secret-value" in rendered or ("sk-" + "A" * 24) in rendered:
                failures.append(f"{name}: synthetic secret leaked into findings")

        found = run_case(root, "js comment ignored", "// const inputPrice = 9.99;\nconst endpoint = 'https://example.invalid';", ".js")
        if not any(item[2] == "URL literal" and item[1] == 2 for item in found) or any(item[1] == 1 for item in found):
            failures.append(f"js comment control failed: {found!r}")
        found = run_case(root, "python comment ignored", "# const inputPrice = 9.99\nvalue = 'https://example.invalid'\n", ".py")
        if not any(item[2] == "URL literal" and item[1] == 2 for item in found) or any(item[1] == 1 for item in found):
            failures.append(f"python comment control failed: {found!r}")

        global yaml, yaml_nodes
        saved_yaml, saved_nodes = yaml, yaml_nodes
        try:
            yaml = None
            probe = root / "manifest.yaml"
            probe.write_text("name: sessemetry\n", encoding="utf-8")
            found = scan_file(probe)
            if not any("YAML parser unavailable" in item[2] for item in found):
                failures.append(f"missing-yaml control failed: {found!r}")
        finally:
            yaml, yaml_nodes = saved_yaml, saved_nodes

        bad = root / "bad.py"
        bad.write_text("value = 'synthetic-secret-value'\nbroken = (\n", encoding="utf-8")
        found = scan_file(bad)
        if not any("Python parse failure" in item[2] for item in found):
            failures.append(f"malformed-source control failed: {found!r}")
        if "synthetic-secret-value" in repr(found):
            failures.append("malformed-source control leaked a synthetic secret")

        # Malformed JSON: controlled redacted failure, never a traceback echo.
        bad_json = root / "bad.json"
        bad_json.write_text('{"api_key": "synthetic-secret-value", broken', encoding="utf-8")
        found = scan_file(bad_json)
        if not any("JSON parse failure" in item[2] for item in found):
            failures.append(f"malformed-json control failed: {found!r}")
        if "synthetic-secret-value" in repr(found):
            failures.append("malformed-json control leaked a synthetic secret")

        # Fresh subprocess with PyYAML unavailable: audit must fail closed with
        if _depth < 1:
            shadow = root / "shadow"
            shadow.mkdir()
            (shadow / "yaml.py").write_text("raise ImportError('hidden for audit control')\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve())],
                cwd=str(ROOT),
                env={**os.environ, "PYTHONPATH": str(shadow), "SESSEMETRY_AUDIT_NO_YAML_PROBE": "1", "SESSEMETRY_AUDIT_DEPTH": str(_depth + 1)},
                capture_output=True, text=True, timeout=120)
            combined = result.stdout + result.stderr
            if result.returncode == 0:
                failures.append("missing-yaml subprocess unexpectedly exited 0")
            if "YAML parser unavailable" not in combined:
                failures.append("missing-yaml subprocess did not report the unavailable parser")
            if "Traceback" in combined or "synthetic-secret-value" in combined:
                failures.append("missing-yaml subprocess leaked a traceback or secret")

        bad_js = root / "bad.js"
        bad_js.write_text("const endpoint = 'https://example.invalid\n", encoding="utf-8")
        found = scan_file(bad_js)
        if not any("JavaScript scan failure" in item[2] for item in found):
            failures.append(f"malformed-js control failed: {found!r}")

        # ASI-boundary controls: exact line + digest assertions prove the
        for _sep, _sname in [(" ", "line"), (" ", "paragraph")]:
            _asi_src = ("const pricing = live ?? 3.25" + _sep
                        + "const unrelated = 999;")
            _probe = root / f"asi-{_sname}.js"
            _probe.write_text(_asi_src, encoding="utf-8")
            _found = scan_file(_probe)
            _pricing = [f for f in _found if f[2] == "numeric pricing assignment"]
            _digests = {f[3] for f in _pricing}
            if _digests != {safe_id("3.25") } or any(f[1] != 1 for f in _pricing):
                failures.append(
                    f"asi boundary control failed ({_sname}): {[(f[1], f[2], f[3]) for f in _found]!r}")
            _clean_src = ("const pricing = live.pricing" + _sep
                          + "const unrelated = 999;")
            _probe2 = root / f"asi-clean-{_sname}.js"
            _probe2.write_text(_clean_src, encoding="utf-8")
            _found2 = scan_file(_probe2)
            if any(f[2] == "numeric pricing assignment" for f in _found2):
                failures.append(f"asi clean control failed ({_sname}): {_found2!r}")

        # Function-valued RHS negative control: a pricing-named helper's body
        fn_probe = root / "pricing-fn.js"
        fn_probe.write_text(
            "const priceFor = row => { const m = Object.keys(row.pricing);"
            " return m.length === 1 ? row.pricing[m[0]] : null; };\n", encoding="utf-8")
        fn_found = scan_file(fn_probe)
        if any(item[2] == "numeric pricing assignment" for item in fn_found):
            failures.append(f"function-valued pricing helper false-positive: {fn_found!r}")

        # Unrelated-identifier negative controls: migrate/separate must not
        for src, label in [
                ("def migrate():\n    return 1\n", "python migrate helper"),
                ("const separate = row => row.length ?? 1;", "js separate helper")]:
            probe = root / ("neg-" + re.sub(r"[^A-Za-z0-9]+", "-", label) + (".py" if src.startswith("def") else ".js"))
            probe.write_text(src, encoding="utf-8")
            neg_found = scan_file(probe)
            if any(item[2] == "numeric pricing assignment" for item in neg_found):
                failures.append(f"negative control failed ({label}): {neg_found!r}")

        # Scope-isolation negative control: the SAME local name defined
        clean_scope = root / "neg-scope.js"
        clean_scope.write_text(
            "function costView(r) { const amount = live(r); return { amount, kind }; }\n",
            encoding="utf-8")
        scope_found = scan_file(clean_scope)
        if any(item[2] == "numeric pricing assignment" for item in scope_found):
            failures.append(f"scope-isolation negative control failed: {scope_found!r}")

        # Dynamic provider-key negative control: { [provider]: live } is
        dyn_key = root / "neg-dynkey.js"
        dyn_key.write_text("const byProvider = { [provider]: live };\n", encoding="utf-8")
        dyn_found = scan_file(dyn_key)
        if any(item[2] == "model/provider name" for item in dyn_found):
            failures.append(f"dynamic provider-key negative control failed: {dyn_found!r}")

        # Legitimate free-marker conversion negative control: converting a
        live_free = root / "neg-livefree.js"
        live_free.write_text(
            "const rate = value => value === 'free' ? 0 : parse(value);\n"
            "const inputRate = rate(effective.input);\n", encoding="utf-8")
        live_found = scan_file(live_free)
        if any(item[2] == "numeric pricing assignment" for item in live_found):
            failures.append(f"live free-marker negative control failed: {live_found!r}")

        # Shipped-validator negative control: absence is expressed as a
        validator = root / "neg-validator.js"
        validator.write_text(
            "function validate(t, ok) { if (t.failed === undefined) { if (ok !== 0) throw new Error('bad'); }"
            " else if (counter(t.failed) !== ok) throw new Error('bad'); return true; }\n",
            encoding="utf-8")
        val_found = scan_file(validator)
        if any(item[2] == "numeric telemetry fallback" for item in val_found):
            failures.append(f"validator negative control failed: {val_found!r}")

        # Parameter-shadowing negative controls (both languages): a
        param_js = root / "neg-param.js"
        param_js.write_text(
            "const amount = 3.25;\n"
            "function estimateCost(amount) { return { amount }; }\n", encoding="utf-8")
        param_found = scan_file(param_js)
        if any(item[2] == "numeric pricing assignment" for item in param_found):
            failures.append(f"js parameter-shadow control failed: {param_found!r}")
        param_py = root / "neg-param.py"
        param_py.write_text(
            "amount = 3.25\n"
            "def price_for(amount):\n    return {'amount': amount}\n", encoding="utf-8")
        param_py_found = scan_file(param_py)
        if any(item[2] == "numeric pricing assignment" for item in param_py_found):
            failures.append(f"python parameter-shadow control failed: {param_py_found!r}")

        # Numeric outer alias shadowed by a clean inner local (JS): the
        shadow_alias = root / "neg-shadow-alias.js"
        shadow_alias.write_text(
            "const amount = 3.25;\n"
            "function estimateCost(r) { const amount = r.live; return { amount }; }\n",
            encoding="utf-8")
        shadow_alias_found = scan_file(shadow_alias)
        if any(item[2] == "numeric pricing assignment" for item in shadow_alias_found):
            failures.append(
                f"js outer-alias shadow control failed: {shadow_alias_found!r}")

        # Expression-bodied arrow parameter shadow (JS): same rule through
        shadow_arrow = root / "neg-shadow-arrow.js"
        shadow_arrow.write_text(
            "const amount = 3.25;\n"
            "const estimateCost = amount => ({ amount });\n", encoding="utf-8")
        shadow_arrow_found = scan_file(shadow_arrow)
        if any(item[2] == "numeric pricing assignment" for item in shadow_arrow_found):
            failures.append(
                f"js arrow-param shadow control failed: {shadow_arrow_found!r}")

        # Live member reads stay clean: the selected property comes from
        live_member = root / "neg-live-member.js"
        live_member.write_text(
            "function estimateCost(r) { const fb = { other: 3.25, mult: r.live };"
            " let amount = r.input * fb.mult; return { amount }; }\n", encoding="utf-8")
        live_member_found = scan_file(live_member)
        if any(item[2] == "numeric pricing assignment" for item in live_member_found):
            failures.append(
                f"live-member negative control failed: {live_member_found!r}")

        # Reverse overwrite: a bundled initializer overwritten by a live
        live_overwrite = root / "neg-live-overwrite.js"
        live_overwrite.write_text(
            "function estimateCost(r) { const fb = { mult: 3.25 }; fb.mult = r.live;"
            " let amount = r.input * fb.mult; return { amount }; }\n", encoding="utf-8")
        live_overwrite_found = scan_file(live_overwrite)
        if any(item[2] == "numeric pricing assignment" and item[3] == safe_id("3.25")
               for item in live_overwrite_found):
            failures.append(
                f"live-overwrite negative control failed: {live_overwrite_found!r}")

        # Compound live-only member update: `fb.mult *= r.liveRate` depends
        live_compound = root / "neg-live-compound.js"
        live_compound.write_text(
            "function estimateCost(r) { const fb = { mult: r.live }; fb.mult *= r.liveRate;"
            " let amount = r.input * fb.mult; return { amount }; }\n", encoding="utf-8")
        live_compound_found = scan_file(live_compound)
        if any(item[2] == "numeric pricing assignment" for item in live_compound_found):
            failures.append(
                f"live-compound negative control failed: {live_compound_found!r}")

        # Live-only exponent member update: `fb.mult **= r.liveRate` —
        live_exp = root / "neg-live-exp.js"
        live_exp.write_text(
            "function estimateCost(r) { const fb = { mult: r.live }; fb.mult **= r.liveRate;"
            " let amount = r.input * fb.mult; return { amount }; }\n", encoding="utf-8")
        live_exp_found = scan_file(live_exp)
        if any(item[2] == "numeric pricing assignment" for item in live_exp_found):
            failures.append(
                f"live-exponent negative control failed: {live_exp_found!r}")

        # Live-only helper declaration: following a plainly-named helper
        live_helper = root / "neg-live-helper.js"
        live_helper.write_text(
            "function passthrough(v) { return v; }"
            " function estimateCost(r) { let amount = r.input * passthrough(r.liveRate);"
            " return { amount }; }\n", encoding="utf-8")
        live_helper_found = scan_file(live_helper)
        if any(item[2] == "numeric pricing assignment" for item in live_helper_found):
            failures.append(
                f"live-helper negative control failed: {live_helper_found!r}")

        # Clean shadowing control: an unrelated same-named declaration in
        shadow_helper = root / "neg-shadow-helper.js"
        shadow_helper.write_text(
            "function tweak(v) { return v; }"
            " function other() { function tweak(v) { return 3.25; } return tweak(1); }"
            " function estimateCost(r) { let amount = r.input * tweak(r.liveRate);"
            " return { amount }; }\n", encoding="utf-8")
        shadow_helper_found = scan_file(shadow_helper)
        if any(item[2] == "numeric pricing assignment" and item[3] == safe_id("3.25")
               for item in shadow_helper_found):
            failures.append(
                f"shadow-helper negative control failed: {shadow_helper_found!r}")

        # Demonstrably-defined argument control: tweak(true) supplies a
        live_default = root / "neg-live-default.js"
        live_default.write_text(
            "function tweak(v = 3.25) { return v; }"
            " function estimateCost(r) { let amount = r.input * tweak(true);"
            " return { amount }; }\n", encoding="utf-8")
        live_default_found = scan_file(live_default)
        if any(item[2] == "numeric pricing assignment" and item[3] == safe_id("3.25")
               for item in live_default_found):
            failures.append(
                f"live-default negative control failed: {live_default_found!r}")

        # Trailing-comma control: tweak(true,) supplies ONE demonstrably
        trailing = root / "neg-trailing-comma.js"
        trailing.write_text(
            "function tweak(v = 3.25) { return v; }"
            " function estimateCost(r) { let amount = r.input * tweak(true,);"
            " return { amount }; }\n", encoding="utf-8")
        trailing_found = scan_file(trailing)
        if any(item[2] == "numeric pricing assignment" and item[3] == safe_id("3.25")
               for item in trailing_found):
            failures.append(
                f"trailing-comma negative control failed: {trailing_found!r}")

        # Live-only object method control: the method returns its live
        live_method = root / "neg-live-method.js"
        live_method.write_text(
            "const helper = { multiplier(v) { return v; } };"
            " function estimateCost(r) { let amount = r.input * helper.multiplier(r.liveRate);"
            " return { amount }; }\n", encoding="utf-8")
        live_method_found = scan_file(live_method)
        if any(item[2] == "numeric pricing assignment" for item in live_method_found):
            failures.append(
                f"live-method negative control failed: {live_method_found!r}")

        # Method-default negative: a DEMONSTRABLY defined argument never
        method_default = root / "neg-method-default.js"
        method_default.write_text(
            "const helper = { multiplier(v = 3.25) { return v; } };"
            " function estimateCost(r) { let amount = r.input * helper.multiplier(true);"
            " return { amount }; }\n", encoding="utf-8")
        method_default_found = scan_file(method_default)
        if any(item[2] == "numeric pricing assignment" and item[3] == safe_id("3.25")
               for item in method_default_found):
            failures.append(
                f"method-default negative control failed: {method_default_found!r}")

        # Python overwritten-value negative control: a dirty intermediate
        py_overwrite = root / "neg-py-overwrite.py"
        py_overwrite.write_text(
            "def price_for(r):\n    a = r.input or 3.25\n    b = a\n    b = r.live\n    return {'amount': b}\n",
            encoding="utf-8")
        py_overwrite_found = scan_file(py_overwrite)
        if any(item[2] == "numeric pricing assignment" for item in py_overwrite_found):
            failures.append(
                f"python overwritten-value negative control failed: {py_overwrite_found!r}")
        # assignment kills the dirty definition, so the return sees only
        overwrite = root / "neg-overwrite.py"
        overwrite.write_text(
            "def price_for(r):\n    v = r.input or 3.25\n    v = r.live\n    return v\n",
            encoding="utf-8")
        overwrite_found = scan_file(overwrite)
        if any(item[2] == "numeric pricing assignment" for item in overwrite_found):
            failures.append(f"python overwrite negative control failed: {overwrite_found!r}")

        # Python reaching-definition control: a return BEFORE a later clean
        reaching = root / "reaching.py"
        reaching.write_text(
            "def price_for(r):\n    v = r.tokens * 3.25\n    return v\n    v = r.live\n",
            encoding="utf-8")
        reaching_found = scan_file(reaching)
        if not any(item[2] == "numeric pricing assignment"
                   and item[3] == safe_id("3.25") for item in reaching_found):
            failures.append(f"reaching-definition control failed: {reaching_found!r}")

        # Dirty-outer/clean-inner scope control: an inner clean definition
        shadow_probe = root / "scope-shadow.js"
        shadow_probe.write_text(
            "function estimateCost(r) { const amount = r.input * 3.25;"
            " function inner() { const amount = live(); return amount; }"
            " return { amount }; }\n", encoding="utf-8")
        shadow_found = scan_file(shadow_probe)
        if not any(item[2] == "numeric pricing assignment"
                   and item[3] == safe_id("3.25") for item in shadow_found):
            failures.append(f"scope-shadow control failed: {shadow_found!r}")

        # Unrelated-dirty-definition negative control: a dirty sibling
        unrelated = root / "scope-unrelated.js"
        unrelated.write_text(
            "function estimateCost(r) { const amount = r.input * 3.25; return { amount }; }\n"
            "function costView(r) { const amount = live(r); return { amount }; }\n",
            encoding="utf-8")
        unrelated_found = scan_file(unrelated)
        _dirty_lines = {item[1] for item in unrelated_found
                        if item[2] == "numeric pricing assignment"}
        if _dirty_lines != {1}:
            failures.append(
                f"unrelated-scope control failed: lines={sorted(_dirty_lines)!r} {unrelated_found!r}")

        # Executable shipped-estimator mutation control: mutate the REAL
        _plugin_path = ROOT / "desktop" / "plugin.js"
        _needle = "let amount = input * r[0] + output * r[1]"
        _mutated_stmt = "let amount = input * r[0] * 3.25 + output * r[1]"
        try:
            _src = _plugin_path.read_text(encoding="utf-8")
        except Exception:
            _src = ""
        if _src.count(_needle) != 1:
            failures.append("shipped-estimator mutation control: needle not exactly once")
        else:
            _clean_probe = root / "mutant-baseline.js"
            _clean_probe.write_text(_src, encoding="utf-8")
            _clean_found = scan_file(_clean_probe)
            _clean_pricing = {(f[1], f[3]) for f in _clean_found
                              if f[2] == "numeric pricing assignment"}
            if _clean_pricing:
                failures.append(
                    f"shipped-estimator mutation control: baseline not clean: {sorted(_clean_pricing)!r}")
            _mut_probe = root / "mutant-estimator.js"
            _mut_probe.write_text(_src.replace(_needle, _mutated_stmt), encoding="utf-8")
            _mut_found = scan_file(_mut_probe)
            _est_line = None
            for _n, _ln in enumerate(_src.splitlines(), 1):
                if _needle in _ln:
                    _est_line = _n
                    break
            _want = (_est_line, safe_id("3.25"))
            _got = {(f[1], f[3]) for f in _mut_found
                    if f[2] == "numeric pricing assignment"}
            if _want not in _got or _clean_pricing:
                failures.append(
                    f"shipped-estimator mutation control failed: want={_want!r} got={sorted(_got)!r}")

        # Executable indexed-fallback mutation control: insert
        _needle2 = "const r = [rate(effective.input), rate(effective.output), rate(effective.cache)]"
        if _src.count(_needle2) != 1:
            failures.append("indexed-fallback mutation control: needle not exactly once")
        else:
            _ins_line = next(n for n, ln in enumerate(_src.splitlines(), 1)
                             if _needle2 in ln)
            _mut2_src = _src.replace(
                _needle2, _needle2 + "\n  r[0] ??= 3.25")
            _mut2_probe = root / "mutant-indexed.js"
            _mut2_probe.write_text(_mut2_src, encoding="utf-8")
            _mut2_found = scan_file(_mut2_probe)
            _want2 = (_ins_line + 1, safe_id("3.25"))
            _got2 = {(f[1], f[3]) for f in _mut2_found
                     if f[2] == "numeric pricing assignment"}
            if _want2 not in _got2:
                failures.append(
                    f"indexed-fallback mutation control failed: want={_want2!r} got={sorted(_got2)!r}")

        # Executable helper-declaration mutation control: hide the
        _mut3_src = _src.replace(
            _needle, "let amount = input * r[0] * tweak(r[0]) + output * r[1]")
        _mut3_src += "\nfunction tweak(v) { return v === null ? 3.25 : v; }\n"
        _mut3_probe = root / "mutant-helper.js"
        _mut3_probe.write_text(_mut3_src, encoding="utf-8")
        _mut3_found = scan_file(_mut3_probe)
        _want3 = (len(_src.splitlines()) + 2, safe_id("3.25"))
        _got3 = {(f[1], f[3]) for f in _mut3_found
                 if f[2] == "numeric pricing assignment"}
        if _want3 not in _got3:
            failures.append(
                f"helper-declaration mutation control failed: want={_want3!r} got={sorted(_got3)!r}")

        # Executable param-default mutation control: the bundled value
        _mut4_src = _src.replace(
            _needle, "let amount = input * r[0] * tweak() + output * r[1]")
        _mut4_src += "\nfunction tweak(v = 3.25) { return v; }\n"
        _mut4_probe = root / "mutant-helper-default.js"
        _mut4_probe.write_text(_mut4_src, encoding="utf-8")
        _mut4_found = scan_file(_mut4_probe)
        _want4 = (len(_src.splitlines()) + 2, safe_id("3.25"))
        _got4 = {(f[1], f[3]) for f in _mut4_found
                 if f[2] == "numeric pricing assignment"}
        if _want4 not in _got4:
            failures.append(
                f"param-default mutation control failed: want={_want4!r} got={sorted(_got4)!r}")

        # Parenthesized-undefined mutation: tweak((undefined)) still
        _mut5_src = _src.replace(
            _needle, "let amount = input * r[0] * tweak((undefined)) + output * r[1]")
        _mut5_src += "\nfunction tweak(v = 3.25) { return v; }\n"
        _mut5_probe = root / "mutant-helper-paren-undef.js"
        _mut5_probe.write_text(_mut5_src, encoding="utf-8")
        _mut5_found = scan_file(_mut5_probe)
        _want5 = (len(_src.splitlines()) + 2, safe_id("3.25"))
        _got5 = {(f[1], f[3]) for f in _mut5_found
                 if f[2] == "numeric pricing assignment"}
        if _want5 not in _got5:
            failures.append(
                f"paren-undefined mutation control failed: want={_want5!r} got={sorted(_got5)!r}")

        # Arrow-default mutation: the bundled value hides in a block-bodied
        _mut6_src = _src.replace(
            _needle, "let amount = input * r[0] * tweak() + output * r[1]")
        _mut6_src += "\nconst tweak = (v = 3.25) => v;\n"
        _mut6_probe = root / "mutant-arrow-default.js"
        _mut6_probe.write_text(_mut6_src, encoding="utf-8")
        _mut6_found = scan_file(_mut6_probe)
        _want6 = (len(_src.splitlines()) + 2, safe_id("3.25"))
        _got6 = {(f[1], f[3]) for f in _mut6_found
                 if f[2] == "numeric pricing assignment"}
        if _want6 not in _got6:
            failures.append(
                f"arrow-default mutation control failed: want={_want6!r} got={sorted(_got6)!r}")

        # Forward numeric binding mutation: a plain constant declared
        _mut7_src = _src.replace(
            _needle, "let amount = input * r[0] * EST_MULT + output * r[1]")
        _mut7_src += "\nconst EST_MULT = 3.25;\n"
        _mut7_probe = root / "mutant-forward-const.js"
        _mut7_probe.write_text(_mut7_src, encoding="utf-8")
        _mut7_found = scan_file(_mut7_probe)
        _want7 = (len(_src.splitlines()) + 2, safe_id("3.25"))
        _got7 = {(f[1], f[3]) for f in _mut7_found
                 if f[2] == "numeric pricing assignment"}
        if _want7 not in _got7:
            failures.append(
                f"forward-const mutation control failed: want={_want7!r} got={sorted(_got7)!r}")

        # Object-method mutation: a neutrally named method on a helper
        _mut9_src = _src.replace(
            _needle, "let amount = input * r[0] * helper.multiplier() + output * r[1]")
        _mut9_src = "const helper = { multiplier() { return 3.25; } };\n" + _mut9_src
        _mut9_probe = root / "mutant-object-method.js"
        _mut9_probe.write_text(_mut9_src, encoding="utf-8")
        _mut9_found = scan_file(_mut9_probe)
        _want9 = (1, safe_id("3.25"))
        _got9 = {(f[1], f[3]) for f in _mut9_found
                 if f[2] == "numeric pricing assignment"}
        if _want9 not in _got9:
            failures.append(
                f"object-method mutation control failed: want={_want9!r} got={sorted(_got9)!r}")

        # Object-method DEFAULT mutation: omitted argument reaches the
        _mut10_src = _src.replace(
            _needle, "let amount = input * r[0] * helper.multiplier() + output * r[1]")
        _mut10_src = "const helper = { multiplier(v = 3.25) { return v; } };\n" + _mut10_src
        _mut10_probe = root / "mutant-object-method-default.js"
        _mut10_probe.write_text(_mut10_src, encoding="utf-8")
        _mut10_found = scan_file(_mut10_probe)
        _want10 = (1, safe_id("3.25"))
        _got10 = {(f[1], f[3]) for f in _mut10_found
                  if f[2] == "numeric pricing assignment"}
        if _want10 not in _got10:
            failures.append(
                f"object-method default mutation failed: want={_want10!r} got={sorted(_got10)!r}")

        # Object.assign mutation: the bundled multiplier arrives via an
        _mut11_src = _src.replace(
            _needle, "let amount = input * r[0] * helper.mult + output * r[1]")
        _mut11_src = "const helper = {};\nObject.assign(helper, { other: 1 }, { mult: 3.25 });\n" + _mut11_src
        _mut11_probe = root / "mutant-object-assign.js"
        _mut11_probe.write_text(_mut11_src, encoding="utf-8")
        _mut11_found = scan_file(_mut11_probe)
        _want11 = (2, safe_id("3.25"))
        _got11 = {(f[1], f[3]) for f in _mut11_found
                  if f[2] == "numeric pricing assignment"}
        if _want11 not in _got11:
            failures.append(
                f"object-assign mutation failed: want={_want11!r} got={sorted(_got11)!r}")

        # Bracket-notation mutation: helper['mult'] = 3.25 feeding a
        _mut12_src = _src.replace(
            _needle, "let amount = input * r[0] * helper.mult + output * r[1]")
        _mut12_src = "const helper = {};\nhelper['mult'] = 3.25;\n" + _mut12_src
        _mut12_probe = root / "mutant-bracket-write.js"
        _mut12_probe.write_text(_mut12_src, encoding="utf-8")
        _mut12_found = scan_file(_mut12_probe)
        _want12 = (2, safe_id("3.25"))
        _got12 = {(f[1], f[3]) for f in _mut12_found
                  if f[2] == "numeric pricing assignment"}
        if _want12 not in _got12:
            failures.append(
                f"bracket-write mutation failed: want={_want12!r} got={sorted(_got12)!r}")

        # Executable recorder mutation control: fabricate the shipped
        _rec_path = ROOT / "__init__.py"
        _needle3 = '"ms": safe_duration(kwargs.get("duration_ms"))'
        try:
            _rec_src = _rec_path.read_text(encoding="utf-8")
        except Exception:
            _rec_src = ""
        if _rec_src.count(_needle3) != 1:
            failures.append("recorder mutation control: needle not exactly once")
        else:
            _rec_line = next(n for n, ln in enumerate(_rec_src.splitlines(), 1)
                             if _needle3 in ln)
            _rec_mut = root / "mutant-recorder.py"
            _rec_mut.write_text(_rec_src.replace(
                _needle3,
                '"ms": safe_duration(kwargs.get("duration_ms")) + 12345'),
                encoding="utf-8")
            _rec_found = scan_file(_rec_mut)
            _want3 = (_rec_line, safe_id("12345"))
            _got3 = {(f[1], f[3]) for f in _rec_found
                     if f[2] == "numeric telemetry fallback"}
            # Clean baseline: the unmutated recorder scan (run by the main
            if _want3 not in _got3:
                failures.append(
                    f"recorder mutation control failed: want={_want3!r} got={sorted(_got3)!r}")

        # Executable shipped-dashboard mutation controls: fabricate the
        _api_path = ROOT / "dashboard" / "plugin_api.py"
        try:
            _api_src = _api_path.read_text(encoding="utf-8")
        except Exception:
            _api_src = ""
        _api_clean = root / "mutant-dashboard-baseline.py"
        _api_clean.write_text(_api_src, encoding="utf-8")
        _api_clean_found = scan_file(_api_clean)
        _api_clean_telemetry = {(f[1], f[3]) for f in _api_clean_found
                                if f[2] == "numeric telemetry fallback"}
        if _api_clean_telemetry:
            failures.append(
                f"dashboard mutation control: baseline not clean: {sorted(_api_clean_telemetry)!r}")
        for _needle4, _repl4, _label4 in [
                ("ok += 1", "ok += 12345", "fabricated ok increment"),
                ("ok = 0", "ok = 42", "nonzero ok initialization"),
                ("ms_total += ms", "ms_total += ms + 54321", "duration inflation"),
                ("tool_ok[name] += 1", "tool_ok[name] += 12345", "fabricated per-tool increment"),
                ("ms_sum[name] += ms", "ms_sum[name] += ms + 54321", "per-tool duration inflation")]:
            if _api_src.count(_needle4) != 1:
                failures.append(
                    f"dashboard mutation control ({_label4}): needle not exactly once")
                continue
            _mline4 = next(n for n, ln in enumerate(_api_src.splitlines(), 1)
                           if _needle4 in ln)
            _mdigest4 = safe_id("12345" if "12345" in _repl4
                                else "42" if "42" in _repl4 else "54321")
            _api_mut = root / ("mutant-dashboard-" + re.sub(r"[^A-Za-z0-9]+", "-", _label4) + ".py")
            _api_mut.write_text(_api_src.replace(_needle4, _repl4), encoding="utf-8")
            _api_mut_found = scan_file(_api_mut)
            _want4 = (_mline4, _mdigest4)
            _got4 = {(f[1], f[3]) for f in _api_mut_found
                     if f[2] == "numeric telemetry fallback"}
            if _want4 not in _got4 or _api_clean_telemetry:
                failures.append(
                    f"dashboard mutation control ({_label4}) failed: want={_want4!r} got={sorted(_got4)!r}")

        # Self-check enforcement controls: an unreviewed literal outside the
        def _stub(extra):
            return "def seed_controls():\n    pass\n" + extra

        unreviewed = _self_check_text(_stub('x = "totally-unreviewed-value-zzz"\n'))
        if not any("unreviewed string literal" in f for f in unreviewed):
            failures.append("self-check control failed: unreviewed string not rejected")
        unreviewed_bytes = _self_check_text(_stub('x = b"\\xff\\xfe"\n'))
        if not any("unreviewed bytes literal" in f for f in unreviewed_bytes):
            failures.append("self-check control failed: unreviewed bytes not rejected")
        allowlisted = _self_check_text(_stub('x = "ok"\n'))
        if allowlisted:
            failures.append(f"self-check control failed: allowlisted value rejected: {allowlisted!r}")
        fabricated = _self_check_text(_stub("payload = {'input': 12345}\n"))
        if not any("numeric telemetry fallback" in f for f in fabricated):
            failures.append("self-check control failed: fabricated counter not rejected")
        in_vocab_region = _self_check_text(
            "SOME_RE = __import__('re').compile(r'zzz-unreviewed-pattern')\n"
            "def seed_controls():\n    pass\n")
        if in_vocab_region:
            failures.append(f"self-check control failed: vocabulary region rejected: {in_vocab_region!r}")

        # TAP plan parser controls: malformed, missing, duplicate, and
        tap_cases = [
            ("malformed plan", "ok 1 - a\n1..invalid\n", True),
            ("missing plan", "ok 1 - a\n", True),
            ("duplicate plan", "ok 1 - a\n1..1\n1..1\n", True),
            ("mismatched plan", "ok 1 - a\n1..2\n", True),
            ("valid plan", "ok 1 - a\nok 2 - b\n1..2\n", False),
        ]
        for label, tap_text, expect_startup in tap_cases:
            _p, _f, _s, _d, startup, _done = _tap_results(tap_text)
            if startup != expect_startup:
                failures.append(f"tap parser control failed: {label}")
    return failures


# -------------------------------------------------------------------------- provenance

def _node_executable() -> str:
    found = shutil.which("node")
    if found:
        return found
    hermes_node = Path.home() / "AppData/Local/hermes/tools/node-26.12.1-win32-x64/node.exe"
    return str(hermes_node) if hermes_node.exists() else "node"


def _run_node_suite(work: Path):
    return subprocess.run(
        [_node_executable(), "--test", "--test-reporter=tap", "tests/plugin.test.cjs"],
        cwd=str(work), capture_output=True, text=True, timeout=300)


def _tap_results(output: str):
    """Return (passed_names, failed_names, skipped, duplicates, startup_error,"""
    passed, failed, skipped = set(), set(), set()
    duplicates = set()
    seen = set()
    startup_error = False
    plan_count = None
    plan_seen = 0
    plan_malformed = False
    total_seen = 0
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("1.."):
            plan_seen += 1
            # Exactly one syntactically valid top-level plan; anything else
            match = re.fullmatch(r"1\.\.(\d+)", stripped)
            if match is None:
                plan_malformed = True
            else:
                plan_count = int(match.group(1))
            continue
        if stripped.startswith("not ok") or stripped.startswith("ok "):
            total_seen += 1
            is_fail = stripped.startswith("not ok")
            rest = stripped.split(" - ", 1)[-1].strip() if " - " in stripped else stripped
            # Directive comments: '# SKIP reason' / '# TODO'
            directive = ""
            name = rest
            if " #" in rest:
                name, directive = rest.split(" #", 1)
                name = name.strip()
            if name in seen:
                duplicates.add(name)
            seen.add(name)
            upper = directive.upper()
            if is_fail:
                failed.add(name)
            elif "SKIP" in upper or "TODO" in upper:
                skipped.add(name)
            else:
                passed.add(name)
    lower = output.lower()
    if "cannot find module" in lower or "syntaxerror" in lower or "test timed out" in lower or "erp_" in lower:
        startup_error = True
    if plan_malformed or plan_seen != 1 or plan_count is None or total_seen != plan_count:
        startup_error = True
    completed = plan_seen == 1 and not plan_malformed and plan_count is not None
    return passed, failed, skipped, duplicates, startup_error, completed


def _prepare_harness(work: Path, plugin_js_text: str):
    (work / "desktop").mkdir(parents=True, exist_ok=True)
    (work / "tests").mkdir(parents=True, exist_ok=True)
    (work / "desktop" / "plugin.js").write_text(plugin_js_text, encoding="utf-8")
    for name in ("plugin.test.cjs", "parity-check.cjs", "producer-trace.json",
                 "host-evidence.json"):
        src = ROOT / "tests" / name
        if src.exists():
            (work / "tests" / name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")


def provenance_checks() -> list[str]:
    failures = []
    js = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
    py = (ROOT / "__init__.py").read_text(encoding="utf-8")
    api = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    node_tests = (ROOT / "tests" / "plugin.test.cjs").read_text(encoding="utf-8")
    py_tests = (ROOT / "tests" / "test_python.py").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    checks = [
        ("TOOLS scope is focusedId from host state", "const focusedId = useValue(host.state.focusedSessionId)" in js and "/summary?session=${encodeURIComponent(focusedId)}" in js and "TOOLS: REST path carries the encoded session id" in node_tests),
        ("CTX scope is sid via session.stats", "host.request('session.stats', { session_id: sid })" in js and "query uses session.stats with the focused session id" in node_tests),
        ("session.usage fallback gated to unsupported-method", "code === -32601" in js and "host.request('session.usage', { session_id: sid })" in js and "falls back to session.usage only for an unsupported method" in node_tests and "a genuine stats failure propagates" in node_tests),
        ("focusedUsage fallback identity-checked", "liveUsage.sessions.some(s => s !== sid)" in js and "focusedUsage fallback needs a focused session" in node_tests),
        ("MCP sourced from mcp.servers.status", "host.request('mcp.servers.status', {})" in js and "MCP: malformed reply is a failure" in node_tests),
        ("rates sourced from model.options", "host.request('model.options', { session_id: sid, explicit_only: true })" in js and "malformed model.options reply" in js),
        ("pricing/paid_equivalent consumed live", "row.pricing[id]" in js and "rates.paid_equivalent" in js and "estimator prices from live rates" in node_tests),
        ("actual cost pairing coherent", "family(inner)" in js and "family(body)" in js and "cost status and amount come from one level" in node_tests),
        ("exact cost surfaces asserted", "assertExactCostSurface" in node_tests and "cost shows only money or —" in node_tests),
        ("ledger hook registers native kwargs", 'register_hook("post_tool_call"' in py and 'kwargs.get("session_id")' in py and 'kwargs.get("tool_name")' in py and 'kwargs.get("duration_ms")' in py),
        ("summary filters session + recognised status", 'row.get("session")' in api and 'status not in VALID_STATUS' in api and "test_session_filter_and_counts" in py_tests and "test_rows_without_a_valid_status_are_not_counted_as_success" in py_tests),
        ("README documents /summary trust boundary", "no plugin-level authentication" in readme and "local gateway/dashboard trust boundary" in readme),
    ]
    for label, ok in checks:
        print(f"- {'PASS' if ok else 'FAIL'}: {label}")
        if not ok:
            failures.append(label)

    # Behavioral mutation proof with a clean unmutated baseline in the SAME
    mutants = [
        ("ungated session.usage fallback",
         js.replace("const unsupported = code === -32601 || (code === undefined && /unknown method/i.test(message))",
                    "const unsupported = true"),
         {"CTX rejects a reply that names another session",
          "CTX: a genuine stats failure propagates instead of reading as empty",
          "a nested session id that disagrees with the focused chat is rejected",
          "a nested session identifier is rejected too",
          "malformed envelopes are rejected, not rendered as empty"}),
        ("comment-keeps-fragment fallback",
         js.replace("const unsupported = code === -32601 || (code === undefined && /unknown method/i.test(message))",
                    "const unsupported = true // code === -32601 unknown method"),
         {"CTX rejects a reply that names another session",
          "CTX: a genuine stats failure propagates instead of reading as empty",
          "a nested session id that disagrees with the focused chat is rejected",
          "a nested session identifier is rejected too",
          "malformed envelopes are rejected, not rendered as empty"}),
        ("removed focusedUsage identity check",
         js.replace("const liveMismatch = Boolean(liveUsage && liveUsage.sessions.some(s => s !== sid))",
                    "const liveMismatch = false"),
         {"the focusedUsage fallback needs a focused session and matching identity"}),
        ("reversed cost-family precedence",
         js.replace("const pair = family(inner) || family(body)", "const pair = family(body) || family(inner)"),
         {"cost status and amount come from one level (no mixed pairing)"}),
        ("genuinely mixed cost pairing",
         js.replace("const pair = family(inner) || family(body) || { status: undefined, amount: undefined }",
                    "const pair = { status: (family(inner) || family(body) || {}).status, amount: (family(body) || family(inner) || {}).amount }"),
         {"cost status and amount come from one level (no mixed pairing)"}),
        ("removed provider-confirmation check",
         js.replace("if (!expected || text(catalog.provider) !== expected) {",
                    "if (false) {"),
         {"provider isolation holds when the catalog omits its own provider",
          "provider isolation: a provider-less catalog never prices confirmed usage",
          "provider confirmation is required: omitted provider never guesses"}),
        ("fabricated counter fallback",
         js.replace("    : liveMismatch ? null : liveUsage",
                    "    : liveMismatch ? { input: 12345, output: 678, total: 13023, context_used: 424242, context_max: 1048576, context_percent: 40, sessions: [] } : liveUsage"),
         {"the focusedUsage fallback needs a focused session and matching identity"}),
    ]
    with tempfile.TemporaryDirectory(prefix="sessemetry-mutant-") as tmp:
        base_work = Path(tmp) / "baseline"
        _prepare_harness(base_work, js)
        baseline = _run_node_suite(base_work)
        base_passed, base_failed, base_skipped, base_dups, base_startup, base_done = _tap_results(
            baseline.stdout + baseline.stderr)
        baseline_inventory = base_passed | base_failed | base_skipped
        if (baseline.returncode != 0 or base_failed or base_startup or base_skipped
                or base_dups or not base_done or not base_passed):
            failures.append("isolated unmutated baseline is not clean/complete")
            print("- FAIL: isolated unmutated baseline is not clean/complete")
        else:
            print(f"- PASS: isolated unmutated baseline clean and complete ({len(base_passed)} tests passed)")

        for label, mutated, expected_failures in mutants:
            if mutated == js:
                failures.append(f"mutation did not apply: {label}")
                continue
            work = Path(tmp) / re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-")
            _prepare_harness(work, mutated)
            result = _run_node_suite(work)
            passed, failed, skipped, dups, startup, done = _tap_results(result.stdout + result.stderr)
            unexpected = failed - expected_failures
            missing = expected_failures - failed
            inventory_ok = (passed | failed | skipped) == baseline_inventory
            passed_ok = passed == (base_passed - expected_failures)
            if (startup or missing or unexpected or skipped or dups or not done
                    or not inventory_ok or not passed_ok or result.returncode == 0):
                failures.append(f"behavioral mutation not precisely detected: {label} "
                                f"(failed={sorted(failed)}, skipped={sorted(skipped)}, "
                                f"inventory_ok={inventory_ok}, passed_ok={passed_ok}, startup_error={startup})")
                print(f"- FAIL: mutation not precisely detected: {label} failed={sorted(failed)} startup={startup}")
            else:
                print(f"- PASS: behavioral mutation detected precisely: {label} -> {sorted(failed)}")
    return failures


def _self_check_text(text):
    """Core self-check over arbitrary source text (real harness or synthetic)."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return ["audit self-check: harness does not parse"]
    span = None
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "seed_controls":
            span = (node.lineno, node.end_lineno)
            break
    docs = python_docstring_ids(tree)
    doc_lines = set()
    for node in ast.walk(tree):
        if id(node) in docs and hasattr(node, "lineno"):
            end = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
            doc_lines.update(range(node.lineno, end + 1))
    vocab_names = {"ALLOWED_STRING_LITERALS", "ALLOWED_BYTES_LITERALS",
                   "ALLOWED_REGEX_LITERALS", "HARNESS_VOCABULARY",
                   "HARNESS_VOCABULARY_BYTES", "_NUMERIC_YAML_TAGS",
                   "_REGEX_PRECEDING_KEYWORDS", "_CONDITION_KEYWORDS",
                   "_PRICING_WORDS", "_OBJECT_PREV_PUNCT",
                   "_OBJECT_PREV_KEYWORDS", "LINE_TERMINATORS",
                   "_TELEMETRY_COUNTER_KEYS", "_TELEMETRY_CONTEXT_KEYS"}
    vocab_lines = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and (
                    target.id.endswith("_RE") or target.id in vocab_names):
                end = int(getattr(node, "end_lineno", node.lineno) or node.lineno)
                vocab_lines.update(range(node.lineno, end + 1))

    def exempt(line):
        return (span and span[0] <= line <= span[1]) or line in doc_lines \
            or line in vocab_lines

    failures = []
    forbidden = {"URL literal", "credential-like value (redacted)",
                 "credential assignment (redacted)", "numeric pricing assignment",
                 "numeric telemetry fallback",
                 "money literal", "absolute local path", "model/provider name"}
    # Forbidden-category findings. Vocabulary-definition lines are exempt
    for item in python_string_findings(Path(__file__), text):
        line, category = item[1], item[2]
        if span and span[0] <= line <= span[1]:
            continue
        if line in vocab_lines:
            continue
        if line in doc_lines and category == "numeric pricing assignment":
            continue
        if category in forbidden:
            failures.append(f"audit self-check: L{line} {category}")
    for item in python_context_findings(Path(__file__), text):
        line, category = item[1], item[2]
        if exempt(line):
            continue
        if category in forbidden:
            failures.append(f"audit self-check: L{line} {category}")
    # Reviewed-vocabulary enforcement for every remaining string/bytes literal.
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant):
            continue
        if exempt(node.lineno):
            continue
        value = node.value
        if isinstance(value, str):
            if value in ALLOWED_STRING_LITERALS or value in HARNESS_VOCABULARY:
                continue
            failures.append(f"audit self-check: L{node.lineno} unreviewed string literal")
        elif isinstance(value, bytes):
            if value in ALLOWED_BYTES_LITERALS or value in HARNESS_VOCABULARY_BYTES:
                continue
            failures.append(f"audit self-check: L{node.lineno} unreviewed bytes literal")
    return failures


def audit_self_check() -> list[str]:
    """Verify the harness itself carries no unsanctioned runtime literals."""
    text = Path(__file__).read_text(encoding="utf-8")
    return _self_check_text(text)


def main() -> int:
    if os.environ.get("SESSEMETRY_AUDIT_NO_YAML_PROBE") == "1":
        # Nested missing-YAML control. The flag suppresses ONLY recursion into
        print("Runtime files scanned (syntax-aware literal inventory):")
        nested_findings = []
        for path in RUNTIME_FILES:
            findings = scan_file(path)
            nested_findings.extend(findings)
            rel = path.relative_to(ROOT)
            print(f"- {rel}: {len(findings)} forbidden/unclassified literal(s)")
            for found_path, line, category, digest in findings:
                where = f"L{line}" if line else "manifest"
                print(f"  {where} {category} sha256:{digest}")
        return 1 if nested_findings else 0
    print("Runtime files scanned (syntax-aware literal inventory):")
    all_findings = []
    for path in RUNTIME_FILES:
        findings = scan_file(path)
        all_findings.extend(findings)
        rel = path.relative_to(ROOT)
        print(f"- {rel}: {len(findings)} forbidden/unclassified literal(s)")
        for found_path, line, category, digest in findings:
            where = f"L{line}" if line else "manifest"
            print(f"  {where} {category} sha256:{digest}")

    print("\nSeeded detection/redaction controls:")
    control_failures = seed_controls()
    if control_failures:
        for failure in control_failures:
            print(f"- FAIL: {failure}")
    else:
        print("- PASS: JS/Python/JSON/YAML seeded cases detected; templates/regex/comments handled; secrets redacted; missing YAML parser fails closed")

    # Nested copy (depth >= 1): never re-run the subprocess-spawning suites.
    _nested = bool(os.environ.get("SESSEMETRY_AUDIT_DEPTH"))

    print("\nTelemetry provenance checks tied to executable candidate evidence:")
    provenance_failures = [] if _nested else provenance_checks()
    print("- NOTE: /summary has no plugin-level authentication; deployment assumes Hermes' local gateway/dashboard trust boundary (README-checked above)")

    print("\nAudit harness self-inventory:")
    self_failures = audit_self_check()
    if self_failures:
        for failure in self_failures[:20]:
            print(f"- FAIL: {failure}")
    else:
        print("- PASS: no unsanctioned literals outside seeded controls")

    failures = all_findings + control_failures + provenance_failures + self_failures
    if failures:
        print(f"\nAUDIT FAIL: {len(failures)} issue(s)")
        return 1
    print("\nAUDIT PASS: no forbidden/unclassified runtime literals; seeded controls pass; provenance checks pass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
