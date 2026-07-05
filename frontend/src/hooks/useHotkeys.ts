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
 *   - Ignora el evento si el target es (o está dentro de) cualquier control
 *     interactivo/focuseable — botón, select, link, `summary`, `role=button`,
 *     un drag handle de dnd-kit (`[data-drag-handle]`, ver PanelShell.tsx),
 *     etc. Generalización del fix M2 original (que solo cubría el drag
 *     handle): sin este guard, un atajo global de una sola tecla (ej. Space)
 *     dispara A LA VEZ que el propio control interactivo enfocado (ej. un
 *     botón normal reaccionando a Space/Enter, o dnd-kit interpretando
 *     Space/flechas como su drag-por-teclado) — y además `preventDefault()`
 *     suprime la semántica nativa de ese control.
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
      // R1 fix (generalizes the original M2 drag-handle-only guard): bail out
      // globally whenever the event target is (or is inside) ANY normal
      // interactive/focusable control. Without this, e.g. Space on a focused
      // "⚙ Tablas" button both toggled tape pause (global hotkey) AND was
      // suppressed on the button by this hook's own `preventDefault()` — the
      // dnd-kit drag-handle case (M2's original motivating example) is still
      // covered here via `[data-drag-handle]`.
      if (
        t &&
        typeof t.closest === 'function' &&
        t.closest('button, select, textarea, input, a[href], summary, [contenteditable="true"], [role="button"], [data-drag-handle]')
      ) return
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
