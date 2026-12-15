/**
 * Sessemetry desktop tests (node:test).
 *
 * Two layers:
 *  1. PURE logic — rate resolution states, the single estimator, costView, fmtCost.
 *  2. RENDERED chips — the real components are invoked with controlled hook state
 *     and their captured queryFns are executed against a stubbed gateway, so RPC
 *     names, session params, enablement, provenance labels, error states and
 *     rendered text are all asserted.
 *
 * Run: node --test tests/plugin.test.cjs
 */
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')

const PLUGIN = __dirname + '/../desktop/plugin.js'
const SID = 'sess-abcdef'

/**
 * Load plugin.js into a vm.
 * `queries` maps queryKey[1] -> { data, isError, isFetching }.
 * Every useQuery is recorded so tests can run its queryFn.
 */
function load({ queries = {}, requests = {}, sessionId = SID, focusedUsage = null } = {}) {
  const src = fs.readFileSync(PLUGIN, 'utf8')
    .replace(/^import .*$/gm, '')
    .replace(/^export default \{/m, 'const plugin = {')
    .replace(/^export function /m, 'function ')
    .replace(/^export const /gm, 'const ')

  const recorded = []
  const calls = []
  const notifications = []
  const ctx = {
    cn: (...a) => a.join(' '),
    host: {
      state: { focusedSessionId: 'ATOM_SID', focusedUsage: 'ATOM_USAGE' },
      request: async (method, params) => {
        calls.push({ method, params })
        const v = requests[method]
        if (v === undefined) throw new Error('unexpected RPC ' + method)
        return typeof v === 'function' ? v(params) : v
      },
      notify: payload => notifications.push(payload),
    },
    Tip: 'Tip',
    useValue: atom => (atom === 'ATOM_SID' ? sessionId : atom === 'ATOM_USAGE' ? focusedUsage : null),
    useQuery: opts => {
      recorded.push(opts)
      // Full-key lookup when the test supplies one (JSON of the whole
      // queryKey), so cache-isolation regressions — e.g. provider dropping
      // out of the live-prices key — are observable. Falls back to
      // queryKey[1] for the many single-key fixtures.
      const byFullKey = queries[JSON.stringify(opts.queryKey)]
      const e = byFullKey !== undefined ? byFullKey : (queries[opts.queryKey[1]] || {})
      return { data: e.data, isError: e.isError === true, isFetching: e.isFetching === true }
    },
    jsx: (type, props) => (typeof type === 'function' ? type(props || {}) : { type, ...(props || {}) }),
    console,
  }
  ctx.jsxs = ctx.jsx
  vm.createContext(ctx)
  vm.runInContext(src + `
    this.chipView = chipView; this.plugin = plugin;
    this.resolveLiveRates = resolveLiveRates; this.estimateCost = estimateCost;
    this.costView = costView; this.fmtCost = fmtCost; this.glyph = glyph;
    this.normaliseUsage = normaliseUsage; this.counter = counter; this.rate = rate; this.money = money;
    this.ToolHealthChip = ToolHealthChip; this.McpChip = McpChip; this.ContextChip = ContextChip;
    this.TipBody = TipBody; this.Row = Row;`, ctx)
  ctx.__recorded = recorded
  ctx.__calls = calls
  ctx.__notifications = notifications
  return ctx
}

/** Flatten every rendered string in a jsx tree. */
function textOf(node) {
  if (node === null || node === undefined) return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(textOf).join(' ')
  if (typeof node === 'object') return [node.label, node.children, node.title].map(textOf).join(' ')
  return ''
}

/** The chip's own label text (the button's children), excluding tooltip rows. */
function chipLabelOf(node) {
  if (node === null || node === undefined) return ''
  if (Array.isArray(node)) { for (const n of node) { const l = chipLabelOf(n); if (l) return l } return '' }
  if (typeof node !== 'object') return ''
  if (node.type === 'button' || typeof node.children === 'string') {
    if (typeof node.children === 'string' && node.className) return node.children
  }
  return node.children === undefined ? '' : chipLabelOf(node.children)
}

/** Find the props passed to the Tip wrapper (its `label` is the tooltip body). */
function tipPropsOf(node) {
  if (node && typeof node === 'object' && node.type === 'Tip') return node
  if (node && typeof node === 'object' && node.children) return tipPropsOf(node.children)
  return null
}

function findButton(node) {
  if (!node || typeof node !== 'object') return null
  if (node.type === 'button') return node
  if (Array.isArray(node)) {
    for (const child of node) {
      const button = findButton(child)
      if (button) return button
    }
    return null
  }
  return findButton(node.children)
}

function tooltipRowsOf(plugin, node) {
  const tip = tipPropsOf(node)
  assert.ok(tip, 'expected a Tip wrapper')
  const rows = []
  const walk = value => {
    if (Array.isArray(value)) {
      value.forEach(walk)
      return
    }
    if (!value || typeof value !== 'object') return
    if (Array.isArray(value.rows)) {
      for (const row of value.rows) {
        if (Array.isArray(row) && row.length >= 2) rows.push([String(row[0]), String(row[1])])
      }
      return
    }
    // The test jsx() stub executes TipBody/Row immediately, leaving rendered
    // span pairs under the Tip label. Read those actual rendered rows.
    if (Array.isArray(value.children) && value.children.length === 2) {
      const [left, right] = value.children
      if (left && typeof left === 'object' && right && typeof right === 'object' &&
          typeof left.children === 'string' && typeof right.children === 'string') {
        rows.push([left.children, right.children])
      }
    }
    Object.values(value).forEach(walk)
  }
  walk(tip.label)
  return rows
}

function costSuffixOf(label) {
  const marker = ' | '
  const index = label.lastIndexOf(marker)
  assert.ok(index >= 0, `expected a cost suffix in label: ${label}`)
  return label.slice(index + marker.length)
}

function assertExactCostSurface(plugin, expectedCost, forbidden = []) {
  const tree = plugin.ContextChip({})
  const label = chipLabelOf(tree)
  assert.equal(costSuffixOf(label), expectedCost, `chip label cost suffix: ${label}`)
  assert.ok(!costSuffixOf(label).startsWith('~'),
    `toolbar cost must not carry an estimate prefix: ${label}`)

  const costRow = tooltipRowsOf(plugin, tree).find(([name]) => name === 'cost')
  assert.ok(costRow, `expected a tooltip cost row in ${JSON.stringify(tooltipRowsOf(plugin, tree))}`)
  // Tooltip/notification detail surfaces may mark estimates with "~"
  // (fmtCost); strip it for the value comparison on those surfaces only.
  assert.equal(costRow[1].replace(/^~/, ''), expectedCost, 'tooltip cost value must match the toolbar value')

  const button = findButton(tree)
  assert.ok(button && typeof button.onClick === 'function', 'expected the chip click handler')
  const before = plugin.__notifications.length
  button.onClick()
  assert.equal(plugin.__notifications.length, before + 1, 'click must emit one notification')
  const notification = plugin.__notifications[plugin.__notifications.length - 1]
  assert.equal(costSuffixOf(notification.message).replace(/^~/, ''), expectedCost,
    `notification cost value: ${notification.message}`)
  const detailCost = String(notification.detail || '').split('\n')
    .find(line => line.trimStart().startsWith('cost'))
  assert.ok(detailCost, `expected a cost detail row in notification: ${notification.detail}`)
  assert.equal(detailCost.trim().slice('cost'.length).trim().replace(/^~/, ''), expectedCost,
    'notification detail cost value must match exactly')

  const surfaces = `${label}\n${costRow.join(' ')}\n${notification.message}\n${notification.detail || ''}`
  for (const phrase of forbidden) {
    assert.ok(!surfaces.includes(phrase), `forbidden cost provenance text "${phrase}" in: ${surfaces}`)
  }
  return { label, costRow, notification }
}

// Internally consistent: by_status sums to total, and the failures attributed to
// named tools equal total - ok (the plugin rejects impossible aggregates).
const RICH = {
  total: 100, ok: 79, avg_ms: 420,
  by_status: { ok: 79, error: 21 },
  top_tools: [
    { tool: 'read_file', ok: 24, failed: 0 },
    { tool: 'patch', ok: 20, failed: 4 },
    { tool: 'terminal', ok: 50, failed: 9 },
    { tool: 'write_file', ok: 10, failed: 3 },
    { tool: 'execute_code', ok: 8, failed: 2 },
    { tool: 'terminal_check', ok: 3, failed: 2 },
    { tool: 'session_search', ok: 0, failed: 1 },
  ],
}

const catalog = (price, { provider = 'cpa-main', model = 'gpt-6-sol' } = {}) => ({
  model, provider,
  providers: [{ slug: provider, pricing: { [model]: price } }],
})

// ------------------------------------------------------------------ chipView

test('tools: empty ledger shows no percentage', () => {
  const v = load().chipView(null)
  assert.equal(v.label, 'TOOLS —')
  assert.equal(v.pct, null)
  assert.equal(JSON.stringify(v.fails), '[]')
  // Absent data is unknown everywhere — never a fabricated zero row.
  for (const [i] of v.rows.entries()) {
    assert.equal(v.rows[i][1], '—', `row ${i} must be unknown, got ${v.rows[i][1]}`)
  }
  const empty = load().chipView({})
  assert.equal(empty.label, 'TOOLS —')
  for (const [i] of empty.rows.entries()) {
    assert.equal(empty.rows[i][1], '—', `empty row ${i} must be unknown`)
  }
})

test('tools: success rate from by_status, pipe divider in label', () => {
  const v = load().chipView(RICH)
  assert.equal(v.label, 'TOOLS 79% | 100')
  assert.equal(v.rows[1][1], '79%')
})

test('tools: sparse status breakdowns keep known counts', () => {
  const p = load()
  // The backend only includes statuses that occurred: {ok, error, blocked}
  // is complete, so `other` is the known blocked count, not unknown.
  const sparse = p.chipView({ total: 3, ok: 1, by_status: { ok: 1, error: 1, blocked: 1 }, top_tools: [], avg_ms: 10 })
  assert.equal(sparse.rows[2][1], '1')
  assert.equal(sparse.rows[3][1], '1')
  const blockedOnly = p.chipView({ total: 2, ok: 0, by_status: { blocked: 2 }, top_tools: [], avg_ms: 10 })
  assert.equal(blockedOnly.rows[3][1], '2')
  const mixed = p.chipView({ total: 6, ok: 2, by_status: { ok: 2, error: 1, timeout: 2, other: 1 }, top_tools: [], avg_ms: 10 })
  assert.equal(mixed.rows[3][1], '3')
  // No breakdown entries at all: totals still determine `other`, and an
  // EMPTY breakdown object is a complete zero ledger (sum 0 === total 0),
  // so every count renders as a known 0 rather than unknown.
  const totals = p.chipView({ total: 5, ok: 3, by_status: {}, top_tools: [], avg_ms: 10 })
  assert.equal(totals.rows[3][1], '—')
  const emptyLedger = p.chipView({ total: 0, ok: 0, by_status: {}, top_tools: [], avg_ms: 0 })
  assert.equal(emptyLedger.rows[2][1], '0')
  assert.equal(emptyLedger.rows[3][1], '0')
  // All-success and blocked-only sparse breakdowns prove their zeroes.
  const allOk = p.chipView({ total: 3, ok: 3, by_status: { ok: 3 }, top_tools: [], avg_ms: 10 })
  assert.equal(allOk.rows[2][1], '0')
  assert.equal(allOk.rows[3][1], '0')
  const blocked = p.chipView({ total: 2, ok: 0, by_status: { blocked: 2 }, top_tools: [], avg_ms: 10 })
  assert.equal(blocked.rows[2][1], '0')
  assert.equal(blocked.rows[3][1], '2')
})

test('tools: fails sorted desc, capped at 5, zero-failure excluded', () => {
  const v = load().chipView(RICH)
  assert.equal(JSON.stringify(v.fails.map(([t]) => t)),
    JSON.stringify(['terminal', 'patch', 'write_file', 'execute_code', 'terminal_check']))
})

test('tools: absent/invalid fields render unknown, genuine zero renders zero', () => {
  const p = load()
  // Booleans, blanks, nulls, arrays and objects are MISSING — never coerced
  // to a fabricated 0 (Number(null) === 0 would invent a count).
  for (const bad of [null, true, false, '', '   ', [], {}, undefined]) {
    const v = p.chipView({ total: bad, ok: bad, by_status: {}, top_tools: [], avg_ms: bad })
    assert.equal(v.label, 'TOOLS —', `total=${JSON.stringify(bad)}`)
    assert.equal(v.pct, null, `total=${JSON.stringify(bad)}`)
    assert.equal(v.rows[0][1], '—', `calls row for total=${JSON.stringify(bad)}`)
    assert.equal(v.rows[2][1], '—', `errors row for by_status=${JSON.stringify(bad)}`)
    assert.equal(v.rows[4][1], '—', `avg row for avg_ms=${JSON.stringify(bad)}`)
  }
  // Genuine numeric zero is data: an empty ledger shows 0 calls, and a
  // boolean true must not become a count of 1.
  const zero = p.chipView({ total: 0, ok: 0, by_status: { ok: 0, error: 0 }, top_tools: [], avg_ms: 0 })
  assert.equal(zero.rows[0][1], '0')
  assert.equal(zero.rows[2][1], '0')
  const one = p.chipView({ total: true, ok: 1, by_status: {}, top_tools: [] })
  assert.equal(one.label, 'TOOLS —')
  // Mixed validity: a positive total with a missing/invalid ok must never
  // render a percentage interpolated from null/NaN.
  for (const badOk of [null, undefined, true, '', '  ', [], {}, NaN]) {
    const v = p.chipView({ total: 10, ok: badOk, by_status: {}, top_tools: [] })
    assert.equal(v.pct, null, `ok=${JSON.stringify(badOk)}`)
    assert.equal(v.label, 'TOOLS —', `ok=${JSON.stringify(badOk)}`)
    assert.equal(v.rows[1][1], '—', `success row for ok=${JSON.stringify(badOk)}`)
    assert.ok(!JSON.stringify(v).includes('NaN'), `no NaN text for ok=${JSON.stringify(badOk)}`)
    assert.ok(!JSON.stringify(v).includes('null%'), `no null% text for ok=${JSON.stringify(badOk)}`)
  }
  // Genuine percentage still renders.
  const mixed = p.chipView({ total: 10, ok: 7, by_status: {}, top_tools: [] })
  assert.equal(mixed.pct, 70)
  assert.equal(mixed.label, 'TOOLS 70% | 10')
  assert.equal(mixed.rows[1][1], '70%')
})

test('mcp glyphs cover all statuses plus fallback dot', () => {
  const g = load().glyph
  assert.equal(g('connected'), '●')
  assert.equal(g('lazy'), '◐')
  assert.equal(g('connecting'), '◌')
  assert.equal(g('disabled'), '○')
  assert.equal(g('failed'), '!')
  assert.equal(g('whatever'), '·')
})

// ------------------------------------------------------- live rate resolution

test('active provider wins; a missing price there is MISSING, never borrowed', () => {
  const p = load()
  const activeHasIt = p.resolveLiveRates(catalog({ input: '$9.00', output: '$9.00' }), 'gpt-6-sol', 'cpa-main')
  assert.equal(activeHasIt.state, 'ok')
  assert.equal(activeHasIt.rates.input, '$9.00')

  // Active provider (cpa-main) does not price the model, but another does.
  const borrowed = p.resolveLiveRates({
    provider: 'cpa-main',
    providers: [
      { slug: 'cpa-main', pricing: {} },
      { slug: 'other', pricing: { 'gpt-6-sol': { input: '$1.00', output: '$1.00' } } },
    ],
  }, 'gpt-6-sol', 'cpa-main')
  assert.equal(borrowed.state, 'missing', 'must not borrow an inactive provider rate')
  assert.equal(borrowed.rates, null)
})

test('provider confirmation is required: omitted provider never guesses', () => {
  const p = load()
  // No provider in usage: unverified even when the catalog has one matching row.
  const unconfirmed = p.resolveLiveRates({
    providers: [{ slug: 'a', pricing: { m1: { input: '$1.00', output: '$1.00' } } }],
  }, 'm1')
  assert.equal(unconfirmed.state, 'unverified')
  assert.equal(unconfirmed.rates, null)
  // Confirmed provider: positive case preserved.
  const confirmed = p.resolveLiveRates({
    provider: 'a',
    providers: [{ slug: 'a', pricing: { m1: { input: '$1.00', output: '$1.00' } } }],
  }, 'm1', 'a')
  assert.equal(confirmed.state, 'ok')
  const none = p.resolveLiveRates({ providers: [] }, 'm1')
  assert.equal(none.state, 'unverified', 'no provider named: never a guess')
})

// ------------------------------------------------------------- the estimator

test('estimator prices from live rates', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
    cache_read: 0, cache_write: 0 }
  const out = p.estimateCost(usage, catalog({ input: '$5.00', output: '$25.00', cache: '$0.50' }))
  assert.ok(Math.abs(out.amount - 5) < 0.01, `amount=${out.amount}`)
  assert.equal(out.kind, 'published')
})

