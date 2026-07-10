import InfoTooltip from '../InfoTooltip'
import type { Metrics } from './nautilusApi'
import { formatNumber } from '../../utils/formatNumber'

interface MetricsGridProps {
  metrics: Metrics | undefined | null
  /** True when resultClass === 'SCREENING' — Cribado PnL is approximate by design. */
  degraded: boolean
}

type Kind = 'pnl' | 'structural'

interface TileSpec {
  key: keyof Metrics
  label: string
  help: string
  kind: Kind
  decimals?: number
  suffix?: string
  signed?: boolean
  /** Colors the value even when not "signed" (e.g. drawdown is always a loss). */
  fixedTone?: string
}

const TILES: TileSpec[] = [
  { key: 'total_pnl', label: 'PnL neto', help: 'Ganancia o pérdida neta total después de comisiones, en USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'total_pnl_pct', label: 'PnL %', help: 'Ganancia o pérdida neta como porcentaje del capital inicial.', kind: 'pnl', signed: true, suffix: '%' },
  { key: 'win_rate', label: 'Win Rate', help: 'Proporción de trades que cerraron con PnL neto positivo.', kind: 'pnl', decimals: 1, suffix: '%' },
  { key: 'profit_factor', label: 'Profit Factor', help: 'Ganancia bruta dividida por la pérdida bruta; por encima de 1 significa que los ganadores pesan más que los perdedores.', kind: 'pnl' },
  { key: 'total_trades', label: 'Trades totales', help: 'Cantidad de trades cerrados en el run.', kind: 'structural', decimals: 0 },
  { key: 'max_drawdown_pct', label: 'Max Drawdown', help: 'La caída de equity más profunda de pico a valle, en porcentaje.', kind: 'structural', decimals: 1, suffix: '%', fixedTone: 'var(--color-negative)' },
  { key: 'sharpe_ratio', label: 'Sharpe', help: 'Retorno ajustado por riesgo usando la volatilidad del retorno total; más alto es mejor.', kind: 'pnl', signed: true },
  { key: 'sortino_ratio', label: 'Sortino', help: 'Retorno ajustado por riesgo que penaliza solo la volatilidad a la baja; más alto es mejor.', kind: 'pnl', signed: true },
  { key: 'expectancy', label: 'Expectativa', help: 'PnL neto promedio que podés esperar por trade, en USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'avg_rr', label: 'R:R prom', help: 'Tamaño promedio del trade ganador dividido por el del trade perdedor.', kind: 'structural' },
  { key: 'avg_win', label: 'Ganancia prom', help: 'PnL neto medio de los trades ganadores, en USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'avg_loss', label: 'Pérdida prom', help: 'PnL neto medio de los trades perdedores, en USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'sqn', label: 'SQN', help: 'System Quality Number: la expectativa escalada por la cantidad de trades y la volatilidad.', kind: 'pnl', signed: true },
  { key: 'calmar_ratio', label: 'Calmar', help: 'Retorno dividido por el max drawdown; cuánto retorno ganás por cada unidad de dolor en el peor caso.', kind: 'pnl', signed: true },
  { key: 'max_consecutive_wins', label: 'Máx. ganadas seguidas', help: 'La racha más larga de trades ganadores consecutivos.', kind: 'structural', decimals: 0 },
  { key: 'max_consecutive_losses', label: 'Máx. perdidas seguidas', help: 'La racha más larga de trades perdedores consecutivos.', kind: 'structural', decimals: 0 },
  { key: 'total_fees', label: 'Comisiones totales', help: 'Suma de todas las comisiones de entrada y salida cobradas en el run, en USDT.', kind: 'structural', suffix: ' USDT' },
]

function formatValue(raw: unknown, spec: TileSpec): { text: string; positive: boolean | null } {
  const n = typeof raw === 'number' ? raw : Number(raw)
  if (raw == null || Number.isNaN(n)) return { text: '—', positive: null }
  if (!Number.isFinite(n)) return { text: n > 0 ? '∞' : '-∞', positive: n > 0 }
  const positive = spec.signed ? (n > 0 ? true : n < 0 ? false : null) : null
  const prefix = spec.signed && n > 0 ? '+' : ''
  return { text: `${prefix}${formatNumber(n, spec.decimals ?? 2)}${spec.suffix ?? ''}`, positive }
}

function Tile({ spec, metrics, degraded }: { spec: TileSpec; metrics: Metrics; degraded: boolean }) {
  const suppressed = degraded && spec.kind === 'pnl'
  const { text, positive } = formatValue(metrics[spec.key], spec)

  let color: string
  if (suppressed) color = 'var(--color-neutral)'
  else if (spec.fixedTone) color = spec.fixedTone
  else if (positive === true) color = 'var(--color-positive)'
  else if (positive === false) color = 'var(--color-negative)'
  else color = 'var(--color-text)'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', opacity: suppressed ? 0.5 : 1 }}>
      <span style={{ display: 'flex', alignItems: 'center', gap: 4, color: 'var(--color-text-muted)', fontSize: 10 }}>
        {spec.label}
        <InfoTooltip content={<span>{spec.help}</span>} />
      </span>
      <span style={{ color, fontWeight: 'bold', fontSize: 12 }}>{text}</span>
      {suppressed && (
        <span style={{ color: 'var(--color-text-muted)', fontSize: 9, fontStyle: 'italic' }}>no significativo</span>
      )}
    </div>
  )
}

export default function MetricsGrid({ metrics, degraded }: MetricsGridProps) {
  const m = metrics || {}

  return (
    <div style={{ fontFamily: 'var(--font-mono)' }}>
      {degraded && (
        <div
          style={{
            marginBottom: 8,
            padding: '5px 8px',
            borderRadius: 4,
            border: '1px solid var(--color-warning)',
            color: 'var(--color-warning)',
            fontSize: 10,
            lineHeight: 1.4,
          }}
        >
          Resultado SCREENING — el PnL, el win rate y los ratios de riesgo son aproximados por diseño
          (los exits se resuelven al cierre de vela, no tick a tick). Leelos como "¿dispara?", nunca
          rankees ni promuevas por ellos.
        </div>
      )}

      {m.liquidated && (
        <div
          style={{
            marginBottom: 8,
            padding: '5px 8px',
            borderRadius: 4,
            border: '1px solid var(--color-negative)',
            background: 'var(--color-negative-deep)',
            color: 'var(--color-negative-bright)',
            fontSize: 11,
            fontWeight: 'bold',
            letterSpacing: '0.06em',
          }}
        >
          LIQUIDADO — la cuenta se barrió durante este run.
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '6px 12px' }}>
        {TILES.map((spec) => (
          <Tile key={String(spec.key)} spec={spec} metrics={m} degraded={degraded} />
        ))}
      </div>
    </div>
  )
}
