import { useState, useEffect, useRef, useCallback } from 'react'
import useAnalysis from '../hooks/useAnalysis'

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

// ── Componentes internos ──────────────────────────────────────────────────────

function DirectionBadge({ direction }) {
  if (!direction) return <span style={{ color: '#475569' }}>N/D</span>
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
        backgroundColor: copied ? '#052e16' : '#1e293b',
        color: copied ? '#22c55e' : '#94a3b8',
        border: '1px solid ' + (copied ? '#22c55e' : '#334155'),
      }}
    >
      {copied ? '✓ Copiado' : '📋 Copiar'}
    </button>
  )
}

function Accordion({ title, children, defaultOpen = false }) {
  const [open, setOpen] = useState(defaultOpen)

  return (
    <div className="rounded mb-2" style={{ border: '1px solid #1e293b' }}>
      <button
        className="w-full flex items-center justify-between px-4 py-2 text-left text-sm font-semibold"
        style={{ backgroundColor: '#111827', color: '#94a3b8' }}
        onClick={() => setOpen((o) => !o)}
      >
        <span>{title}</span>
        <span style={{ color: '#475569', fontSize: '12px' }}>{open ? '▲' : '▼'}</span>
      </button>
      {open && (
        <div
          className="px-4 py-3 font-mono text-xs whitespace-pre-wrap overflow-x-auto"
          style={{ backgroundColor: '#0d1117', color: '#cbd5e1', lineHeight: '1.6' }}
        >
          {children}
        </div>
      )}
    </div>
  )
}

function TweetPanel({ tweets }) {
  const tabs = [
    { key: 'a', label: 'Ext. 1' },
    { key: 'b', label: 'Ext. 2' },
    { key: 'c', label: 'Est. 1' },
    { key: 'd', label: 'Est. 2' },
  ]
  const [active, setActive] = useState('a')
  const currentTweet = tweets?.[active] || ''

  return (
    <div>
      {/* Tabs */}
      <div className="flex gap-1 mb-2">
        {tabs.map((t) => (
          <button
            key={t.key}
            onClick={() => setActive(t.key)}
            className="px-3 py-1 rounded text-xs font-mono transition-colors"
            style={{
              backgroundColor: active === t.key ? '#1e3a5f' : '#1e293b',
              color: active === t.key ? '#3b82f6' : '#64748b',
              border: '1px solid ' + (active === t.key ? '#3b82f6' : '#334155'),
            }}
          >
            {t.label}
          </button>
        ))}
      </div>

      {/* Tweet content */}
      <div
        className="rounded p-3 font-mono text-xs whitespace-pre-wrap"
        style={{ backgroundColor: '#0d1117', border: '1px solid #1e3a5f', color: '#cbd5e1', lineHeight: '1.6', minHeight: '80px' }}
      >
        {currentTweet || <span style={{ color: '#334155' }}>Sin contenido para esta versión.</span>}
      </div>

      {/* Footer */}
      <div className="flex items-center justify-between mt-1 px-1">
        <span className="text-xs" style={{ color: '#334155' }}>
          {currentTweet.length} caracteres
        </span>
        <CopyButton text={currentTweet} />
      </div>
    </div>
  )
}