test('estimator never invents a figure without live pricing', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
    cache_read: 0, cache_write: 0 }
  assert.equal(p.estimateCost(usage, null), null)
  assert.equal(p.estimateCost(usage, { providers: [] }), null)
})

test('free tier uses its paid equivalent; a free tier without one is unknown', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol:free', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
    cache_read: 0, cache_write: 0 }
  const equiv = p.estimateCost(usage, catalog(
    { free: true, paid_equivalent: { input: '$3.00', output: '$9.00', cache: '$0.30' } },
    { model: 'gpt-6-sol:free' }))
  assert.equal(equiv.kind, 'paid-equivalent')
  assert.ok(Math.abs(equiv.amount - 3) < 0.01)

  const bare = p.estimateCost(usage, catalog({ free: true }, { model: 'gpt-6-sol:free' }))
  assert.equal(bare, null)
})

test('live session capture renders the dash, never a fabricated estimate', () => {
  // Real session.stats row (state.db, sanitized) + the real catalog row for
  // the same model id under its REAL provider slug (commandcode) recorded
  // in tests/host-evidence.json without relabeling. The routed provider
  // (cpa-main) has no confirmed rate in this capture, so the candidate
  // must show a dash for BOTH the real pairing and a mismatched one --
  // never a number it cannot justify.
  const p = load()
  const evidence = JSON.parse(fs.readFileSync(__dirname + '/host-evidence.json', 'utf8'))
  const cap = evidence.live_rpc_capture
  assert.ok(cap, 'recorded live capture must exist')
  const usage = p.normaliseUsage(cap.session_stats_reply)
  assert.ok(usage, 'the real stats reply must normalise')
  assert.ok(usage.input > 0 && usage.cache_read > 0,
    'the real reply must carry explicit input and cache-read counters')
  assert.equal(usage.model, cap.session_stats_reply.model)
  assert.equal(usage.provider, cap.session_stats_reply.provider)
  assert.notEqual(cap.model_options_reply.provider, usage.provider,
    'the capture is honest about the unconfirmed provider')
  assert.equal(p.estimateCost(usage, cap.model_options_reply), null,
    'unconfirmed routing must dash')
  assert.equal(p.estimateCost(usage, { ...cap.model_options_reply, provider: 'other-router' }), null,
    'mismatched routing must dash')
  const view = p.costView(usage, usage.cost_usd, null)
  assert.equal(p.toolbarCost(view), '—', 'the toolbar shows only the dash')
})

