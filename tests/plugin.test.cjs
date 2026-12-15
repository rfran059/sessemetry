/**
 * Sessemetry desktop tests (node:test).
 *
 * Two layers:
 *  1. PURE logic — payload normalisation and chipView aggregation.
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
      // queryKey). Falls back to queryKey[1] for single-key fixtures.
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
    this.glyph = glyph;
    this.normaliseUsage = normaliseUsage; this.counter = counter;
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

// -------------------------------------------------------------- rendered chips

const ctxUsage = (over = {}) => ({
  input: 1_000_000, output: 0, cache_read: 0, cache_write: 0,
  context_used: 50_000, context_max: 200_000, context_percent: 25,
  total: 1_000_000, ...over,
})

test('CTX: query uses session.stats with the focused session id', async () => {
  const usage = ctxUsage()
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

test('CTX: flat payload variants are normalised (prompt, cache hit)', () => {
  const p = load({
    queries: {
      usage: { data: {
        input_tokens: 10, output_tokens: 2, prompt_tokens: 20, cache_hit_pct: 33,
        context_used: 5, context_max: 10, total_tokens: 12 } },
    },
  })
  const text = textOf(p.ContextChip({}))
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
    queries: { usage: { data: { usage: ctxUsage() }, isError: true } },
  })
  const text = textOf(p.ContextChip({}))
  assert.ok(text.includes('CTX !'), text)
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
    input_tokens: '   ',
    output_tokens: 5,
    total_tokens: 5,
  })
  assert.equal(u.input, null, 'a blank string is not a count')
  assert.equal(u.output, 5)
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

test('nested cache_write_tokens is normalised (no silent zero)', () => {
  const p = load()
  const u = p.normaliseUsage({ usage: { input_tokens: 1, cache_write_tokens: 5000, total_tokens: 5001 } })
  assert.equal(u.cache_write, 5000)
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
  assert.ok(text.includes('424.2k/1049k | 40%'), `matching projection counters must render: ${text}`)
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


// ---------------------------------------------------------------- CTX display

test('CTX: toolbar label puts the | divider before the percentage and carries no cost', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage() } } } })
  const chip = p.ContextChip({})
  const label = chipLabelOf(chip)
  assert.equal(label, 'CTX 50.0k/200k | 25%')
  const text = textOf(chip)
  assert.ok(!text.includes('$'), `no cost may render: ${text}`)
  assert.ok(!text.includes('cost'), `no cost row may render: ${text}`)
  assert.ok(!text.includes('| —'), `stale cost divider must be gone: ${text}`)
})

test('CTX: notification carries percentage context only, never cost', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage() } } } })
  const chip = p.ContextChip({})
  const clickable = (function find(node) {
    if (!node || typeof node !== 'object') return null
    if (node.onClick) return node
    return find(node.children)
  })(chip)
  clickable.onClick()
  assert.equal(p.__notifications.length, 1)
  assert.equal(p.__notifications[0].title, 'Session usage')
  assert.equal(p.__notifications[0].message, '25% context')
  assert.ok(!p.__notifications[0].message.includes('$'))
  assert.ok(!p.__notifications[0].detail.includes('cost'))
})

test('CTX: hover panel shows live tok/s from fractional tokens_per_s', () => {
  const p = load({ queries: { usage: { data: { input_tokens: 10, output_tokens: 2,
    total_tokens: 12, tokens_per_s: 42.66 } } } })
  const u = p.normaliseUsage({ input_tokens: 10, output_tokens: 2, total_tokens: 12,
    tokens_per_s: 42.66 })
  assert.equal(u.avg_tps, 42.66, 'fractional throughput must survive normalisation')
  const chip = p.ContextChip({})
  const rows = tooltipRowsOf(p, chip)
  const speed = rows.find(([name]) => name === 'live tok/s')
  assert.ok(speed, `expected a live tok/s row in ${JSON.stringify(rows)}`)
  assert.equal(speed[1], '42.7 tok/s')
})

test('CTX: hover panel omits live tok/s when absent and rejects negative throughput', () => {
  const p = load({ queries: { usage: { data: { usage: ctxUsage() } } } })
  const rows = tooltipRowsOf(p, p.ContextChip({}))
  assert.ok(!rows.some(([name]) => name === 'live tok/s'), JSON.stringify(rows))
  const u = p.normaliseUsage({ input_tokens: 10, output_tokens: 2, total_tokens: 12,
    tokens_per_s: -3 })
  assert.equal(u.avg_tps, null, 'negative throughput is not telemetry')
})

test('CTX: no pricing query or model.options request is made', async () => {
  const usage = ctxUsage()
  const p = load({
    queries: { usage: { data: { usage } } },
    requests: { 'session.stats': { usage } },
  })
  p.ContextChip({})
  const keys = p.__recorded.map(q => q.queryKey[1])
  assert.equal(JSON.stringify(keys), JSON.stringify(['usage']))
  const q = p.__recorded.find(x => x.queryKey[1] === 'usage')
  assert.equal(typeof q.queryFn, 'function')
  await q.queryFn()
  assert.equal(p.__calls.length, 1)
  assert.equal(p.__calls[0].method, 'session.stats')
  assert.equal(p.__calls[0].params.session_id, SID)
  assert.ok(!p.__calls.some(c => c.method === 'model.options' || /pric/i.test(c.method)))
})

test('CTX: reconstructed session.stats shape normalises nested counters without cost', () => {
  // Reconstructed from a session database row (not a live RPC capture):
  // counters nested under usage, cost fields present but ignored, and
  // throughput (55.5) is a synthetic fractional value for parser coverage.
  const body = {
    model: 'deepseek/deepseek-v4.1-flash',
    provider: 'cpa-main',
    session_id: 'captured-session',
    usage: {
      input_tokens: 182188, output_tokens: 66471, cache_read_tokens: 5170176,
      cache_write_tokens: 0, reasoning_tokens: 40039,
    },
    session_cost_status: 'unknown',
    session_estimated_cost_usd: 0.0,
    tokens_per_s: 55.5,
  }
  const p = load({ queries: { usage: { data: body } } })
  const u = p.normaliseUsage(body)
  assert.equal(u.session, 'captured-session')
  assert.equal(u.input, 182188)
  assert.equal(u.output, 66471)
  assert.equal(u.cache_read, 5170176)
  assert.equal(u.cache_write, 0)
  assert.equal(u.reasoning, 40039)
  assert.equal(u.avg_tps, 55.5)
  assert.equal(u.cost_status, undefined)
  assert.equal(u.cost_usd, undefined)
  const text = textOf(p.ContextChip({}))
  assert.ok(!text.includes('$'), text)
  assert.ok(!text.includes('cost'), text)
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
