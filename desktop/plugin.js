/**
 * Sessemetry — session telemetry chips for the Hermes desktop status bar:
 * TOOLS (tool-call success rate from a local ledger), MCP (server health),
 * CTX (context, tokens, cost).
 *
 * No bundled data of any kind: every figure is read at render time from the
 * gateway (session.stats, mcp.servers.status, model.options) or from the local
 * ledger. When the gateway cannot price a model yet, cost renders as "—"
 * rather than an invented number.
 *
 * Install: copy this package to <hermes home>/plugins/sessemetry/
 * Reload:  Ctrl+K -> "Reload desktop plugins"
 *
 * Plain ESM, loaded uncompiled by the desktop app. Only @hermes/plugin-sdk,
 * react and react/jsx-runtime resolve as imports. UI is jsx() calls, not JSX.
 */

import { cn, host, Tip, useQuery, useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'sessemetry'
let API = null

const chipClass = cn(
  'inline-flex h-full items-center gap-1 px-1.5 text-[0.6875rem] transition-colors',
  'text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
)
const tipClass = 'bg-card text-foreground border border-border'

const glyph = status =>
  status === 'connected' ? '●' :
  status === 'lazy' ? '◐' :
  status === 'connecting' ? '◌' :
  status === 'disabled' ? '○' :
  status === 'failed' ? '!' : '·'

/** Strict numeric coercion for payload fields: a finite number, or null for
 * absent/unparseable — never a fabricated zero. Booleans, blanks, nulls,
 * arrays and objects are MISSING, not coerced (Number(null) === 0 would
 * fabricate a count). */
const number = v => {
  if (typeof v === 'number' && Number.isFinite(v)) return v
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v)
  return null
}
const text = (v, fallback = '') => (typeof v === 'string' && v.trim() ? v : fallback)
/** NaN-marked variant of number(): callers compare with Number.isFinite()
 * and render unknown counts as unknown ('—'), never as zero. */
const n = v => { const x = number(v); return x === null ? NaN : x }

/** Compact duration: "350ms" under a second, "1.2s" / "15s" above. */
const fmtMs = ms =>
  ms >= 10_000 ? `${Math.round(ms / 1000)}s`
    : ms >= 1000 ? `${(ms / 1000).toFixed(1)}s`
      : `${Math.round(ms)}ms`

/** "$12.50" | "free" -> 12.5 | 0 | null (unparseable). */
const rate = value => value === 'free' ? 0 :
  typeof value === 'string' && /^\$\d+(?:\.\d+)?$/.test(value)
    ? Number(value.slice(1)) : null

/* ------------------------------------------------------------------ pricing */

/** Pricing resolution states. Only OK yields a figure; everything else renders
 * as unavailable so an unknown cost is never shown as a number. */
const PRICE_OK = 'ok'
const PRICE_MISSING = 'missing'      // the gateway prices nothing for this model
const PRICE_AMBIGUOUS = 'ambiguous'  // several providers, no active one identified
const PRICE_UNVERIFIED = 'unverified' // the catalog does not confirm the session's provider

/** Resolve a model's published rates from the LIVE gateway catalog.
 *
 * Contract (deliberately strict):
 *  - the session's active provider wins outright; if it has no price for the
 *    model, nothing is borrowed from another provider;
 *  - with no active provider, a match is accepted only when exactly one
 *    provider prices the model; several distinct prices are ambiguous and
 *    refused rather than guessed.
 *
 * @returns {{state: string, rates: object|null}}
 */