test('a non-per-million unit refuses instead of silently mispricing', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
    cache_read: 0, cache_write: 0 }
  const perK = p.estimateCost(usage, catalog(
    { input: '$3.00', output: '$9.00', cache: '$0.30', unit: 'per_1k_tokens' }))
  assert.equal(perK, null)
  const perM = p.estimateCost(usage, catalog(
    { input: '$3.00', output: '$9.00', cache: '$0.30', unit: 'per_million_tokens' }))
  assert.ok(Math.abs(perM.amount - 3) < 0.01, `amount=${perM.amount}`)
})

test('unit guard rejects prefix/suffix collisions and conflicting declarations', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
    cache_read: 0, cache_write: 0 }
  // Substring lookalikes must not satisfy an exact allowlist.
  assert.equal(p.estimateCost(usage, catalog(
    { input: '$3.00', output: '$9.00', cache: '$0.30', unit: 'per_1minute' })), null)
  assert.equal(p.estimateCost(usage, catalog(
    { input: '$3.00', output: '$9.00', cache: '$0.30', unit: 'per_million_requests' })), null)
  // Conflicting declarations across the fields the entry draws from refuse.
  assert.equal(p.estimateCost(usage, catalog(
    { input: '$3.00', output: '$9.00', cache: '$0.30',
      units: 'per_million_tokens', pricing_unit: 'per_1m_tokens' })), null)
  // A bad unit hiding on the paid-equivalent side refuses too.
  const freeUsage = { ...usage, model: 'gpt-6-sol:free' }
  assert.equal(p.estimateCost(freeUsage, catalog(
    { free: true, unit: 'per_million_tokens',
      paid_equivalent: { input: '$3.00', output: '$9.00', cache: '$0.30', unit: 'per_1k_tokens' } },
    { model: 'gpt-6-sol:free' })), null)
  // Consistent declarations on both tiers still price.
  const ok = p.estimateCost(freeUsage, catalog(
    { free: true, unit: 'per_million_tokens',
      paid_equivalent: { input: '$3.00', output: '$9.00', cache: '$0.30', unit: 'per_million_tokens' } },
    { model: 'gpt-6-sol:free' }))
  assert.ok(ok && Math.abs(ok.amount - 3) < 0.01, `amount=${ok && ok.amount}`)
})

test('unitless catalog rows price per-million (gateway contract fixture)', () => {
  // Producer evidence: tests/producer-trace.json, captured 2026-12-14 by
  // executing the pinned core's _normalize_token_rates +
  // _format_price_per_mtok (Hermes v1.0.3, 0d1146454c1f) for three
  // spellings of the same $3/$15-per-MTok quote. This test reads that
  // artifact, asserts every spelling emits $3.00/$15.00, then prices the
  // emitted rows through the candidate: 2M input @ $3.00 + 1M output @
  // $15.00 = $21.00, computed independently of the implementation.
  const fs = require('node:fs')
  const path = require('node:path')
  const trace = JSON.parse(fs.readFileSync(
    path.join(__dirname, 'producer-trace.json'), 'utf8'))
  assert.equal(trace.revision, '0d1146454c1f98757ec420f14ab480c29dc8367e')
  // Evidence scope is part of the contract: the artifact establishes ONLY
  // the three recorded normalization cases. Top-level keys are asserted so
  // no unrecorded claim (catalog inventory, upstream tests) can drift in.
  assert.deepEqual(Object.keys(trace).sort(),
    ['cases', 'evidence_scope', 'producer', 'recorded', 'revision', 'version'])
  assert.ok(trace.evidence_scope.includes('three recorded cases'))
  assert.deepEqual(trace.cases.map(c => c.spelling),
    ['explicit per-million', 'explicit per-1K', 'unitless'])
  for (const c of trace.cases) {
    // The recorded quote, its declared unit, and the normalized per-token
    // values are part of the contract: assert them, not just the labels.
    assert.deepEqual(Object.keys(c).sort(),
      ['emitted', 'input', 'normalized', 'spelling', 'unit'])
    assert.deepEqual(c.emitted, { prompt: '$3.00', completion: '$15.00' },
      `${c.spelling} must publish $3.00/$15.00`)
    assert.equal(Number(c.normalized.prompt), 3e-6,
      `${c.spelling} normalized prompt must be 3e-6`)
    // The per-1K completion carries the producer's real float artifact
    // (1.4999999999999999e-05); assert the recorded value exactly rather
    // than rounding it away.
    const expectedCompletion = c.spelling === 'explicit per-1K' ? 1.4999999999999999e-5 : 1.5e-5
    assert.equal(Number(c.normalized.completion), expectedCompletion,
      `${c.spelling} normalized completion mismatch`)
  }
  assert.deepEqual(trace.cases.map(c => c.input), [
    { prompt: '3.0', completion: '15.0' },
    { prompt: '0.003', completion: '0.015' },
    { prompt: '3.0', completion: '15.0' },
  ])
  assert.deepEqual(trace.cases.map(c => c.unit),
    ['per_1m_tokens', 'per_1k_tokens', null])
  const emitted = trace.cases[2].emitted
  const p = load()
  const emittedRow = { cache: '$0.30', free: false, input: emitted.prompt, output: emitted.completion }
  const usage = { model: 'm', provider: 'cpa-main', cost_status: 'unknown', input: 2_000_000, output: 1_000_000,
    cache_read: 0, cache_write: 0 }
  const out = p.estimateCost(usage, { provider: 'cpa-main', providers: [{ slug: 'cpa-main', pricing: { m: emittedRow } }] })
  assert.ok(out && out.amount === 21, `amount=${out && out.amount}`)
  assert.equal(p.fmtCost(p.costView(usage, null, out)), '~$21.00')
  // Paid-equivalent tier on the same emitted contract.
  const freeRow = { free: true, input: '$0.00', output: '$0.00',
    paid_equivalent: { input: emitted.prompt, output: emitted.completion, cache: '$0.30' } }
  const freeOut = p.estimateCost({ ...usage, model: 'm:free' },
    { provider: 'cpa-main', providers: [{ slug: 'cpa-main', pricing: { 'm:free': freeRow } }] })
  assert.ok(freeOut && freeOut.amount === 21 && freeOut.kind === 'paid-equivalent',
    `paid-equivalent amount=${freeOut && freeOut.amount} kind=${freeOut && freeOut.kind}`)
  assert.equal(p.fmtCost(p.costView({ ...usage, model: 'm:free' }, null, freeOut)), '~$21.00')
})

