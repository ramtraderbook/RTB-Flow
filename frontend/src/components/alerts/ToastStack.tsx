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

  if (typeof document === 'undefined') return null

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
