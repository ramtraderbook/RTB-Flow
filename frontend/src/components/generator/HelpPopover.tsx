import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import './HelpPopover.css'

interface HelpPopoverProps {
  label: string
  children: ReactNode
  placement?: 'top' | 'bottom' | 'auto'
  width?: number
}

const OPEN_EVENT = 'generator-help-open'
const MARGIN = 8

export default function HelpPopover({ label, children, placement = 'auto', width = 340 }: HelpPopoverProps) {
  const id = useId()
  const trigger = useRef<HTMLButtonElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const [position, setPosition] = useState({ top: MARGIN, left: MARGIN })

  const cancelClose = () => {
    if (timer.current !== null) clearTimeout(timer.current)
    timer.current = null
  }
  const close = () => { cancelClose(); setPinned(false); setOpen(false) }
  const show = () => {
    cancelClose()
    document.dispatchEvent(new CustomEvent(OPEN_EVENT, { detail: id }))
    setOpen(true)
  }
  const scheduleClose = () => {
    cancelClose()
    if (!pinned) timer.current = setTimeout(() => setOpen(false), 150)
  }

  useEffect(() => () => cancelClose(), [])
  useEffect(() => {
    if (!open) return
    const onOtherOpen = (event: Event) => {
      if ((event as CustomEvent<string>).detail !== id && !pinned) close()
    }
    const onOutside = (event: PointerEvent) => {
      const target = event.target as Node
      if (pinned && !trigger.current?.contains(target) && !box.current?.contains(target)) close()
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') close()
    }
    document.addEventListener(OPEN_EVENT, onOtherOpen)
    document.addEventListener('pointerdown', onOutside)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener(OPEN_EVENT, onOtherOpen)
      document.removeEventListener('pointerdown', onOutside)
      document.removeEventListener('keydown', onKey)
    }
  }, [open, pinned, id])

  useLayoutEffect(() => {
    if (!open) return
    const update = () => {
      if (!trigger.current || !box.current) return
      const anchor = trigger.current.getBoundingClientRect()
      const rect = box.current.getBoundingClientRect()
      const below = anchor.bottom + MARGIN
      const above = anchor.top - rect.height - MARGIN
      const useAbove = placement === 'top' ? above >= MARGIN || below + rect.height > window.innerHeight - MARGIN : below + rect.height > window.innerHeight - MARGIN && above >= MARGIN
      const top = useAbove ? above : below
      setPosition({
        top: Math.max(MARGIN, Math.min(top, window.innerHeight - rect.height - MARGIN)),
        left: Math.max(MARGIN, Math.min(anchor.left, window.innerWidth - rect.width - MARGIN)),
      })
    }
    update()
    window.addEventListener('resize', update)
    window.addEventListener('scroll', update, true)
    return () => { window.removeEventListener('resize', update); window.removeEventListener('scroll', update, true) }
  }, [open, placement, width, children])

  return <>
    <button ref={trigger} type="button" className="gen-help-trigger" aria-label={label}
      aria-describedby={open ? id : undefined} aria-expanded={pinned}
      onMouseEnter={show} onMouseLeave={scheduleClose} onFocus={show} onBlur={close}
      onClick={() => { if (pinned) close(); else { show(); setPinned(true) } }}>ⓘ</button>
    {open && createPortal(<div ref={box} id={id} role="tooltip" className="gen-help-popover"
      style={{ top: position.top, left: position.left, width }}
      onMouseEnter={cancelClose} onMouseLeave={scheduleClose}>{children}</div>, document.body)}
  </>
}
