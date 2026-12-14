"""Dépôt d'un plugin ou d'une extension : GitHub uniquement.

Les installations sur les VPS téléchargent le code depuis l'API GitHub au tag
de la version, puis le comparent à l'empreinte validée par le pipeline. Un
dépôt hébergé ailleurs (GitLab, Bitbucket…) rendrait la version
ininstallable : il est refusé dès la saisie.
"""

from __future__ import annotations

import re
from typing import Optional

_GITHUB_REPO_RE = re.compile(
    r"(?:https?://(?:www\.)?github\.com/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?",
    re.IGNORECASE,
)

GITHUB_ONLY_MESSAGE = (
    "Seuls les dépôts GitHub sont acceptés (https://github.com/owner/repo ou owner/repo) : "
    "les installations sont téléchargées depuis ce dépôt"
)


def github_repo_url(value) -> Optional[str]:
    """`https://github.com/owner/repo` normalisé, ou None si `value` n'est pas
    un dépôt GitHub (URL github.com ou forme courte owner/repo)."""
    if not isinstance(value, str):
        return None
    m = _GITHUB_REPO_RE.fullmatch(value.strip())
    if not m or m.group(1) in (".", "..") or m.group(2) in (".", ".."):
        return None
    return f"https://github.com/{m.group(1)}/{m.group(2)}"


def repository_field(value: Optional[str]) -> Optional[str]:
    """Validateur Pydantic du champ `repository` : vide → None, GitHub →
    URL normalisée, autre chose → erreur 422 explicite."""
    if value is None or not value.strip():
        return None
    url = github_repo_url(value)
    if url is None:
        raise ValueError(GITHUB_ONLY_MESSAGE)
    return url
