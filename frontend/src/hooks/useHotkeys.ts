/**
 * useHotkeys.ts — hook genérico de atajos de teclado globales.
 *
 * Uso:
 *   useHotkeys({
 *     '1': () => focusColumn(1),
 *     ' ': () => togglePause(),   // Space
 *     '?': () => toggleHelp(),
 *   })
 *
 * Reglas:
 *   - Ignora el evento si el foco está en un input/textarea/contentEditable,
 *     para no robar teclas mientras el usuario escribe.
 *   - Ignora el evento si el target es (o está dentro de) un drag handle de
 *     dnd-kit (`[data-drag-handle]`, ver PanelShell.tsx) — evita que Space
 *     dispare el atajo global (pausar tape) A LA VEZ que dnd-kit interpreta
 *     Space/flechas como su propio drag-por-teclado (M2 fix).
 *   - Ignora combinaciones con Ctrl/Cmd/Alt (reservadas al navegador/OS).
 *   - Las bindings se leen desde un ref, así el consumidor NO necesita
 *     memoizar el objeto: siempre se usa la última versión sin re-registrar
 *     el listener en cada render.
 */

import { useEffect, useRef } from 'react'

export type HotkeyBindings = Record<string, (e: KeyboardEvent) => void>

export interface UseHotkeysOptions {
  enabled?: boolean
}

export default function useHotkeys(
  bindings: HotkeyBindings,
  { enabled = true }: UseHotkeysOptions = {}
): void {
  const bindingsRef = useRef(bindings)

  // Mantener el ref con la última versión de las bindings sin re-registrar el
  // listener. Se actualiza tras el commit (no durante el render).
  useEffect(() => {
    bindingsRef.current = bindings
  })

  useEffect(() => {
    if (!enabled) return

    const handler = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
      // M2 fix: a dnd-kit keyboard-drag reads the SAME keys (Space to pick
      // up/drop, arrows to move) while focus sits on a panel's drag handle.
      // Without this guard, Space both toggled tape pause (global hotkey)
      // AND drove the sortable drag — bail out globally whenever the event
      // target is inside a drag handle.
      if (t && typeof t.closest === 'function' && t.closest('[data-drag-handle]')) return
      if (e.metaKey || e.ctrlKey || e.altKey) return

      const fn = bindingsRef.current[e.key]
      if (typeof fn === 'function') {
        e.preventDefault()
        fn(e)
      }
    }

    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [enabled])
}