test('unit guard rejects empty or non-string declarations (presence, not truthiness)', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
    cache_read: 0, cache_write: 0 }
  const base = { input: '$3.00', output: '$9.00', cache: '$0.30' }
  assert.equal(p.estimateCost(usage, catalog({ ...base, unit: '' })), null)
  assert.equal(p.estimateCost(usage, catalog({ ...base, unit: '  ' })), null)
  assert.equal(p.estimateCost(usage, catalog({ ...base, unit: 1000000 })), null)
  assert.equal(p.estimateCost(usage, catalog({ ...base, unit: null })), null)
  // An empty declaration beside a supported one still refuses.
  assert.equal(p.estimateCost(usage, catalog(
    { ...base, unit: 'per_million_tokens', pricing_unit: '' })), null)
  // Genuinely absent fields keep the verified unitless path.
  assert.ok(p.estimateCost(usage, catalog({ ...base })) !== null)
})

test('cache writes need a live write rate (no implicit bundled fallback)', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 0, output: 0,
    cache_read: 0, cache_write: 1_000_000 }
  assert.equal(p.estimateCost(usage, catalog({ input: '$2.00', output: '$10.00', cache: '$0.20' })), null)
  const priced = p.estimateCost(usage, catalog(
    { input: '$2.00', output: '$10.00', cache: '$0.20', write: '$4.00' }))
  assert.ok(Math.abs(priced.amount - 4) < 0.01, `write=${priced.amount}`)
})

test('cache-hit percentage without a read count refuses (no undercount)', () => {
  const p = load()
  assert.equal(p.estimateCost(
    { model: 'gpt-6-sol', cost_status: 'unknown', input: 1000, output: 100,
      cache_read: null, cache_hit_pct: 40, cache_write: 0 },
    catalog({ input: '$2.00', output: '$10.00', cache: '$1.00' })), null)
})

test('an actual charge is never re-estimated', () => {
  const p = load()
  assert.equal(p.estimateCost(
    { model: 'gpt-6-sol', cost_status: 'actual', cost_usd: 1, input: 10, output: 1,
      cache_read: 0, cache_write: 0 },
    catalog({ input: '$2.00', output: '$10.00', cache: '$1.00' })), null)
})

// ---------------------------------------------------------------- cost display

test('costView: only an actual status yields a charge; unknown keeps a null amount', () => {
  const p = load()
  assert.equal(JSON.stringify(p.costView({ cost_status: 'actual' }, 1.5, null)),
    JSON.stringify({ amount: 1.5, approximate: false }))
  assert.equal(p.costView({ cost_status: 'included' }, 0, { amount: 2, kind: 'paid-equivalent' }).amount, 2)
  assert.equal(p.costView({ cost_status: 'unknown' }, 0, { amount: 2, kind: 'published' }).amount, 2)
  const unknown = p.costView({ cost_status: 'unknown' }, 0, null)
  assert.equal(unknown.amount, null, 'a reported 0 with unknown status is not a charge')
})

test('fmtCost: em dash when unavailable, $0.00 only for a real zero', () => {
  const p = load()
  assert.equal(p.fmtCost({ amount: null, approximate: false }), '—')
  assert.equal(p.fmtCost({ amount: 0, approximate: false }), '$0.00')
  assert.equal(p.fmtCost({ amount: 2, approximate: true }), '~$2.00')
})

// -------------------------------------------------------------- rendered chips

const ctxUsage = (over = {}) => ({
  model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 1_000_000, output: 0,
  cache_read: 0, cache_write: 0, context_used: 50_000, context_max: 200_000,
  context_percent: 25, total: 1_000_000, ...over,
})

test('CTX: unknown cost renders an em dash, never $0.00', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage({ model: 'mystery' }) } } } })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('—'), text)
  assert.ok(!text.includes('$0.00'), text)
})

test('CTX: unknown status with a reported 0 does not render $0.00', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage({ cost_usd: 0 }) } } } })
  const text = textOf(p.ContextChip({}))
  assert.ok(!text.includes('$0.00'), text)
  assert.ok(text.includes('cost') && text.includes('| —'), text)
  assert.ok(!text.includes('Unknown'), text)
})

test('CTX: a real charge renders money with no tilde or provenance label', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage({ cost_status: 'actual', cost_usd: 1.25 }) } } } })
  assertExactCostSurface(p, '$1.25', ['Actual', 'Estimated', 'Equivalent', 'live', '(Unknown)'])
})

test('CTX: included usage with a reported zero still requests live pricing (A1 regression)', () => {
  const p = load({
    queries: {
      usage: { data: { usage: ctxUsage({ cost_status: 'included', cost_usd: 0 }) } },
      'live-prices': { data: catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' }) },
    },
  })
  p.ContextChip({})
  const pricing = p.__recorded.find(q => q.queryKey[1] === 'live-prices')
  assert.ok(pricing, 'pricing query must exist')
  assert.equal(pricing.enabled, true, 'included usage must still ask the gateway')
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('$3.00'), `expected live rate, got: ${text}`)
  assert.ok(!text.includes('(Unknown)'), text)
})

test('CTX: actual charge does not trigger a pricing request', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage({ cost_status: 'actual', cost_usd: 2 }) } } } })
  p.ContextChip({})
  const pricing = p.__recorded.find(q => q.queryKey[1] === 'live-prices')
  assert.equal(pricing.enabled, false)
})