function resolveLiveRates(catalog, model, provider) {
  const id = text(model)
  if (!catalog || typeof catalog !== 'object' || !Array.isArray(catalog.providers)) {
    return { state: PRICE_MISSING, rates: null }
  }
  if (!id) return { state: PRICE_MISSING, rates: null }

  const priceFor = row => {
    if (!row || !row.pricing || typeof row.pricing !== 'object') return null
    if (row.pricing[id]) return row.pricing[id]
    const matches = Object.keys(row.pricing)
      .filter(key => key.slice(key.indexOf('/') + 1) === id)
    return matches.length === 1 ? row.pricing[matches[0]] : null
  }

  // ONE provider-confirmation rule, applied to estimation as well as rendering:
  // usage must NAME its provider and the catalog must confirm it. An omitted
  // provider is unconfirmed routing, not a license to guess from the catalog.
  const expected = text(provider)
  if (!expected || text(catalog.provider) !== expected) {
    return { state: PRICE_UNVERIFIED, rates: null }
  }

  // A confirmed provider is authoritative: if its row is absent, or carries no
  // price for the model, the result is MISSING — it is never borrowed.
  const active = catalog.providers.find(p => p && p.slug === expected)
  const rates = active ? priceFor(active) : null
  return rates ? { state: PRICE_OK, rates } : { state: PRICE_MISSING, rates: null }
}

/** The single estimation path. Live rates only; refuses rather than improvising
 * when a required component (e.g. a cache-write rate) is absent, so a live
 * estimate can never be padded with a stale bundled number.
 *
 * `kind` is 'published' (the routed model's own rates) or 'paid-equivalent'
 * (a `:free` model priced at its base model's rates).
 */
function estimateCost(usage, catalog) {
  if (!usage) return null
  const status = text(usage.cost_status).toLowerCase()
  if (status === 'actual') return null           // a real charge needs no estimate
  const model = text(usage.model)
  if (!model) return null

  const { state, rates } = resolveLiveRates(catalog, model, text(usage.provider))
  if (state !== PRICE_OK || !rates) return null

  let effective = rates
  let kind = 'published'
  if (rates.free === true) {
    // A free tier publishes $0: only its base model's rates are meaningful.
    if (!rates.paid_equivalent) return null
    effective = rates.paid_equivalent
    kind = 'paid-equivalent'
  }
  // Unit guard: the estimate divides by 1M. That divisor is the gateway's
  // per-million contract; a declared unit must match it exactly.
  const PER_MILLION_UNITS = new Set([
    'per_1m_tokens', 'per1mtokens', 'per_million_tokens', 'per_million',
    'per_1m', 'per1m', 'per_million_token', 'per_1m_token',
    'per million tokens', 'per million token', 'per 1m tokens',
  ])
  // Presence matters, not just value: an absent unit field is the verified
  // legacy unitless spelling; any present unit must be per-million.
  const UNIT_FIELDS = ['unit', 'units', 'pricing_unit']
  const declaredUnits = [rates, effective, rates.paid_equivalent]
    .filter(row => row && typeof row === 'object')
    .flatMap(row => UNIT_FIELDS
      .filter(field => field in row)
      .map(field => typeof row[field] === 'string' ? row[field].trim().toLowerCase() : null))
  if (declaredUnits.length
      && (declaredUnits.some(u => u === null || !PER_MILLION_UNITS.has(u))
        || new Set(declaredUnits).size !== 1)) return null

  const input = number(usage.input)
  const output = number(usage.output)
  // A cache block that reports one side only is not evidence that the other is
  // zero, so both sides must be present or absent together.
  const readsSeen = number(usage.cache_read)
  const writesSeen = number(usage.cache_write)
  if ((readsSeen === null) !== (writesSeen === null)) return null
  if (readsSeen === null) return null
  const reads = readsSeen
  const writes = writesSeen
  if (input === null || output === null || reads === null) return null
  if ([input, output, reads, writes].some(v => v < 0)) return null
  if (input + output + reads + writes === 0) return null

  const r = [rate(effective.input), rate(effective.output), rate(effective.cache)]
  if (r[0] === null || r[1] === null || (reads > 0 && r[2] === null)) return null
  // Zero-usage components are omitted, never priced at a synthesized free
  // zero rate.
  let amount = input * r[0] + output * r[1]
  if (reads > 0) amount += reads * r[2]
  if (writes > 0) {
    const writeRate = rate(effective.write ?? effective.cache_write)
    if (writeRate === null) return null
    amount += writes * writeRate
  }
  amount /= 1_000_000
  // Totality: finite operands can still overflow in the weighted sum. The
  // money contract rejects any non-renderable amount.
  if (money(amount) === null) return null
  return { amount, kind }
}

