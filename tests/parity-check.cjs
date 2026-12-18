/**
 * Parity check against the plugins Sessemetry replaces.
 *  - TOOLS: chipView is carried over unchanged and must behave identically
 *    (labels differ only by the "|" divider).
 *  - MCP: the chip label is compared against the installed mcp-status-bar for
 *    connected / lazy / disabled / failed / empty fixtures. The one intentional
 *    difference (an unknown tool count renders "?t" instead of 0) is asserted too.
 *  - CTX: NOT compared. The old plugin's CTX chip carried pricing and bundled
 *    rate surfaces that Sessemetry does not have; CTX behaviour is covered by
 *    tests/plugin.test.cjs.
 *
 *
 * Exit status:
 *   0  baselines found and every assertion passed
 *   0  --skip-baselines supplied and self-checks passed
 *   1  a baseline is missing (without --skip-baselines), or any assertion failed
 *
 * Path-portable: the candidate comes from __dirname, baselines from $HERMES_HOME.
 *
 * Run: node tests/parity-check.cjs [--skip-baselines]
 */
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const CANDIDATE = path.resolve(__dirname, '..', 'desktop', 'plugin.js')
const SKIP = process.argv.includes('--skip-baselines')

function hermesHome() {
  const fromEnv = process.env.HERMES_HOME
  if (fromEnv && fs.existsSync(fromEnv)) return fromEnv
  const fallback = process.env.LOCALAPPDATA ? path.join(process.env.LOCALAPPDATA, 'hermes') : null
  return fallback && fs.existsSync(fallback) ? fallback : null
}

