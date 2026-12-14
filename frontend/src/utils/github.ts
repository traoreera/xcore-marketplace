/** Extrait owner/repo d'une URL GitHub (https://github.com/owner/repo[.git]).
 * Partagé entre DeploymentsPage (manifeste .xdeploy) et PluginEditPage /
 * ServiceEditPage (panneau CI/CD) — un seul endroit pour ce parsing plutôt
 * qu'une copie par page. */
export function parseGithubRepo(url?: string | null): { owner: string; repo: string } | null {
  if (!url) return null
  const m = url.match(/github\.com[:/]+([^/]+)\/([^/.]+)/i)
  return m ? { owner: m[1], repo: m[2].replace(/\.git$/, '') } : null
}

/** Même règle que le backend (services/repository.py) : URL github.com ou
 * forme courte owner/repo. Les installations sont téléchargées depuis ce
 * dépôt — un autre hébergeur est refusé. */
export function isGithubRepo(value: string): boolean {
  return /^(?:https?:\/\/(?:www\.)?github\.com\/)?[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+?(?:\.git)?\/?$/i.test(value.trim())
}
