/**
 * CachePanel — gestión del Indicator Cache Nautilus (canónico) desde el UI.
 *
 * Muestra cobertura actual del cache Nautilus (el que alimenta el Cribado /
 * screening) y permite buildear días faltantes sin terminal. El cache legacy
 * quedó fuera del flujo canónico y ya no se maneja desde acá.
 * Polling de status cada 8s en idle, cada 2s cuando hay job activo.
 */
import { useState, useEffect, useRef, useCallback } from 'react'

const styles: Record<string, any> = {
  panel: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: 12,
    marginBottom: 8,
  },
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 10,
  },
  title: {
    color: '#9ca3af',
    fontSize: 11,
    fontWeight: 'bold',
    letterSpacing: '0.04em',
    textTransform: 'uppercase',
  },
  statusRow: {
    display: 'flex',
    gap: 14,
    marginBottom: 8,
    color: '#d1d5db',
    fontSize: 11,
    flexWrap: 'wrap',
  },
  statusItem: {
    display: 'flex',
    flexDirection: 'column',
    minWidth: 80,
  },
  statusLabel: { color: '#6b7280', fontSize: 9, textTransform: 'uppercase' },
  statusValue: { color: '#e5e7eb', fontSize: 12, fontWeight: 'bold' },
  rangeLine: { color: '#9ca3af', fontSize: 10 },
  warning: { color: '#fbbf24', fontSize: 10, marginTop: 4 },
  formRow: { display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6 },
  input: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    fontSize: 11,
    padding: '4px 6px',
    width: 110,
  },
  btn: {
    background: '#0ea5e9',
    border: 'none',
    borderRadius: 4,
    color: 'white',
    fontSize: 11,
    fontWeight: 'bold',
    padding: '5px 10px',
    cursor: 'pointer',
  },
  btnSecondary: {
    background: 'transparent',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#9ca3af',
    fontSize: 11,
    padding: '5px 10px',
    cursor: 'pointer',
  },
  btnDanger: {
    background: 'transparent',
    border: '1px solid #b91c1c',
    borderRadius: 4,
    color: '#fca5a5',
    fontSize: 10,
    padding: '3px 8px',
    cursor: 'pointer',
  },
  jobBox: {
    background: '#0f172a',
    border: '1px solid #1e3a5f',
    borderRadius: 4,
    padding: 8,
    marginTop: 6,
    fontSize: 10,
    color: '#9ca3af',
  },
  jobStatusBadge: (status) => ({
    display: 'inline-block',
    padding: '1px 6px',
    borderRadius: 3,
    fontSize: 9,
    fontWeight: 'bold',
    color: 'white',
    background:
      status === 'running' ? '#0ea5e9' :
      status === 'completed' ? '#16a34a' :
      status === 'failed' ? '#dc2626' :
      status === 'cancelled' ? '#737373' : '#525252',
  }),
  logTail: {
    fontFamily: 'monospace',
    fontSize: 9,
    background: '#020617',
    padding: 6,
    marginTop: 6,
    borderRadius: 3,
    maxHeight: 140,
    overflowY: 'auto',
    whiteSpace: 'pre-wrap',
  },
}

// Mantener same-origin/proxy por defecto; override explícito para Lab separado.
const API_BASE = import.meta.env.VITE_LAB_URL || ''

function todayUtcIso() {
  return new Date().toISOString().slice(0, 10)
}

