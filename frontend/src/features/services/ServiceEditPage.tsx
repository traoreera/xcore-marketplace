import { safeHref } from '../../utils/url'
import { useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import {
  ArrowLeft, Save, ExternalLink, Download, Star, Calendar,
  Globe, GitBranch, Code2, ChevronDown, ChevronUp, Lock,
  Loader2, Server, Tag, Hash, Activity, Check, Trash2,
} from 'lucide-react'
import { services as servicesApi } from '../../api'
import { useAuthStore } from '../../stores/auth'
import { useToast } from '../../components/Toast'
import { PageLoading } from '../../components/Skeleton'
import { Panel, Pill, StatusIcon, RelativeTime } from '../../components/ui'
import PipelineReport from '../../components/PipelineReport'
import CiWorkflowPanel from '../dashboard/CiWorkflowPanel'
import { isGithubRepo, parseGithubRepo } from '../../utils/github'
import { isInstallable, shortRoot, versionStatus } from '../../utils/versions'
import type { Service, ServiceSubmission, ServiceSubmissionStatus } from '../../types'

const STATUS_LABEL: Record<ServiceSubmissionStatus, string> = {
  pending: 'En attente', processing: 'En cours', approved: 'Approuvé',
  rejected: 'Rejeté', manual_review: 'En révision', failed: 'Échoué',
}

function ScoreChip({ score }: { score: number }) {
  const color = score <= 20 ? 'var(--success)' : score < 50 ? 'var(--warning)' : score < 80 ? '#ff8c00' : '#ff4444'
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <div style={{ width: 64, height: 4, background: 'var(--border2)', borderRadius: 2, overflow: 'hidden' }}>
        <div style={{ width: `${Math.min(score, 100)}%`, height: '100%', background: color, borderRadius: 2 }} />
      </div>
      <span style={{ fontSize: 12, fontFamily: 'var(--f-mono)', color, fontWeight: 700 }}>{score}</span>
    </div>
  )
}

