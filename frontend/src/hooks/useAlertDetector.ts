/**
 * useAlertDetector.ts — detecta eventos de mercado y dispara alertas (toast + sonido).
 *
 * Detectores:
 *   whale     — nueva orden agresiva ≥ 1 BTC (store.whaleOrders[0])
 *   cascade   — nueva liquidación con cascade_active (store.liquidations[0])
 *   spoofing  — nueva depth alert de spoofing (store.depthAlerts[0])
 *   signal    — nueva señal LONG/SHORT del motor (store.lastSignal)
 *
 * Diseño:
 *   - Suscripción imperativa a useStore (como useSignalDetector), sin selectores
 *     reactivos, para no re-renderizar App en cada tick.
 *   - Baseline al montar: se guardan las claves de los eventos actuales, así los
 *     datos preexistentes al cargar la página NO generan alertas retroactivas.
 *   - Throttle por detector para evitar spam de beeps durante cascadas.
 *   - Respeta la config de alertsStore (master mute + toast/sound por detector).
 *
 * Montaje: llamar una vez en App.tsx. Side-effect puro, no retorna nada.
 */

import { useEffect } from 'react'
import useStore from './useStore'
import useAlertsStore from '../stores/alertsStore'
import { ALERT_DEFS } from '../components/alerts/alertDefs'
import { playBeep } from '../utils/sound'
import { formatNumber } from '../utils/format'

// Mínimo entre alertas del mismo detector.
const THROTTLE_MS = 2500

export default function useAlertDetector(): void {
  useEffect(() => {
    const alerts = useAlertsStore.getState()

    // Baseline: claves de los eventos ya presentes al montar.
    const init = useStore.getState()
    let lastWhaleSeq: any = init.whaleOrders?.[0]?._seq ?? null
    let lastLiqSeq: any = init.liquidations?.[0]?._seq ?? null
    let lastDepthTs: any = init.depthAlerts?.[0]?.timestamp ?? null
    let lastSignalRef: any = init.lastSignal ?? null

    const lastEmit: Record<string, number> = {}

    function emit(detectorId: string, message: string) {
      const now = Date.now()
      if (now - (lastEmit[detectorId] ?? 0) < THROTTLE_MS) return
      lastEmit[detectorId] = now

      const def = (ALERT_DEFS as Record<string, any>)[detectorId]
      if (!def) return

      if (alerts.isChannelActive(detectorId, 'toast')) {
        alerts.pushToast({
          detectorId,
          icon: def.icon,
          title: def.label,
          message,
          color: def.color,
        })
      }
      if (alerts.isChannelActive(detectorId, 'sound')) {
        playBeep(def.sound)
      }
    }

    const unsubscribe = useStore.subscribe((state) => {
      // ── whale ──
      const whale = state.whaleOrders?.[0]
      if (whale && whale._seq !== lastWhaleSeq) {
        lastWhaleSeq = whale._seq
        const side = whale.side || ''
        emit('whale', `${side} ${formatNumber(whale.quantity, 2)} BTC @ ${formatNumber(whale.price, 2)}`)
      }

      // ── cascade liquidation ──
      const liq = state.liquidations?.[0]
      if (liq && liq._seq !== lastLiqSeq) {
        lastLiqSeq = liq._seq
        if (liq.cascade_active) {
          const dir = liq.cascade_direction || liq.liq_type || ''
          const count = liq.cascade_count || 0
          emit('cascade', `${dir}${count ? ` · ${count} liqs` : ''}`.trim() || 'Cascada de liquidaciones')
        }
      }

      // ── spoofing (depth alert) ──
      const depthAlert = state.depthAlerts?.[0]
      if (depthAlert && depthAlert.timestamp !== lastDepthTs) {
        lastDepthTs = depthAlert.timestamp
        if (/SPOOF/i.test(depthAlert.type || '')) {
          const dir = depthAlert.data?.direction || depthAlert.data?.spoofing_direction || ''
          emit('spoofing', dir ? dir.toUpperCase() : 'Spoofing detectado')
        }
      }

      // ── trading signal LONG/SHORT ──
      const sig = state.lastSignal
      if (sig && sig !== lastSignalRef) {
        lastSignalRef = sig
        const dir = String(sig.signal || sig.action || sig.side || sig.direction || '').toUpperCase()
        if (dir === 'LONG' || dir === 'SHORT') {
          const strat = sig.strategy || sig.strategy_name || sig.source || ''
          emit('signal', `${dir}${strat ? ` · ${strat}` : ''}`)
        }
      }
    })

    return unsubscribe
  }, [])
}