/** Known costs render as money; every unknown cost is simply Unknown. */
function costView(usage, reportedCost, estimate) {
  const status = text(usage && usage.cost_status).toLowerCase()
  if (status === 'actual' && reportedCost !== null) {
    // Actual charges pass the same money contract before rendering.
    const amount = money(reportedCost)
    if (amount !== null) return { amount, approximate: false }
  }
  if (estimate && money(estimate.amount) !== null) {
    return { amount: estimate.amount, approximate: true }
  }
  return { amount: null, approximate: false }
}

/** Money text: an unavailable cost is "—"; known costs are exactly
 * $XXX.XX (two decimals). Approximate estimates keep the "~" prefix. */
function fmtCost(cost) {
  const amount = cost.amount
  if (amount === null || amount === undefined) return '—'
  return `${cost.approximate ? '~' : ''}$${amount.toFixed(2)}`
}

/** Toolbar text: ONLY "—" (unknown) or $XXX.XX — no "~" estimate prefix,
 * no labels. The tooltip keeps fmtCost's "~" marking (detail surface);
 * the toolbar chip itself is money-or-dash, two decimals, nothing else. */
function toolbarCost(cost) {
  if (cost.amount === null || cost.amount === undefined) return '—'
  return `$${cost.amount.toFixed(2)}`
}

/* ---------------------------------------------------------------- primitives */

function Row({ label, value }) {
  return jsxs('div', {
    className: 'flex items-baseline justify-between',
    children: [
      jsx('span', { className: 'truncate text-muted-foreground', children: String(label) }),
      jsx('span', {
        className: 'shrink-0 text-right font-semibold tabular-nums text-foreground',
        children: String(value)
      })
    ]
  })
}

function TipBody({ rows, width = '15rem' }) {
  return jsx('div', {
    className: 'flex flex-col gap-0 leading-tight',
    style: { minWidth: width },
    children: rows.map(([label, value], i) => jsx(Row, { key: i, label, value }))
  })
}

/* ------------------------------------------------------------------ MCP chip */
/** Cached runtime state per configured server. Never connects or probes.
 *
 * Gateway-wide by design: MCP servers are machine-level, so this figure is not
 * session-scoped. A failure is surfaced, never flattened into "none configured".
 */
function McpChip() {
  const { data, isError } = useQuery({
    queryKey: [ID, 'mcp-servers'],
    queryFn: async () => {
      const res = await host.request('mcp.servers.status', {})
      if (!res || typeof res !== 'object' || !Array.isArray(res.servers)) {
        throw new Error('malformed mcp.servers.status reply')
      }
      for (const s of res.servers) {
        if (!s || typeof s !== 'object') throw new Error('malformed server entry in mcp.servers.status')
        if (typeof s.name !== 'string' || !s.name.trim()) throw new Error('malformed server entry in mcp.servers.status')
        if (s.tools !== undefined && s.tools !== null) {
          const count = number(s.tools)
          if (count === null || count < 0 || !Number.isInteger(count)) {
            throw new Error('malformed tool count in mcp.servers.status')
          }
        }
        if (s.status !== undefined && s.status !== null && typeof s.status !== 'string') {
          throw new Error('malformed server status in mcp.servers.status')
        }
      }
      return res.servers
    },
    refetchInterval: 15_000,
    staleTime: 10_000,
    retry: 1
  })

  const servers = Array.isArray(data) ? data : []
  const enabled = servers.filter(s => s.disabled !== true)
  // A missing tool count is unknown, not zero.
  const counts = enabled.map(s => number(s.tools))
  // A partial sum must never be presented as the total: one unknown count makes
  // the whole count unknown (null).
  const knownCount = enabled.length === 0
    ? 0
    : counts.every(c => c !== null)
      ? counts.reduce((sum, c) => sum + c, 0)
      : null
  const toolCount = knownCount
  const toolLabel = toolCount === null ? '?t' : `${toolCount}t`
  const label = isError
    ? 'MCP !'
    : servers.length
      ? `MCP ${enabled.length}/${servers.length} | ${toolLabel}`
      : 'MCP —'

  const rows = []
  for (const s of servers) {
    const status = text(s.status, 'unknown')
    const running = s.connected === true || status === 'connected'
    const short = s.disabled === true
      ? 'off'
      : running
        ? 'active'
        : status === 'lazy'
          ? 'lazy'
          : status === 'configured'
            ? 'idle'
            : status === 'connecting'
              ? 'connecting'
              : status === 'failed'
                ? 'failed'
                : status
    const error = text(s.error)
    const transport = text(s.transport, '?')
    const tr = transport.indexOf('://') >= 0 ? transport.split('://')[0] : transport.slice(0, 12)
    const toolText = number(s.tools) === null ? '?t' : `${number(s.tools)}t`
    rows.push([`${glyph(status)} ${s.name}`, `${error ? 'error' : short} | ${toolText} | ${tr}`])
  }
  const activeCount = servers.filter(s => s.connected === true || text(s.status) === 'connected').length
  const lazyCount = servers.filter(s => text(s.status) === 'lazy').length
  const offCount = servers.filter(s => s.disabled === true).length
  const summary = `${activeCount} active | ${lazyCount} lazy | ${offCount} off`

  return jsx(Tip, {
    className: tipClass,
    label: isError
      ? 'MCP status unavailable — the gateway did not answer mcp.servers.status'
      : rows.length ? jsx(TipBody, { rows }) : 'No MCP servers configured',
    children: jsx('button', {
      type: 'button',
      className: chipClass,
      title: 'MCP server health (gateway-wide, cached state)',
      onClick: () => host.notify({
        kind: isError ? 'warning' : 'info',
        title: isError ? 'MCP unreachable' : `MCP servers | ${enabled.length}/${servers.length} enabled`,
        message: isError ? 'Server status is unavailable right now.' : summary,
        detail: isError ? '' : rows.map(([k, v]) => `${k.trim().padEnd(24)}${v}`).join('\n')
      }),
      children: label
    })
  })
}

