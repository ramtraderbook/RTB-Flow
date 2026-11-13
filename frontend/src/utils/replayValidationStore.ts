/**
 * In-flight state of full-window Replay validations, kept OUTSIDE React.
 *
 * A full-window Replay can run for hours. The panel that launches it unmounts
 * whenever the operator switches tab or selects another iteration; if the
 * state lived in the component, coming back would show an idle button and
 * allow a second, equally expensive Replay of the same strategy. Keyed by
 * strategy id, this store survives unmounts for the lifetime of the page.
 */
import {
  validateWithFreshReplay,
  type FreshReplayPhase,
  type ReplayApproval,
} from './freshReplayValidation'

export type ReplayValidationState = {
  phase: FreshReplayPhase | null
  freshRunId: string | null
  approval: ReplayApproval | null
  error: string | null
  interruptedReplayId?: string | null
  storageWarning?: string | null
}

const IDLE: ReplayValidationState = Object.freeze({
  phase: null,
  freshRunId: null,
  approval: null,
  error: null,
})

const states = new Map<string, ReplayValidationState>()
const running = new Map<string, Promise<ReplayValidationState>>()
const listeners = new Set<() => void>()

type StoredReplay = { strategyId: string; owningRunId: string; replayRunId: string | null; dateFrom: string; dateTo: string; capital: number; leverage: number }
const storageKey = (key: string) => `generator-replay:${key}`
const memoryRecords = new Map<string, string>()
const STORAGE_WARNING = 'Storage del navegador no disponible; seguimiento solo en memoria. Al recargar se puede perder la asociación; verificá el Replay antes de lanzar otro.'

function warnStorage(key: string) {
  publish(key, { ...getReplayValidationState(key), storageWarning: STORAGE_WARNING })
}
function readRecord(key: string): string | null {
  if (memoryRecords.has(key)) return memoryRecords.get(key) ?? null
  try { return localStorage.getItem(storageKey(key)) } catch { warnStorage(key); return null }
}
function writeRecord(key: string, value: string) {
  memoryRecords.set(key, value)
  try { localStorage.setItem(storageKey(key), value) } catch { warnStorage(key) }
}
function clearRecord(key: string) {
  try {
    localStorage.removeItem(storageKey(key))
    memoryRecords.delete(key)
  } catch {
    // Tombstone: the stored association could not be removed, so memory must
    // keep overriding it; otherwise a later successful read would resurrect it.
    memoryRecords.set(key, '')
    warnStorage(key)
  }
}

export function restoreReplayValidation(strategyId: number | string, runId: string): Promise<ReplayValidationState> {
  const key = String(strategyId)
  const existing = running.get(key)
  if (existing) return existing
  const raw = readRecord(key)
  if (!raw) return Promise.resolve(getReplayValidationState(key))
  publish(key, { ...getReplayValidationState(key), phase: 'running', error: null, interruptedReplayId: null })
  const promise = (async () => {
    let record: StoredReplay
    try { record = JSON.parse(raw) } catch { throw new Error('Replay association record is corrupt') }
    if (!record || record.strategyId !== key || record.owningRunId !== runId) throw new Error('Replay association mismatch')
    if (!record.replayRunId) throw new Error('Replay launch outcome unknown; no second Replay was launched')
    const response = await fetch(`/api/nautilus/backtest/runs/${encodeURIComponent(record.replayRunId)}/generator-association?strategy_id=${encodeURIComponent(key)}&generator_run_id=${encodeURIComponent(runId)}`)
    if (response.status === 404 || response.status === 409) {
      clearRecord(key)
      throw new Error('Replay association unavailable or mismatched')
    }
    if (!response.ok) throw new Error('Replay association could not be checked')
    const body = await response.json()
    const c = body.context
    if (body.run_id !== record.replayRunId || !c || c.strategy_id !== Number(key) || c.generator_run_id !== runId || c.date_from !== record.dateFrom || c.date_to !== record.dateTo || c.capital !== record.capital || c.leverage !== record.leverage) {
      clearRecord(key)
      throw new Error('Replay association mismatch')
    }
    return validateWithFreshReplay({ strategyId, runId, resumeRunId: record.replayRunId, onDefinitiveOutcome: () => clearRecord(key), onPhase: (phase, id) => publish(key, { ...getReplayValidationState(key), phase, freshRunId: id ?? record.replayRunId }) })
  })().then((result) => {
    clearRecord(key)
    const next = { ...getReplayValidationState(key), phase: null, freshRunId: result.freshRunId, approval: result.replayApproval, error: null, interruptedReplayId: null }
    publish(key, next)
    return next
  }).catch((error: unknown) => {
    if (error instanceof Error && /association mismatch|record is corrupt/.test(error.message)) clearRecord(key)
    const next = { ...getReplayValidationState(key), phase: null, error: error instanceof Error ? error.message : String(error) }
    publish(key, next)
    return next
  }).finally(() => { running.delete(key) })
  running.set(key, promise)
  return promise
}

function publish(key: string, next: ReplayValidationState) {
  states.set(key, next)
  listeners.forEach((listener) => listener())
}

export function subscribeReplayValidation(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function getReplayValidationState(strategyId: number | string | null | undefined): ReplayValidationState {
  if (strategyId === null || strategyId === undefined) return IDLE
  return states.get(String(strategyId)) ?? IDLE
}

/**
 * Start (or join) the validation of one strategy. A second call while one is
 * running returns the same promise: never two Replays for the same strategy.
 */
export function startReplayValidation(
  strategyId: number | string,
  runId: string,
  supersedeInterrupted = false,
): Promise<ReplayValidationState> {
  const key = String(strategyId)
  const inFlight = running.get(key)
  if (inFlight) return inFlight

  if (readRecord(key)) return restoreReplayValidation(strategyId, runId)
  const previous = getReplayValidationState(key)
  let stored: StoredReplay | null = null
  publish(key, { ...previous, phase: 'launching', freshRunId: null, approval: previous.approval, error: null, interruptedReplayId: null })

  const promise = validateWithFreshReplay({
    strategyId,
    runId,
    supersedeInterrupted,
    onDefinitiveOutcome: () => { stored = null; clearRecord(key) },
    onLaunchContext: (context) => {
      stored = { strategyId: key, owningRunId: runId, replayRunId: null, ...context }
      writeRecord(key, JSON.stringify(stored))
    },
    onPhase: (phase, freshRunId) => {
      if (stored && freshRunId) {
        stored.replayRunId = freshRunId
        writeRecord(key, JSON.stringify(stored))
      }
      const current = getReplayValidationState(key)
      publish(key, { ...current, phase, freshRunId: freshRunId ?? current.freshRunId })
    },
  })
    .then((result) => {
      clearRecord(key)
      const done: ReplayValidationState = {
        ...getReplayValidationState(key),
        phase: null,
        freshRunId: result.freshRunId,
        approval: result.replayApproval,
        error: null,
        interruptedReplayId: null,
      }
      publish(key, done)
      return done
    })
    .catch((e: any) => {
      const failed: ReplayValidationState = {
        ...getReplayValidationState(key),
        phase: null,
        error: e?.message || String(e),
        interruptedReplayId: e?.interruptedReplayId ?? null,
      }
      publish(key, failed)
      return failed
    })
    .finally(() => {
      running.delete(key)
    })
  running.set(key, promise)
  return promise
}

/** Test helper: forget every validation. */
export function resetReplayValidations() {
  states.clear()
  running.clear()
  memoryRecords.clear()
  listeners.forEach((listener) => listener())
}
