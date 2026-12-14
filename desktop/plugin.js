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

const num = (v, fallback = 0) => {
  if (v === null || v === undefined || v === '') return fallback
  const n = Number(v)
  return Number.isFinite(n) ? n : fallback
}
const finite = v => {
  if (typeof v === 'number') return Number.isFinite(v) ? v : null
  if (typeof v === 'string' && v.trim() !== '') {
    const n = Number(v)
    return Number.isFinite(n) ? n : null
  }
  return null
}
const text = (v, fallback = '') => (typeof v === 'string' && v.trim() ? v : fallback)
const n = v => (Number.isFinite(Number(v)) ? Number(v) : 0)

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
  // when the session reports a provider, the catalog must confirm that same
  // provider before any of its rates may be used. An omitted marker is not a
  // confirmation — a catalog that prices A while the session runs on B is not
  // evidence about B.
  const expected = text(provider)
  if (expected && text(catalog.provider) !== expected) {
    return { state: PRICE_UNVERIFIED, rates: null }
  }

  // A confirmed provider is authoritative: if its row is absent, or carries no
  // pricing, the answer is MISSING — never another provider's rates. Without any
  // known provider, fall back to the catalog's own active-provider marker.
  const activeSlug = expected || text(catalog.provider)
  if (activeSlug) {
    const active = catalog.providers.find(p => p && p.slug === activeSlug)
    const rates = active ? priceFor(active) : null
    return rates ? { state: PRICE_OK, rates } : { state: PRICE_MISSING, rates: null }
  }

  const providers = catalog.providers.filter(p => p && p.pricing)
  const candidates = providers.map(priceFor).filter(Boolean)
  if (candidates.length === 0) return { state: PRICE_MISSING, rates: null }
  if (candidates.length > 1) {
    const distinct = new Set(candidates.map(c => JSON.stringify(c)))
    if (distinct.size > 1) return { state: PRICE_AMBIGUOUS, rates: null }
  }
  return { state: PRICE_OK, rates: candidates[0] }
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

  const input = finite(usage.input)
  const output = finite(usage.output)
  // A cache block that reports one side only is not evidence that the other is
  // zero: refuse rather than bill a partial picture.
  const readsSeen = finite(usage.cache_read)
  const writesSeen = finite(usage.cache_write)
  if ((readsSeen === null) !== (writesSeen === null)) return null
  const writes = writesSeen ?? 0
  const prompt = finite(usage.prompt)
  let reads = finite(usage.cache_read)
  // Older payloads report only `prompt`: derive reads when possible.
  if (reads === null && prompt !== null && input !== null) reads = prompt - input - writes
  if (input === null || output === null || reads === null) return null
  if ([input, output, reads, writes].some(v => v < 0)) return null
  if (input + output + reads + writes === 0) return null
  // A reported cache-hit percentage without a read count would undercount.
  if (finite(usage.cache_hit_pct) > 0 && finite(usage.cache_read) === null) return null

  const r = [rate(effective.input), rate(effective.output), rate(effective.cache)]
  if (r[0] === null || r[1] === null || (reads > 0 && r[2] === null)) return null
  const writeRate = writes > 0
    ? rate(effective.write ?? effective.cache_write)
    : 0
  if (writes > 0 && writeRate === null) return null

  return {
    amount: (input * r[0] + output * r[1] + reads * (r[2] ?? 0) + writes * writeRate) / 1_000_000,
    kind
  }
}

/** Cost classification. Only an `actual` status can produce a charge; an
 * unknown cost is a null amount (rendered "—"), never a $0.00 reading. */
function costView(usage, reportedCost, estimate) {
  const status = text(usage && usage.cost_status).toLowerCase()
  if (status === 'actual' && reportedCost !== null) {
    return { amount: reportedCost, label: 'Actual', approximate: false }
  }
  if (estimate && estimate.kind === 'paid-equivalent') {
    return { amount: estimate.amount, label: 'Equivalent', approximate: true }
  }
  if (estimate) {
    return { amount: estimate.amount, label: 'Estimated', approximate: true }
  }
  return { amount: null, label: 'Unknown', approximate: false }
}

