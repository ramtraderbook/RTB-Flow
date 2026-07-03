/**
 * useGeneratorProgressSync — always-mounted bridge from useStore.generatorProgress
 * (fed by the WS handler in useWebSocket.js) to useGeneratorStore.syncProgress.
 *
 * FIX 4 (R4 #6): previously this bridge lived inside a useEffect in
 * ProgressPanel.tsx, which only renders while the user stays on /generator.
 * If the user navigated away during a run, the generator store never advanced
 * (no "listo" notification either), unlike the backtest store's bridge which
 * is wired at App-level via useWebSocket.
 *
 * Mount this once in App.tsx (alongside useSignalDetector/useAlertDetector) so
 * the generator store keeps advancing regardless of which page is active.
 */
import { useEffect } from 'react'
import useStore from './useStore'
import { useGeneratorStore } from './useGenerator'

export default function useGeneratorProgressSync() {
  const wsProgress = useStore((s) => s.generatorProgress)

  useEffect(() => {
    if (wsProgress && wsProgress.run_id) {
      useGeneratorStore.getState().syncProgress(wsProgress)
    }
  }, [wsProgress])
}
