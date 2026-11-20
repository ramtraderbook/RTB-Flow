import type { FunnelData, StageRun } from './campaignApi'
import { formatNumber } from '../../utils/formatNumber'
import { redactReservedWindowKeys } from './reservedWindowGuard'
export default function FunnelComparison({ funnel, runs }: { funnel: FunnelData; runs: StageRun[] }) {
  return <section aria-label="Comparación del funnel"><h3>Comparación del funnel</h3><p>{funnel.funnel?.status ?? 'Sin funnel'}</p><table><thead><tr><th>Posición</th><th>Candidato</th><th>Actividad Cribado (trades)</th><th>Replay</th><th>Última etapa</th></tr></thead><tbody>
    {[...(funnel.members ?? [])].sort((a, b) => a.position - b.position).map(member => {
      const attempt = (funnel.attempts ?? []).find(item => item.candidate_id === member.candidate_id)
      const latest = runs.filter(item => item.candidate_id === member.candidate_id).slice().sort((a, b) => (b.heartbeat_at_ms ?? 0) - (a.heartbeat_at_ms ?? 0))[0]
      return <tr key={member.candidate_id}><td>{formatNumber(member.position, 0)}</td><td>{redactReservedWindowKeys(member.candidate_id).value}</td><td>{member.activity_trades == null ? '—' : formatNumber(member.activity_trades, 0)}</td><td>{redactReservedWindowKeys(attempt?.verdict ?? '—').value}</td><td>{redactReservedWindowKeys(latest ? `${latest.stage}: ${latest.status}` : '—').value}</td></tr>
    })}</tbody></table></section>
}