function CachePanel() {
  const [status, setStatus] = useState<any>(null)
  const [job, setJob] = useState<any>(null)
  const [dateFrom, setDateFrom] = useState('2026-01-01')
  const [dateTo, setDateTo] = useState(todayUtcIso())
  const [workers, setWorkers] = useState<any>(8)
  const [chunkDays, setChunkDays] = useState<any>(30)
  const [warmupDays, setWarmupDays] = useState<any>(60) // ADR-0012: default bumped 14 -> 60
  const [error, setError] = useState<any>(null)
  const [busy, setBusy] = useState(false)
  const pollTimer = useRef<any>(null)
  const jobRef = useRef<any>(null)
  const dateFromTouched = useRef(false)
  const dateToTouched = useRef(false)

  const fetchNautilusStatus = useCallback(async () => {
    try {
      // Fuente única: el cache Nautilus (canónico), enriquecido con los campos
      // ricos de cobertura. Pasamos el rango del form para que el reporte de
      // coverage (uncovered_dates/build_command) matchee lo que el usuario pide.
      const qs = `?symbol=btcusdt&date_from=${encodeURIComponent(dateFrom)}&date_to=${encodeURIComponent(dateTo)}`
      const r = await fetch(`${API_BASE}/api/cache/nautilus-status${qs}`)
      if (!r.ok) throw new Error(`HTTP ${r.status}`)
      const j = await r.json()
      // Limpiar el error SOLO al recuperar (éxito) — no al arrancar el fetch,
      // para no borrar un error de build en el próximo poll idle.
      setError(null)
      setStatus(j)
      // Si el cache tiene data, pre-popular date_from con el primer día disponible
      if (j.data_first_day && !dateFromTouched.current) {
        setDateFrom(j.data_first_day)
      }
      if (j.data_last_day && !dateToTouched.current) {
        setDateTo(j.data_last_day)
      }
    } catch (e) {
      setError(`Cache status: ${e.message}`)
    }
  }, [dateFrom, dateTo])

  const handleBuildNautilus = async (from, to) => {
    setError(null)
    setBusy(true)
    try {
      const r = await fetch(`${API_BASE}/api/cache/build-nautilus`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          date_from: from,
          date_to: to,
          symbol: 'btcusdt',
          workers: Math.max(1, Math.min(32, parseInt(workers, 10) || 1)),
          chunk_days: Math.max(1, Math.min(365, parseInt(chunkDays, 10) || 30)),
          warmup_days: Math.max(0, Math.min(90, parseInt(warmupDays, 10) || 0)),
        }),
      })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        throw new Error(detail.detail || `HTTP ${r.status}`)
      }
      const j = await r.json()
      jobRef.current = j
      setJob(j)
      // Refresh coverage after kickoff (job will fill gaps)
      setTimeout(fetchNautilusStatus, 800)
    } catch (e) {
      setError(`Build: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }

  const fetchActiveJob = useCallback(async () => {
    try {
      const r = await fetch(`${API_BASE}/api/cache/jobs`)
      if (!r.ok) return
      const jobs = await r.json()
      // Job activo o último completado
      const active = jobs.find((j) => j.status === 'running' || j.status === 'queued')
      if (active) {
        const r2 = await fetch(`${API_BASE}/api/cache/jobs/${active.job_id}`)
        if (r2.ok) {
          const nextJob = await r2.json()
          jobRef.current = nextJob
          setJob(nextJob)
        }
        return
      }
      const latest = jobs[0]
      const currentJob = jobRef.current
      if (latest && (
        !currentJob
        || currentJob.job_id !== latest.job_id
        || currentJob.status !== latest.status
      )) {
        const r2 = await fetch(`${API_BASE}/api/cache/jobs/${latest.job_id}`)
        if (r2.ok) {
          const nextJob = await r2.json()
          jobRef.current = nextJob
          setJob(nextJob)
        }
      }
    } catch (_e) {
      // silencio — endpoint puede no estar
    }
  }, [])

  // Polling adaptativo: rápido si hay job activo, lento en idle
  useEffect(() => {
    fetchNautilusStatus()
    fetchActiveJob()
    return () => { if (pollTimer.current) clearInterval(pollTimer.current) }
  }, [fetchActiveJob, fetchNautilusStatus])

  useEffect(() => {
    if (pollTimer.current) clearInterval(pollTimer.current)
    const isActive = job?.status === 'running' || job?.status === 'queued'
    const interval = isActive ? 2000 : 8000
    pollTimer.current = setInterval(() => {
      fetchActiveJob()
      if (!isActive) {
        fetchNautilusStatus()
      }
    }, interval)
    return () => { if (pollTimer.current) clearInterval(pollTimer.current) }
    // dateFrom/dateTo incluidos: fetchNautilusStatus manda el rango del form
    // en la query string (uncovered_dates/build_command dependen de él). Sin
    // estas deps, editar las fechas no re-armaba el interval y los polls de
    // fondo seguían pegándole al rango viejo.
  }, [job?.status, dateFrom, dateTo, fetchActiveJob, fetchNautilusStatus])

  const handleCancel = async () => {
    if (!job?.job_id) return
    try {
      await fetch(`${API_BASE}/api/cache/jobs/${job.job_id}/cancel`, { method: 'POST' })
    } catch (e) {
      setError(`Cancel: ${e.message}`)
    }
  }

  if (!status) {
    // Si el PRIMER fetch falló, no quedarse pegado en "Cargando..." para
    // siempre — mostrar el error + una forma de reintentar.
    if (error) {
      return (
        <div className="bg-panel" style={styles.panel}>
          <div style={styles.header}>
            <div style={styles.title}>Indicator Cache (Nautilus)</div>
            <button style={styles.btnSecondary} onClick={fetchNautilusStatus}>↻ Reintentar</button>
          </div>
          <div style={{ color: '#fca5a5', fontSize: 11 }}>{error}</div>
        </div>
      )
    }
    return (
      <div className="bg-panel" style={styles.panel}>
        <div style={styles.header}>
          <div style={styles.title}>Indicator Cache (Nautilus)</div>
        </div>
        <div style={{ color: '#6b7280', fontSize: 11 }}>Cargando...</div>
      </div>
    )
  }

  // Un 200 "degradado" (falló el check de coverage o el escaneo del cache
  // dir) no debe mostrar ceros engañosos — mostrar un estado explícito de
  // cobertura desconocida.
  const scanErrorMsg = status.error || status.rich_scan_error || null

  // Calcular missing dentro del rango seleccionado (date_from, date_to).
  // Cruza data_days_list (con data) contra cached_days_list (ya construidos)
  // y filtra por el rango actual del form. Esto hace que el contador FALTAN
  // y el boton "Buildear faltantes" reflejen lo que el usuario realmente
  // necesita para el rango pedido, no el global del cache.
  const cachedSet = new Set(status.cached_days_list || [])
  const dataInRange = (status.data_days_list || []).filter(
    (d) => d >= dateFrom && d <= dateTo,
  )
  const missingInRange = dataInRange.filter((d) => !cachedSet.has(d))
  const missingCountInRange = missingInRange.length
  const hasGaps = missingCountInRange > 0
  const isActive = job?.status === 'running' || job?.status === 'queued'

  return (
    <div className="bg-panel" style={styles.panel}>
      <div style={styles.header}>
        {/* Sin "precise": el payload de /nautilus-status no trae campo `mode`
            (era un literal hardcodeado que no reflejaba nada real). */}
        <div style={styles.title}>Indicator Cache (Nautilus) · {status.symbol}</div>
        <button style={styles.btnSecondary} onClick={fetchNautilusStatus} disabled={busy}>↻</button>
      </div>

      {scanErrorMsg && (
        <div style={{ color: '#fca5a5', fontSize: 10, marginBottom: 8 }}>
          ⚠ Cobertura desconocida — falló el escaneo del cache: {scanErrorMsg}
        </div>
      )}

      <div style={styles.statusRow}>
        <div style={styles.statusItem}>
          <span style={styles.statusLabel}>Cacheado</span>
          <span style={styles.statusValue}>{status.cached_days} dias</span>
        </div>
        <div style={styles.statusItem}>
          <span style={styles.statusLabel}>Tamaño</span>
          <span style={styles.statusValue}>{status.total_size_mb} MB</span>
        </div>
        <div style={styles.statusItem}>
          <span style={styles.statusLabel}>Data disp.</span>
          <span style={styles.statusValue}>{status.data_days} dias</span>
        </div>
        <div style={styles.statusItem}>
          <span style={styles.statusLabel}>Faltan (rango)</span>
          <span style={{
            ...styles.statusValue,
            color: hasGaps ? '#fbbf24' : '#16a34a',
          }} title={`${missingCountInRange} días con data y SIN cache en [${dateFrom}, ${dateTo}]. Global: ${status.missing_days}`}>
            {missingCountInRange}
          </span>
        </div>
      </div>

      {(status.cached_first_day || status.data_first_day) && (
        <div style={styles.rangeLine}>
          Cache: {status.cached_first_day || '—'} → {status.cached_last_day || '—'} ·
          Data: {status.data_first_day || '—'} → {status.data_last_day || '—'}
        </div>
      )}

      {status.code_hash_warning && (
        <div style={styles.warning}>
          ⚠ Hay artefactos stale en disco (construidos con otro código —
          seguros de borrar). El rebuild escribe archivos NUEVOS y deja los
          viejos ahí; este warning no se auto-limpia. Considerar rebuildear
          si tocaste backend_nautilus/indicators/*.
        </div>
      )}

      {/* Build form */}
      <div style={{ marginTop: 10, paddingTop: 10, borderTop: '1px solid #1f2937' }}>
        <div style={styles.formRow}>
          <span style={{ color: '#9ca3af', fontSize: 10 }}>Desde:</span>
          <input
            style={styles.input}
            type="text"
            value={dateFrom}
            onChange={(e) => { dateFromTouched.current = true; setDateFrom(e.target.value) }}
            placeholder="YYYY-MM-DD"
            disabled={isActive}
          />
          <span style={{ color: '#9ca3af', fontSize: 10 }}>Hasta:</span>
          <input
            style={styles.input}
            type="text"
            value={dateTo}
            onChange={(e) => { dateToTouched.current = true; setDateTo(e.target.value) }}
            placeholder="YYYY-MM-DD"
            disabled={isActive}
          />
        </div>
        <div style={styles.formRow}>
          <span style={{ color: '#9ca3af', fontSize: 10 }}>Workers:</span>
          <input
            style={{ ...styles.input, width: 50 }}
            type="number"
            min={1}
            max={32}
            value={workers}
            onChange={(e) => setWorkers(e.target.value)}
            disabled={isActive}
            title="Cantidad de cores en paralelo. Cada worker procesa UN chunk continuo."
          />
          <span style={{ color: '#9ca3af', fontSize: 10 }}>Chunk dias:</span>
          <input
            style={{ ...styles.input, width: 50 }}
            type="number"
            min={1}
            max={365}
            value={chunkDays}
            onChange={(e) => setChunkDays(e.target.value)}
            disabled={isActive}
            title="Tamano de cada chunk en dias. Dentro del chunk el replay es continuo (indicators acumulan cross-day). Mas chico = mas paralelismo, mas overhead warmup."
          />
          <span style={{ color: '#9ca3af', fontSize: 10 }}>Warmup dias:</span>
          <input
            style={{ ...styles.input, width: 50 }}
            type="number"
            min={0}
            max={90}
            value={warmupDays}
            onChange={(e) => setWarmupDays(e.target.value)}
            disabled={isActive}
            title="Dias previos a cada chunk que se replayan SIN escribir (warmup de indicators cross-day como volume_15m_percentile, vwap_weekly). 0 = sin warmup."
          />
        </div>
        <div style={{ color: '#6b7280', fontSize: 9, marginBottom: 6, marginLeft: 2 }}>
          Cada chunk replay {Math.max(0, parseInt(warmupDays, 10) || 0) + (parseInt(chunkDays, 10) || 30)}d
          (warmup {parseInt(warmupDays, 10) || 0}d + save {parseInt(chunkDays, 10) || 30}d).
          Indicators cross-day correctos desde el dia 1 del chunk guardado.
        </div>
        <div style={{ display: 'flex', gap: 6 }}>
          <button
            style={styles.btn}
            onClick={() => handleBuildNautilus(dateFrom, dateTo)}
            disabled={busy || isActive}
          >
            Buildear rango
          </button>
          {hasGaps && !isActive && missingInRange.length > 0 && (
            <button
              style={styles.btnSecondary}
              onClick={() => handleBuildNautilus(missingInRange[0], missingInRange[missingInRange.length - 1])}
              disabled={busy}
              title={`Construir los ${missingCountInRange} días faltantes dentro del rango ${dateFrom} -> ${dateTo}`}
            >
              Buildear faltantes ({missingCountInRange})
            </button>
          )}
        </div>
      </div>

      <div style={{ marginTop: 8 }}>
        {/* Cobertura Nautilus (del mismo /nautilus-status ya cargado en `status`).
            El cache siempre es de clase SCREENING; los finalistas se validan
            con un fresh Replay Nautilus. */}
        {'has_full_coverage' in status && (
          <div className="text-fg-dim" style={{ fontSize: 10, marginTop: 6 }}>
            Cobertura [{status.date_from || dateFrom} → {status.date_to || dateTo}]:{' '}
            {scanErrorMsg
              ? 'desconocida (scan falló)'
              : status.has_full_coverage
                ? 'COMPLETA'
                : `${(status.uncovered_dates || []).length} gaps`}
            {' · uso SCREENING (validar finalistas con Replay Nautilus)'}
          </div>
        )}
      </div>

      {/* Job display (covers both legacy and nautilus jobs via shared /jobs) */}
      {job && (
        <div style={styles.jobBox}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <div>
              <span style={styles.jobStatusBadge(job.status)}>{job.status.toUpperCase()}</span>
              <span style={{ marginLeft: 6 }}>
                {job.date_from} → {job.date_to}
                {job.workers > 1 && ` · ${job.workers} workers`}
                {(job.build_type === 'nautilus' || job.mode === 'nautilus') && ' · NAUTILUS'}
                {job.elapsed_seconds != null && ` · ${job.elapsed_seconds}s`}
              </span>
            </div>
            {isActive && (
              <button style={styles.btnDanger} onClick={handleCancel}>cancelar</button>
            )}
          </div>
          {job.error && <div style={{ color: '#fca5a5', marginTop: 4 }}>Error: {job.error}</div>}
          {job.log_tail && (
            <div style={styles.logTail}>{job.log_tail}</div>
          )}
        </div>
      )}

      {error && (
        <div style={{ color: '#fca5a5', marginTop: 6, fontSize: 10 }}>{error}</div>
      )}
    </div>
  )
}

export default CachePanel
