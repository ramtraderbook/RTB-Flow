import HelpPopover from '../../HelpPopover'
import { formatNumber } from '../../../../utils/format'
import { baseNotional, MIN_NOTIONAL_USDT } from '../../minNotional'

export default function MinNotionalWarning({ config }: { config: any }) {
  const notional = baseNotional(config)
  if (notional == null || notional >= MIN_NOTIONAL_USDT) return null
  const fmt = (n: number) => formatNumber(n, 2).replace(/,00$/, '').replace(/(,\d)0$/, '$1')
  return <p style={{ color: 'var(--color-warning)' }}>Orden base {fmt(notional)} USDT &lt; mínimo {fmt(MIN_NOTIONAL_USDT)} USDT: las entradas de ese tamaño se rechazarán. <HelpPopover label="Ayuda: Mínimo nocional">El mínimo de 100 USDT es el mismo que Binance. Aumentá capital, apalancamiento o % base (o el monto fijo) para alcanzar el mínimo.</HelpPopover></p>
}