/* ------------------------------------------------------------------ CTX chip */
/** Token counters are whole, non-negative integers only; negative and
 * fractional token counts are rejected rather than displayed. */
const counter = v => {
  const n = number(v)
  return n !== null && Number.isInteger(n) && n >= 0 ? n : null
}
/** Charges are fractional and non-negative. One money contract for actual
 * and estimated amounts alike: finite, nonnegative, and renderable in the
 * fixed-decimal money format. (1e21).toFixed(2) is "1e+21" — not money —
 * so exponential notation at any magnitude is refused, not formatted. */
const money = v => {
  const n = number(v)
  if (n === null || !Number.isFinite(n) || n < 0) return null
  return /^\d+\.\d\d$/.test(n.toFixed(2)) ? n : null
}
/** A percentage is bounded 0..100. */
const percent = v => {
  const n = number(v)
  return n !== null && n >= 0 && n <= 100 ? n : null
}

/** Map a session stats payload onto the counters the chip shows. One routine is
 * used for validation and for rendering, so a field cannot validate and then be
 * discarded. Handles the canonical `session.stats`, the legacy nested `usage`
 * projection and flat aliases of both. */
function normaliseUsage(body) {
  if (!body || typeof body !== 'object') return null
  const inner = body.usage && typeof body.usage === 'object' ? body.usage : null
  const pick = (...values) => {
    for (const v of values) {
      const n = counter(v)
      if (n !== null) return n
    }
    return null
  }
  const usage = {
    model: text(body.model) || text(inner && inner.model) || '',
    provider: text(body.provider) || text(inner && inner.provider) || '',
    session: text(body.session_id) || text(body.session) ||
      text(inner && inner.session_id) || text(inner && inner.session) || '',
    sessions: [text(body.session_id), text(body.session),
      text(inner && inner.session_id), text(inner && inner.session)].filter(Boolean),
    input: pick(inner && inner.input, inner && inner.input_tokens, body.input_tokens, body.input),
    output: pick(inner && inner.output, inner && inner.output_tokens, body.output_tokens, body.output),
    cache_read: pick(inner && inner.cache_read, inner && inner.cache_read_tokens, body.cache_read_tokens, body.cache_read),
    cache_write: pick(inner && inner.cache_write, inner && inner.cache_write_tokens,
      body.cache_write_tokens, body.cache_write),
    cache_hit_pct: percent(pick(inner && inner.cache_hit_pct, body.cache_hit_pct, inner && inner.cache_hit_percent, body.cache_hit_percent)),
    context_used: pick(inner && inner.context_used, body.context_used, inner && inner.context_tokens, body.context_tokens),
    // A window of zero is not a window; it would render 0% context.
    context_max: (() => {
      const m = pick(inner && inner.context_max, body.context_max, inner && inner.context_length, body.context_length)
      return m !== null && m > 0 ? m : null
    })(),
    context_percent: percent(pick(inner && inner.context_percent, body.context_percent)),
    total: pick(inner && inner.total, inner && inner.total_tokens, body.total_tokens, body.total),
    avg_tps: pick(inner && inner.avg_tps, body.tokens_per_s),
    compressions: pick(inner && inner.compressions, body.compression_count),
    reasoning: pick(inner && inner.reasoning, body.reasoning_tokens),
  }
  // Cost status and amount are one authoritative pair chosen by field FAMILY:
  const family = obj => {
    if (!obj) return null
    if (obj.session_cost_status !== undefined || obj.session_estimated_cost_usd !== undefined) {
      return { status: obj.session_cost_status, amount: obj.session_estimated_cost_usd }
    }
    if (obj.cost_status !== undefined || obj.cost_usd !== undefined) {
      return { status: obj.cost_status, amount: obj.cost_usd }
    }
    return null
  }
  const pair = family(inner) || family(body) || { status: undefined, amount: undefined }
  usage.cost_status = pair.status
  usage.cost_usd = money(pair.amount)
  // A payload must carry at least one real counter to be usable.
  const counters = ['input', 'output', 'total', 'context_used', 'context_max']
  if (!counters.some(k => usage[k] !== null)) return null
  return usage
}

