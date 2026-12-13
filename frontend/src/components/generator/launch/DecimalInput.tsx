import { useEffect, useRef, useState } from 'react'
import type { ChangeEvent, InputHTMLAttributes } from 'react'

export function parseDecimal(text: string): number | null {
  const trimmed = text.trim()
  const europeanGrouped = /^[+-]?\d{1,3}(?:\.\d{3})+,\d*(?:[eE][+-]?\d+)?$/.test(trimmed)
  const normalized = (europeanGrouped ? trimmed.replace(/\./g, '') : trimmed).replace(',', '.')
  if (!/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(normalized)) return null
  const value = Number(normalized)
  return Number.isFinite(value) ? value : null
}

export function formatDecimal(value: number | string | undefined): string {
  if (value === '' || value == null) return ''
  const n = Number(value)
  if (!Number.isFinite(n)) return ''
  const [mantissa, exponent = '0'] = String(n).split('e')
  const sign = mantissa.startsWith('-') ? '-' : ''
  const [whole, fraction = ''] = mantissa.replace('-', '').split('.')
  const digits = whole + fraction
  const point = whole.length + Number(exponent)
  const integer = point <= 0 ? '0' : digits.slice(0, point).padEnd(point, '0')
  const decimal = point <= 0 ? '0'.repeat(-point) + digits : digits.slice(point)
  return sign + integer + (decimal ? ',' + decimal : '')
}

type Props = Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'value'> & { value: number | string | undefined; allowEmpty?: boolean }

export default function DecimalInput({ value, onChange, onBlur, allowEmpty: _allowEmpty, ...props }: Props) {
  const [text, setText] = useState(() => formatDecimal(value))
  const [invalid, setInvalid] = useState(false)
  const lastValue = useRef(value)
  const inputRef = useRef<HTMLInputElement>(null)
  useEffect(() => {
    if (value !== lastValue.current) {
      lastValue.current = value
      setText(formatDecimal(value))
      setInvalid(false)
      inputRef.current?.setCustomValidity('')
    }
  }, [value])
  return <input {...props} ref={inputRef} type="text" inputMode="decimal" value={text} aria-invalid={invalid || undefined}
    onChange={(event) => {
      const raw = event.target.value
      setText(raw)
      const parsed = parseDecimal(raw)
      const empty = raw === ''
      const outOfRange = parsed !== null && ((props.min != null && parsed < Number(props.min)) || (props.max != null && parsed > Number(props.max)))
      const isInvalid = (parsed === null && !empty) || outOfRange
      event.target.setCustomValidity(isInvalid ? 'Valor inválido' : '')
      setInvalid(isInvalid)
      if (!isInvalid) {
        const normalized = empty ? '' : String(parsed)
        lastValue.current = empty ? '' : parsed
        onChange?.({ ...event, target: { ...event.target, value: normalized }, currentTarget: { ...event.currentTarget, value: normalized } } as ChangeEvent<HTMLInputElement>)
      }
    }}
    onBlur={(event) => {
      setText(formatDecimal(value))
      setInvalid(false)
      event.currentTarget.setCustomValidity('')
      onBlur?.(event)
    }} />
}