/** Money text: an unavailable cost is "—"; a real zero keeps its sign. */
function fmtCost(cost) {
  const amount = cost.amount
  if (amount === null || amount === undefined) return '—'
  const zero = amount === 0
  const digits = !zero && Math.abs(amount) < 1 ? 4 : 2
  return `${cost.approximate ? '~' : ''}$${amount.toFixed(digits)}`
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
          const count = finite(s.tools)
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
  const counts = enabled.map(s => finite(s.tools))
  // A partial sum must never be presented as the total: one unknown count makes
  // the aggregate unknown.
  // Nothing enabled is a KNOWN total of zero; only an unreported count on an
  // enabled server is unknown.
  const knownCount = enabled.length === 0
    ? 0
    : counts.every(c => c !== null)
      ? counts.reduce((sum, c) => sum + c, 0)
      : null
  const partiallyUnknown = counts.some(c => c === null)
  const toolCount = knownCount
  const toolLabel = toolCount === null ? '?t' : `${toolCount}t${partiallyUnknown ? '+' : ''}`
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
    const toolText = finite(s.tools) === null ? '?t' : `${finite(s.tools)}t`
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
/** Read a counter/charge: real numbers (or numeric strings) only. Booleans,
 * blanks, nulls and objects are MISSING, never a coerced zero. */
/** A token/charge counter. Only a real, non-negative INTEGER is telemetry:
 * negative and fractional token counts are rejected rather than displayed. */
const number = v => {
  if (typeof v === 'number' && Number.isFinite(v)) return v
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v)
  return null
}
/** Token counters are whole, non-negative numbers only. */
const counter = v => {
  const n = number(v)
  return n !== null && Number.isInteger(n) && n >= 0 ? n : null
}
/** Charges are fractional and non-negative. */
const money = v => {
  const n = number(v)
  return n !== null && n >= 0 ? n : null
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
    prompt: pick(inner && inner.prompt, inner && inner.prompt_tokens, body.prompt_tokens, body.prompt),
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
  // the session-prefixed family, the generic family, or the nested projection.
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
        // nesting level.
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
        // match applies only when the gateway supplies no structured code.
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
  const { data: catalog, isError: pricingFailed, isFetching: pricingPending } = useQuery({
    // Session + model + provider: a routing change must not reuse another
    // provider's catalog.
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
  // Unverified when the catalog names another provider, or names none at all
  // while the session reports one: rates must be confirmed, not assumed.
  const routingStale = Boolean(usage.provider && catalog &&
    text(catalog.provider) !== usage.provider)
  const estimate = needsPricing && !pricingFailed && !routingStale
    ? estimateCost(usage, catalog)
    : null
  const cost = costView(usage, reportedCost, estimate)
  const costText = fmtCost(cost)
  const pricingState = !needsPricing
    ? null
    : pricingFailed
      ? 'pricing unavailable'
      : routingStale
        ? 'provider unverified'
        : pricingPending && !catalog
          ? 'pricing…'
          : estimate
            ? 'live'
            : 'no published rate'

  const ctxPart = max !== null && used !== null && max > 0
    ? `CTX ${(used / 1000).toFixed(1)}k/${(max / 1000).toFixed(0)}k${pct === null ? '' : ` ${pct}%`}`
    : total !== null
      ? `CTX ${total.toLocaleString()} tok`
      : 'CTX —'
  const label = `${ctxPart} | ${costText}`

  const rows = [
    ['context', `${show(used)} / ${show(max)}`],
    ['session tokens', show(total)],
    ['  in', show(usage.input)],
    ['  out', show(usage.output)],
    ['reasoning', show(usage.reasoning)],
    ['cost', pricingState ? `${costText} (${cost.label} | ${pricingState})` : `${costText} (${cost.label})`],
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
        message: `${pct === null ? 'context —' : `${pct}% context`} | ${costText}`,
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
  const pct = total > 0 ? Math.round((100 * ok) / total) : null
  const failed = n(by.error)
  const other = n(by.blocked) + n(by.cancelled) + n(by.timeout) + n(by.other)
  // Up to five failing tools, biggest failure count first (ties keep backend order).
  const fails = (Array.isArray(d.top_tools) ? d.top_tools : [])
    .filter(t => t && n(t.failed) > 0)
    .sort((a, b) => n(b.failed) - n(a.failed))
    .slice(0, 5)
    .map(t => [String(t.tool), n(t.failed)])
  const rows = [
    ['calls', total.toLocaleString()],
    ['success rate', total ? `${pct}%` : '—'],
    ['errors', failed.toLocaleString()],
    ['other', other.toLocaleString()],
    ['avg duration', d.avg_ms == null ? '—' : fmtMs(n(d.avg_ms))],
  ]
  return {
    label: total ? `TOOLS ${pct}% | ${total.toLocaleString()}` : 'TOOLS —',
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
  // readout to the focused session makes every stat below per-session. A failed
  // request stays a failure (retryable, distinct from an empty ledger).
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
      // invented telemetry (e.g. a missing `ok` reading as 0% success).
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
      // non-negative integers that reconcile with the totals.
      // The breakdown is what the chip displays, so it is required, not optional.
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
        // `by_status.ok` is the same fact as `ok`: an absent entry counts as
        // zero, so the two spellings can never disagree.
        const fromBreakdown = body.by_status.ok === undefined ? 0 : counter(body.by_status.ok)
        if (fromBreakdown === null || fromBreakdown !== ok) {
          throw new Error('inconsistent /summary counts')
        }
      }
      // Failures attributed to named tools cannot exceed the total failures.
      if (Array.isArray(body.top_tools)) {
        let attributed = 0
        for (const t of body.top_tools) {
          if (!t || typeof t !== 'object') throw new Error('malformed /summary tool row')
          const failed = t.failed === undefined ? 0 : counter(t.failed)
          const ranOk = t.ok === undefined ? 0 : counter(t.ok)
          if (failed === null || ranOk === null || failed < 0 || ranOk < 0) {
            throw new Error('malformed /summary tool row')
          }
          attributed += failed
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
    // text). The rows below set text-foreground, so without the card classes
    // the numbers render white-on-white.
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
