# Sessemetry

Session telemetry for the Hermes desktop status bar — tool-call success rate, MCP server health, and context/cost, in one install.

## Install

```bash
hermes plugins install rfran059/sessemetry
```

Then:

1. `hermes plugins enable sessemetry` — activates the recorder hook and the dashboard API.
2. **Ctrl+K → "Reload desktop plugins"** — loads the status-bar chips into the running app.

No configuration, no API keys, no services, no bundled data.

Remove with `hermes plugins remove sessemetry`.

### Upgrading on Windows from the old standalone recorder

The old TOOLS recorder kept its ledger in the legacy Hermes home. Sessemetry
reads the new location first and only falls back to the old ledger when an
operator marker authorizes that exact file (it names your Hermes home and the
source ledger identity); otherwise the old history is left untouched. To
cut over:

1. Quiesce in-flight Hermes sessions (the recorder serializes on a lockfile).
2. Back up `<legacy home>\plugin-data\sessemetry\tool_calls.jsonl`.
3. Note its identity `<device>:<inode>` (e.g. `os.stat(path).st_dev` and
   `.st_ino` in Python).
4. Publish `<legacy home>\plugin-data\sessemetry\.upgrade-authorized` with
   two lines: your current Hermes home path, then the identity. To supersede
   an older authorization, publish `.upgrade-authorized.000002` instead of
   editing the old one.
5. Restart the gateway and confirm the TOOLS history in the chip tooltip:
   the recorder copies the old rows, verifies them from disk, and only then
   removes the old ledger and the marker.

If anything fails the old ledger and marker stay in place and the next
append retries; a marker that does not match the file on disk is ignored.

### Replacing the standalone TOOLS / MCP / CTX plugins

Sessemetry owns all three chips. If you already run `tool-health` or
`mcp-status-bar`, disable them after installing so the bar does not show both
sets:

```bash
hermes plugins disable tool-health           # TOOLS chip + recorder hook
hermes plugins remove mcp-status-bar         # MCP + CTX chips (desktop plugin)
```

The recorder starts a **fresh ledger**. A previous `tool-health` history is not
imported — the formats are unrelated, and silently re-labelling old rows would
attribute them to this plugin. Historical success rates therefore begin at zero
for the new ledger; delete the old `plugin-data/tool-health/` directory once you
are happy with the cutover.

Only one `post_tool_call` recorder should be active: `hermes plugins doctor
sessemetry` reports `1 hook(s)`, and disabling `tool-health` removes the other.

**Requirements:** a Hermes build that provides the desktop plugin SDK (`@hermes/plugin-sdk`, `statusBar.right` areas) and plugin dashboard APIs. On a build without those surfaces the chips do not render; the Python recorder loads independently of the desktop half and records whatever tool calls the host emits.

## What it shows

Three chips, ordered TOOLS · MCP · CTX:

- **TOOLS** — success rate for the focused chat, from a local append-only ledger.
- **MCP** — configured/enabled servers and tool counts with connection state. **Gateway-wide**, not per-session: MCP servers are machine-level, so every chat shows the same figure.
- **CTX** — context used/max, tokens and cost for the focused chat.

TOOLS and CTX follow the focused session. A failed request renders `!` (`TOOLS !`, `MCP !`) with an "unavailable" tooltip and notification, so unavailable never looks like "nothing recorded".

### Cost

Cost is priced from the gateway's own `model.options` rates — estimates use whatever rates the gateway currently publishes (refreshed at most once a minute), so there is no bundled price table to go stale in this plugin. When the gateway has no rate for a model, or routing can't be confirmed for the session's provider, the chip shows `—`.

| Shown | Meaning |
|---|---|
| `$1.25` | an actual charge reported by the gateway |
| `$2.40` | an estimate from live published rates |
| `—` | no actual charge or usable estimate available |

The toolbar chip shows only `—` or `$XXX.XX` (two decimals, no prefix or
label); the hover detail may mark an estimate with `~`.

An unknown cost is never shown as `$0.00`.

## Privacy

The ledger records only: timestamp, tool name, status, duration and session id. No arguments, no tool results, no prompt text, and **no error text at all** — a provider error can echo a credential or the prompt, so nothing of it is stored or returned. Everything stays in `<hermes home>/plugin-data/sessemetry/tool_calls.jsonl`.

## Retention

The ledger is trimmed on either independent limit — 20,000 rows or ~4 MB — keeping the newest suffix that fits both budgets (with 1,000 rows / 8 KB of headroom so the triggering append cannot immediately re-cross them). The check runs on every append (so short-lived CLI processes cannot grow it unbounded) and a profile-scoped lock file serialises the read-modify-replace across processes. A trim can drop the oldest part of a very long session's history; the TOOLS aggregate covers whatever the ledger still holds. If the atomic replace fails under contention (for example a concurrent reader on Windows), retention is best-effort for that append — the new row is still recorded and a later append retries the trim. The dashboard `/summary` endpoint has no plugin-level authentication: deployment assumes Hermes' local gateway/dashboard trust boundary. Do not expose that backend beyond the local/trusted gateway surface without adding authentication in front of it.

## Layout

```
plugin.yaml          agent plugin manifest (post_tool_call hook)
__init__.py          ledger recorder
_shared.py           shared home/marker trust helpers
dashboard/
  manifest.json      backend manifest
  plugin_api.py      GET /summary?session=<id>
desktop/
  plugin.js          the three chips
tests/               python (unittest) + node (node:test) + parity harness
```

## Develop

```bash
python tests/test_python.py                    # recorder + API
node --test tests/plugin.test.cjs              # pure logic + rendered chips
node tests/parity-check.cjs                    # TOOLS parity vs tool-health (installed)
node tests/parity-check.cjs --skip-baselines   # candidate self-checks only, no baselines
```

`parity-check.cjs` requires both installed baselines and fails without them
(unless `--skip-baselines`). It compares the TOOLS `chipView` logic carried over
verbatim, and the MCP chip label for connected / lazy / disabled / failed / empty
fixtures against `mcp-status-bar`, asserting the one intentional difference (an
unknown tool count renders `?t` instead of a partial sum). CTX is not
compared: it prices from live gateway rates only, so the replaced plugin's bundled
snapshot is gone by design — CTX behaviour is covered by `tests/plugin.test.cjs`.

MIT licensed.
