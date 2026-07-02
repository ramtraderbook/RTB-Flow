/**
 * useHotkeys.js — hook genérico de atajos de teclado globales.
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
 *   - Ignora combinaciones con Ctrl/Cmd/Alt (reservadas al navegador/OS).
 *   - Las bindings se leen desde un ref, así el consumidor NO necesita
 *     memoizar el objeto: siempre se usa la última versión sin re-registrar
 *     el listener en cada render.
 */

import { useEffect, useRef } from 'react'

export default function useHotkeys(bindings, { enabled = true } = {}) {
  const bindingsRef = useRef(bindings)

  // Mantener el ref con la última versión de las bindings sin re-registrar el
  // listener. Se actualiza tras el commit (no durante el render).
  useEffect(() => {
    bindingsRef.current = bindings
  })

  useEffect(() => {
    if (!enabled) return

    const handler = (e) => {
      const t = e.target
      if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return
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
