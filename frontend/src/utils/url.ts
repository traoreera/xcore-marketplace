/**
 * Retourne l'URL seulement si elle est en http(s), sinon undefined.
 * À utiliser pour tout lien construit à partir de données saisies par un
 * développeur (homepage, repository…) : un `javascript:` dans un href
 * s'exécuterait au clic avec la session de l'utilisateur.
 */
export function safeHref(url: string | null | undefined): string | undefined {
  if (!url) return undefined;
  try {
    const parsed = new URL(url.trim());
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : undefined;
  } catch {
    return undefined;
  }
}