export default function ServiceEditPage() {
  const { slug } = useParams<{ slug: string }>()
  const navigate = useNavigate()
  const { user } = useAuthStore()
  const { toast } = useToast()
  const queryClient = useQueryClient()

  const [expandedSub, setExpandedSub] = useState<string | null>(null)
  const [desc, setDesc] = useState('')
  const [homepage, setHomepage] = useState('')
  const [repository, setRepository] = useState('')
  const repoInvalid = repository.trim() !== '' && !isGithubRepo(repository)
  const [visibility, setVisibility] = useState<'public' | 'private'>('public')
  const [formDirty, setFormDirty] = useState(false)

  const { data: service, isLoading: serviceLoading } = useQuery<Service>({
    queryKey: ['service-edit', slug],
    queryFn: async () => {
      const s = await servicesApi.get(slug!)
      setDesc(s.description ?? ''); setHomepage(s.homepage ?? ''); setRepository(s.repository ?? '')
      setVisibility(s.visibility === 'private' ? 'private' : 'public')
      setFormDirty(false)
      return s
    },
    enabled: !!slug,
  })

  const { data: subs, isLoading: subsLoading } = useQuery<ServiceSubmission[]>({
    queryKey: ['service-subs', slug],
    queryFn: () => servicesApi.submissions.forService(slug!),
    enabled: !!slug,
    refetchInterval: (q) => {
      const list = q.state.data as ServiceSubmission[] | undefined
      return list?.some(s => s.status === 'pending' || s.status === 'processing') ? 8000 : false
    },
  })

  const saveMutation = useMutation({
    mutationFn: () => servicesApi.update(slug!, { description: desc || undefined, homepage: homepage || undefined, repository: repository || undefined, visibility }),
    onSuccess: (updated) => {
      toast('Service mis à jour !', 'success')
      setFormDirty(false)
      queryClient.setQueryData(['service-edit', slug], updated)
      queryClient.invalidateQueries({ queryKey: ['my-services'] })
    },
    onError: (e: Error) => toast(e.message, 'error'),
  })

  const deleteMutation = useMutation({
    mutationFn: () => servicesApi.delete(slug!),
    onSuccess: () => { toast('Service supprimé.', 'info'); queryClient.invalidateQueries({ queryKey: ['my-services'] }); navigate('/dashboard') },
    onError: (e: Error) => toast(e.message, 'error'),
  })

  if (!user) {
    return (
      <div className="page">
        <div className="empty" style={{ paddingTop: 120 }}>
          <div className="empty__icon"><Server size={40} strokeWidth={1.5} /></div>
          <div className="empty__title">Connexion requise</div>
          <button className="btn btn-primary" onClick={() => navigate('/auth?mode=login')}>Se connecter</button>
        </div>
      </div>
    )
  }

  if (serviceLoading) return <PageLoading text="Chargement du service…" />

  if (!service) {
    return (
      <div className="page">
        <div className="empty" style={{ paddingTop: 120 }}>
          <div className="empty__icon"><Server size={40} strokeWidth={1.5} /></div>
          <div className="empty__title">Service introuvable</div>
          <button className="btn btn-secondary" onClick={() => navigate('/dashboard')}>Retour au dashboard</button>
        </div>
      </div>
    )
  }

  const versions = service.versions ?? []
  const submissionList: ServiceSubmission[] = subs ?? []
  const ghRepo = parseGithubRepo(service.repository)

  return (
    <div className="page" style={{ paddingBottom: 80 }}>
      {/* Sticky header */}
      <div style={{ borderBottom: '1px solid var(--border)', background: 'var(--surface)', position: 'sticky', top: 'var(--nav-h)', zIndex: 10 }}>
        <div style={{ maxWidth: 'var(--max-w)', margin: '0 auto', padding: '0 var(--side-pad)', display: 'flex', alignItems: 'center', gap: 16, height: 56 }}>
          <button className="btn btn-ghost btn-sm btn-icon" onClick={() => navigate('/dashboard')} title="Retour au dashboard"><ArrowLeft size={16} /></button>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flex: 1, minWidth: 0 }}>
            <div style={{ width: 28, height: 28, borderRadius: 'var(--r-md)', background: 'var(--acc-subtle)', border: '1px solid var(--border)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
              <Server size={14} style={{ color: 'var(--acc)' }} />
            </div>
            <div style={{ minWidth: 0 }}>
              <span style={{ fontWeight: 700, fontSize: 15 }}>{service.name}</span>
              <span className="ledger-id" style={{ marginLeft: 8 }}>{service.slug}</span>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexShrink: 0 }}>
            <Pill variant={service.is_published ? 'success' : 'default'}>{service.is_published ? 'Publié' : 'Brouillon'}</Pill>
            <button className="btn btn-ghost btn-sm" onClick={() => navigate(`/services/${service.slug}`)}><ExternalLink size={13} /> Voir la fiche</button>
            {formDirty && (
              <button className="btn btn-primary btn-sm" disabled={saveMutation.isPending || repoInvalid} onClick={() => saveMutation.mutate()}>
                {saveMutation.isPending ? <><Loader2 size={13} className="spin" /> Enregistrement…</> : <><Save size={13} /> Enregistrer</>}
              </button>
            )}
          </div>
        </div>
      </div>

      <div style={{ maxWidth: 'var(--max-w)', margin: '0 auto', padding: 'clamp(24px, 3vw, 40px) var(--side-pad)', display: 'grid', gridTemplateColumns: `1fr var(--sidebar-w)`, gap: 24, alignItems: 'start' }}>
        {/* Left column */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
          <Panel title="Modifier les métadonnées">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
              <div className="input-wrap">
                <label className="input-label">Description publique</label>
                <textarea className="input" style={{ resize: 'vertical', minHeight: 100, lineHeight: 1.6 }} placeholder="Décrivez les fonctionnalités et le cas d'usage principal…"
                  value={desc} onChange={e => { setDesc(e.target.value); setFormDirty(true) }} />
                <p style={{ fontSize: 11, color: 'var(--text3)', marginTop: 4 }}>Visible dans le catalogue et sur la fiche du service.</p>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16 }}>
                <div className="input-wrap">
                  <label className="input-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><Globe size={12} style={{ color: 'var(--acc)' }} /> Site web</label>
                  <input type="url" className="input" placeholder="https://mon-projet.dev" value={homepage} onChange={e => { setHomepage(e.target.value); setFormDirty(true) }} />
                </div>
                <div className="input-wrap">
                  <label className="input-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><GitBranch size={12} style={{ color: 'var(--acc)' }} /> Dépôt GitHub (obligatoire pour publier)</label>
                  <input type="text" className="input" placeholder="https://github.com/user/repo" value={repository} onChange={e => { setRepository(e.target.value); setFormDirty(true) }} />
                  {repoInvalid && <p className="text-xs mt-1" style={{ color: 'var(--danger)' }}>Seuls les dépôts GitHub sont acceptés : les installations sont téléchargées depuis ce dépôt.</p>}
                </div>
              </div>

              <div className="input-wrap">
                <label className="input-label">Visibilité</label>
                <div className="segmented" style={{ width: 'fit-content' }}>
                  <button type="button" className={`segmented__item${visibility === 'public' ? ' active' : ''}`} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}
                    onClick={() => { setVisibility('public'); setFormDirty(true) }}>
                    <Globe size={13} /> Public
                  </button>
                  <button type="button" className={`segmented__item${visibility === 'private' ? ' active' : ''}`} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}
                    onClick={() => { setVisibility('private'); setFormDirty(true) }}>
                    <Lock size={13} /> Privé
                  </button>
                </div>
                <p style={{ fontSize: 11, color: 'var(--text3)', marginTop: 4 }}>
                  {visibility === 'public' ? 'Visible et installable par tous les utilisateurs du Hub.' : 'Visible uniquement par vous et votre équipe.'}
                </p>
              </div>

              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: 10, paddingTop: 16, borderTop: '1px solid var(--border)' }}>
                {[
                  { icon: Hash, label: 'Slug', value: service.slug },
                  { icon: Tag, label: 'Dernière version', value: service.latest_version ?? '—' },
                  { icon: Code2, label: 'Classe d’entrée', value: service.entry_class ?? 'Non renseignée' },
                  { icon: Calendar, label: 'Créé le', value: <RelativeTime date={service.created_at} /> },
                ].map((f, i) => {
                  const Icon = f.icon
                  return (
                    <div key={i} className="panel panel--muted" style={{ padding: '10px 14px' }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 }}>
                        <Icon size={11} style={{ color: 'var(--text3)' }} />
                        <span style={{ fontSize: 10, color: 'var(--text3)', fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.06em' }}>{f.label}</span>
                      </div>
                      <div style={{ fontSize: 13, fontWeight: 500, fontFamily: 'var(--f-mono)', color: 'var(--text)', wordBreak: 'break-all' }}>{f.value}</div>
                    </div>
                  )
                })}
              </div>

              {formDirty && (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '14px 16px', background: 'var(--acc-subtle)', border: '1px solid var(--border-acc)', borderRadius: 'var(--r-md)' }}>
                  <span style={{ fontSize: 13, color: 'var(--text2)' }}>Modifications non enregistrées</span>
                  <div style={{ display: 'flex', gap: 8 }}>
                    <button className="btn btn-ghost btn-sm" onClick={() => {
                      setDesc(service.description ?? ''); setHomepage(service.homepage ?? ''); setRepository(service.repository ?? '')
                      setVisibility(service.visibility === 'private' ? 'private' : 'public')
                      setFormDirty(false)
                    }}>Annuler</button>
                    <button className="btn btn-primary btn-sm" disabled={saveMutation.isPending || repoInvalid} onClick={() => saveMutation.mutate()}>
                      {saveMutation.isPending ? <><Loader2 size={13} className="spin" /> Enregistrement…</> : <><Save size={13} /> Enregistrer</>}
                    </button>
                  </div>
                </div>
              )}
            </div>
          </Panel>

          {/* CI/CD — republication auto sur push de tag. Accessible ici (pas
              seulement lors d'une nouvelle soumission depuis l'Atelier) pour
              un service déjà publié dont la clé CI n'a jamais été créée. */}
          {ghRepo ? (
            <CiWorkflowPanel owner={ghRepo.owner} repo={ghRepo.repo} target="service" />
          ) : (
            <Panel title="CI/CD — republication auto">
              <p className="text-sm text-muted">
                Renseignez un repository GitHub ci-dessus (champ « Repository ») pour activer la republication automatique à chaque tag Git.
              </p>
            </Panel>
          )}

          <Panel title={`Versions (${versions.length})`}>
            {versions.length === 0 ? (
              <div style={{ textAlign: 'center', padding: '32px 0', color: 'var(--text3)', fontSize: 14 }}>Aucune version disponible.</div>
            ) : (
              <div className="list" style={{ border: 'none' }}>
                {versions.map((v) => {
                  const latest = v.version === service.latest_version
                  const st = versionStatus(v)
                  return (
                  <div key={v.id} className="list-row" style={{ opacity: isInstallable(v) ? 1 : 0.6 }}>
                    <StatusIcon status={v.is_yanked ? 'blocked' : isInstallable(v) ? 'passed' : v.publish_status} size={14} />
                    <div className="list-row__main">
                      <div className="list-row__title" style={{ color: latest ? 'var(--acc)' : 'var(--text)' }}>
                        v{v.version}
                        {latest && <Pill variant="acc">Dernière</Pill>}
                        {v.is_stable && isInstallable(v) && <Pill variant="success">Stable</Pill>}
                        <Pill variant={st.variant}>{st.label}</Pill>
                      </div>
                      {v.is_yanked && v.yanked_reason && <div className="list-row__meta"><span style={{ color: 'var(--danger)' }}>{v.yanked_reason}</span></div>}
                      {v.merkle_root && (
                        <div className="list-row__meta">
                          <span className="font-mono text-xs text-faint" title={v.merkle_root}>empreinte {shortRoot(v.merkle_root)}</span>
                        </div>
                      )}
                    </div>
                    <div className="list-row__side">
                      {v.anomaly_score != null && <ScoreChip score={v.anomaly_score} />}
                      <span style={{ fontSize: 12, color: 'var(--text3)' }}><RelativeTime date={v.created_at} /></span>
                    </div>
                  </div>
                  )
                })}
              </div>
            )}
          </Panel>

          <Panel title={`Historique des soumissions (${submissionList.length})`}>
            {subsLoading ? (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--text3)', fontSize: 13 }}><Loader2 size={14} className="spin" /> Chargement…</div>
            ) : submissionList.length === 0 ? (
              <div style={{ textAlign: 'center', padding: '32px 0', color: 'var(--text3)', fontSize: 14 }}>Aucune soumission pour ce service.</div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                {submissionList.map((sub) => {
                  const canExpand = sub.status === 'approved' || sub.status === 'rejected' || sub.status === 'manual_review' || sub.status === 'failed'
                  const isOpen = expandedSub === sub.id
                  return (
                    <div key={sub.id} className="panel" style={{ background: isOpen ? 'var(--surface2)' : 'var(--surface)' }}>
                      <div className="list-row" style={{ border: 'none', cursor: canExpand ? 'pointer' : 'default' }} onClick={() => canExpand && setExpandedSub(isOpen ? null : sub.id)}>
                        <StatusIcon status={sub.status} size={14} />
                        <div className="list-row__main">
                          <div className="list-row__title" style={{ color: 'var(--text)' }}>
                            v{sub.service_version}
                            <Pill variant={sub.status === 'approved' ? 'success' : sub.status === 'rejected' || sub.status === 'failed' ? 'danger' : 'warning'}>{STATUS_LABEL[sub.status] ?? sub.status}</Pill>
                          </div>
                          <div className="list-row__meta">
                            {sub.source === 'github' && sub.github_repo && <span><GitBranch size={10} /> {sub.github_repo}</span>}
                            <span><RelativeTime date={sub.created_at} /></span>
                          </div>
                        </div>
                        <div className="list-row__side">
                          {sub.anomaly_score != null && <ScoreChip score={sub.anomaly_score} />}
                          {canExpand && (isOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />)}
                        </div>
                      </div>
                      {isOpen && <div style={{ borderTop: '1px solid var(--border)', padding: 16 }}><PipelineReport submissionId={sub.id} fetchReport={servicesApi.submissions.report} /></div>}
                    </div>
                  )
                })}
              </div>
            )}
          </Panel>
        </div>

        {/* Right column */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
          <Panel title="Statistiques">
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
              {[
                { icon: Download, label: 'Installations', value: (service.install_count ?? 0).toLocaleString('fr') },
                { icon: Star, label: 'Note moyenne', value: service.avg_rating != null ? `${service.avg_rating.toFixed(1)} / 5` : '—' },
                { icon: Activity, label: 'Évaluations', value: (service.rating_count ?? 0).toLocaleString('fr') },
                { icon: Tag, label: 'Versions', value: versions.length.toString() },
              ].map((s, i) => {
                const Icon = s.icon
                return (
                  <div key={i} className="panel panel--muted" style={{ padding: 12, textAlign: 'center' }}>
                    <Icon size={16} style={{ color: 'var(--acc)', margin: '0 auto 6px', display: 'block' }} strokeWidth={1.5} />
                    <div style={{ fontSize: 17, fontWeight: 700, marginBottom: 2 }}>{s.value}</div>
                    <div style={{ fontSize: 10, color: 'var(--text3)', fontWeight: 600 }}>{s.label}</div>
                  </div>
                )
              })}
            </div>
          </Panel>

          {service.categories && service.categories.length > 0 && (
            <Panel title="Catégories">
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                {service.categories.map(c => <Pill key={c.id} variant="acc">{c.name}</Pill>)}
              </div>
              <p style={{ fontSize: 11, color: 'var(--text3)', marginTop: 10 }}>Les catégories sont gérées lors des soumissions.</p>
            </Panel>
          )}

          <Panel title="Actions rapides">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <button className="btn btn-secondary btn-sm" style={{ justifyContent: 'flex-start' }} onClick={() => navigate(`/services/${service.slug}`)}><ExternalLink size={13} /> Voir la fiche publique</button>
              <button className="btn btn-secondary btn-sm" style={{ justifyContent: 'flex-start' }} onClick={() => navigate('/dashboard')}><Activity size={13} /> Nouvelle soumission</button>
              {service.repository && (
                <a href={safeHref(service.repository)} target="_blank" rel="noopener noreferrer" className="btn btn-ghost btn-sm" style={{ justifyContent: 'flex-start', textDecoration: 'none' }}>
                  <GitBranch size={13} /> Ouvrir le repository
                </a>
              )}
            </div>
          </Panel>

          <Panel title="Checklist publication">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {[
                { ok: !!service.description, label: 'Description renseignée' },
                { ok: !!service.homepage || !!service.repository, label: 'Site web ou repo renseigné' },
                { ok: !!service.latest_version, label: 'Au moins une version installable' },
                { ok: (service.categories?.length ?? 0) > 0, label: 'Catégorie assignée' },
                { ok: service.is_published, label: 'Service visible dans le catalogue' },
              ].map((item, i) => (
                <div key={i} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  {item.ok ? <Check size={13} style={{ color: 'var(--success)', flexShrink: 0 }} /> : <div style={{ width: 13, height: 13, borderRadius: '50%', border: '1.5px solid var(--border2)', flexShrink: 0 }} />}
                  <span style={{ fontSize: 12, color: item.ok ? 'var(--text)' : 'var(--text3)' }}>{item.label}</span>
                </div>
              ))}
            </div>
          </Panel>

          <Panel title="Zone de danger">
            <p style={{ fontSize: 12, color: 'var(--text2)', marginBottom: 12, lineHeight: 1.5 }}>Supprime définitivement ce service, ses versions et son historique de soumissions.</p>
            <button className="btn btn-secondary btn-sm w-full" style={{ justifyContent: 'center', color: 'var(--danger)', borderColor: 'var(--danger)' }}
              disabled={deleteMutation.isPending}
              onClick={() => { if (confirm(`Supprimer définitivement "${service.name}" ? Cette action est irréversible.`)) deleteMutation.mutate() }}>
              {deleteMutation.isPending ? <><Loader2 size={13} className="spin" /> Suppression…</> : <><Trash2 size={13} /> Supprimer le service</>}
            </button>
          </Panel>
        </div>
      </div>
    </div>
  )
}