test('CTX: cost shows only money or — on chip, tooltip, and notification', () => {
  const forbidden = ['Actual', 'Estimated', 'Equivalent', 'live', 'pricing', 'provider unverified', 'no published rate']

  const actual = load({
    queries: { usage: { data: { usage: ctxUsage({ cost_status: 'actual', cost_usd: 1.25 }) } } },
  })
  assertExactCostSurface(actual, '$1.25', forbidden)

  const estimated = load({
    queries: {
      usage: { data: { usage: ctxUsage() } },
      'live-prices': { data: catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' }) },
    },
  })
  assertExactCostSurface(estimated, '$3.00', forbidden)

  const paidEquivalent = load({
    queries: {
      usage: { data: { usage: ctxUsage({ model: 'gpt-6-sol:free', provider: 'cpa-main' }) } },
      'live-prices': { data: catalog(
        { free: true, paid_equivalent: { input: '$3.00', output: '$12.00', cache: '$0.30' } },
        { model: 'gpt-6-sol:free' }) },
    },
  })
  assertExactCostSurface(paidEquivalent, '$3.00', forbidden)

  const pending = load({
    queries: { usage: { data: { usage: ctxUsage() } }, 'live-prices': { isFetching: true } },
  })
  assertExactCostSurface(pending, '—', forbidden)

  const failed = load({
    queries: { usage: { data: { usage: ctxUsage() } }, 'live-prices': { isError: true } },
  })
  assertExactCostSurface(failed, '—', forbidden)

  const routingMismatch = load({
    queries: {
      usage: { data: { usage: ctxUsage({ cost_status: 'unknown', provider: 'cpa-main' }) } },
      'live-prices': { data: { ...catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' }),
        provider: 'other-pool' } },
    },
  })
  assertExactCostSurface(routingMismatch, '—', forbidden)

  const unavailableRate = load({
    queries: { usage: { data: { usage: ctxUsage() } }, 'live-prices': { data: { providers: [] } } },
  })
  assertExactCostSurface(unavailableRate, '—', forbidden)

  // Overflow totality with genuinely finite operands. The rate is a valid
  // decimal-dollar quote ($1 followed by 303 zeros = 1e303) that the
  // plugin's OWN parser accepts as finite; the overflow happens only in
  // the weighted sum (1e6 tokens × 1e303). estimateCost itself must refuse
  // (null), and every rendered surface must read Unknown.
  const finiteHugeRate = '$1' + '0'.repeat(303)
  const probe = load()
  const parsed = probe.rate(finiteHugeRate)
  assert.ok(Number.isFinite(parsed),
    'fixture premise: the plugin rate parser must accept the quote as finite')
  assert.equal(1_000_000 * parsed, Infinity,
    'fixture premise: the unscaled weighted product must overflow')
  const overflowUsage = ctxUsage()
  const overflowCatalog = catalog({ input: finiteHugeRate, output: '$1.00', cache: '$0.30' })
  assert.equal(probe.estimateCost(overflowUsage, overflowCatalog), null,
    'estimateCost must refuse a weighted sum that overflows to Infinity')
  const overflow = load({
    queries: {
      usage: { data: { usage: overflowUsage } },
      'live-prices': { data: overflowCatalog },
    },
  })
  assertExactCostSurface(overflow, '—', forbidden)
  // Exponential-notation boundary: a finite 1e21 amount cannot render in
  // fixed-decimal money form. Both paths refuse — an actual charge of 1e21
  // and an estimate whose amount is exactly 1e21 (1e6 tokens at a
  // $1e21/MTok rate: 1e6 × 1e21 / 1e6).
  const expActual = load({
    queries: {
      usage: { data: { usage: ctxUsage({ cost_status: 'actual', cost_usd: 1e21 }) } },
      'live-prices': { data: catalog({ input: '$1.00', output: '$1.00', cache: '$0.30' }) },
    },
  })
  assertExactCostSurface(expActual, '—', forbidden)
  const expRate = '$1' + '0'.repeat(21)
  assert.equal(probe.rate(expRate), 1e21, 'fixture premise: rate parses to exactly 1e21')
  const expUsage = ctxUsage()
  const expCatalog = catalog({ input: expRate, output: '$1.00', cache: '$0.30' })
  assert.equal(1_000_000 * probe.rate(expRate) / 1_000_000, 1e21,
    'fixture premise: the estimated amount is exactly 1e21')
  assert.equal(probe.estimateCost(expUsage, expCatalog), null,
    'estimateCost must refuse an amount that is not fixed-decimal renderable')
  const expEstimate = load({
    queries: {
      usage: { data: { usage: expUsage } },
      'live-prices': { data: expCatalog },
    },
  })
  assertExactCostSurface(expEstimate, '—', forbidden)
})

test('CTX: query uses session.stats with the focused session id', async () => {
  const usage = ctxUsage({ cost_status: 'actual', cost_usd: 1 })
  const p = load({ queries: { usage: { data: { usage } } }, requests: { 'session.stats': { usage } } })
  p.ContextChip({})
  const q = p.__recorded.find(x => x.queryKey[1] === 'usage')
  assert.equal(q.queryKey[2], SID)
  await q.queryFn()
  assert.equal(p.__calls[0].method, 'session.stats')
  assert.equal(p.__calls[0].params.session_id, SID)
})

test('CTX: falls back to session.usage only for an unsupported method', async () => {
  const usage = ctxUsage()
  const p = load({
    queries: { usage: { data: { usage } } },
    requests: {
      'session.stats': () => { const e = new Error('unknown method'); e.code = -32601; throw e },
      'session.usage': { usage },
    },
  })
  p.ContextChip({})
  const q = p.__recorded.find(x => x.queryKey[1] === 'usage')
  const result = await q.queryFn()
  assert.ok(result, 'fallback result expected')
  assert.equal(p.__calls.map(c => c.method).join(','), 'session.stats,session.usage')
})

test('CTX: a genuine stats failure propagates instead of reading as empty', async () => {
  const p = load({
    queries: { usage: { data: { usage: ctxUsage() } } },
    requests: { 'session.stats': () => { throw new Error('gateway down') } },
  })
  p.ContextChip({})
  const q = p.__recorded.find(x => x.queryKey[1] === 'usage')
  await assert.rejects(() => q.queryFn(), /gateway down/)
})

test('CTX: flat payload variants are normalised (cost, prompt, cache hit)', () => {
  const p = load({
    queries: {
      usage: { data: { model: 'gpt-6-sol', cost_status: 'actual', cost_usd: 0.5,
        input_tokens: 10, output_tokens: 2, prompt_tokens: 20, cache_hit_pct: 33,
        context_used: 5, context_max: 10, total_tokens: 12 } },
    },
  })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('$0.50'), text)
  assert.ok(text.includes('33%'), text)
})

test('MCP: unavailable is stated in the label, tooltip and notification', () => {
  const p = load({ queries: { 'mcp-servers': { isError: true } } })
  const chip = p.McpChip({})
  assert.ok(textOf(chip).includes('MCP !'))
  assert.ok(textOf(tipPropsOf(chip).label).includes('unavailable'))
  chip.children.props ? null : null
  const button = tipPropsOf(chip) || chip
  // click handler must warn, not claim zero servers
  const clickable = (function find(node) {
    if (!node || typeof node !== 'object') return null
    if (node.onClick) return node
    return find(node.children)
  })(chip)
  assert.ok(clickable, 'chip must be clickable')
  clickable.onClick()
  assert.equal(p.__notifications.length, 1)
  assert.equal(p.__notifications[0].kind, 'warning')
  assert.ok(/unavailable/i.test(p.__notifications[0].message))
})

test('MCP: successful render shows counts with pipe dividers', () => {
  const p = load({ queries: { 'mcp-servers': { data: [{ name: 'ctx', status: 'connected', tools: 2 }] } } })
  const text = textOf(p.McpChip({}))
  assert.ok(text.includes('MCP 1/1'), text)
  assert.ok(text.includes('| 2t'), text)
})

test('MCP: malformed reply is a failure, not an empty list', async () => {
  const p = load({ queries: { 'mcp-servers': { data: [] } }, requests: { 'mcp.servers.status': { nope: 1 } } })
  p.McpChip({})
  const q = p.__recorded.find(x => x.queryKey[1] === 'mcp-servers')
  await assert.rejects(() => q.queryFn(), /malformed/)
})

test('TOOLS: unavailable is stated in the label, tooltip and notification', () => {
  const p = load({ queries: { summary: { isError: true } } })
  const chip = p.ToolHealthChip({})
  assert.ok(textOf(chip).includes('TOOLS !'))
  assert.ok(textOf(tipPropsOf(chip).label).includes('unavailable'))
  const clickable = (function find(node) {
    if (!node || typeof node !== 'object') return null
    if (node.onClick) return node
    return find(node.children)
  })(chip)
  clickable.onClick()
  assert.equal(p.__notifications[0].kind, 'warning')
  assert.ok(/unavailable/i.test(p.__notifications[0].message))
})

