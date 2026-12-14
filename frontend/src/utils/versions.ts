/** Règles de version, miroir de backends/app/marketplace/src/services/versions.py.
 * Une version est installable si elle est approuvée et non retirée — jamais
 * en révision ni rejetée. La « dernière » est `latest_version` du backend
 * (plus haut numéro installable, stables d'abord), pas la première de la liste. */

export interface VersionLike {
  version: string
  publish_status: string
  is_yanked: boolean
}

export function isInstallable(v: VersionLike): boolean {
  return v.publish_status === 'auto_published' && !v.is_yanked
}

/** Ce que voit le public : installables + retirées (pour expliquer le retrait). */
export function publicVersions<T extends VersionLike>(versions: T[] | undefined | null): T[] {
  return (versions ?? []).filter(v => isInstallable(v) || v.is_yanked)
}

export const VERSION_STATUS: Record<string, { label: string; variant: 'default' | 'acc' | 'success' | 'danger' | 'warning' }> = {
  auto_published: { label: 'Installable', variant: 'success' },
  manual_review: { label: 'En révision', variant: 'warning' },
  rejected: { label: 'Rejetée', variant: 'danger' },
  yanked: { label: 'Retirée', variant: 'danger' },
  pending: { label: 'En attente', variant: 'default' },
}

export function versionStatus(v: VersionLike) {
  if (v.is_yanked) return VERSION_STATUS.yanked
  return VERSION_STATUS[v.publish_status] ?? { label: v.publish_status, variant: 'default' as const }
}

/** "v1.2.0", ou un tiret si aucune version installable (évite un "v" seul). */
export function formatVersion(v?: string | null): string {
  return v ? `v${v}` : '—'
}

export function shortRoot(root?: string | null): string {
  if (!root) return ''
  const [prefix, hex] = root.includes(':') ? root.split(':', 2) : ['', root]
  return `${prefix ? prefix + ':' : ''}${hex.slice(0, 12)}…`
}
