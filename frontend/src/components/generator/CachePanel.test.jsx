/**
 * Tests del CachePanel — verifica que la UI del Indicator Cache (Nautilus,
 * canónico) funciona.
 *
 * El panel ahora tiene UNA sola fuente de verdad: GET /api/cache/nautilus-status
 * (enriquecido con los campos ricos de cobertura) y UN solo path de build:
 * POST /api/cache/build-nautilus. El cache legacy quedó fuera del flujo.
 *
 * Cobertura:
 * - Renderiza loading state inicial
 * - Renderiza coverage correctamente (cached / missing / size / rangos)
 * - Muestra warning si code_hash mismatch
 * - Botón "Buildear faltantes" aparece solo cuando hay gaps
 * - Click en "Buildear rango" llama POST /api/cache/build-nautilus con params correctos
 * - Click en "Buildear faltantes" usa el rango exacto de missing
 * - Display de job activo con badge de status correcto
 * - Botón cancelar visible solo cuando job está running
 * - FALTAN recomputa según el rango del form
 * - Display de error
 *
 * Estrategia: mock global de fetch, render del componente, simular interacciones,
 * assertir contra el DOM y contra las llamadas a fetch.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CachePanel from './CachePanel'

// ─── Helpers ─────────────────────────────────────────────────────────────

function _dateRange(from, to) {
  // Helper test-local: lista YYYY-MM-DD entre dos fechas inclusive.
  const out = []
  const d = new Date(from + 'T00:00:00Z')
  const end = new Date(to + 'T00:00:00Z')
  while (d <= end) {
    out.push(d.toISOString().slice(0, 10))
    d.setUTCDate(d.getUTCDate() + 1)
  }
  return out
}

/**
 * Payload con la forma enriquecida de /api/cache/nautilus-status:
 * campos ricos (mismos nombres que el legacy) + campos de cobertura Nautilus.
 */
function _statusPayload(overrides = {}) {
  const cached_days_list = overrides.cached_days_list ?? _dateRange('2026-01-01', '2026-01-05')
  const data_days_list = overrides.data_days_list ?? _dateRange('2026-01-01', '2026-01-30')
  // uncovered = data - cached (aprox., para el reporte de cobertura Nautilus)
  const cachedSet = new Set(cached_days_list)
  const uncovered_dates = data_days_list.filter((d) => !cachedSet.has(d))
  return {
    symbol: 'btcusdt',
    cache_dir: 'data/nautilus_indicator_cache/btcusdt_precise',
    date_from: data_days_list[0] || null,
    date_to: data_days_list[data_days_list.length - 1] || null,
    // ── Rich fields (forma legacy, calculados contra el cache Nautilus) ──
    cached_days: cached_days_list.length,
    cached_first_day: cached_days_list[0] || null,
    cached_last_day: cached_days_list[cached_days_list.length - 1] || null,
    cached_days_list,
    total_size_mb: 24.5,
    data_days: data_days_list.length,
    data_first_day: data_days_list[0] || null,
    data_last_day: data_days_list[data_days_list.length - 1] || null,
    data_days_list,
    missing_days: uncovered_dates.length,
    missing_examples: uncovered_dates.slice(0, 10),
    code_hash_warning: false,
    // ── Coverage contract fields (preservados) ──
    uncovered_dates,
    build_command: uncovered_dates.length
      ? `python scripts/build_cache_nautilus.py --from ${uncovered_dates[0]} --to ${uncovered_dates[uncovered_dates.length - 1]}`
      : '',
    has_full_coverage: uncovered_dates.length === 0,
    nautilus_available: true,
    ...overrides,
  }
}

function _jobPayload(overrides = {}) {
  return {
    job_id: 'nautilus_cache_12345_abc',
    status: 'running',
    date_from: '2026-01-06',
    date_to: '2026-01-30',
    symbol: 'btcusdt',
    mode: 'nautilus',
    build_type: 'nautilus',
    started_at: 1716000000,
    finished_at: 0,
    elapsed_seconds: 42.5,
    return_code: null,
    error: null,
    log_path: 'logs/nautilus_cache_build_nautilus_cache_12345_abc.log',
    log_tail: '[1/25] Building 2026-01-06 ...\n   ok (140.5s)',
    ...overrides,
  }
}