function loadPlugin(file, queries = {}) {
  const src = fs.readFileSync(file, 'utf8')
    .replace(/^import .*$/gm, '')
    .replace(/^export default \{/m, 'const plugin = {')
    .replace(/^export function /m, 'function ')
    .replace(/^export const /gm, 'const ')
  const ctx = {
    cn: (...a) => a.join(' '),
    host: { state: {}, request: async () => { throw new Error('no RPC in parity harness') }, notify: () => {} },
    Tip: 'Tip',
    useQuery: opts => ({ data: (queries[opts.queryKey[1]] || {}).data }),
    useValue: () => null,
    jsx: (t, p) => (typeof t === 'function' ? t(p || {}) : { type: t, ...(p || {}) }),
    console,
  }
  ctx.jsxs = ctx.jsx
  vm.createContext(ctx)
  vm.runInContext(src + `
    this.chipView = typeof chipView !== 'undefined' ? chipView : null;
    this.McpChip = typeof McpChip !== 'undefined' ? McpChip : null;`, ctx)
  return ctx
}

let fails = 0
const eq = (label, a, b) => {
  const ok = JSON.stringify(a) === JSON.stringify(b)
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}`)
  if (!ok) {
    fails++
    console.log('  new:', JSON.stringify(a))
    console.log('  old:', JSON.stringify(b))
  }
}

function baselineVersion(file) {
  const manifest = path.join(path.dirname(path.dirname(file)), 'plugin.yaml')
  try {
    const m = fs.readFileSync(manifest, 'utf8').match(/^version:\s*(.+)$/m)
    return m ? m[1].trim() : 'unknown'
  } catch {
    return 'unknown'
  }
}

console.log(`candidate: ${CANDIDATE}`)
const NEW = loadPlugin(CANDIDATE)

if (SKIP) {
  const src = fs.readFileSync(CANDIDATE, 'utf8')
  const checks = [
    ['CTX label keeps the | divider before the percentage', src.includes('` | ${pct}%`')],
    ['hover panel restores live tok/s from fractional throughput',
      src.includes("avg_tps: pickRate(inner && inner.avg_tps, body.tokens_per_s)")],
    ['cost/pricing surface is absent',
      !/resolveLiveRates|estimateCost|costView|fmtCost|toolbarCost|model\.options|live-prices|cost_status|cost_usd|paid_equivalent/.test(src)],
    ['candidate loads chipView and McpChip', typeof NEW.chipView === 'function' && typeof NEW.McpChip === 'function'],
  ]
  for (const [label, ok] of checks) {
    console.log(`${ok ? 'PASS' : 'FAIL'}  ${label}`)
    if (!ok) fails++
  }
  console.log('\n--skip-baselines supplied: self-checks only, no baseline comparison')
  console.log(fails === 0 ? 'PARITY: SELF-CHECKS PASS' : `PARITY: ${fails} FAILURES`)
  process.exit(fails ? 1 : 0)
}

const home = hermesHome()
const base = process.env.SEMMETRY_TOOL_HEALTH_BASELINE || (home ? path.join(home, 'plugins', 'tool-health', 'desktop', 'plugin.js') : null)
const present = Boolean(base && fs.existsSync(base))

if (!present) {
  console.error(
    `\nFAIL  baseline not found: ${base || '(HERMES_HOME unset)'}\n` +
    '      The replaced tool-health plugin must be installed to prove parity.\n' +
    '      Run with --skip-baselines to check only this package.')
  process.exit(1)
}

const OLD = loadPlugin(base)
const RICH = {
  total: 100, ok: 94, avg_ms: 420, by_status: { ok: 94, error: 4, blocked: 2 },
  top_tools: [
    { tool: 'patch', ok: 20, failed: 4 },
    { tool: 'terminal', ok: 50, failed: 9 },
    { tool: 'read_file', ok: 24, failed: 0 },
  ],
}
for (const [name, fx] of [['rich', RICH], ['null', null], ['empty', {}]]) {
  const a = NEW.chipView(fx)
  const b = OLD.chipView(fx)
  eq(`chipView ${name}: pct/total/rows/fails`,
    [a.pct, a.total, a.rows, a.fails], [b.pct, b.total, b.rows, b.fails])
  eq(`chipView ${name}: label (divider-normalised)`,
    a.label.replaceAll(' | ', ' · '), b.label)
}

// --- MCP chip: behavioural comparison against the installed mcp-status-bar ---
const MCP_BASE = process.env.SEMMETRY_MCP_BASELINE || (home ? path.join(home, 'desktop-plugins', 'mcp-status-bar', 'plugin.js') : null)

/** The rendered chip label (the button's text), flattened. */
function chipLabel(plugin, fixture) {
  const loaded = loadPlugin(plugin, { 'mcp-servers': { data: fixture } })
  const tree = loaded.McpChip({})
  const find = node => {
    if (node === null || node === undefined) return null
    if (Array.isArray(node)) { for (const n of node) { const f = find(n); if (f) return f } return null }
    if (typeof node !== 'object') return null
    if (node.type === 'Tip') return find(node.children)
    if (node.type === 'button' || node.children !== undefined) {
      if (typeof node.children === 'string') return node.children
      return find(node.children)
    }
    return null
  }
  return find(tree)
}

if (!MCP_BASE || !fs.existsSync(MCP_BASE)) {
  console.error(`\nFAIL  MCP baseline not found: ${MCP_BASE || '(HERMES_HOME unset)'}`)
  process.exit(1)
}
{
  const fixtures = [
    ['single connected', [{ name: 'ctx', status: 'connected', connected: true, tools: 2 }]],
    ['mixed states', [
      { name: 'a', status: 'connected', connected: true, tools: 2 },
      { name: 'b', status: 'lazy', tools: 5 },
      { name: 'c', status: 'disabled', disabled: true, tools: 0 },
    ]],
    ['failed server', [{ name: 'x', status: 'failed', tools: 1, error: 'boom' }]],
    ['none configured', []],
  ]
  for (const [name, fixture] of fixtures) {
    const a = chipLabel(CANDIDATE, fixture)
    const b = chipLabel(MCP_BASE, fixture)
    eq(`MCP chip ${name}: label matches replaced plugin (divider-normalised)`,
      (a || '').replaceAll(' | ', ' · '), b)
  }
}

// Intentional difference, asserted rather than assumed: an unknown tool count
// renders "?t" where the replaced plugin printed 0.
{
  const fixture = [{ name: 'y', status: 'connecting' }]
  const label = chipLabel(CANDIDATE, fixture) || ''
  eq('MCP chip: unknown tool count renders ?t (intentional improvement)',
    label.includes('?t'), true)
}

console.log(`baselines: tool-health ${baselineVersion(base)} | mcp-status-bar ${baselineVersion(MCP_BASE)}`)
console.log(fails === 0 ? '\nPARITY: ALL PASS' : `\nPARITY: ${fails} FAILURES`)
process.exit(fails ? 1 : 0)
