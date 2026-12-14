from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from .category import CategoryOut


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


class PluginCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=128)
    description: Optional[str] = None
    homepage: Optional[str] = None
    repository: Optional[str] = None
    category_ids: List[str] = []
    visibility: str = "public"

    @field_validator("homepage")
    @classmethod
    def _check_homepage(cls, value: Optional[str]) -> Optional[str]:
        return _http_url_or_none(value)

    @field_validator("repository")
    @classmethod
    def _check_repository(cls, value: Optional[str]) -> Optional[str]:
        return _repository_or_none(value)

    @model_validator(mode="after")
    def validate_visibility(self) -> "PluginCreate":
        if self.visibility not in ("public", "private"):
            raise ValueError("visibility doit être 'public' ou 'private'")
        return self


class VersionYankRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=256)


class PluginVersionOut(BaseModel):
    id: str
    version: str
    anomaly_score: int
    is_stable: bool
    is_yanked: bool = False
    yanked_reason: Optional[str] = None
    publish_status: str = "pending"
    changelog: Optional[str] = None
    merkle_root: Optional[str]
    created_at: datetime

    model_config = {"from_attributes": True}


class PluginUpdate(BaseModel):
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


class PluginAdminUpdate(BaseModel):
    is_published: Optional[bool] = None
    description: Optional[str] = None
    category_ids: Optional[List[str]] = None


class PluginOut(BaseModel):
    id: str
    developer_id: str
    name: str
    slug: str
    description: Optional[str]
    homepage: Optional[str]
    repository: Optional[str]
    visibility: str = "public"
    tenant_id: Optional[str] = None
    is_published: bool
    avg_rating: float = 0.0
    rating_count: int = 0
    download_count: int = 0
    latest_version: Optional[str] = None
    created_at: datetime
    versions: List[PluginVersionOut] = []
    categories: List[CategoryOut] = []
    dev_mail: Optional[str] = None

    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def compute_latest_version(self) -> "PluginOut":
        # Dernière version INSTALLABLE (mêmes règles que la route install) :
        # `xcli plugin update` installe ce numéro, il ne doit donc jamais
        # désigner une version en revue, rejetée ou retirée.
        if self.latest_version is None:
            self.latest_version = next(
                (
                    v.version
                    for v in self.versions
                    if v.publish_status == "auto_published" and not v.is_yanked
                ),
                None,
            )
        return self
