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

**Requirements:** a Hermes build that provides the desktop plugin SDK (`@hermes/plugin-sdk`, `statusBar.right` areas) and plugin dashboard APIs. Verified on Hermes 0.23.x on Windows. On a build without those surfaces the chips do not render and the recorder hook is never called — nothing else breaks.

## What it shows

Three chips, ordered TOOLS · MCP · CTX:

- **TOOLS** — success rate for the focused chat, from a local append-only ledger.
- **MCP** — configured/enabled servers and tool counts with connection state. **Gateway-wide**, not per-session: MCP servers are machine-level, so every chat shows the same figure.
- **CTX** — context used/max, tokens and cost for the focused chat.

TOOLS and CTX follow the focused session. A failed request renders `!` (`TOOLS !`, `MCP !`) with an "unavailable" tooltip and notification, so unavailable never looks like "nothing recorded".

### Cost

Cost is priced from the gateway's own `model.options` rates. There is no bundled price table, so nothing can go stale: when the gateway has no rate for a model, the chip shows `—`.

| Shown | Meaning |
|---|---|
| `$1.25` | an actual charge reported by the gateway (`Actual`) |
| `~$2.40` | an estimate from live published rates (`Estimated`, or `Equivalent` for a `:free` model priced at its base model) |
| `—` | unknown — no charge reported and no live rate available |

The tooltip states the pricing provenance: `live`, `pricing…`, `pricing unavailable`, or `no published rate`. An unknown cost is never shown as `$0.00`.

## Privacy

The ledger records only: timestamp, tool name, status, duration and session id. No arguments, no tool results, no prompt text, and **no error text at all** — a provider error can echo a credential or the prompt, so nothing of it is stored or returned. Everything stays in `<hermes home>/plugin-data/sessemetry/tool_calls.jsonl`.

## Retention

The ledger is trimmed once it passes ~4 MB, down to the newest 19,000 rows (1,000 of headroom under the 20,000-row cap) so the append that triggered the trim cannot immediately re-cross it. The check runs on every append (so short-lived CLI processes cannot grow it unbounded) and a profile-scoped lock file serialises the read-modify-replace across processes. A trim can drop the oldest part of a very long session's history; the TOOLS aggregate covers whatever the ledger still holds.

## Layout

```
plugin.yaml          agent plugin manifest (post_tool_call hook)
__init__.py          ledger recorder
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
