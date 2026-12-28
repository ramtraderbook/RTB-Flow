/**
 * SessionSafetySummary — compact operator safety strip shared by the session
 * list (SessionSelector) and the fleet page (FleetPage).
 *
 * Missing data is shown as "SIN DATO", never as a healthy value. Numeric
 * values use the European format helpers (utils/format). Spanish labels match
 * the operator-facing texts of the live pages.
 */
import { formatNumber, formatUSD } from '../../utils/format'

export interface SessionSafetyFields {
  possible_open_position?: boolean | null
  died_with_position?: boolean | null
  unconfirmed_flat?: boolean | null
  flatten_command?: string | null
  protection_fault_count?: number | null
  safety_net_count?: number | null
  data_delay_entry_hold?: boolean | null
  unproved_in_a_row?: number | null
  kill_switch_tripped?: boolean | null
  flatten_failure?: boolean | null
  daily_loss_used_usdt?: number | null
  daily_loss_limit_usdt?: number | null
}

const MUTED = 'var(--color-text-muted)'
const DANGER = '#ef4444'
const WARNING = '#f59e0b'
const NEUTRAL = 'var(--color-text-secondary)'

const cellStyle = {
  fontFamily: 'monospace',
  fontSize: 10,
  whiteSpace: 'nowrap',
} as const

function showBool(value: boolean | null | undefined): string {
  if (value === true) return 'SÍ'
  if (value === false) return 'NO'
  return 'SIN DATO'
}

function showCount(value: number | null | undefined): string {
  if (typeof value === 'number' && Number.isFinite(value)) return formatNumber(value, 0)
  return 'SIN DATO'
}

function showDailyLoss(
  used: number | null | undefined,
  limit: number | null | undefined,
): string {
  const hasUsed = typeof used === 'number' && Number.isFinite(used)
  const hasLimit = typeof limit === 'number' && Number.isFinite(limit)
  if (!hasUsed && !hasLimit) return 'SIN DATO'
  const usedText = hasUsed ? formatUSD(used) : 'SIN DATO'
  const limitText = hasLimit ? formatUSD(limit) : 'SIN DATO'
  return `${usedText} / ${limitText}`
}

function colorForBool(value: boolean | null | undefined, alarmColor: string): string {
  if (value === true) return alarmColor
  if (value === false) return NEUTRAL
  return MUTED
}

function Cell({
  label,
  value,
  color,
  testId,
}: {
  label: string
  value: string
  color: string
  testId?: string
}) {
  return (
    <span style={cellStyle} data-testid={testId}>
      <span style={{ color: MUTED }}>{label}: </span>
      <span style={{ color }}>{value}</span>
    </span>
  )
}

export default function SessionSafetySummary({ fields }: { fields: SessionSafetyFields }) {
  const died = fields.died_with_position === true
  const possible = fields.possible_open_position === true
  const unconfirmed = fields.unconfirmed_flat === true
  const command = fields.flatten_command ?? null
  const killSwitch = fields.kill_switch_tripped
  const flattenFailure = fields.flatten_failure
  const entryHold = fields.data_delay_entry_hold
  const unproved = fields.unproved_in_a_row
  const protectionFaults = fields.protection_fault_count
  const safetyNet = fields.safety_net_count

  return (
    <div
      data-testid="session-safety-strip"
      style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '4px 10px' }}
    >
      {died && (
        <span
          data-testid="dead-with-position"
          style={{
            ...cellStyle,
            color: DANGER,
            fontWeight: 700,
            letterSpacing: '0.04em',
          }}
        >
          SESIÓN MUERTA CON POSICIÓN ABIERTA POSIBLE
        </span>
      )}
      {unconfirmed && (
        <span
          data-testid="unconfirmed-flat"
          style={{
            ...cellStyle,
            color: DANGER,
            fontWeight: 700,
            letterSpacing: '0.04em',
          }}
        >
          TERMINÓ SIN CONFIRMAR PLANO
        </span>
      )}
      <Cell
        label="POSICIÓN ABIERTA POSIBLE"
        value={showBool(fields.possible_open_position)}
        color={colorForBool(fields.possible_open_position, DANGER)}
        testId="safety-possible-open-position"
      />
      <Cell
        label="FALLAS PROT."
        value={showCount(protectionFaults)}
        color={
          typeof protectionFaults === 'number' && protectionFaults > 0 ? WARNING : MUTED
        }
        testId="safety-protection-faults"
      />
      <Cell
        label="RED SEG."
        value={showCount(safetyNet)}
        color={typeof safetyNet === 'number' && safetyNet > 0 ? WARNING : MUTED}
        testId="safety-safety-net"
      />
      <Cell
        label="RETENCIÓN DATOS"
        value={showBool(entryHold)}
        color={colorForBool(entryHold, WARNING)}
        testId="safety-entry-hold"
      />
      <Cell
        label="DIF. NO PROBADA"
        value={showCount(unproved)}
        color={typeof unproved === 'number' && unproved > 0 ? WARNING : MUTED}
        testId="safety-unproved"
      />
      <Cell
        label="KILL SWITCH"
        value={showBool(killSwitch)}
        color={colorForBool(killSwitch, DANGER)}
        testId="safety-kill-switch"
      />
      <Cell
        label="FALLA FLATTEN"
        value={showBool(flattenFailure)}
        color={colorForBool(flattenFailure, DANGER)}
        testId="safety-flatten-failure"
      />
      <Cell
        label="PÉRDIDA DIARIA"
        value={showDailyLoss(fields.daily_loss_used_usdt, fields.daily_loss_limit_usdt)}
        color={NEUTRAL}
        testId="safety-daily-loss"
      />
      {(died || possible || unconfirmed) && command && (
        <span
          data-testid="flatten-command"
          style={{
            ...cellStyle,
            color: (died || unconfirmed) ? DANGER : WARNING,
            whiteSpace: 'normal',
            wordBreak: 'break-all',
          }}
        >
          Aplanar con: {command}
        </span>
      )}
    </div>
  )
}