/** Focused-session counters from session.stats, falling back to the legacy
 * session.usage ONLY for an unsupported method (-32601). */
function ContextChip() {
  const sid = useValue(host.state.focusedSessionId)
  const live = useValue(host.state.focusedUsage)
  const { data, isError } = useQuery({
    queryKey: [ID, 'usage', sid || 'none'],
    queryFn: async () => {
      if (!sid) return null
      const validate = body => {
        const usage = normaliseUsage(body)
        if (!usage) throw new Error('malformed session usage reply')
        // Every supplied session identifier must match the focused chat, at any
        // depth of the reply.
        if (sid && usage.sessions.some(s => s !== sid)) {
          throw new Error('session usage reply is for another session')
        }
        return body
      }
      try {
        return validate(await host.request('session.stats', { session_id: sid }))
      } catch (error) {
        const code = error && error.code
        const message = String((error && error.message) || error || '')
        // -32601 is the authoritative "method not implemented" signal. The text
        // fallback only applies when no code was provided.
        const unsupported = code === -32601 || (code === undefined && /unknown method/i.test(message))
        if (!unsupported) throw error
        return validate(await host.request('session.usage', { session_id: sid }))
      }
    },
    enabled: Boolean(sid),
    refetchInterval: 10_000,
    staleTime: 5_000,
    retry: 1
  })

  // No focused session means no session telemetry, whatever the fallback holds.
  const liveUsage = !data && sid && live && typeof live === 'object' ? normaliseUsage(live) : null
  const liveMismatch = Boolean(liveUsage && liveUsage.sessions.some(s => s !== sid))
  const usage = data && typeof data === 'object'
    ? normaliseUsage(data)
    : liveMismatch ? null : liveUsage

  const reportedCost = usage ? money(usage.cost_usd) : null
  const reportedStatus = text(usage && usage.cost_status).toLowerCase()
  const needsPricing = Boolean(sid && usage && reportedStatus !== 'actual')
  const { data: catalog, isError: pricingFailed } = useQuery({
    // Session + model + provider: a routing change must not reuse another
    // session's cached live prices.
    queryKey: [ID, 'live-prices', sid || 'none',
      text(usage && usage.model) || 'none', text(usage && usage.provider) || 'any'],
    queryFn: async () => {
      const result = await host.request('model.options', { session_id: sid, explicit_only: true })
      if (!result || typeof result !== 'object' || !Array.isArray(result.providers)) {
        throw new Error('malformed model.options reply')
      }
      return result
    },
    enabled: needsPricing,
    staleTime: 60_000,
    refetchInterval: 60_000,
    retry: 1
  })

  // A failed refetch must not present cached numbers as current telemetry.
  if (isError) {
    return jsx('span', {
      className: chipClass,
      title: 'Session usage unavailable — the gateway did not answer session.stats',
      children: 'CTX !'
    })
  }
  if (!usage) {
    return jsx('span', {
      className: chipClass,
      title: 'No session usage available',
      children: 'CTX —'
    })
  }

  // Missing counters stay missing: they are never rendered as zero.
  const used = usage.context_used
  const max = usage.context_max
  const pct = usage.context_percent ?? (max !== null && used !== null && max > 0
    ? Math.round((used / max) * 100) : null)
  const total = usage.total
  const show = v => (v === null || v === undefined ? '—' : v.toLocaleString())

  // The catalog must describe the same provider the session is routed through.
  const routingStale = Boolean(usage.provider && catalog &&
    text(catalog.provider) !== usage.provider)
  const estimate = needsPricing && !pricingFailed && !routingStale
    ? estimateCost(usage, catalog)
    : null
  const cost = costView(usage, reportedCost, estimate)
  const costText = fmtCost(cost)
  const costDetail = cost.amount === null ? '—' : costText

  const ctxPart = max !== null && used !== null && max > 0
    ? `CTX ${(used / 1000).toFixed(1)}k/${(max / 1000).toFixed(0)}k${pct === null ? '' : ` ${pct}%`}`
    : total !== null
      ? `CTX ${total.toLocaleString()} tok`
      : 'CTX —'
  const label = `${ctxPart} | ${toolbarCost(cost)}`

  const rows = [
    ['context', `${show(used)} / ${show(max)}`],
    ['session tokens', show(total)],
    ['  in', show(usage.input)],
    ['  out', show(usage.output)],
    ['reasoning', show(usage.reasoning)],
    ['cost', costDetail],
    usage.cache_hit_pct === null ? null : ['cache hit', `${usage.cache_hit_pct}%`],
    usage.cache_read === null ? null : ['cache read', `${usage.cache_read.toLocaleString()} tokens`],
    usage.avg_tps === null ? null : ['speed', `${usage.avg_tps.toFixed(1)} tok/s`],
    usage.compressions === null ? null : ['compressions', String(usage.compressions)]
  ].filter(Boolean)
  const detail = rows.map(([k, v]) => `${k.trim().padEnd(20)}${v}`).join('\n')

  return jsx(Tip, {
    className: tipClass,
    label: jsx(TipBody, { rows, width: '12rem' }),
    children: jsx('button', {
      type: 'button',
      className: chipClass,
      title: 'Focused-session context and cost',
      onClick: () => host.notify({
        kind: 'info',
        title: 'Session usage',
        message: `${pct === null ? 'context —' : `${pct}% context`} | ${costDetail}`,
        detail
      }),
      children: label
    })
  })
}