test('TOOLS: REST path carries the encoded session id', async () => {
  const p = load({ queries: { summary: { data: RICH } } })
  const restCalls = []
  p.plugin.register({
    register: () => {},
    rest: async (path, opts) => { restCalls.push({ path, opts }); return RICH },
  })
  p.ToolHealthChip({})
  const q = p.__recorded.find(x => x.queryKey[1] === 'summary')
  assert.equal(q.queryKey[2], SID)
  assert.equal(q.enabled, true)
  await q.queryFn()
  assert.equal(restCalls[0].path, `/summary?session=${encodeURIComponent(SID)}`)
})

test('an absent active provider is MISSING, not another provider\'s rates', () => {
  const p = load()
  // catalog names provider A, but only B exists and prices the model.
  const out = p.resolveLiveRates({
    provider: 'A',
    providers: [{ slug: 'B', pricing: { 'gpt-6-sol': { input: '$1.00', output: '$1.00' } } }],
  }, 'gpt-6-sol', 'A')
  assert.equal(out.state, 'missing')
  assert.equal(out.rates, null)

  // active row present but pricing explicitly null
  const nullPricing = p.resolveLiveRates({
    provider: 'A',
    providers: [
      { slug: 'A', pricing: null },
      { slug: 'B', pricing: { 'gpt-6-sol': { input: '$1.00', output: '$1.00' } } },
    ],
  }, 'gpt-6-sol', 'A')
  assert.equal(nullPricing.state, 'missing')
})

test('paid-equivalent must not borrow the free tier\'s write rate', () => {
  const p = load()
  const usage = { model: 'gpt-6-sol:free', provider: 'A', cost_status: 'unknown', input: 0, output: 0,
    cache_read: 0, cache_write: 1_000_000 }
  const out = p.estimateCost(usage, catalog({
    free: true,
    write: '$0.10',                                     // outer free-tier write rate
    paid_equivalent: { input: '$3.00', output: '$9.00', cache: '$0.30' },  // no write rate
  }, { model: 'gpt-6-sol:free' }))
  assert.equal(out, null, 'an unpriced paid-equivalent write component must refuse')
})

test('cost status and amount come from one level (no mixed pairing)', () => {
  const p = load({
    queries: {
      usage: { data: {
        model: 'gpt-6-sol',
        session_estimated_cost_usd: 0,                  // top-level estimate
        usage: { cost_status: 'actual', cost_usd: 1.25,   // authoritative nested charge
          input: 10, output: 1, context_used: 5, context_max: 10, total: 11 },
      } },
    },
  })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('$1.25'), `nested actual charge must win: ${text}`)
  assert.ok(!text.includes('$0.00'), text)
  assert.ok(!text.includes('Actual'), text)
  assert.ok(!text.includes('(Unknown)'), text)
})

test('a failed pricing refetch suppresses the cached estimate', () => {
  const p = load({
    queries: {
      usage: { data: { usage: ctxUsage() } },
      'live-prices': { data: catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' }), isError: true },
    },
  })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('—'), text)
  assert.ok(!text.includes('$3.00'), `stale estimate must not render: ${text}`)
})

test('malformed envelopes are rejected, not rendered as empty', async () => {
  const p = load({ queries: { 'mcp-servers': { data: [] }, usage: { data: {} } } })
  p.McpChip({})
  let q = p.__recorded.find(x => x.queryKey[1] === 'mcp-servers')
  p.__calls.length = 0
  // {servers:[{}]} has no usable entry
  const malformedMcp = load({ queries: { 'mcp-servers': { data: [] } },
    requests: { 'mcp.servers.status': { servers: [{}] } } })
  malformedMcp.McpChip({})
  await assert.rejects(
    () => malformedMcp.__recorded.find(x => x.queryKey[1] === 'mcp-servers').queryFn(),
    /malformed server entry/)

  const emptyStats = load({ queries: { usage: { data: {} } },
    requests: { 'session.stats': {} } })
  emptyStats.ContextChip({})
  await assert.rejects(
    () => emptyStats.__recorded.find(x => x.queryKey[1] === 'usage').queryFn(),
    /malformed session usage/)

  const badPrices = load({ queries: { usage: { data: { usage: ctxUsage() } } },
    requests: { 'model.options': { model: 'x' } } })
  badPrices.ContextChip({})
  await assert.rejects(
    () => badPrices.__recorded.find(x => x.queryKey[1] === 'live-prices').queryFn(),
    /malformed model.options/)
})

test('TOOLS rejects malformed, wrong-session and inconsistent bodies', async () => {
  const cases = [
    [{ error: 'boom' }, /malformed \/summary reply/],
    [{ ...RICH, session: 'someone-else' }, /another session/],
    [{ total: 5 }, /malformed \/summary reply/],                    // no ok count
    [{ total: 5, ok: 9 }, /inconsistent \/summary counts/],          // ok > total
    [{ total: 5, ok: 2, avg_ms: -1 }, /malformed \/summary duration/],
  ]
  for (const [body, pattern] of cases) {
    const p = load({ queries: { summary: { data: RICH } } })
    p.plugin.register({ register: () => {}, rest: async () => body })
    p.ToolHealthChip({})
    const q = p.__recorded.find(x => x.queryKey[1] === 'summary')
    await assert.rejects(() => q.queryFn(), pattern, JSON.stringify(body))
  }
  // A consistent body is accepted.
  const ok = load({ queries: { summary: { data: RICH } } })
  ok.plugin.register({ register: () => {}, rest: async () => ({ ...RICH, session: SID }) })
  ok.ToolHealthChip({})
  const accepted = await ok.__recorded.find(x => x.queryKey[1] === 'summary').queryFn()
  assert.equal(accepted.total, 100)
})

test('CTX: a failed usage refetch renders unavailable, not stale numbers', () => {
  const p = load({
    queries: { usage: { data: { usage: ctxUsage({ cost_status: 'actual', cost_usd: 5 }) }, isError: true } },
  })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('CTX !'), text)
  assert.ok(!text.includes('$5.00'), 'cached numbers must not be presented as current')
})

test('CTX rejects a reply that names another session', async () => {
  const p = load({ queries: { usage: { data: {} } },
    requests: { 'session.stats': { session_id: 'other-chat', input: 5, total: 5 } } })
  p.ContextChip({})
  await assert.rejects(
    () => p.__recorded.find(x => x.queryKey[1] === 'usage').queryFn(), /another session/)
})

test('CTX: nested token aliases normalise instead of rendering zero', () => {
  const p = load({ queries: { usage: { data: {
    usage: { input_tokens: 10, output_tokens: 2, total_tokens: 12 },
  } } } })
  const u = p.normaliseUsage({ usage: { input_tokens: 10, output_tokens: 2, total_tokens: 12 } })
  assert.equal(u.input, 10)
  assert.equal(u.output, 2)
  assert.equal(u.total, 12)
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('12 tok'), `expected the total to render: ${text}`)
})

test('CTX: booleans, blanks and nulls are missing, not zero', () => {
  const p = load()
  const u = p.normaliseUsage({
    session_cost_status: 'actual',
    session_estimated_cost_usd: false,
    input_tokens: '   ',
    output_tokens: 5,
    total_tokens: 5,
  })
  assert.equal(u.cost_usd, null, 'a boolean is not a charge')
  assert.equal(u.input, null, 'a blank string is not a count')
  assert.equal(u.output, 5)
})

test('CTX: a routing change suspends the estimate until the catalog catches up', () => {
  const p = load({
    queries: {
      usage: { data: { usage: ctxUsage({ cost_status: 'unknown', provider: 'cpa-main' }) } },
      'live-prices': { data: { ...catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' }),
        provider: 'other-pool' } },
    },
  })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('—'), text)
  assert.ok(!text.includes('$3.00'), `a stale catalog must not price the answer: ${text}`)
})