function ExecutiveSummary({ executive }) {
  if (!executive || !executive.trade_signal) return null

  return (
    <div
      className="rounded p-4 mb-4"
      style={{ backgroundColor: '#0a0f1a', border: '1px solid #1e3a5f' }}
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

function ExecRow({ label, value, children }) {
  return (
    <>
      <span className="py-0.5 font-semibold" style={{ color: '#475569' }}>{label}</span>
      <span className="py-0.5" style={{ color: '#94a3b8' }}>
        {children || value || <span style={{ color: '#334155' }}>N/D</span>}
      </span>
    </>
  )
}

// ── Panel principal ───────────────────────────────────────────────────────────

export default function AIAnalysisPanel() {
  const {
    analysis,
    isLoading,
    error,
    lastGeneratedAt,
    userContext,
    generateAnalysis,
    setUserContext,
    clearAnalysis,
  } = useAnalysis()

  // Countdown de 60s tras generar (throttle del botón)
  const [countdown, setCountdown] = useState(0)
  const countdownRef = useRef(null)
  const [tweetsExpanded, setTweetsExpanded] = useState(false)

  const handleGenerate = useCallback(async () => {
    await generateAnalysis()
    setCountdown(60)
  }, [generateAnalysis])

  useEffect(() => {
    if (countdown <= 0) return
    countdownRef.current = setInterval(() => {
      setCountdown((c) => {
        if (c <= 1) {
          clearInterval(countdownRef.current)
          return 0
        }
        return c - 1
      })
    }, 1000)
    return () => clearInterval(countdownRef.current)
  }, [countdown])

  const btnDisabled = isLoading || countdown > 0

  return (
    <div
      className="flex flex-col h-full overflow-y-auto"
      style={{ backgroundColor: '#0a0e17', color: '#e2e8f0' }}
    >
      {/* ── HEADER ─────────────────────────────────────────────────────── */}
      <div
        className="flex items-center justify-between px-5 py-3 sticky top-0 z-10"
        style={{ backgroundColor: '#0d1320', borderBottom: '1px solid #1e293b' }}
      >
        <div className="flex items-center gap-3">
          <div className="w-1.5 h-5 rounded" style={{ backgroundColor: '#3b82f6' }} />
          <span className="font-semibold tracking-widest text-sm" style={{ color: '#94a3b8' }}>
            🤖 AI ANALYSIS ENGINE
          </span>
        </div>

        {/* Badge de estado */}
        {isLoading && (
          <span className="text-xs font-mono animate-pulse" style={{ color: '#475569' }}>
            ⏳ Analizando mercado...
          </span>
        )}
        {!isLoading && lastGeneratedAt && !error && (
          <span className="text-xs font-mono px-2 py-0.5 rounded" style={{ backgroundColor: '#052e16', color: '#22c55e' }}>
            ✓ Generado: {fmtTime(lastGeneratedAt)}
          </span>
        )}
        {!isLoading && error && (
          <span className="text-xs font-mono px-2 py-0.5 rounded" style={{ backgroundColor: '#2d0a0a', color: '#f43f5e' }}>
            ✗ {error}
          </span>
        )}
      </div>

      {/* ── CONTENIDO ──────────────────────────────────────────────────── */}
      <div className="flex flex-col gap-4 p-5">

        {/* INPUT */}
        <div>
          <div className="flex items-end justify-between mb-1">
            <label className="text-xs font-semibold" style={{ color: '#475569' }}>
              Contexto adicional (opcional)
            </label>
            <span className="text-xs font-mono" style={{ color: '#334155' }}>
              {userContext.length}/500
            </span>
          </div>
          <textarea
            value={userContext}
            onChange={(e) => setUserContext(e.target.value.slice(0, 500))}
            placeholder="Eventos macro, noticias, sesión de mercado, sesgo previo..."
            rows={3}
            className="w-full rounded px-3 py-2 text-xs font-mono resize-none"
            style={{
              backgroundColor: '#111827',
              border: '1px solid #1e293b',
              color: '#94a3b8',
              outline: 'none',
            }}
          />

          <div className="flex gap-2 mt-2">
            <button
              onClick={handleGenerate}
              disabled={btnDisabled}
              className="flex items-center gap-2 px-4 py-2 rounded text-sm font-semibold transition-colors"
              style={{
                backgroundColor: btnDisabled ? '#1e293b' : '#1d4ed8',
                color: btnDisabled ? '#475569' : '#e2e8f0',
                cursor: btnDisabled ? 'not-allowed' : 'pointer',
              }}
            >
              {isLoading ? (
                <span className="animate-spin">⟳</span>
              ) : (
                '⚡'
              )}
              {isLoading
                ? 'Analizando... (30-40s)'
                : countdown > 0
                ? `Esperar ${countdown}s`
                : 'Generar Análisis'}
            </button>

            {analysis && (
              <button
                onClick={clearAnalysis}
                className="px-3 py-2 rounded text-xs transition-colors"
                style={{ backgroundColor: '#1e293b', color: '#475569', border: '1px solid #334155' }}
              >
                Limpiar
              </button>
            )}
          </div>

          {/* Nota de costo estimado */}
          <p className="mt-1 text-xs" style={{ color: '#1e293b' }}>
            ~$0,04 USD por análisis · claude-sonnet-4-6 · máx 4096 tokens
          </p>
        </div>

        {/* ESTADO VACÍO */}
        {!analysis && !isLoading && !error && (
          <div className="flex flex-col items-center justify-center py-16 gap-3">
            <span style={{ fontSize: '48px' }}>📈</span>
            <p className="text-sm text-center" style={{ color: '#334155', maxWidth: '300px' }}>
              Sin análisis previo. Añade contexto opcional y haz clic en <strong style={{ color: '#475569' }}>Generar Análisis</strong>.
            </p>
          </div>
        )}

        {/* Loading skeleton */}
        {isLoading && !analysis && (
          <div className="flex flex-col gap-3 animate-pulse">
            {[1, 2, 3, 4].map((i) => (
              <div
                key={i}
                className="rounded h-12"
                style={{ backgroundColor: '#111827' }}
              />
            ))}
            <p className="text-center text-xs" style={{ color: '#334155' }}>
              Consultando a Claude... puede tardar 30-40 segundos
            </p>
          </div>
        )}

        {/* ANÁLISIS */}
        {analysis && (
          <>
            {/* Resumen ejecutivo */}
            <ExecutiveSummary executive={analysis.executive} />

            {/* Tweets (colapsable) */}
            <div
              className="rounded"
              style={{ border: '1px solid #1e293b' }}
            >
              <button
                className="w-full flex items-center justify-between px-4 py-2 text-left"
                style={{ backgroundColor: '#111827' }}
                onClick={() => setTweetsExpanded((v) => !v)}
              >
                <span className="text-sm font-semibold" style={{ color: '#94a3b8' }}>
                  🐦 Tweets de Análisis
                </span>
                <span style={{ color: '#475569', fontSize: '12px' }}>{tweetsExpanded ? '▲' : '▼'}</span>
              </button>
              {tweetsExpanded && (
                <div className="px-4 py-3" style={{ backgroundColor: '#0d1117' }}>
                  <TweetPanel tweets={analysis.tweets} />
                </div>
              )}
            </div>

            {/* Acordeón de secciones */}
            <div>
              <Accordion title="📊 Paso 1 — Interpretación por Timeframe" defaultOpen={true}>
                {analysis.sections?.step1 || analysis.raw?.split('PASO 2')[0] || 'Sin datos'}
              </Accordion>
              <Accordion title="🔍 Paso 2 — Señales Clave" defaultOpen={true}>
                {analysis.sections?.step2 || ''}
              </Accordion>
              <Accordion title="🔗 Paso 3 — Análisis Convergente" defaultOpen={true}>
                {analysis.sections?.step3 || ''}
              </Accordion>
              <Accordion title="⚡ Paso 4 — Plan de Acción" defaultOpen={true}>
                {analysis.sections?.step4 || ''}
              </Accordion>
              <Accordion title="📋 Resumen Ejecutivo (texto completo)" defaultOpen={false}>
                {analysis.sections?.summary || ''}
              </Accordion>
              <Accordion title="📄 Respuesta completa (raw)" defaultOpen={false}>
                {analysis.raw || ''}
              </Accordion>
            </div>
          </>
        )}
      </div>
    </div>
  )
}
