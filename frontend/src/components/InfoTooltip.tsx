import { useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'

interface InfoTooltipProps {
  label?: string
  content?: ReactNode
  align?: 'right' | 'left'
}

export default function InfoTooltip({ label = '?', content, align = 'right' }: InfoTooltipProps) {
  const [visible, setVisible] = useState(false)
  const [coords, setCoords] = useState({ top: 0, left: 0 })
  const ref = useRef<HTMLSpanElement | null>(null)

  const show = () => {
    if (ref.current) {
      const rect = ref.current.getBoundingClientRect()
      setCoords({
        top: rect.bottom + window.scrollY + 6,
        left: align === 'right'
          ? rect.right + window.scrollX - 310
          : rect.left + window.scrollX,
      })
    }
    setVisible(true)
  }

  return (
    <span
      ref={ref}
      role="button"
      tabIndex={0}
      aria-label="More information"
      style={{ cursor: 'help', display: 'inline-block' }}
      onMouseEnter={show}
      onMouseLeave={() => setVisible(false)}
      onFocus={show}
      onBlur={() => setVisible(false)}
    >
      <span style={{ borderBottom: '1px dashed var(--color-border-strong)', paddingBottom: 1 }}>{label}</span>
      {visible && createPortal(
        <div style={{
          position: 'absolute',
          top: coords.top,
          left: coords.left,
          zIndex: 99999,
          backgroundColor: 'var(--color-panel-alt)',
          border: '1px solid var(--color-border)',
          borderRadius: 6,
          padding: '10px 12px',
          width: 310,
          boxShadow: '0 8px 32px rgba(0,0,0,0.8)',
          pointerEvents: 'none',
          fontFamily: 'monospace',
          fontSize: '0.7rem',
        }}>
          {content}
        </div>,
        document.body
      )}
    </span>
  )
}