test('CTX: provider cache isolation — a cached catalog for provider A never prices provider B', () => {
  // Both providers price the same model, at different rates. The stub cache
  // holds ONLY provider A's catalog, under A's full query key. Rendering a
  // session routed via B must show Unknown (B's fetch is outstanding; A's
  // cached entry must not satisfy B's key), then B's own price once B's
  // catalog lands under B's key.
  const catalogA = catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' },
    { provider: 'pool-a' })
  const catalogB = catalog({ input: '$7.00', output: '$14.00', cache: '$0.70' },
    { provider: 'pool-b' })
  const keyA = JSON.stringify(['sessemetry', 'live-prices', SID, 'gpt-6-sol', 'pool-a'])
  const keyB = JSON.stringify(['sessemetry', 'live-prices', SID, 'gpt-6-sol', 'pool-b'])
  const usageB = ctxUsage({ cost_status: 'unknown', provider: 'pool-b' })

  const switched = load({ queries: {
    usage: { data: { usage: usageB } },
    [keyA]: { data: catalogA },
    // pool-b's key deliberately absent: its fetch has not landed.
  } })
  const switchedText = textOf(switched.ContextChip({}))
  assertExactCostSurface(switched, '—')
  assert.ok(!switchedText.includes('$3.00') && !switchedText.includes('~$3.00')
    && !switchedText.includes('$7.00'),
    `neither provider's price may appear before B's catalog lands: ${switchedText}`)

  const landed = load({ queries: {
    usage: { data: { usage: usageB } },
    [keyA]: { data: catalogA },
    [keyB]: { data: catalogB },
  } })
  // B's exact price: ctxUsage defaults give input 1,000,000 tokens at
  // $7.00/MTok → $7.00 on the toolbar. Anything else is a wrong-provider
  // or fabricated figure.
  assertExactCostSurface(landed, '$7.00')

  // Positive cache control: provider A under its own key renders A's price.
  const usageA = ctxUsage({ cost_status: 'unknown', provider: 'pool-a' })
  const ownA = load({ queries: {
    usage: { data: { usage: usageA } },
    [keyA]: { data: catalogA },
  } })
  assertExactCostSurface(ownA, '$3.00')
})

test('CTX: pricing query key carries session, model and provider', () => {
  const p = load({
    queries: {
      usage: { data: { usage: ctxUsage({ model: 'gpt-6-sol', provider: 'cpa-main' }) } },
      'live-prices': { data: catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' }) },
    },
  })
  p.ContextChip({})
  const q = p.__recorded.find(x => x.queryKey[1] === 'live-prices')
  assert.equal(JSON.stringify(q.queryKey.slice(2)), JSON.stringify([SID, 'gpt-6-sol', 'cpa-main']))
})

test('MCP: an unknown tool count renders "?t", never 0', () => {
  const p = load({ queries: { 'mcp-servers': { data: [{ name: 'ctx', status: 'connected' }] } } })
  const text = textOf(p.McpChip({}))
  assert.ok(text.includes('?t'), text)
  assert.ok(!text.includes('| 0t'), text)
})

test('MCP: a bad tool count is rejected by the query', async () => {
  const p = load({ queries: { 'mcp-servers': { data: [] } },
    requests: { 'mcp.servers.status': { servers: [{ name: 'x', tools: 'many' }] } } })
  p.McpChip({})
  await assert.rejects(
    () => p.__recorded.find(x => x.queryKey[1] === 'mcp-servers').queryFn(), /malformed tool count/)
})

test('provider isolation holds when the catalog omits its own provider', () => {
  const p = load()
  const catalogNoProvider = {
    providers: [{ slug: 'B', pricing: { 'gpt-6-sol': { input: '$1.00', output: '$1.00' } } }],
  }
  // Usage says the session runs on A and the catalog does not confirm A, so no
  // rate in it may be used — even B's, and even if A were priced.
  const out = p.resolveLiveRates(catalogNoProvider, 'gpt-6-sol', 'A')
  assert.equal(out.state, 'unverified')
  const withA = { provider: undefined, providers: [
    { slug: 'A', pricing: { 'gpt-6-sol': { input: '$9.00', output: '$9.00' } } }] }
  assert.equal(p.resolveLiveRates(withA, 'gpt-6-sol', 'A').state, 'unverified',
    'an unconfirmed marker is not confirmation, even for the right row')
  const usage = { model: 'gpt-6-sol', provider: 'A', cost_status: 'unknown',
    input: 1_000_000, output: 0, cache_read: 0, cache_write: 0 }
  assert.equal(p.estimateCost(usage, catalogNoProvider), null)
})

test('nested cache_write_tokens is normalised (no silent zero)', () => {
  const p = load()
  const u = p.normaliseUsage({ usage: { input_tokens: 1, cache_write_tokens: 5000, total_tokens: 5001 } })
  assert.equal(u.cache_write, 5000)
  const usage = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown', input: 0, output: 0,
    cache_read: 0, cache_write: u.cache_write }
  // write rate absent -> refuse rather than price writes at zero
  assert.equal(p.estimateCost(usage, catalog({ input: '$2.00', output: '$10.00', cache: '$0.20' })), null)
})

test('a nested session id that disagrees with the focused chat is rejected', async () => {
  const p = load({ queries: { usage: { data: {} } },
    requests: { 'session.stats': { usage: { session_id: 'other-chat', total_tokens: 5 } } } })
  p.ContextChip({})
  await assert.rejects(
    () => p.__recorded.find(x => x.queryKey[1] === 'usage').queryFn(), /another session/)
})

test('CTX renders unknown counters as em dash, never zero', () => {
  const p = load({ queries: { usage: { data: { input_tokens: 10, output_tokens: 2 } } } })
  const text = textOf(p.ContextChip({}))
  assert.ok(!text.includes('0 tok'), `must not invent a zero total: ${text}`)
  assert.ok(text.includes('—'), text)
})

test('MCP: one unknown count makes the whole aggregate unknown', () => {
  const p = load({ queries: { 'mcp-servers': { data: [
    { name: 'a', status: 'connected', tools: 2 },
    { name: 'b', status: 'lazy' },
  ] } } })
  const label = chipLabelOf(p.McpChip({}))
  assert.ok(label.includes('?t'), `a partial sum must not be presented as the total: ${label}`)
  assert.ok(!label.includes('2t'), label)
})

test('TOOLS rejects a status breakdown that contradicts the totals', async () => {
  const cases = [
    [{ total: 5, ok: 2, by_status: { ok: 5 } }, /inconsistent \/summary counts/],
    [{ total: 5, ok: 2, by_status: { ok: 2, error: 'x' } }, /malformed \/summary status breakdown/],
    [{ total: 5, ok: 2, by_status: { ok: 2, error: 3 }, top_tools: [{ tool: 't', failed: 9 }] },
      /inconsistent \/summary tool rows/],
  ]
  for (const [body, pattern] of cases) {
    const p = load({ queries: { summary: { data: RICH } } })
    p.plugin.register({ register: () => {}, rest: async () => body })
    p.ToolHealthChip({})
    await assert.rejects(
      () => p.__recorded.find(x => x.queryKey[1] === 'summary').queryFn(), pattern, JSON.stringify(body))
  }
})

test('provider isolation: a provider-less catalog never prices confirmed usage', () => {
  const p = load()
  // The session is routed through A; the catalog prices only B and declares no
  // active provider. A's price is unknown, so nothing may be borrowed.
  const cat = { providers: [{ slug: 'B', pricing: { 'gpt-6-sol': { input: '$3.00', output: '$12.00', cache: '$0.30' } } }] }
  assert.equal(p.resolveLiveRates(cat, 'gpt-6-sol', 'A').state, 'unverified')
  assert.equal(p.estimateCost({ model: 'gpt-6-sol', provider: 'A', cost_status: 'unknown',
    input: 1_000_000, output: 0, cache_read: 0 }, cat), null)
  // And with no provider named by usage, nothing is guessed from the catalog.
  assert.equal(p.resolveLiveRates(cat, 'gpt-6-sol').state, 'unverified')
})

test('nested cache_write_tokens is normalised and priced', () => {
  const p = load()
  const u = p.normaliseUsage({ model: 'gpt-6-sol', provider: 'cpa-main',
    usage: { input_tokens: 1_000_000, output_tokens: 0, cache_read_tokens: 0,
      cache_write_tokens: 1_000_000 } })
  assert.equal(u.cache_write, 1_000_000, 'the nested write alias must not be dropped')
  u.cost_status = 'unknown'
  const withRate = p.estimateCost(u, catalog({ input: '$3.00', output: '$12.00',
    cache: '$0.30', write: '$3.75' }))
  assert.ok(withRate && withRate.amount > 3, `write tokens must be billed: ${JSON.stringify(withRate)}`)
  // ...and the write-rate requirement still refuses when that rate is absent.
  assert.equal(p.estimateCost(u, catalog({ input: '$3.00', output: '$12.00', cache: '$0.30' })), null)
})

