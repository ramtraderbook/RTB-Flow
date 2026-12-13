import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import useAnalysis from '../hooks/useAnalysis'
import { stripSignalEmoji } from '../utils/textFormat'
import { getAppProfile, getDataUiUrl } from '../config/appProfile'

// ── Vista activa: 'current' | 'history' ──────────────────────────────────────
const VIEWS = { CURRENT: 'current', HISTORY: 'history' }

// ── Helpers ──────────────────────────────────────────────────────────────────

function fmtTime(isoStr) {
  if (!isoStr) return null
  try {
    const d = new Date(isoStr)
    const hh = String(d.getUTCHours()).padStart(2, '0')
    const mm = String(d.getUTCMinutes()).padStart(2, '0')
    const ss = String(d.getUTCSeconds()).padStart(2, '0')
    return `${hh}:${mm}:${ss} UTC`
  } catch {
    return isoStr
  }
}

// ── Mapping sección frontend → panel id en TradingPage ───────────────────────

const SECTION_TO_PANEL = {
  'CVD':               'panel-cvd',
  'Delta':             'panel-delta',
  'Volume Analysis':   'panel-volume',
  'Trade Activity':    'panel-trades',
  'OI':                'panel-oi',
  'Net Positions':     'panel-netpos',
  'Absorción':         'panel-absorption',
  'Imbalance':         'panel-imbalance',
  'Liquidaciones':     'panel-liq',
  'Trapped Traders':   'panel-trapped',
  'Sweeps':            'panel-sweeps',
  'Volume Profile':    'panel-vp',
  'VWAP Multi':        'panel-vwap',
  'Price Levels':      'panel-levels',
  'DOM':               'panel-dom',
  'OB Depth':          'panel-obdepth',
  'Órdenes Agresivas': 'panel-aggressive',
  'OHLCV':             'panel-delta',   // OHLCV está implícito en el panel Delta
  'Precio':            null,            // Siempre visible en el Header
}

// Colores semánticos por sección (acento para chips)
const SECTION_COLOR = {
  'CVD':               '#22d3ee',
  'Delta':             '#22d3ee',
  'Volume Analysis':   '#60a5fa',
  'Trade Activity':    '#60a5fa',
  'OI':                '#a78bfa',
  'Net Positions':     '#a78bfa',
  'Absorción':         '#34d399',
  'Imbalance':         '#34d399',
  'Liquidaciones':     '#f43f5e',
  'Trapped Traders':   '#f59e0b',
  'Sweeps':            '#f59e0b',
  'Volume Profile':    '#fb923c',
  'VWAP Multi':        '#fb923c',
  'Price Levels':      '#94a3b8',
  'DOM':               '#3b82f6',
  'OB Depth':          '#3b82f6',
  'Órdenes Agresivas': '#f59e0b',
  'OHLCV':             '#22d3ee',
  'Precio':            '#94a3b8',
}

// ── Componentes internos ──────────────────────────────────────────────────────

function DirectionBadge({ direction }) {
  if (!direction) return <span style={{ color: 'var(--color-text-muted)' }}>N/D</span>
  const cfg = {
    LARGOS: { bg: '#052e16', color: '#22c55e', icon: '▲', label: 'LARGOS' },
    CORTOS: { bg: '#2d0a0a', color: '#f43f5e', icon: '▼', label: 'CORTOS' },
    ESPERAR: { bg: '#1c1507', color: '#f59e0b', icon: '◆', label: 'ESPERAR' },
  }
  const c = cfg[direction.toUpperCase()] || cfg.ESPERAR
  return (
    <span
      className="px-2 py-0.5 rounded font-semibold font-mono text-xs"
      style={{ backgroundColor: c.bg, color: c.color }}
    >
      {c.icon} {c.label}
    </span>
  )
}

function CopyButton({ text }) {
  const [copied, setCopied] = useState(false)

  const handleCopy = useCallback(async () => {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      // fallback
    }
  }, [text])

  return (
    <button
      onClick={handleCopy}
      className="text-xs px-2 py-0.5 rounded transition-colors"
      style={{
        backgroundColor: copied ? '#052e16' : 'var(--color-surface-3)',
        color: copied ? '#22c55e' : 'var(--color-text-secondary)',
        border: '1px solid ' + (copied ? '#22c55e' : 'var(--color-border-strong)'),
      }}
    >
      {copied ? '✓ Copiado' : '📋 Copiar'}
    </button>
  )
}

// ── MarkdownLite — render mínimo sin dependencias ────────────────────────────
// Soporta **negrita**, bullets (- / •) y saltos de línea. Los Pasos 1-4 piden
// markdown al modelo; sin esto los asteriscos se mostraban literales.

function renderInlineBold(text, keyPrefix) {
  // Divide por **...** preservando el contenido
  const parts = text.split(/(\*\*[^*]+\*\*)/g)
  return parts.map((part, i) => {
    if (part.startsWith('**') && part.endsWith('**')) {
      return (
        <strong key={`${keyPrefix}-b${i}`} style={{ color: 'var(--color-text)', fontWeight: 700 }}>
          {part.slice(2, -2)}
        </strong>
      )
    }
    return part
  })
}

function MarkdownLite({ text }) {
  if (!text) return null
  const lines = text.split('\n')
  return (
    <div style={{ lineHeight: '1.6' }}>
      {lines.map((line, i) => {
        const trimmed = line.trimStart()
        const isBullet = trimmed.startsWith('- ') || trimmed.startsWith('• ')
        if (isBullet) {
          const content = trimmed.replace(/^[-•]\s+/, '')
          return (
            <div key={`l${i}`} style={{ display: 'flex', gap: '6px', paddingLeft: '4px' }}>
              <span style={{ color: 'var(--color-focus-ring)' }}>›</span>
              <span>{renderInlineBold(content, `l${i}`)}</span>
            </div>
          )
        }
        if (!line.trim()) return <div key={`l${i}`} style={{ height: '6px' }} />
        return <div key={`l${i}`}>{renderInlineBold(line, `l${i}`)}</div>
      })}
    </div>
  )
}

