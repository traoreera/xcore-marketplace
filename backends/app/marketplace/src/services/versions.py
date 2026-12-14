"""Règles de version communes : installation, fiche plugin et mises à jour.

Une seule définition de « installable » et de « dernière version », pour que
`GET /plugins/{slug}` (latest_version), `/install?version=latest` et
`/updates` désignent toujours la même version.
"""

from __future__ import annotations

from datetime import datetime
from typing import Iterable, Optional, Sequence

from packaging.version import InvalidVersion, Version


def is_installable(version) -> bool:
    """Seules les versions approuvées (auto ou par un admin) et non retirées
    sont installables — jamais une version en revue manuelle ou rejetée."""
    return version.publish_status == "auto_published" and not version.is_yanked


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
