import { useQuery } from '@tanstack/react-query'
import { Loader2, Fingerprint } from 'lucide-react'
import { Pill, StatusIcon } from './ui'
import type { PublicSecuritySummary } from '../types'

/** Résumé public du rapport de pipeline d'une version installable : verdict
 * par étape, nombre d'alertes et empreinte vérifiée par les VPS. Le détail
 * des alertes (code, fichiers) reste réservé au propriétaire. */
export default function SecuritySummary({
  queryKey,
  version,
  fetchSummary,
}: {
  queryKey: string
  version?: string | null
  fetchSummary: (version: string) => Promise<PublicSecuritySummary>
}) {
  const { data, isLoading, error } = useQuery({
    queryKey: [queryKey, version],
    queryFn: () => fetchSummary(version!),
    enabled: !!version,
    retry: false,
  })

  if (!version) return <div className="empty"><div className="empty__text">Aucune version installable.</div></div>
  if (isLoading) return (
    <div className="flex items-center gap-2 text-muted text-sm"><Loader2 size={14} className="spin" /> Chargement…</div>
  )
  if (error || !data) return <div className="text-sm text-faint">Rapport indisponible pour cette version.</div>

  return (
    <div className="flex-col gap-4">
      {data.merkle_root && (
        <div style={{ padding: '10px 12px', background: 'var(--surface)', borderRadius: 'var(--r-md)', border: '1px solid var(--border)' }}>
          <div className="flex items-center gap-2 text-xs font-bold" style={{ marginBottom: 4 }}>
            <Fingerprint size={13} style={{ color: 'var(--acc)' }} /> Empreinte de la version
          </div>
          <code className="text-xs font-mono" style={{ wordBreak: 'break-all', color: 'var(--text2)' }}>{data.merkle_root}</code>
          <div className="text-xs text-faint" style={{ marginTop: 4 }}>
            Calculée sur le code validé. xcli la compare au code téléchargé depuis GitHub (en-tête X-Merkle-Root) et refuse l'installation si elle diffère.
          </div>
        </div>
      )}
      <div className="flex items-center gap-3 text-sm">
        {data.anomaly_score != null && <span>Score d'anomalie : <strong className="font-mono">{data.anomaly_score}</strong></span>}
        {data.manually_approved && <Pill variant="warning">Approuvée après revue manuelle</Pill>}
      </div>
      {data.gates.length > 0 ? (
        <div className="list" style={{ border: 'none' }}>
          {data.gates.map((g) => {
            const alerts = Object.entries(g.findings).filter(([, n]) => n > 0)
            return (
              <div className="list-row" key={g.gate} style={{ cursor: 'default' }}>
                <StatusIcon status={g.status} />
                <div className="list-row__main">
                  <div className="list-row__title" style={{ color: 'var(--text)' }}>{g.gate}</div>
                  {alerts.length > 0 && (
                    <div className="list-row__meta">
                      {alerts.map(([sev, n]) => <span key={sev}>{n} {SEVERITY_LABEL[sev] ?? sev}</span>)}
                    </div>
                  )}
                </div>
                <div className="list-row__side">
                  <Pill variant={g.status === 'passed' ? 'success' : 'warning'}>{g.status === 'passed' ? 'OK' : g.status}</Pill>
                </div>
              </div>
            )
          })}
        </div>
      ) : <div className="text-sm text-faint">Détail des étapes non disponible pour cette version.</div>}
    </div>
  )
}

const SEVERITY_LABEL: Record<string, string> = {
  critical: 'critique(s)', high: 'élevée(s)', medium: 'modérée(s)', low: 'faible(s)', info: 'info',
}