test('a nested session identifier is rejected too', async () => {
  const p = load({ queries: { usage: { data: {} } },
    requests: { 'session.stats': { usage: { session_id: 'other-chat', total_tokens: 50 } } } })
  p.ContextChip({})
  await assert.rejects(
    () => p.__recorded.find(x => x.queryKey[1] === 'usage').queryFn(), /another session/)
})

test('the focusedUsage fallback needs a focused session and matching identity', () => {
  // no focused session -> the projection is not ours, even when it has data
  const none = load({ queries: { usage: { data: null } }, sessionId: null,
    focusedUsage: { input: 5, total: 5 } })
  assert.ok(textOf(none.ContextChip({})).includes('CTX —'), textOf(none.ContextChip({})))
  // projection belonging to another chat -> refused
  const other = load({ queries: { usage: { data: null } },
    focusedUsage: { session_id: 'other-chat', input: 5, total: 5 } })
  assert.ok(textOf(other.ContextChip({})).includes('CTX —'), textOf(other.ContextChip({})))
  // projection for THIS chat -> its exact counters render (positive control)
  const mine = load({ queries: { usage: { data: null } },
    focusedUsage: { session_id: SID, input: 12345, output: 678, total: 13023,
      context_used: 424242, context_max: 1048576, context_percent: 40 } })
  const text = textOf(mine.ContextChip({}))
  // Expected counters use the same bare toLocaleString() as the runtime, so
  // grouping follows the host locale while the digits asserted stay exact.
  assert.ok(text.includes('424.2k/1049k 40%'), `matching projection counters must render: ${text}`)
  assert.ok(text.includes((13023).toLocaleString()), text)
  assert.ok(text.includes((12345).toLocaleString()), text)
  assert.ok(!text.includes('CTX !'), text)
})

test('missing counters never render as zero', () => {
  const p = load({ queries: { usage: { data: { input_tokens: 10, output_tokens: 2 } } } })
  const text = textOf(p.ContextChip({}))
  assert.ok(!/CTX 0 tok/.test(text), `invented zero total: ${text}`)
  assert.ok(text.includes('CTX —') || text.includes('CTX 12'), text)
  // only a context max, no usage: 0% must not be invented
  const q = load({ queries: { usage: { data: { context_max: 200_000, input_tokens: 1 } } } })
  const t2 = textOf(q.ContextChip({}))
  assert.ok(!/%/.test(t2), `invented percentage: ${t2}`)
})

test('an unknown MCP count poisons the aggregate instead of shrinking it', () => {
  const p = load({ queries: { 'mcp-servers': { data: [
    { name: 'a', status: 'connected', tools: 2 },
    { name: 'b', status: 'connected' },
  ] } } })
  const label = chipLabelOf(p.McpChip({}))
  assert.ok(label.includes('?t'), `partial sum presented as total: ${label}`)
  assert.ok(!label.includes('2t'), label)
})

test('TOOLS: the breakdown is required and by_status.ok must equal ok', async () => {
  const cases = [
    [{ total: 5, ok: 2 }, /missing \/summary status breakdown/],
    [{ total: 5, ok: 2, by_status: { error: 5 } }, /inconsistent \/summary counts/],
    [{ total: 5, ok: 2, by_status: { ok: 3, error: 2 } }, /inconsistent \/summary counts/],
    [{ total: 5, ok: 2, by_status: { ok: 2, error: 2 } }, /inconsistent \/summary counts/],
  ]
  for (const [body, pattern] of cases) {
    const p = load({ queries: { summary: { data: RICH } } })
    p.plugin.register({ register: () => {}, rest: async () => body })
    p.ToolHealthChip({})
    await assert.rejects(
      () => p.__recorded.find(x => x.queryKey[1] === 'summary').queryFn(), pattern, JSON.stringify(body))
  }
})

test('MCP: an all-disabled configuration knows its total is zero', () => {
  const p = load({ queries: { 'mcp-servers': { data: [
    { name: 'a', status: 'disabled', disabled: true, tools: 0 },
    { name: 'b', status: 'disabled', disabled: true, tools: 0 },
  ] } } })
  const label = chipLabelOf(p.McpChip({}))
  assert.ok(label.includes('0t'), `a known zero must be shown as 0t: ${label}`)
  assert.ok(!label.includes('?t'), label)
})

test('CTX: a half-reported cache block refuses instead of billing a zero', () => {
  const p = load()
  // cache_write reported, cache_read omitted -> the read side is unknown
  const u = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown',
    input: 1_000_000, output: 0, cache_write: 1_000_000 }
  assert.equal(p.estimateCost(u, catalog({ input: '$3.00', output: '$12.00',
    cache: '$0.30', write: '$3.75' })), null, 'a one-sided cache block cannot be priced')
})

test('estimator refuses prompt-derived cache reads when both cache counters are absent', () => {
  const p = load()
  // Legacy inference would have derived reads as prompt - input - writes.
  const inferred = { model: 'gpt-6-sol', provider: 'cpa-main', cost_status: 'unknown',
    input: 1_000_000, output: 0, prompt: 1_500_000 }
  const priced = catalog({ input: '$3.00', output: '$12.00', cache: '$0.30', write: '$3.75' })
  assert.equal(p.estimateCost(inferred, priced), null,
    'absent cache counters must not be reconstructed from prompt')

  const omitted = load({
    queries: {
      usage: { data: { usage: (() => {
        const usage = ctxUsage({ prompt: 1_500_000 })
        delete usage.cache_read
        delete usage.cache_write
        return usage
      })() } },
      'live-prices': { data: priced },
    },
  })
  assertExactCostSurface(omitted, '—')

  const explicitNull = load({
    queries: {
      usage: { data: { usage: { ...ctxUsage({ prompt: 1_500_000 }), cache_read: null, cache_write: null } } },
      'live-prices': { data: priced },
    },
  })
  assertExactCostSurface(explicitNull, '—')

  // Positive control: explicitly reported counters price normally.
  const explicit = p.estimateCost({ ...inferred, cache_read: 500_000, cache_write: 0 }, priced)
  assert.ok(explicit && Math.abs(explicit.amount - 3.15) < 0.01,
    `explicit counters must price: ${JSON.stringify(explicit)}`)
})

test('CTX: negative and fractional counters are rejected, not displayed', () => {
  const p = load()
  const u = p.normaliseUsage({ input_tokens: -5, output_tokens: 2.5, total_tokens: 10 })
  assert.equal(u.input, null, 'a negative token count is not telemetry')
  assert.equal(u.output, null, 'a fractional token count is not telemetry')
  assert.equal(u.total, 10)
  // a zero-sized window is not a window
  const w = p.normaliseUsage({ context_max: 0, input_tokens: 1 })
  assert.equal(w.context_max, null)
})

// ------------------------------------------------------------------ packaging

test('registration: three chips, orders 119/120/121, statusBar.right', () => {
  const p = load()
  const regs = []
  p.plugin.register({ register: r => regs.push(r) })
  assert.equal(JSON.stringify(regs.map(r => r.id)),
    JSON.stringify(['sessemetry-tools', 'sessemetry-mcp', 'sessemetry-ctx']))
  assert.equal(JSON.stringify(regs.map(r => r.order)), JSON.stringify([119, 120, 121]))
  assert.ok(regs.every(r => r.area === 'statusBar.right'))
  assert.equal(p.plugin.id, 'sessemetry')
})

test('no bullet-divider and no bundled rate table remain', () => {
  const src = fs.readFileSync(PLUGIN, 'utf8')
  const scan = src.replace(/status === 'failed' \? '!' : '·'/, '')
  assert.ok(!scan.includes('·'), 'middot divider outside the glyph fallback')
  assert.ok(!/POSTED_RATE_SNAPSHOT|FALLBACK_WRITE_RATES/.test(src),
    'no bundled pricing tables may remain')
})