function Accordion({ title, children, defaultOpen = false, markdown = false }) {
  const [open, setOpen] = useState(defaultOpen)

  return (
    <div className="rounded mb-2 border border-border">
      <button
        className="w-full flex items-center justify-between px-4 py-2 text-left text-sm font-semibold bg-panel text-fg-dim"
        onClick={() => setOpen((o) => !o)}
      >
        <span>{title}</span>
        <span className="text-fg-muted" style={{ fontSize: '12px' }}>{open ? '▲' : '▼'}</span>
      </button>
      {open && (
        <div
          className="px-4 py-3 font-mono text-xs overflow-x-auto bg-panel-alt"
          style={{
            color: 'var(--color-text-secondary)',
            lineHeight: '1.6',
            whiteSpace: markdown ? 'normal' : 'pre-wrap',
          }}
        >
          {markdown && typeof children === 'string'
            ? <MarkdownLite text={children} />
            : children}
        </div>
      )}
    </div>
  )
}

// ── ScenarioBar — probabilidades Alcista/Lateral/Bajista ─────────────────────

function ScenarioBar({ scenarios }) {
  if (!scenarios || scenarios.alcista == null) return null
  const { alcista = 0, lateral = 0, bajista = 0 } = scenarios
  const total = alcista + lateral + bajista || 1
  const segs = [
    { key: 'alcista', label: 'Alcista', pct: alcista, color: '#22c55e' },
    { key: 'lateral', label: 'Lateral', pct: lateral, color: '#94a3b8' },
    { key: 'bajista', label: 'Bajista', pct: bajista, color: '#f43f5e' },
  ]
  return (
    <div className="mb-3">
      <div className="flex items-center justify-between mb-1.5">
        <span className="text-xs font-semibold text-fg-muted">
          🎲 Probabilidad de escenario
        </span>
        {total !== 100 && (
          <span className="text-xs font-mono" style={{ color: '#f59e0b' }} title="Las bandas no suman 100%">
            ⚠ suma {total}%
          </span>
        )}
      </div>
      {/* Barra apilada */}
      <div className="flex rounded overflow-hidden border border-border" style={{ height: '22px' }}>
        {segs.map((s) => (
          <div
            key={s.key}
            style={{
              width: `${(s.pct / total) * 100}%`,
              backgroundColor: s.color,
              transition: 'width 0.3s',
            }}
            title={`${s.label}: ${s.pct}%`}
          />
        ))}
      </div>
      {/* Leyenda */}
      <div className="flex items-center justify-between mt-1.5">
        {segs.map((s) => (
          <div key={s.key} className="flex items-center gap-1.5">
            <span style={{ width: '8px', height: '8px', borderRadius: '2px', backgroundColor: s.color, display: 'inline-block' }} />
            <span className="text-xs font-mono text-fg-dim">
              {s.label} <span style={{ color: s.color, fontWeight: 700 }}>{s.pct}%</span>
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}

function TweetPanel({ tweets, parseWarnings }) {
  const tabs = [
    { key: 'a', label: 'Ext. 1' },
    { key: 'b', label: 'Ext. 2' },
    { key: 'c', label: 'Est. 1' },
    { key: 'd', label: 'Est. 2' },
  ]
  const [active, setActive] = useState('a')
  const currentTweet = tweets?.[active] || ''

  // Límites por versión: A/B largo (500-700), C/D corto (240-280)
  const limits = { a: [500, 700], b: [500, 700], c: [240, 280], d: [240, 280] }
  const tweetWarnings = parseWarnings?.filter((w) => w.type === 'tweet_length') || []
  const activeWarning = tweetWarnings.find((w) => w.detail?.version === active)

  const getLengthColor = (key, length) => {
    if (!length) return 'var(--color-text-muted)'
    const [min, max] = limits[key]
    if (length >= min && length <= max) return '#22c55e'
    return '#ef4444'
  }

  return (
    <div>
      {/* Tabs */}
      <div className="flex gap-1 mb-2">
        {tabs.map((t) => {
          const hasWarning = tweetWarnings.some((w) => w.detail?.version === t.key)
          return (
            <button
              key={t.key}
              onClick={() => setActive(t.key)}
              className="px-3 py-1 rounded text-xs font-mono transition-colors relative"
              style={{
                backgroundColor: active === t.key ? 'var(--color-primary-wash)' : 'var(--color-surface-3)',
                color: active === t.key ? 'var(--color-focus-ring)' : 'var(--color-text-muted)',
                border: '1px solid ' + (active === t.key ? 'var(--color-primary)' : hasWarning ? '#ef444460' : 'var(--color-border-strong)'),
              }}
            >
              {t.label}
              {hasWarning && <span style={{ color: '#ef4444', marginLeft: '3px', fontSize: '10px' }}>⚠</span>}
            </button>
          )
        })}
      </div>

      {/* Warning de longitud para la versión activa */}
      {activeWarning && (
        <div
          className="flex items-center gap-2 rounded px-3 py-1.5 mb-2 text-xs font-mono"
          style={{ backgroundColor: '#2d0a0a', border: '1px solid #7f1d1d', color: '#fca5a5' }}
        >
          ⚠ {activeWarning.message}
        </div>
      )}

      {/* Tweet content */}
      <div
        className="rounded p-3 font-mono text-xs whitespace-pre-wrap"
        style={{ backgroundColor: 'var(--color-panel-alt)', border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)', lineHeight: '1.6', minHeight: '80px' }}
      >
        {currentTweet || <span style={{ color: 'var(--color-text-muted)' }}>Sin contenido para esta versión.</span>}
      </div>

      {/* Footer */}
      <div className="flex items-center justify-between mt-1 px-1">
        <span className="text-xs font-mono" style={{ color: getLengthColor(active, currentTweet.length) }}>
          {currentTweet.length} / {limits[active][0]}–{limits[active][1]} chars
        </span>
        <CopyButton text={currentTweet} />
      </div>
    </div>
  )
}

// ── ScorecardBadge — veredicto del call anterior ─────────────────────────────

function ScorecardBadge({ scorecard }) {
  if (!scorecard || !scorecard.verdict) return null
  const cfg = {
    ACIERTO:   { color: '#22c55e', bg: '#052e16', icon: '✓', label: 'ACIERTO' },
    FALLO:     { color: '#f43f5e', bg: '#2d0a0a', icon: '✗', label: 'FALLO' },
    PARCIAL:   { color: '#f59e0b', bg: '#1c1507', icon: '◐', label: 'PARCIAL' },
    EN_CURSO:  { color: '#94a3b8', bg: 'var(--color-surface-2)', icon: '◇', label: 'EN CURSO' },
    SIN_DATOS: { color: '#94a3b8', bg: 'var(--color-surface-2)', icon: '·', label: 'SIN DATOS' },
  }
  const c = cfg[scorecard.verdict] || cfg.SIN_DATOS
  const isDiscrete = scorecard.mode === 'discrete'

  return (
    <div className="rounded p-3 mb-3" style={{ backgroundColor: c.bg, border: `1px solid ${c.color}40` }}>
      <div className="flex items-center justify-between mb-1">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-fg-muted">
            📊 Call anterior:
          </span>
          <span className="text-xs font-mono font-bold px-2 py-0.5 rounded" style={{ color: c.color, backgroundColor: `${c.color}18`, border: `1px solid ${c.color}40` }}>
            {c.icon} {c.label}
          </span>
          {scorecard.evaluated_direction && (
            <span className="text-xs font-mono text-fg-muted">
              ({scorecard.evaluated_direction})
            </span>
          )}
        </div>
        <span
          className="text-xs font-mono"
          style={{ color: isDiscrete ? '#f59e0b' : '#94a3b8' }}
          title={isDiscrete
            ? 'Verificado solo con puntos discretos (klines no disponibles): no se pudo confirmar si tocó SL/entrada intra-período'
            : 'Verificado contra el high/low real del período (klines)'}
        >
          {isDiscrete ? '~ aprox' : '✓ klines'}
        </span>
      </div>
      {scorecard.detail && (
        <p className="text-xs font-mono text-fg-dim" style={{ lineHeight: '1.5' }}>
          {scorecard.detail}
        </p>
      )}
    </div>
  )
}

function ExecutiveSummary({ executive }) {
  if (!executive) return null

  return (
    <div
      className="rounded p-4 mb-4"
      style={{ backgroundColor: 'var(--color-panel-alt)', border: '1px solid var(--color-border)' }}
    >
      {/* Señal */}
      <div className="mb-3">
        <span
          className="text-sm font-semibold font-mono"
          style={{ color: '#f59e0b' }}
        >
          🎯 {executive.trade_signal}
        </span>
      </div>

      {/* Probabilidades de escenario */}
      <ScenarioBar scenarios={executive.scenarios} />

      {/* Tabla */}
      <div className="grid gap-1 font-mono text-xs" style={{ gridTemplateColumns: '120px 1fr' }}>
        <ExecRow label="Dirección">
          <DirectionBadge direction={executive.direction} />
        </ExecRow>
        <ExecRow label="Entrada" value={executive.entry} />
        <ExecRow label="Stop Loss" value={executive.stop_loss} />
        <ExecRow label="Sesgo CP" value={executive.sesgo_corto} />
        <ExecRow label="Sesgo LP" value={executive.sesgo_largo} />
        <ExecRow label="Invalidación" value={executive.invalidation} />
      </div>
    </div>
  )
}

function ExecRow({ label, value, children }: { label: any; value?: any; children?: any }) {
  return (
    <>
      <span className="py-0.5 font-semibold text-fg-muted">{label}</span>
      <span className="py-0.5 text-fg-dim">
        {children || value || <span style={{ color: 'var(--color-text-muted)' }}>N/D</span>}
      </span>
    </>
  )
}

// ── EvidenceBlocks ────────────────────────────────────────────────────────────

function EvidenceChip({ block, onClick, lab, dataUiUrl }) {
  const panelId = SECTION_TO_PANEL[block.frontend_section]
  const color = SECTION_COLOR[block.frontend_section] || '#94a3b8'
  const isClickable = Boolean(block.verifiable && panelId && (!lab || dataUiUrl))
  const Chip: any = lab ? (isClickable ? 'a' : 'span') : 'button'
  const href = lab && isClickable ? `${dataUiUrl}/#${panelId}` : undefined

  return (
    <Chip
      href={href}
      onClick={!lab && isClickable ? onClick : undefined}
      title={
        isClickable
          ? `Ir al panel "${block.frontend_section}" en el dashboard`
          : `No verificable en el dashboard. Disponible via /api/analysis/snapshot`
      }
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: '4px',
        padding: '3px 8px',
        borderRadius: '4px',
        fontSize: '10px',
        fontFamily: 'monospace',
        lineHeight: '1.4',
        backgroundColor: isClickable
          ? `${color}12`
          : 'var(--color-surface-3)',
        border: `1px solid ${isClickable ? color + '40' : 'var(--color-border-strong)'}`,
        color: isClickable ? color : 'var(--color-text-muted)',
        cursor: isClickable ? 'pointer' : 'default',
        transition: 'background-color 0.15s, border-color 0.15s',
        textAlign: 'left',
        maxWidth: '100%',
      }}
      onMouseEnter={isClickable ? (e) => {
        e.currentTarget.style.backgroundColor = `${color}22`
        e.currentTarget.style.borderColor = `${color}80`
      } : undefined}
      onMouseLeave={isClickable ? (e) => {
        e.currentTarget.style.backgroundColor = `${color}12`
        e.currentTarget.style.borderColor = `${color}40`
      } : undefined}
    >
      {/* Indicador de verifiability */}
      <span style={{ fontSize: '8px', opacity: 0.8 }}>
        {isClickable ? '↗' : '~'}
      </span>
      {/* Sección */}
      <span style={{ opacity: 0.7, fontWeight: 600 }}>
        {block.frontend_section}
      </span>
      {/* TF si existe */}
      {block.timeframe && (
        <span style={{
          padding: '0 3px',
          borderRadius: '2px',
          backgroundColor: `${color}20`,
          color: color,
          fontSize: '9px',
          fontWeight: 700,
        }}>
          {block.timeframe.toUpperCase()}
        </span>
      )}
      {/* Valor condensado */}
      <span style={{ opacity: 0.85, maxWidth: '120px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
        {formatEvidenceValue(block.value)}
      </span>
    </Chip>
  )
}

function formatEvidenceValue(value) {
  if (value === null || value === undefined) return 'N/D'
  if (typeof value === 'boolean') return value ? 'SÍ' : 'NO'
  if (typeof value === 'string') {
    // Limitar longitud
    return value.length > 20 ? value.slice(0, 18) + '…' : value
  }
  if (typeof value === 'number') {
    if (Math.abs(value) >= 1000) return value.toLocaleString('es-AR', { maximumFractionDigits: 0 })
    if (Math.abs(value) >= 1) return value.toLocaleString('es-AR', { maximumFractionDigits: 2 })
    return value.toLocaleString('es-AR', { maximumFractionDigits: 4 })
  }
  if (typeof value === 'object') {
    // Para dicts como oi_divergence — mostrar el campo signal si existe
    if (value.signal) return value.signal
    if (value.count !== undefined) return `${value.count} items`
    return '...'
  }
  return String(value).slice(0, 20)
}

function EvidenceBlocks({ blocks, navigate }) {
  const [open, setOpen] = useState(false)
  const lab = getAppProfile() === 'lab'
  const dataUiUrl = lab ? getDataUiUrl() : null

  // Agrupar por frontend_section
  const grouped: Record<string, any[]> = useMemo(() => {
    if (!blocks?.length) return {}
    return blocks.reduce((acc: Record<string, any[]>, b: any) => {
      const sec = b.frontend_section
      if (!acc[sec]) acc[sec] = []
      acc[sec].push(b)
      return acc
    }, {} as Record<string, any[]>)
  }, [blocks])

  const total = blocks?.length || 0
  const verifiable = blocks?.filter((b) => b.verifiable && SECTION_TO_PANEL[b.frontend_section]).length || 0
  const sections = Object.keys(grouped).length

  if (!total) return null

  const handleChipClick = (block) => {
    const panelId = SECTION_TO_PANEL[block.frontend_section]
    if (!panelId) return
    // Navegar a TradingPage con hash → el useEffect en TradingPage hace scrollIntoView
    navigate(`/#${panelId}`)
  }

  return (
    <div className="rounded border border-border">
      {/* Header colapsable */}
      <button
        className="w-full flex items-center justify-between px-4 py-2 text-left bg-panel"
        onClick={() => setOpen((v) => !v)}
      >
        <div className="flex items-center gap-2">
          <span className="text-sm font-semibold text-fg-dim">
            🔗 Evidencia Trazable
          </span>
          <span
            className="text-xs font-mono px-2 py-0.5 rounded"
            style={{ backgroundColor: '#0a2a20', color: '#22c55e', border: '1px solid #22c55e30' }}
          >
            {verifiable} verificables
          </span>
          <span
            className="text-xs font-mono px-2 py-0.5 rounded text-fg-muted border border-border"
            style={{ backgroundColor: 'var(--color-panel-alt)' }}
          >
            {sections} secciones
          </span>
        </div>
        <span className="text-fg-muted" style={{ fontSize: '12px' }}>{open ? '▲' : '▼'}</span>
      </button>

      {open && (
        <div className="px-4 py-3 bg-panel-alt">
          {/* Leyenda */}
          <div className="flex items-center gap-3 mb-3 text-fg-muted" style={{ fontSize: '10px', fontFamily: 'monospace' }}>
            <span style={{ color: '#22d3ee' }}>↗ verificable en dashboard</span>
            <span>~ solo via snapshot</span>
            <span>·</span>
            <span>{lab && !dataUiUrl ? 'Configura VITE_DATA_UI_URL para abrir paneles de Trading.' : 'Click en chip → ir al panel'}</span>
          </div>

          {/* Chips agrupados por sección */}
          <div className="flex flex-col gap-2">
            {Object.entries(grouped).map(([section, sectionBlocks]) => (
              <div key={section} className="flex flex-wrap items-start gap-1.5">
                {sectionBlocks.map((block, i) => (
                  <EvidenceChip
                    key={`${block.indicator}-${i}`}
                    block={block}
                    lab={lab}
                    dataUiUrl={dataUiUrl}
                    onClick={() => handleChipClick(block)}
                  />
                ))}
              </div>
            ))}
          </div>

          {/* Footer info */}
          <div className="mt-3 pt-2 border-t border-border">
            <p style={{ fontSize: '10px', color: 'var(--color-text-muted)', fontFamily: 'monospace' }}>
              {total} indicadores enviados a Claude en este análisis.
              Los no verificables ({total - verifiable}) están disponibles via{' '}
              <code className="text-fg-muted">GET /api/analysis/snapshot</code>.

[671 more lines in file. Use offset=601 to continue.]
            </p>
          </div>
        </div>
      )}
    </div>
  )
}

// ── HistoryPanel ──────────────────────────────────────────────────────────────

function DirectionDot({ direction }) {
  const cfg = {
    LARGOS:  { color: '#22c55e', icon: '▲' },
    CORTOS:  { color: '#f43f5e', icon: '▼' },
    ESPERAR: { color: '#f59e0b', icon: '◆' },
  }
  const d = direction?.toUpperCase()
  const c = cfg[d] || { color: '#94a3b8', icon: '·' }
  return (
    <span style={{ color: c.color, fontSize: '11px', fontWeight: 700 }}>
      {c.icon} {d || 'N/D'}
    </span>
  )
}

function fmtDateTime(isoStr) {
  if (!isoStr) return 'N/D'
  try {
    const d = new Date(isoStr)
    const dd = String(d.getUTCDate()).padStart(2, '0')
    const mo = String(d.getUTCMonth() + 1).padStart(2, '0')
    const hh = String(d.getUTCHours()).padStart(2, '0')
    const mm = String(d.getUTCMinutes()).padStart(2, '0')
    return `${dd}/${mo} ${hh}:${mm} UTC`
  } catch {
    return isoStr
  }
}

function HistoryPanel({ history, historyLoading, onLoad, onBack }) {
  if (historyLoading) {
    return (
      <div className="flex flex-col items-center justify-center py-16 gap-2">
        <span className="animate-spin text-2xl">⟳</span>
        <p className="text-xs text-fg-muted">Cargando historial...</p>
      </div>
    )
  }

  if (!history || history.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center py-16 gap-3">
        <span style={{ fontSize: '40px' }}>🗂️</span>
        <p className="text-sm text-center" style={{ color: 'var(--color-text-muted)', maxWidth: '280px' }}>
          Sin análisis en el historial. Genera el primero con el botón <strong className="text-fg-muted">Generar Análisis</strong>.
        </p>
        <button
          onClick={onBack}
          className="mt-2 text-xs px-3 py-1.5 rounded"
          style={{ backgroundColor: 'var(--color-surface-3)', color: 'var(--color-text-muted)', border: '1px solid var(--color-border-strong)' }}
        >
          ← Volver
        </button>
      </div>
    )
  }

  return (
    <div className="flex flex-col gap-1 p-5">
      <div className="flex items-center justify-between mb-3">
        <span className="text-sm font-semibold text-fg-dim">
          🗂️ Historial de Análisis
        </span>
        <span className="text-xs font-mono px-2 py-0.5 rounded text-fg-muted border border-border" style={{ backgroundColor: 'var(--color-panel-alt)' }}>
          {history.length} / 10
        </span>
      </div>

      {/* Bloque de evolución de sesgos */}
      {history.length >= 2 && (() => {
        const DIR_LABEL = {
          'LARGOS':  { label: 'LRG', color: '#22c55e', bg: '#0a2a20' },
          'CORTOS':  { label: 'CRT', color: '#ef4444', bg: '#2a0a0a' },
          'ESPERAR': { label: 'ESP', color: '#f59e0b', bg: '#2a1f0a' },
        }
        const recent = history.slice(0, Math.min(history.length, 5)).reverse()
        return (
          <div className="mb-3 px-1">
            <p className="text-xs mb-1.5 text-fg-muted">Evolución de sesgo (más antiguo → más reciente)</p>
            <div className="flex items-center gap-1.5 flex-wrap">
              {recent.map((item, i) => {
                const dir = item.executive?.direction || 'N/D'
                const cfg = DIR_LABEL[dir] || { label: dir.slice(0,3).toUpperCase(), color: '#94a3b8', bg: 'var(--color-surface-2)' }
                const isLast = i === recent.length - 1
                return (
                  <div key={i} className="flex items-center gap-1.5">
                    <span
                      className="text-xs font-mono font-bold px-2 py-0.5 rounded"
                      style={{
                        backgroundColor: cfg.bg,
                        color: cfg.color,
                        border: `1px solid ${cfg.color}40`,
                        boxShadow: isLast ? `0 0 6px ${cfg.color}30` : 'none',
                        opacity: 0.4 + (i / recent.length) * 0.6,
                      }}
                    >
                      {cfg.label}
                    </span>
                    {!isLast && <span style={{ color: 'var(--color-surface-3)', fontSize: '10px' }}>→</span>}
                  </div>
                )
              })}
              {history.length > 5 && (
                <span className="text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>+{history.length - 5} más</span>
              )}
            </div>
          </div>
        )
      })()}

      {history.map((item, idx) => {
        const exec = item.executive || {}
        const conf = item.confidence_metadata?.overall || 'N/D'
        const confColor = conf === 'ALTA' ? '#22c55e' : conf === 'MEDIA' ? '#f59e0b' : '#ef4444'
        const signal = exec.trade_signal || ''
        // Quitar emojis de señal para truncar limpio
        const signalClean = stripSignalEmoji(signal)
        const usage = item.llm_usage || {}

        return (
          <button
            key={idx}
            onClick={() => onLoad(idx)}
            className="w-full text-left rounded p-3 transition-colors bg-panel border border-border"
            onMouseEnter={(e) => {
              e.currentTarget.style.backgroundColor = 'var(--color-row-alt)'
              e.currentTarget.style.borderColor = 'var(--color-primary)'
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.backgroundColor = 'var(--color-panel)'
              e.currentTarget.style.borderColor = 'var(--color-border)'
            }}
          >
            {/* Fila 1: timestamp + dirección + confianza */}
            <div className="flex items-center justify-between mb-1">
              <span className="font-mono text-xs text-fg-muted">
                #{idx + 1} · {fmtDateTime(item.generated_at)}
              </span>
              <div className="flex items-center gap-2">
                <span className="text-xs font-mono px-1.5 rounded" style={{ backgroundColor: `${confColor}15`, color: confColor === '#ef4444' ? 'var(--color-text)' : confColor, border: `1px solid ${confColor === '#ef4444' ? confColor : confColor + '30'}` }}>
                  {conf}
                </span>
                <DirectionDot direction={exec.direction} />
              </div>
            </div>

            {/* Fila 2: señal / trade_signal */}
            {signalClean ? (
              <p className="text-xs font-mono" style={{ color: 'var(--color-text-muted)', overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis' }}>
                {signal.startsWith('🔍') ? '🔍' : '⚠️'} {signalClean.length > 80 ? signalClean.slice(0, 78) + '…' : signalClean}
              </p>
            ) : (
              <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>Sin señal</p>
            )}

            {/* Fila 3: sesgos */}
            {(exec.sesgo_corto || exec.sesgo_largo) && (
              <div className="flex gap-3 mt-1">
                {exec.sesgo_corto && (
                  <span className="text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>
                    CP: <span style={{ color: 'var(--color-text-muted)' }}>{exec.sesgo_corto.slice(0, 30)}{exec.sesgo_corto.length > 30 ? '…' : ''}</span>
                  </span>
                )}
                {exec.sesgo_largo && (
                  <span className="text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>
                    LP: <span style={{ color: 'var(--color-text-muted)' }}>{exec.sesgo_largo.slice(0, 30)}{exec.sesgo_largo.length > 30 ? '…' : ''}</span>
                  </span>
                )}
              </div>
            )}

            {/* Fila 4: modelo + tokens + costo */}
            {usage.model && (
              <div className="flex items-center gap-2 mt-1.5 flex-wrap">
                <span className="text-xs font-mono px-1.5 py-0.5 rounded" style={{ backgroundColor: 'var(--color-panel-alt)', color: 'var(--color-focus-ring)', border: '1px solid var(--color-border)' }}>
                  {usage.model.replace('claude-', 'C-').replace('gemini-', 'G-').replace('gpt-', 'GPT-')}
                </span>
                {usage.input_tokens != null && (
                  <span className="text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>
                    ↑{usage.input_tokens.toLocaleString('es-AR')} ↓{(usage.output_tokens || 0).toLocaleString('es-AR')} tok
                  </span>
                )}
                {usage.estimated_cost_usd != null && (
                  <span className="text-xs font-mono px-1.5 py-0.5 rounded" style={{ backgroundColor: '#0a2a20', color: '#22c55e', border: '1px solid #22c55e30' }}>
                    ${usage.estimated_cost_usd.toFixed(4)}
                  </span>
                )}
                {usage.latency_ms != null && (
                  <span className="text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>
                    {(usage.latency_ms / 1000).toFixed(1)}s
                  </span>
                )}
              </div>
            )}
          </button>
        )
      })}
    </div>
  )
}

// ── Panel principal ───────────────────────────────────────────────────────────

export default function AIAnalysisPanel() {
  const navigate = useNavigate()
  const {
    analysis,
    isLoading,
    error,
    lastGeneratedAt,
    latestGeneratedAt,
    userContext,
    history,
    historyLoading,
    models,
    selectedModel,
    selectedTemperature,
    modelsError,
    generateAnalysis,
    setUserContext,
    useMemory,
    setUseMemory,
    handleSelectModel,
    setSelectedTemperature,
    clearAnalysis,
    cancelAnalysis,
    loadHistoryItem,
  } = useAnalysis()

  const [view, setView] = useState(VIEWS.HISTORY)
  // Countdown de 60s tras generar (throttle del botón)
  // Un único interval iniciado al generar — no se recrea en cada tick
  const [countdown, setCountdown] = useState(0)
  const countdownRef = useRef(null)
  const [tweetsExpanded, setTweetsExpanded] = useState(false)

  const handleGenerate = useCallback(async () => {
    const success = await generateAnalysis()
    setView(VIEWS.CURRENT)
    // El countdown solo arranca si el análisis se generó exitosamente
    if (!success) return
    setCountdown(60)
    if (countdownRef.current) clearInterval(countdownRef.current)
    countdownRef.current = setInterval(() => {
      setCountdown((c) => {
        if (c <= 1) {
          clearInterval(countdownRef.current)
          countdownRef.current = null
          return 0
        }
        return c - 1
      })
    }, 1000)
  }, [generateAnalysis])

  const handleLoadHistory = useCallback(async (idx) => {
    await loadHistoryItem(idx)
    setView(VIEWS.CURRENT)
  }, [loadHistoryItem])

  // Cleanup del interval al desmontar
  useEffect(() => {
    return () => {
      if (countdownRef.current) {
        clearInterval(countdownRef.current)
        countdownRef.current = null
      }
    }
  }, [])

  const btnDisabled = isLoading || countdown > 0

  return (
    <div
      className="flex flex-col h-full overflow-y-auto text-fg"
      style={{ backgroundColor: 'var(--color-bg)' }}
    >
      {/* ── HEADER ─────────────────────────────────────────────────────── */}
      <div
        className="flex items-center justify-between px-5 py-3 sticky top-0 z-10 border-b border-border"
        style={{ backgroundColor: 'var(--color-panel)' }}
      >
        <div className="flex items-center gap-3">
          <div className="w-1.5 h-5 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
          <span className="font-semibold tracking-widest text-sm text-fg-dim">
            🤖 AI ANALYSIS ENGINE
          </span>
        </div>

        {/* Botones de vista + estado */}
        <div className="flex items-center gap-2">
          {isLoading && (
            <span className="text-xs font-mono animate-pulse text-fg-muted">
              ⏳ Analizando...
            </span>
          )}
          {!isLoading && lastGeneratedAt && !error && view === VIEWS.CURRENT && (
            <span className="text-xs font-mono px-2 py-0.5 rounded" style={{ backgroundColor: '#052e16', color: '#22c55e' }}>
              ✓ {fmtTime(lastGeneratedAt)}
            </span>
          )}
          {!isLoading && error && (
            <span className="text-xs font-mono px-2 py-0.5 rounded" style={{ backgroundColor: '#2d0a0a', color: '#f43f5e' }}>
              ✗ {error}
            </span>
          )}
          {/* Toggle historial */}
          <button
            onClick={() => setView((v) => v === VIEWS.HISTORY ? VIEWS.CURRENT : VIEWS.HISTORY)}
            className="flex items-center gap-1 text-xs px-2.5 py-1 rounded transition-colors"
            style={{
              backgroundColor: view === VIEWS.HISTORY ? 'var(--color-primary-wash)' : 'var(--color-surface-3)',
              color: view === VIEWS.HISTORY ? 'var(--color-focus-ring)' : 'var(--color-text-muted)',
              border: '1px solid ' + (view === VIEWS.HISTORY ? 'var(--color-primary)' : 'var(--color-border-strong)'),
            }}
            title="Historial de análisis"
          >
            🗂️
            {history.length > 0 && (
              <span className="font-mono font-bold">{history.length}</span>
            )}
          </button>
        </div>
      </div>

      {/* ── READ-ONLY DISCLAIMER ──────────────────────────────────────── */}
      <div
        className="flex items-center gap-2 px-5 py-1.5"
        style={{ backgroundColor: 'var(--color-panel-alt)', borderBottom: '1px solid var(--color-border-row)' }}
      >
        <span className="text-fg-muted" style={{ fontSize: '10px', fontFamily: 'monospace' }}>
          Lectura personal · No automatiza señales ni ejecución
        </span>
      </div>

      {/* ── VISTA HISTORIAL ────────────────────────────────────────────── */}
      {view === VIEWS.HISTORY && (
        <HistoryPanel
          history={history}
          historyLoading={historyLoading}
          onLoad={handleLoadHistory}
          onBack={() => setView(VIEWS.CURRENT)}
        />
      )}

      {/* ── CONTROLES — siempre visibles (independiente de la vista) ────── */}
      <div className="flex flex-col gap-3 px-5 pt-4 pb-2" style={{ borderTop: view === VIEWS.HISTORY ? '1px solid var(--color-border)' : 'none', marginTop: view === VIEWS.HISTORY ? 'auto' : '0' }}>
        <div>
          <div className="flex items-end justify-between mb-1">
            <label className="text-xs font-semibold text-fg-muted">
              Contexto adicional (opcional)
            </label>
            <span className="text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>
              {userContext.length}/500
            </span>
          </div>
          <textarea
            value={userContext}
            onChange={(e) => setUserContext(e.target.value.slice(0, 500))}
            placeholder="Eventos macro, noticias, sesión de mercado, sesgo previo..."
            rows={2}
            className="w-full rounded px-3 py-2 text-xs font-mono resize-none bg-panel border border-border text-fg-dim"
            style={{ outline: 'none' }}
          />

          {/* Selector de modelo y temperatura */}
          {models.length > 0 && (
            <div className="flex gap-2 mt-2 items-end flex-wrap">
              {/* Modelo */}
              <div className="flex flex-col gap-1 flex-1" style={{ minWidth: '180px' }}>
                <label className="text-xs" style={{ color: 'var(--color-text-muted)' }}>Modelo</label>
                <select
                  value={selectedModel || ''}
                  onChange={(e) => handleSelectModel(e.target.value)}
                  className="rounded px-2 py-1 text-xs font-mono bg-panel border border-border text-fg-dim"
                  style={{ outline: 'none' }}
                >
                  {models.map((m) => (
                    <option key={m.id} value={m.id}>{m.label}</option>
                  ))}
                </select>
              </div>

              {/* Temperatura — oculta para modelos de razonamiento que la descartan */}
              {models.find((m) => m.id === selectedModel)?.supports_temperature === false ? (
                <div className="flex flex-col gap-1" style={{ minWidth: '120px' }}>
                  <label className="text-xs" style={{ color: 'var(--color-text-muted)' }}>Temp</label>
                  <span
                    className="text-xs font-mono text-fg-muted"
                    style={{ paddingTop: '4px' }}
                    title="Este modelo de razonamiento no acepta el parámetro temperature; el backend lo omite."
                  >
                    N/A · fija
                  </span>
                </div>
              ) : (
                <div className="flex flex-col gap-1" style={{ minWidth: '120px' }}>
                  <div className="flex items-center justify-between">
                    <label className="text-xs" style={{ color: 'var(--color-text-muted)' }}>Temp</label>
                    <span
                      className="text-xs font-mono text-fg-muted"
                      title={models.find((m) => m.id === selectedModel)?.temp_note || ''}
                    >
                      {selectedTemperature?.toFixed(1) ?? '–'}
                      {models.find((m) => m.id === selectedModel)?.temp_recommended === selectedTemperature && (
                        <span style={{ color: '#22c55e', marginLeft: '3px' }} title="Temperatura recomendada para este modelo">★</span>
                      )}
                    </span>
                  </div>
                  <input
                    type="range"
                    min="0"
                    max="1"
                    step="0.1"
                    value={selectedTemperature ?? 0.5}
                    onChange={(e) => setSelectedTemperature(parseFloat(e.target.value))}
                    style={{ accentColor: 'var(--color-primary)', width: '100%', cursor: 'pointer' }}
                    title={models.find((m) => m.id === selectedModel)?.temp_note || ''}
                  />
                </div>
              )}
            </div>
          )}

          {/* modelsError — catálogo no disponible */}
          {modelsError && (
            <div
              className="flex items-center gap-2 rounded px-3 py-1.5 mb-2 text-xs font-mono"
              style={{ backgroundColor: '#2d0a0a', border: '1px solid #7f1d1d', color: '#fca5a5' }}
            >
              ⚠ {modelsError}
            </div>
          )}

          {/* Info del modelo seleccionado */}
          {models.length > 0 && selectedModel && (() => {
            const m = models.find((x) => x.id === selectedModel)
            if (!m) return null
            return (
              <p className="mt-1 text-xs font-mono" style={{ color: 'var(--color-text-muted)' }}>
                ~${((m.input_cost * 3 + m.output_cost * 2) / 1000).toFixed(4)} USD estimado
                · ctx {(m.context_window / 1000).toFixed(0)}K tokens
                {m.temp_note ? (
                  <span style={{ color: 'var(--color-text-muted)', marginLeft: '6px' }} title={m.temp_note}>ⓘ {m.temp_note.slice(0, 50)}{m.temp_note.length > 50 ? '…' : ''}</span>
                ) : null}
              </p>
            )
          })()}

          <div className="flex gap-2 mt-2 items-center flex-wrap">
            <button
              onClick={handleGenerate}
              disabled={btnDisabled}
              className="flex items-center gap-2 px-4 py-2 rounded text-sm font-semibold transition-colors"
              style={{
                backgroundColor: btnDisabled ? 'var(--color-surface-3)' : 'var(--color-primary)',
                color: btnDisabled ? 'var(--color-text-muted)' : 'var(--color-text)',
                cursor: btnDisabled ? 'not-allowed' : 'pointer',
              }}
            >
              {isLoading ? <span className="animate-spin">⟳</span> : '⚡'}
              {isLoading
                ? 'Analizando... (30-40s)'
                : countdown > 0
                ? `Esperar ${countdown}s`
                : 'Generar Análisis'}
            </button>

            {/* Toggle de memoria */}
            <button
              onClick={() => setUseMemory((v) => !v)}
              className="flex items-center gap-1.5 px-3 py-2 rounded text-xs transition-colors"
              title={useMemory
                ? 'Memoria activa: el modelo verá el resumen del análisis anterior'
                : 'Memoria desactivada: cada análisis empieza desde cero'}
              style={{
                backgroundColor: useMemory ? 'var(--color-primary-wash)' : 'var(--color-surface-3)',
                color: useMemory ? 'var(--color-focus-ring)' : 'var(--color-text-muted)',
                border: '1px solid ' + (useMemory ? 'var(--color-primary)' : 'var(--color-border-strong)'),
              }}
            >
              {useMemory ? '🧠' : '🔲'} Memoria
            </button>

            {isLoading && (
              <button
                onClick={cancelAnalysis}
                className="px-3 py-2 rounded text-xs transition-colors"
                style={{ backgroundColor: '#2d0a0a', color: '#f87171', border: '1px solid #7f1d1d' }}
                title="Deja de esperar y libera el estado. La llamada al proveedor puede seguir corriendo pero su resultado se descartará."
              >
                Cancelar
              </button>
            )}
            {analysis && !isLoading && (
              <button
                onClick={clearAnalysis}
                className="px-3 py-2 rounded text-xs transition-colors text-fg-muted"
                style={{ backgroundColor: 'var(--color-surface-3)', border: '1px solid var(--color-border-strong)' }}
              >
                Limpiar
              </button>
            )}
          </div>
        </div>
      </div>

      {/* ── VISTA PRINCIPAL (CURRENT) ───────────────────────────────────── */}
      {view === VIEWS.CURRENT && (
      <div className="flex flex-col gap-4 px-5 pb-5">

        {/* ESTADO VACÍO */}
        {!analysis && !isLoading && !error && (
          <div className="flex flex-col items-center justify-center py-16 gap-3">
            <span style={{ fontSize: '48px' }}>📈</span>
            <p className="text-sm text-center" style={{ color: 'var(--color-text-muted)', maxWidth: '300px' }}>
              Sin análisis previo. Añade contexto opcional y haz clic en <strong className="text-fg-muted">Generar Análisis</strong>.
            </p>
          </div>
        )}

        {/* Loading skeleton */}
        {isLoading && !analysis && (
          <div className="flex flex-col gap-3 animate-pulse">
            {[1, 2, 3, 4].map((i) => (
              <div
                key={i}
                className="rounded h-12 bg-panel"
              />
            ))}
            <p className="text-center text-xs" style={{ color: 'var(--color-text-muted)' }}>
              Consultando a Claude... puede tardar 30-40 segundos
            </p>
          </div>
        )}

        {/* ANÁLISIS */}
        {analysis && (
          <>
            {/* Badge "viendo historial": compara contra latestGeneratedAt
                (solo se actualiza al generar, no al cargar del historial) */}
            {latestGeneratedAt && analysis.generated_at && analysis.generated_at !== latestGeneratedAt && (
              <div
                className="flex items-center justify-between rounded px-3 py-2"
                style={{ backgroundColor: '#1c1507', border: '1px solid #f59e0b30' }}
              >
                <span className="text-xs font-mono" style={{ color: '#f59e0b' }}>
                  📂 Viendo análisis del historial · {fmtTime(analysis.generated_at)}
                </span>
                <button
                  onClick={() => loadHistoryItem(0)}
                  className="text-xs px-2 py-0.5 rounded"
                  style={{ backgroundColor: 'var(--color-surface-3)', color: 'var(--color-text-muted)', border: '1px solid var(--color-border-strong)' }}
                >
                  Ver el más reciente
                </button>
              </div>
            )}

            {/* Parse warnings — errores de parseo del modelo */}
            {analysis.parse_warnings?.some((w) => w.type === 'parse_error') && (
              <div
                className="rounded px-4 py-3 mb-2"
                style={{ backgroundColor: '#1c0a0a', border: '1px solid #7f1d1d' }}
              >
                <p className="text-xs font-semibold mb-1" style={{ color: '#f87171' }}>
                  ⚠ Parseo incompleto — algunas secciones no se encontraron
                </p>
                {analysis.parse_warnings
                  .filter((w) => w.type === 'parse_error')
                  .map((w, i) => (
                    <p key={i} className="text-xs font-mono" style={{ color: '#fca5a5' }}>
                      {w.message}
                    </p>
                  ))}
              </div>
            )}

            {/* Contradicciones de fidelidad — narrativa vs datos */}
            {analysis.parse_warnings?.some((w) => w.type === 'fidelity_contradiction') && (
              <div className="rounded px-4 py-3" style={{ backgroundColor: '#1c1507', border: '1px solid #f59e0b40' }}>
                <p className="text-xs font-semibold mb-1.5" style={{ color: '#f59e0b' }}>
                  ⚠ Contradicciones narrativa vs datos
                </p>
                {analysis.parse_warnings
                  .filter((w) => w.type === 'fidelity_contradiction')
                  .map((w, i) => (
                    <p key={i} className="text-xs font-mono" style={{ color: '#fcd34d', lineHeight: '1.5' }}>
                      • {w.message}
                    </p>
                  ))}
                <p className="text-xs font-mono mt-1.5" style={{ color: '#854d0e' }}>
                  El modelo afirmó algo que el snapshot contradice. Verificá el panel correspondiente.
                </p>
              </div>
            )}

            {/* Scorecard del call anterior */}
            <ScorecardBadge scorecard={analysis.prev_scorecard} />

            {/* Resumen ejecutivo */}
            <ExecutiveSummary executive={analysis.executive} />

            {/* Evidence blocks — trazabilidad Fase 5 */}
            <EvidenceBlocks
              blocks={analysis.evidence_blocks}
              navigate={navigate}
            />

            {/* Tweets (colapsable) */}
            <div className="rounded border border-border">
              <button
                className="w-full flex items-center justify-between px-4 py-2 text-left bg-panel"
                onClick={() => setTweetsExpanded((v) => !v)}
              >
                <span className="text-sm font-semibold text-fg-dim">
                  🐦 Tweets de Análisis
                </span>
                <span className="text-fg-muted" style={{ fontSize: '12px' }}>{tweetsExpanded ? '▲' : '▼'}</span>
              </button>
              {tweetsExpanded && (
                <div className="px-4 py-3 bg-panel-alt">
                  <TweetPanel tweets={analysis.tweets} parseWarnings={analysis.parse_warnings} />
                </div>
              )}
            </div>

            {/* Acordeón de secciones */}
            <div>
              <Accordion title="📊 Paso 1 — Interpretación por Timeframe" defaultOpen={true} markdown>
                {analysis.sections?.step1 || 'Sin datos'}
              </Accordion>
              <Accordion title="🔍 Paso 2 — Señales Clave" defaultOpen={true} markdown>
                {analysis.sections?.step2 || ''}
              </Accordion>
              <Accordion title="🔗 Paso 3 — Análisis Convergente" defaultOpen={true} markdown>
                {analysis.sections?.step3 || ''}
              </Accordion>
              <Accordion title="⚡ Paso 4 — Plan de Acción" defaultOpen={true} markdown>
                {analysis.sections?.step4 || ''}
              </Accordion>
              <Accordion title="📋 Resumen Ejecutivo (texto completo)" defaultOpen={false}>
                {analysis.sections?.summary || ''}
              </Accordion>
              {analysis.reasoning && (
                <Accordion title="🧠 Razonamiento del modelo (auditoría)" defaultOpen={false} markdown>
                  {analysis.reasoning}
                </Accordion>
              )}
              <Accordion title="📄 Respuesta completa (raw)" defaultOpen={false}>
                {analysis.raw || ''}
              </Accordion>
            </div>
          </>
        )}
      </div>
      )}
    </div>
  )
}