/* ----------------------------------------------------------------- TOOLS chip */

// Desktop loads this file after Tailwind compilation; keep chip layout in inline styles.
const labelStyle = { textAlign: 'left', fontWeight: 400, padding: '0 0.75rem 0 0',
  maxWidth: '13rem', overflowWrap: 'anywhere' }
const valueStyle = { textAlign: 'right', whiteSpace: 'nowrap', padding: 0,
  fontVariantNumeric: 'tabular-nums' }
const captionStyle = { textAlign: 'left', paddingBottom: '0.25rem', whiteSpace: 'nowrap' }

/** Pure: computes the label and hover rows from the backend payload. */
export function chipView(data) {
  const d = data && typeof data === 'object' ? data : {}
  const total = n(d.total)
  const ok = n(d.ok)
  const by = d.by_status && typeof d.by_status === 'object' ? d.by_status : {}
  const pct = Number.isFinite(total) && Number.isFinite(ok) && total > 0
    ? Math.round((100 * ok) / total)
    : null
  const failed = n(by.error)
  // `other` is the sum of the OBSERVED non-ok, non-error statuses. The
  // remainder is derived from the totals when the breakdown is complete.
  const otherParts = [by.blocked, by.cancelled, by.timeout, by.other]
    .filter(v => v !== undefined)
  const otherFromParts = otherParts.length && otherParts.every(v => Number.isFinite(n(v)))
    ? otherParts.reduce((sum, v) => sum + n(v), 0)
    : NaN
  // Completeness: the production validator requires sum(by_status) ===
  // total, so a partial breakdown cannot be trusted.
  const complete = (Object.keys(by).length > 0
    || (total === 0 && ok === 0))
    && Number.isFinite(total) && Number.isFinite(ok)
  const failedKnown = Number.isFinite(failed) ? failed
    : complete && otherParts.length === 0 ? total - ok
    : complete && Number.isFinite(otherFromParts) ? total - ok - otherFromParts
    : NaN
  const other = Number.isFinite(otherFromParts)
    ? otherFromParts
    : (Number.isFinite(failedKnown)
      ? total - ok - failedKnown
      : NaN)
  // Up to five failing tools, biggest failure count first (ties keep backend order).
  const fails = (Array.isArray(d.top_tools) ? d.top_tools : [])
    .filter(t => t && n(t.failed) > 0)
    .sort((a, b) => n(b.failed) - n(a.failed))
    .slice(0, 5)
    .map(t => [String(t.tool), n(t.failed)])
  const avgMs = n(d.avg_ms)
  const rows = [
    ['calls', Number.isFinite(total) ? total.toLocaleString() : '—'],
    ['success rate', pct === null ? '—' : `${pct}%`],
    ['errors', Number.isFinite(failedKnown) ? failedKnown.toLocaleString() : '—'],
    ['other', Number.isFinite(other) ? other.toLocaleString() : '—'],
    ['avg duration', d.avg_ms == null || !Number.isFinite(avgMs) ? '—' : fmtMs(avgMs)],
  ]
  return {
    label: total && pct !== null ? `TOOLS ${pct}% | ${total.toLocaleString()}` : 'TOOLS —',
    pct,
    total,
    summaryTitle: 'Summary',
    rows,
    fails,
    detail: [...rows, ...fails].map(([k, v]) => `${String(k).padEnd(14)}${v}`).join('\n'),
  }
}

