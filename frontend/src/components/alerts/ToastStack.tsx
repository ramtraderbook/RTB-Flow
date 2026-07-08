import { createPortal } from 'react-dom'
import useAlertsStore from '../../stores/alertsStore'
import AlertToast from './AlertToast'

/**
 * ToastStack — capa global de toasts. Se monta una vez (App.tsx) y renderiza,
 * vía portal a document.body, la cola de toasts del alertsStore en la esquina
 * superior derecha, por debajo del header fijo (62px).
 */
export default function ToastStack() {
  const toasts = useAlertsStore((s) => s.toasts)
  const dismissToast = useAlertsStore((s) => s.dismissToast)
  const menuOpen = useAlertsStore((s) => s.menuOpen)

  if (typeof document === 'undefined') return null

  // Mientras el popover de config de alertas está abierto, pausamos la pila de
  // toasts: ambos viven en la esquina superior derecha y se solaparían. Las
  // alertas siguen registrándose en el store (tape/historial); sólo se oculta
  // la capa visual efímera durante los segundos que dura la configuración.
  if (menuOpen) return null

  return createPortal(
    <div
      style={{
        position: 'fixed',
        top: 70,
        right: 16,
        zIndex: 100000,
        display: 'flex',
        flexDirection: 'column',
        gap: 8,
        pointerEvents: 'none',
      }}
    >
      {toasts.map((toast: any) => (
        <AlertToast key={toast.id} toast={toast} onDismiss={dismissToast} />
      ))}
    </div>,
    document.body
  )
}
