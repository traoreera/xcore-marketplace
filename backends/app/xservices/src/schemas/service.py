from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


def _http_url_or_none(value: Optional[str]) -> Optional[str]:
    """homepage/repository sont rendus en <a href> : seules les URL http(s)
    sont acceptées (un `javascript:` permettait un XSS stocké)."""
    from urllib.parse import urlsplit

    if value is None or not value.strip():
        return None
    cleaned = value.strip()
    try:
        parts = urlsplit(cleaned)
    except ValueError as exc:
        raise ValueError("URL invalide") from exc
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        raise ValueError("Seules les URL http(s) sont acceptées")
    return cleaned


_GITHUB_SHORT_RE = __import__("re").compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _repository_or_none(value: Optional[str]) -> Optional[str]:
    """Comme _http_url_or_none, mais accepte aussi la forme courte
    `owner/repo` que la route d'installation sait résoudre vers GitHub."""
    if value is not None and _GITHUB_SHORT_RE.match(value.strip()):
        return value.strip()
    return _http_url_or_none(value)


class CategoryOut(BaseModel):
    id: str
    name: str
    slug: str
    description: Optional[str] = None

    model_config = {"from_attributes": True}


class ServiceVersionOut(BaseModel):
    id: str
    version: str
    anomaly_score: int
    is_stable: bool
    is_yanked: bool
    yanked_reason: Optional[str] = None
    publish_status: str
    changelog: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ServiceOut(BaseModel):
    id: str
    developer_id: str
    name: str
    slug: str
    description: Optional[str] = None
    entry_class: Optional[str] = None
    homepage: Optional[str] = None
    repository: Optional[str] = None
    visibility: str = "public"
    tenant_id: Optional[str] = None
    is_published: bool
    avg_rating: float
    rating_count: int
    install_count: int
    categories: List[CategoryOut] = []
    versions: List[ServiceVersionOut] = []
    latest_version: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_with_latest(cls, obj: object) -> "ServiceOut":
        data = cls.model_validate(obj)
        versions = getattr(obj, "versions", [])
        # Dernière version INSTALLABLE (mêmes règles que les routes install) :
        # xcli s'en sert pour les mises à jour.
        installable = [
            v for v in versions
            if not getattr(v, "is_yanked", False)
            and getattr(v, "publish_status", None) == "auto_published"
        ]
        if installable:
            data.latest_version = getattr(installable[0], "version", None)
        return data


class ServiceSummary(BaseModel):
    id: str
    name: str
    slug: str
    description: Optional[str] = None
    entry_class: Optional[str] = None
    # Absent jusqu'ici (contrairement à PluginOut côté marketplace) — sans lui,
    # le frontend ne peut pas proposer le panneau CI/CD (owner/repo dérivés du
    # repository) sur la carte "Mes services" sans un fetch supplémentaire par
    # service. Champ public sur ServiceOut de toute façon, rien de sensible.
    repository: Optional[str] = None
    is_published: bool
    visibility: str = "public"
    avg_rating: float
    rating_count: int
    install_count: int
    categories: List[CategoryOut] = []
    latest_version: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}

    @classmethod
    def from_orm_with_latest(cls, obj: object) -> "ServiceSummary":
        data = cls.model_validate(obj)
        versions = getattr(obj, "versions", [])
        # Dernière version INSTALLABLE (mêmes règles que les routes install) :
        # xcli s'en sert pour les mises à jour.
        installable = [
            v for v in versions
            if not getattr(v, "is_yanked", False)
            and getattr(v, "publish_status", None) == "auto_published"
        ]
        if installable:
            data.latest_version = getattr(installable[0], "version", None)
        return data


class ServiceUpdate(BaseModel):
    description: Optional[str] = None
    homepage: Optional[str] = None
    repository: Optional[str] = None
    visibility: Optional[str] = None

    @field_validator("homepage")
    @classmethod
    def _check_homepage(cls, value: Optional[str]) -> Optional[str]:
        return _http_url_or_none(value)

    @field_validator("repository")
    @classmethod
    def _check_repository(cls, value: Optional[str]) -> Optional[str]:
        return _repository_or_none(value)


class RatingCreate(BaseModel):
    score: int = Field(..., ge=1, le=5)
    comment: Optional[str] = Field(None, max_length=1000)


class RatingOut(BaseModel):
    id: str
    service_id: str
    user_id: str
    score: int
    comment: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}