function MetricsTable({ title, rows }) {
  return jsxs('table', {
    style: { borderCollapse: 'separate', borderSpacing: 0, lineHeight: 1.4 },
    children: [
      jsx('caption', { className: 'font-semibold', style: captionStyle, children: title }),
      jsx('tbody', {
        children: rows.map(([label, value]) => jsxs('tr', {
          children: [
            jsx('th', {
              scope: 'row', className: 'text-muted-foreground',
              style: labelStyle,
              children: label,
            }),
            jsx('td', { className: 'font-semibold', style: valueStyle, children: String(value) }),
          ],
        }, label)),
      }),
    ],
  })
}

function ToolTipBody({ title, rows, fails }) {
  return jsxs('div', {
    style: { display: 'flex', alignItems: 'flex-start', columnGap: '0.625rem' },
    children: [
      jsx(MetricsTable, { title, rows }),
      fails.length ? jsx(MetricsTable, { title: 'Top failed tools', rows: fails }) : null,
    ],
  })
}

function ToolHealthChip() {
  // Ledger rows carry the desktop runtime id of their chat, so scoping the
  // query to the focused session keeps each chip per-chat.
  const focusedId = useValue(host.state.focusedSessionId)
  const { data, isError } = useQuery({
    queryKey: [ID, 'summary', focusedId],
    enabled: Boolean(API && focusedId),
    queryFn: async () => {
      if (!API || !focusedId) return null
      const body = await API.rest(
        `/summary?session=${encodeURIComponent(focusedId)}`,
        { timeoutMs: 15_000 },
      )
      // A resolved-but-error-shaped or partial body must not be rendered as
      // a valid summary; validate it before displaying.
      if (!body || typeof body !== 'object') throw new Error('malformed /summary reply')
      if (body.session !== undefined && body.session !== focusedId) {
        throw new Error('/summary replied for another session')
      }
      const total = counter(body.total)
      const ok = counter(body.ok)
      if (total === null || ok === null) throw new Error('malformed /summary reply')
      if (!Number.isInteger(total) || !Number.isInteger(ok) || total < 0 || ok < 0 || ok > total) {
        throw new Error('inconsistent /summary counts')
      }
      if (body.avg_ms !== undefined && body.avg_ms !== null) {
        const avg = counter(body.avg_ms)
        if (avg === null || avg < 0) throw new Error('malformed /summary duration')
      }
      // The status breakdown is what the chip actually displays: it must be
      // present and reconcile with the totals.
      if (body.by_status === undefined) throw new Error('missing /summary status breakdown')
      {
        if (!body.by_status || typeof body.by_status !== 'object') {
          throw new Error('malformed /summary status breakdown')
        }
        let sum = 0
        for (const [key, value] of Object.entries(body.by_status)) {
          const count = counter(value)
          if (count === null || count < 0 || !Number.isInteger(count)) {
            throw new Error('malformed /summary status breakdown')
          }
          sum += count
          if (key === 'ok' && count !== ok) throw new Error('inconsistent /summary counts')
        }
        if (sum !== total) throw new Error('inconsistent /summary counts')
        // `by_status.ok` is the same fact as `ok`: an absent entry counts
        // as zero, and a present entry must agree.
        if (body.by_status.ok === undefined) {
          if (ok !== 0) throw new Error('inconsistent /summary counts')
        } else if (counter(body.by_status.ok) !== ok) {
          throw new Error('inconsistent /summary counts')
        }
      }
      // Failures attributed to named tools cannot exceed the total failures.
      if (Array.isArray(body.top_tools)) {
        let attributed = 0
        for (const t of body.top_tools) {
          if (!t || typeof t !== 'object') throw new Error('malformed /summary tool row')
          // Present fields must validate; absent fields simply do not
          // contribute to the attributed total.
          if (t.failed !== undefined) {
            const failed = counter(t.failed)
            if (failed === null || failed < 0) throw new Error('malformed /summary tool row')
            attributed += failed
          }
          if (t.ok !== undefined) {
            const ranOk = counter(t.ok)
            if (ranOk === null || ranOk < 0) throw new Error('malformed /summary tool row')
          }
        }
        if (attributed > total - ok) throw new Error('inconsistent /summary tool rows')
      }
      return body
    },
    refetchInterval: 15_000,
    staleTime: 10_000,
    retry: 1,
  })
  const view = isError ? null : chipView(data)
  return jsx(Tip, {
    // The default Tip bubble is bg-foreground/text-background (white with dark
    // text), so the rows below set text-foreground and card classes.
    className: tipClass,
    label: view
      ? jsx(ToolTipBody, { title: view.summaryTitle, rows: view.rows, fails: view.fails })
      : 'Tool ledger unavailable — the Sessemetry backend did not answer',
    children: jsx('button', {
      type: 'button',
      className: chipClass,
      title: 'Tool call success rate this session (local ledger)',
      onClick: () => host.notify({
        kind: isError ? 'warning' : 'info',
        title: isError ? 'Tool ledger unavailable' : 'Tool health',
        message: isError
          ? 'Tool ledger unavailable — the Sessemetry backend did not answer.'
          : view.total
            ? `${view.pct}% success across ${view.total} calls this session`
            : 'No tool calls recorded yet',
        detail: isError ? '' : view.detail,
      }),
      children: isError ? 'TOOLS !' : view.label,
    }),
  })
}

export default {
  id: ID,
  name: 'Sessemetry',
  register(ctx) {
    API = ctx
    ctx.register({ id: 'sessemetry-tools', area: 'statusBar.right', order: 119, render: () => jsx(ToolHealthChip, {}) })
    ctx.register({ id: 'sessemetry-mcp', area: 'statusBar.right', order: 120, render: () => jsx(McpChip, {}) })
    ctx.register({ id: 'sessemetry-ctx', area: 'statusBar.right', order: 121, render: () => jsx(ContextChip, {}) })
  }
}
