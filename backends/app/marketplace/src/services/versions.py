"""Règles de version communes : installation, fiche plugin et mises à jour.

Une seule définition de « installable » et de « dernière version », pour que
`GET /plugins/{slug}` (latest_version), `/install?version=latest` et
`/updates` désignent toujours la même version.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional, Sequence

from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field


def is_installable(version) -> bool:
    """Seules les versions approuvées (auto ou par un admin) et non retirées
    sont installables — jamais une version en revue manuelle ou rejetée."""
    return version.publish_status == "auto_published" and not version.is_yanked


def is_stable_number(value: Optional[str]) -> bool:
    """Stable = numéro PEP 440 sans pré-version ni dev (1.2.0, pas 1.2.0b1).

    Ne dépend pas de la décision du pipeline : une version approuvée après
    revue manuelle est aussi stable qu'une version publiée automatiquement."""
    raw = (value or "").strip()
    if raw[:1] in ("v", "V"):
        raw = raw[1:]
    try:
        parsed = Version(raw)
    except InvalidVersion:
        return False
    return not (parsed.is_prerelease or parsed.is_devrelease)


def version_key(value: Optional[str]) -> tuple:
    """Clé de tri PEP 440 (un préfixe « v » est ignoré). Un numéro non
    conforme se classe sous tous les numéros valides."""
    raw = (value or "").strip()
    if raw[:1] in ("v", "V"):
        raw = raw[1:]
    try:
        return (1, Version(raw))
    except InvalidVersion:
        return (0, raw)


def _sort_key(v) -> tuple:
    return (version_key(v.version), getattr(v, "created_at", None) or datetime.min)


def latest_installable(versions: Iterable) -> Optional[object]:
    """Plus haut numéro installable, en préférant les versions stables.

    Le tri se fait sur le numéro, pas sur la date de publication : un
    correctif 1.4.1 publié après une 2.0.0 ne doit pas « mettre à jour » les
    VPS en 2.0.0 vers 1.4.1.
    """
    installable = [v for v in versions if is_installable(v)]
    stable = [v for v in installable if v.is_stable]
    pool = stable or installable
    return max(pool, key=_sort_key) if pool else None


def newer_installable(versions: Iterable, current: Optional[str]) -> Sequence:
    """Versions installables plus récentes que `current`, de la plus récente
    à la plus ancienne (toutes si `current` est inconnu)."""
    installable = [v for v in versions if is_installable(v)]
    if current:
        base = version_key(current)
        installable = [v for v in installable if version_key(v.version) > base]
    return sorted(installable, key=_sort_key, reverse=True)


def find_version(versions: Iterable, number: Optional[str]):
    """Version portant ce numéro (« v1.0.0 » et « 1.0.0 » sont équivalents)."""
    if not number:
        return None
    wanted = version_key(number)
    for v in versions:
        if v.version == number or version_key(v.version) == wanted:
            return v
    return None


# ─── Mises à jour (agent VPS / xcli … update) ───────────────────────────────

_MAX_CHANGELOG = 20
_MAX_BATCH = 100


class InstalledItem(BaseModel):
    slug: str = Field(..., min_length=1, max_length=128)
    version: str | None = Field(None, max_length=64)


class UpdateCheckRequest(BaseModel):
    plugins: list[InstalledItem] = Field(..., max_length=_MAX_BATCH)


class ServiceUpdateCheckRequest(BaseModel):
    services: list[InstalledItem] = Field(..., max_length=_MAX_BATCH)


def _version_out(v) -> dict:
    return {
        "version": v.version,
        "is_stable": bool(v.is_stable),
        "changelog": v.changelog,
        "merkle_root": v.merkle_root,
        "published_at": v.created_at.isoformat() if v.created_at else None,
    }


def update_info(item, current: str | None, install_prefix: str) -> dict:
    """État de mise à jour d'un plugin/extension pour la version installée
    `current` ; `install_prefix` : ex. "/app/marketplace/plugins".

    - update_available : une version installable différente et plus récente
      existe — ou la version installée n'est plus installable (retirée /
      repassée en revue) et une autre l'est.
    - must_update : la version installée a été retirée (yank) ou n'est plus
      approuvée ; l'agent doit migrer, éventuellement en arrière (downgrade).
    """
    latest = latest_installable(item.versions)
    installed = find_version(item.versions, current)

    if current is None:
        current_status = None
    elif installed is None:
        current_status = "unknown"
    elif installed.is_yanked or installed.publish_status == "yanked":
        current_status = "yanked"
    elif is_installable(installed):
        current_status = "installable"
    else:
        current_status = "withdrawn"

    is_latest = (
        latest is not None and current is not None
        and version_key(latest.version) == version_key(current)
    )
    must_update = current_status in ("yanked", "withdrawn") and latest is not None and not is_latest
    newer_than_current = latest is not None and (
        current is None or version_key(latest.version) > version_key(current)
    )
    update_available = latest is not None and not is_latest and (newer_than_current or must_update)

    return {
        "slug": item.slug,
        "name": item.name,
        "current": current,
        "current_status": current_status,
        "yanked_reason": installed.yanked_reason if current_status == "yanked" else None,
        "latest_version": latest.version if latest else None,
        "latest_merkle_root": latest.merkle_root if latest else None,
        "update_available": update_available,
        "must_update": must_update,
        "downgrade": update_available and not newer_than_current,
        "newer_versions": [
            _version_out(v)
            for v in newer_installable(item.versions, current)[:_MAX_CHANGELOG]
        ],
        "install_path": (
            f"{install_prefix}/{item.slug}/install?version={latest.version}"
            if update_available else None
        ),
    }