/**
 * Mock de fetch que despacha por URL pattern. Cada test define qué endpoints
 * responden con qué payload. Útil porque CachePanel hace varias requests.
 */
function _mockFetch(routes) {
  return vi.fn(async (url, init) => {
    const path = typeof url === 'string' ? url : url.toString()
    for (const [pattern, handler] of Object.entries(routes)) {
      if (path.includes(pattern)) {
        const result = typeof handler === 'function' ? handler(path, init) : handler
        return {
          ok: result.ok ?? true,
          status: result.status ?? 200,
          json: async () => result.body ?? result,
        }
      }
    }
    throw new Error(`No mock for ${path}`)
  })
}

// ─── Tests ───────────────────────────────────────────────────────────────

describe('CachePanel', () => {
  beforeEach(() => {
    // Reset fetch mock entre tests
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/jobs': [],
    })
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it.each(['running', 'queued'])(
    'keeps %s-job requests bounded to the two-second polling cadence',
    async (activeStatus) => {
    vi.useFakeTimers()
    let jobListCalls = 0
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload({
        data_first_day: null,
        data_last_day: null,
      }),
      '/api/cache/jobs': (path) => {
        if (path.includes('/jobs/')) return _jobPayload({ status: activeStatus })
        jobListCalls += 1
        return [_jobPayload({ status: activeStatus })]
      },
    })

    render(<CachePanel />)
    await vi.waitFor(() => expect(screen.getByText(activeStatus.toUpperCase())).toBeInTheDocument())
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
      await Promise.resolve()
    })
    expect(jobListCalls).toBe(1)

    await act(async () => vi.advanceTimersByTimeAsync(1000))
    expect(jobListCalls).toBe(1)
    await act(async () => vi.advanceTimersByTimeAsync(1000))
    expect(jobListCalls).toBe(2)
  })

  it('renderiza loading state inicial antes del primer fetch', () => {
    // Mock que nunca resuelve — el componente queda en loading
    global.fetch = vi.fn(() => new Promise(() => {}))
    render(<CachePanel />)
    expect(screen.getByText('Cargando...')).toBeInTheDocument()
  })

  it('muestra cobertura cache después del fetch inicial', async () => {
    render(<CachePanel />)
    expect(await screen.findByText('5 dias')).toBeInTheDocument()
    expect(screen.getByText('24.5 MB')).toBeInTheDocument()
    expect(screen.getByText('30 dias')).toBeInTheDocument()
    // Missing en rango (data_first_day → data_last_day por el pre-populate):
    // data 30 días - cached 5 días = 25 días missing en el rango por default.
    expect(screen.getByText('25')).toBeInTheDocument()
  })

  it('renderiza el rango cacheado y el rango de data disponible', async () => {
    render(<CachePanel />)
    await waitFor(() => {
      expect(screen.getByText(/Cache: 2026-01-01.*2026-01-05/)).toBeInTheDocument()
      expect(screen.getByText(/Data: 2026-01-01.*2026-01-30/)).toBeInTheDocument()
    })
  })

  it('muestra warning cuando code_hash no matchea', async () => {
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload({ code_hash_warning: true }),
      '/api/cache/jobs': [],
    })
    render(<CachePanel />)
    expect(await screen.findByText(/artefactos stale en disco/)).toBeInTheDocument()
  })

  it('botón "Buildear faltantes" aparece SOLO cuando hay gaps', async () => {
    render(<CachePanel />)
    expect(await screen.findByText(/Buildear faltantes \(25\)/)).toBeInTheDocument()
  })

  it('botón "Buildear faltantes" NO aparece si no hay gaps en el rango', async () => {
    // Cached cubre exactamente la misma lista que data → no hay gaps
    const fullList = _dateRange('2026-01-01', '2026-01-30')
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload({
        cached_days_list: fullList,
        data_days_list: fullList,
      }),
      '/api/cache/jobs': [],
    })
    render(<CachePanel />)
    // Esperar al render del panel — usar el botón "Buildear rango" como ancla
    // (siempre visible) en vez de "30 dias" que ahora aparece 2 veces (cached + data).
    await screen.findByText('Buildear rango')
    expect(screen.queryByText(/Buildear faltantes/)).not.toBeInTheDocument()
  })

  it('click en "Buildear rango" llama POST /api/cache/build-nautilus con date_from/to del form', async () => {
    const user = userEvent.setup()
    const buildCalls = []
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/build-nautilus': (path, init) => {
        buildCalls.push(JSON.parse(init.body))
        return _jobPayload()
      },
      '/api/cache/jobs': (path) => {
        if (path.includes('/jobs/')) return _jobPayload()
        return []
      },
    })

    render(<CachePanel />)
    // Esperar que cargue para que se pre-popule date_from/date_to con data_first/last
    await screen.findByText('5 dias')

    await user.click(screen.getByText('Buildear rango'))

    await waitFor(() => {
      expect(buildCalls).toHaveLength(1)
      expect(buildCalls[0]).toMatchObject({
        date_from: '2026-01-01',
        date_to: '2026-01-30',
        symbol: 'btcusdt',
        workers: 8, // default del componente
        chunk_days: 30, // default del componente
        warmup_days: 60, // default del componente (ADR-0012)
      })
      // build-nautilus NO lleva campo `mode`
      expect(buildCalls[0]).not.toHaveProperty('mode')
    })
  })

  it('campos workers/chunk/warmup se envian con el POST y respetan el valor del input', async () => {
    const user = userEvent.setup()
    const buildCalls = []
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/build-nautilus': (path, init) => {
        buildCalls.push(JSON.parse(init.body))
        return _jobPayload()
      },
      '/api/cache/jobs': [],
    })

    render(<CachePanel />)
    await screen.findByText('5 dias')

    const workersInput = screen.getByTitle(/Cantidad de cores en paralelo/)
    await user.clear(workersInput)
    await user.type(workersInput, '4')
    const chunkInput = screen.getByTitle(/Tamano de cada chunk en dias/)
    await user.clear(chunkInput)
    await user.type(chunkInput, '15')
    const warmupInput = screen.getByTitle(/Dias previos a cada chunk/)
    await user.clear(warmupInput)
    await user.type(warmupInput, '7')

    await user.click(screen.getByText('Buildear rango'))

    await waitFor(() => {
      expect(buildCalls).toHaveLength(1)
      expect(buildCalls[0].workers).toBe(4)
      expect(buildCalls[0].chunk_days).toBe(15)
      expect(buildCalls[0].warmup_days).toBe(7)
    })
  })

  it('click en "Buildear faltantes" usa rango exacto de missing dentro del form', async () => {
    const user = userEvent.setup()
    const buildCalls = []
    // cached: Jan 1-5, data: Jan 1-30 → missing en rango Jan 1-30 = Jan 6-30
    // missingInRange[0] = '2026-01-06', missingInRange[last] = '2026-01-30'
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/build-nautilus': (path, init) => {
        buildCalls.push(JSON.parse(init.body))
        return _jobPayload()
      },
      '/api/cache/jobs': [],
    })

    render(<CachePanel />)
    await user.click(await screen.findByText(/Buildear faltantes/))

    await waitFor(() => {
      expect(buildCalls).toHaveLength(1)
      expect(buildCalls[0]).toMatchObject({
        date_from: '2026-01-06',
        date_to: '2026-01-30',
        workers: 8,
        chunk_days: 30,
        warmup_days: 60,
      })
    })
  })

  it('renderiza job activo con badge RUNNING', async () => {
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/jobs': (path) => {
        if (path.includes('/jobs/')) return _jobPayload({ status: 'running' })
        return [_jobPayload({ status: 'running' })]
      },
    })

    render(<CachePanel />)
    expect(await screen.findByText('RUNNING')).toBeInTheDocument()
    // log_tail visible
    expect(screen.getByText(/Building 2026-01-06/)).toBeInTheDocument()
  })

  it('botón cancelar visible solo cuando job está running', async () => {
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/jobs': (path) => {
        if (path.includes('/jobs/')) return _jobPayload({ status: 'completed', finished_at: 1716000100 })
        return [_jobPayload({ status: 'completed' })]
      },
    })

    render(<CachePanel />)
    await screen.findByText('COMPLETED')
    expect(screen.queryByText('cancelar')).not.toBeInTheDocument()
  })

  it('FALTAN refleja el rango del form, no el global del cache', async () => {
    const user = userEvent.setup()
    // Cached: Jan 1-5, Data: Jan 1-30 (global missing = 25)
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/jobs': [],
    })

    render(<CachePanel />)
    await screen.findByText('30 dias')

    // Default: form muestra todo el rango de data → FALTAN = 25
    expect(screen.getByText('25')).toBeInTheDocument()

    // Cambiar el rango a Jan 1-10: missing dentro = Jan 6-10 = 5 días
    const fromInput = screen.getAllByPlaceholderText('YYYY-MM-DD')[0]
    const toInput = screen.getAllByPlaceholderText('YYYY-MM-DD')[1]
    await user.clear(fromInput); await user.type(fromInput, '2026-01-01')
    await user.clear(toInput); await user.type(toInput, '2026-01-10')

    await waitFor(() => {
      expect(screen.getByText('5')).toBeInTheDocument()
    })
  })

  it('muestra el error (no queda pegado en Cargando...) si el primer fetch falla', async () => {
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': () => ({ ok: false, status: 500, body: {} }),
      '/api/cache/jobs': [],
    })
    render(<CachePanel />)
    expect(await screen.findByText(/Cache status:.*HTTP 500/)).toBeInTheDocument()
    expect(screen.queryByText('Cargando...')).not.toBeInTheDocument()
    expect(screen.getByText('↻ Reintentar')).toBeInTheDocument()
  })

  it('muestra estado de cobertura desconocida cuando el payload trae error/rich_scan_error (no "0 gaps" engañoso)', async () => {
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload({
        error: 'Nautilus cache contract unavailable: boom',
        rich_scan_error: null,
        cached_days_list: [],
        cached_days: 0,
        has_full_coverage: true, // el backend degradado fuerza false, pero probamos que el frontend no confía ciegamente
        uncovered_dates: [],
      }),
      '/api/cache/jobs': [],
    })
    render(<CachePanel />)
    expect(await screen.findByText(/Cobertura desconocida — falló el escaneo del cache/)).toBeInTheDocument()
    expect(screen.getByText(/desconocida \(scan falló\)/)).toBeInTheDocument()
    expect(screen.queryByText(/COMPLETA/)).not.toBeInTheDocument()
  })

  it('un poll exitoso limpia el error de un fetch previo fallido (no queda el banner rojo pegado)', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': () => ({ ok: false, status: 500, body: {} }),
      '/api/cache/jobs': [],
    })
    render(<CachePanel />)
    expect(await screen.findByText(/Cache status:.*HTTP 500/)).toBeInTheDocument()

    // El endpoint se recupera — el próximo fetch (disparado por "Reintentar",
    // que llama al mismo fetchNautilusStatus del polling) debe limpiar el error.
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/jobs': [],
    })
    await user.click(screen.getByText('↻ Reintentar'))

    await waitFor(() => {
      expect(screen.queryByText(/Cache status:.*HTTP 500/)).not.toBeInTheDocument()
    })
    expect(await screen.findByText('5 dias')).toBeInTheDocument()
  })

  it('muestra error rojo si POST /api/cache/build-nautilus falla', async () => {
    const user = userEvent.setup()
    global.fetch = _mockFetch({
      '/api/cache/nautilus-status': _statusPayload(),
      '/api/cache/build-nautilus': () => ({
        ok: false, status: 400,
        body: { detail: 'date_from > date_to' },
      }),
      '/api/cache/jobs': [],
    })

    render(<CachePanel />)
    await screen.findByText('5 dias')
    await user.click(screen.getByText('Buildear rango'))

    expect(await screen.findByText(/Build:.*date_from > date_to/)).toBeInTheDocument()
  })
})
