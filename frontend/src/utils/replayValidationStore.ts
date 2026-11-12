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
): Promise<ReplayValidationState> {
  const key = String(strategyId)
  const inFlight = running.get(key)
  if (inFlight) return inFlight

  const previous = getReplayValidationState(key)
  publish(key, { phase: 'launching', freshRunId: null, approval: previous.approval, error: null })

  const promise = validateWithFreshReplay({
    strategyId,
    runId,
    onPhase: (phase, freshRunId) => {
      const current = getReplayValidationState(key)
      publish(key, { ...current, phase, freshRunId: freshRunId ?? current.freshRunId })
    },
  })
    .then((result) => {
      const done: ReplayValidationState = {
        phase: null,
        freshRunId: result.freshRunId,
        approval: result.replayApproval,
        error: null,
      }
      publish(key, done)
      return done
    })
    .catch((e: any) => {
      const failed: ReplayValidationState = {
        ...getReplayValidationState(key),
        phase: null,
        error: e?.message || String(e),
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
  listeners.forEach((listener) => listener())
}
