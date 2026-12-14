"""
Route CLI : GET /plugins/{slug}/install?version=latest
Authentification par API key (X-API-Key: xdk_...).
Télécharge le ZIP depuis GitHub, le signe avec la clé HMAC du dev, le renvoie.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import tempfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Header, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select, text

from ..models.github import DeveloperGitHubToken
from ..models.plugin import Plugin
from ..models.submission import Submission
from ..services.plugin import PluginService

logger = logging.getLogger("hub.marketplace.install")


from ..services.versions import find_version, is_installable as _is_installable
from ..services.versions import latest_installable, newer_installable, version_key

_INSTALL_TMP = Path(tempfile.gettempdir()) / "xcore_install"
_INSTALL_TMP.mkdir(exist_ok=True)


async def _resolve_api_key(raw_key: str, db: Any, ctx: Any) -> str:
    """Vérifie la clé API via xdevkeys (IPC `devkeys.authenticate`) — retourne
    user_id, sans vérifier de projet. Utilisé là où l'appel n'est pas lié à
    un plugin précis (ex: recompute_from_ci dans github.py, déclenché par
    owner/repo/tag, pas par slug) — voir `_resolve_api_key_for_plugin`
    ci-dessous pour la version qui vérifie le rattachement à un projet."""
    response = await ctx("xdevkeys", "devkeys.authenticate", {"raw_key": raw_key})
    if response.get("status") != "ok":
        raise HTTPException(status_code=401, detail="Clé API invalide ou révoquée")
    return response["user_id"]


async def _resolve_api_key_for_plugin(raw_key: str, slug: str, ctx: Any) -> str:
    """Vérifie la clé API via xdevkeys (IPC `devkeys.authenticate`) ET que son
    projet correspond bien à CE plugin — retourne user_id.

    Une clé est rattachée à un seul projet de déploiement (kind, slug) ; sans
    cette vérification, n'importe quelle clé valide pouvait installer
    n'importe quel plugin public, pas seulement celui pour lequel elle a été
    émise.

    Auparavant une requête SQL directe sur devkeys_api_keys, dupliquant à la
    main ce que xdevkeys.ApiKeyService.authenticate() fait déjà (hash,
    vérification is_active, last_used_at) — deux implémentations du même
    contrôle d'accès à faire évoluer en synchronie, exactement le genre de
    duplication qui finit par diverger silencieusement."""
    response = await _authenticate_key(raw_key, ctx)
    error = _key_scope_error(response, slug)
    if error is not None:
        raise HTTPException(status_code=403, detail=error)
    return response["user_id"]


async def _authenticate_key(raw_key: str, ctx: Any) -> dict:
    """Réponse de xdevkeys pour une clé valide, sinon 401."""
    response = await ctx("xdevkeys", "devkeys.authenticate", {"raw_key": raw_key})
    if response.get("status") != "ok":
        raise HTTPException(status_code=401, detail="Clé API invalide ou révoquée")
    return response


def _key_scope_error(response: dict, slug: str) -> str | None:
    """None si la clé authentifiée peut agir sur ce plugin, sinon la raison.

    Clé "personnelle" (obtenue via xcli login / device-flow, voir
    app/xdevkeys/src/routes/device.py) — pas de projet, valide pour
    N'IMPORTE QUEL plugin ; la visibilité privée reste contrôlée à part
    (_can_access), elle ne dépend que de user_id."""
    if response.get("is_personal"):
        return None
    if response.get("project_id") is None:
        return (
            "Cette clé n'est rattachée à aucun projet de déploiement. "
            "Créez un projet (POST /xdevkeys/projects) et une clé pour ce "
            "projet avant d'installer un plugin."
        )
    if response.get("project_kind") != "plugin" or response.get("project_slug") != slug:
        return f"Cette clé est rattachée au projet '{response.get('project_slug')}', pas '{slug}'."
    return None


async def _can_access(plugin, user_id: str, ctx: Any) -> bool:
    """Plugin publié, et s'il est privé : propriétaire ou membre de l'équipe
    propriétaire (IPC xauth.tenant_access, pas un import d'un autre plugin)."""
    if plugin is None or not plugin.is_published:
        return False
    if plugin.visibility != "private" or user_id == plugin.developer_id:
        return True
    if not plugin.tenant_id:
        return False
    access = await ctx(
        "auth",
        "xauth.tenant_access",
        {"user_id": user_id, "tenant_id": plugin.tenant_id, "permissions": []},
    )
    return access.get("status") == "ok" and bool(access.get("has_access", False))

def _decrypt_secret(ciphertext_hex: str, master_key: bytes, user_id: str) -> str:
    """Déchiffre un signing secret stocké par xdevkeys (XOR+PBKDF2)."""
    import hashlib as _hl
    raw = bytes.fromhex(ciphertext_hex)
    salt, ct = raw[:16], raw[16:]
    keystream = _hl.pbkdf2_hmac(
        "sha256", master_key + user_id.encode(), salt, 100_000, dklen=len(ct)
    )
    return bytes(a ^ b for a, b in zip(ct, keystream)).decode()


async def _get_signing_secret(user_id: str, db: Any, master_key: bytes) -> str:
    """Récupère et déchiffre le signing secret de l'utilisateur."""
    async with db.session() as session:
        result = await session.execute(
            text("SELECT secret_encrypted FROM devkeys_signing_keys WHERE user_id=:uid"),
            {"uid": user_id},
        )
        row = result.fetchone()
    if row is None:
        raise HTTPException(
            status_code=400,
            detail="Aucune clé de signature configurée. Créez-en une sur le marketplace.",
        )
    try:
        return _decrypt_secret(row[0], master_key, user_id)
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Clé de signature corrompue. Régénérez-la via POST /xdevkeys/signing-key.",
        )


async def _verify_tag(repo_owner: str, repo_name: str, ref: str, github_token: str | None) -> bool:
    """Vérifie que `ref` est un tag Git existant sur le repo (déploiement forcé sur tag)."""
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    url = f"https://api.github.com/repos/{repo_owner}/{repo_name}/git/refs/tags/{ref}"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url, headers=headers)
    return resp.status_code == 200


async def _download_zip(repo_owner: str, repo_name: str, ref: str, github_token: str | None) -> bytes:
    headers = {"Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    url = f"https://api.github.com/repos/{repo_owner}/{repo_name}/zipball/{ref}"
    async with httpx.AsyncClient(follow_redirects=True, timeout=60) as client:
        resp = await client.get(url, headers=headers)
    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail=f"Repo GitHub '{repo_owner}/{repo_name}@{ref}' introuvable")
    if resp.status_code == 401:
        raise HTTPException(status_code=400, detail="Token GitHub invalide. Reliez votre compte GitHub.")
    resp.raise_for_status()
    return resp.content


async def _verified_merkle(zip_data: bytes, expected: str | None, label: str) -> str:
    """Refuse de servir un code différent de celui validé par le pipeline."""
    from starlette.concurrency import run_in_threadpool

    from sandbox.integrity import IntegrityError, check_merkle_root

    try:
        return await run_in_threadpool(check_merkle_root, zip_data, expected)
    except IntegrityError as exc:
        logger.error("[install] %s refusé — vérification d'intégrité : %s", label, exc)
        raise HTTPException(status_code=409, detail=str(exc))


def _sign_zip(data: bytes, secret: str) -> str:
    return hmac.new(secret.encode(), data, hashlib.sha256).hexdigest()


# ─── Mises à jour (agent VPS / xcli plugin update) ──────────────────────────

_MAX_CHANGELOG = 20
_MAX_BATCH = 100


class InstalledPlugin(BaseModel):
    slug: str = Field(..., min_length=1, max_length=128)
    version: str | None = Field(None, max_length=64)


class UpdateCheckRequest(BaseModel):
    plugins: list[InstalledPlugin] = Field(..., max_length=_MAX_BATCH)


def _version_out(v) -> dict:
    return {
        "version": v.version,
        "is_stable": bool(v.is_stable),
        "changelog": v.changelog,
        "merkle_root": v.merkle_root,
        "published_at": v.created_at.isoformat() if v.created_at else None,
    }


def _update_info(plugin, current: str | None) -> dict:
    """État de mise à jour d'un plugin pour la version installée `current`.

    - update_available : une version installable différente et plus récente
      existe — ou la version installée n'est plus installable (retirée /
      repassée en revue) et une autre l'est.
    - must_update : la version installée a été retirée (yank) ou n'est plus
      approuvée ; l'agent doit migrer, éventuellement en arrière (downgrade).
    """
    latest = latest_installable(plugin.versions)
    installed = find_version(plugin.versions, current)

    if current is None:
        current_status = None
    elif installed is None:
        current_status = "unknown"
    elif installed.is_yanked or installed.publish_status == "yanked":
        current_status = "yanked"
    elif _is_installable(installed):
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
        "slug": plugin.slug,
        "name": plugin.name,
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
            for v in newer_installable(plugin.versions, current)[:_MAX_CHANGELOG]
        ],
        "install_path": (
            f"/app/marketplace/plugins/{plugin.slug}/install?version={latest.version}"
            if update_available else None
        ),
    }


def install_router(db: Any, master_key: bytes, ctx: Any) -> APIRouter:
    router = APIRouter(prefix="/plugins", tags=["install"])

    @router.get("/{slug}/install")
    async def install_plugin(
        slug: str,
        version: str = Query("latest", description="Version du plugin (ex: 1.0.0 ou 'latest')"),
        x_api_key: str = Header(..., alias="X-API-Key", description="Clé API xcore (xdk_...)"),
    ) -> Response:
        """
        Endpoint CLI — télécharge et signe le ZIP d'un plugin.

        Retourne :
          - Corps       : ZIP binaire
          - X-Signature : hmac_sha256:<hex>
          - X-Plugin    : nom@version
          - X-Repo      : owner/repo@ref
          - X-Merkle-Root : empreinte vérifiée du code (identique à la validation)
        """
        # 1. Authentifier la clé API — et vérifier qu'elle est bien rattachée à CE plugin
        user_id = await _resolve_api_key_for_plugin(x_api_key, slug, ctx)

        # 2. Récupérer le plugin — un plugin privé n'est installable que par son
        # propriétaire ou un membre de l'équipe propriétaire.
        async with db.session() as session:
            plugin = await PluginService(session).get_by_slug(slug)
        if not await _can_access(plugin, user_id, ctx):
            raise HTTPException(status_code=404, detail=f"Plugin '{slug}' introuvable ou non publié")

        # 3. Résoudre la version
        # Même règle que latest_version (fiche plugin) et /updates.
        if version == "latest":
            target_obj = latest_installable(plugin.versions)
            if target_obj is None:
                raise HTTPException(status_code=404, detail="Aucune version disponible")
        else:
            target_obj = find_version(plugin.versions, version)
            if target_obj is None or not _is_installable(target_obj):
                raise HTTPException(status_code=404, detail=f"Version '{version}' introuvable ou retirée")
        target_version = target_obj.version

        # 4. Extraire le repo GitHub depuis plugin.repository
        if not plugin.repository:
            raise HTTPException(status_code=400, detail="Ce plugin n'a pas de repo GitHub configuré")

        # Formats acceptés : https://github.com/owner/repo  ou  owner/repo
        repo_str = plugin.repository.removeprefix("https://github.com/").strip("/")
        parts = repo_str.split("/")
        if len(parts) < 2:
            raise HTTPException(status_code=400, detail=f"URL de repo invalide : {plugin.repository}")
        repo_owner, repo_name = parts[0], parts[1]

        # 5. Chercher la branche utilisée pour publier cette version
        async with db.session() as session:
            sub_row = await session.scalar(
                select(Submission)
                .where(
                    Submission.plugin_name == plugin.name,
                    Submission.plugin_version == target_version,
                    Submission.source.in_(("github", "ci")),  # CI recompute = même flux GitHub
                    Submission.github_branch.isnot(None),
                )
                .order_by(Submission.created_at.desc())
            )
        ref = sub_row.github_branch if sub_row and sub_row.github_branch else target_version

        # 7. Token GitHub du propriétaire du plugin
        async with db.session() as session:
            gh_token_row = await session.scalar(
                select(DeveloperGitHubToken).where(
                    DeveloperGitHubToken.user_id == plugin.developer_id
                )
            )
        github_token = gh_token_row.access_token if gh_token_row else None

        # 7bis. Vérifier que le ref résolu est bien un tag Git existant (déploiement forcé sur tag)
        if not await _verify_tag(repo_owner, repo_name, ref, github_token):
            raise HTTPException(
                status_code=400,
                detail=f"La version '{target_version}' ne correspond à aucun tag Git existant "
                f"sur {repo_owner}/{repo_name} (ref='{ref}'). Le déploiement doit être fait "
                "depuis un tag Git.",
            )

        # 8. Télécharger le ZIP
        logger.info("[install] %s@%s ← %s/%s@%s", slug, target_version, repo_owner, repo_name, ref)
        zip_data = await _download_zip(repo_owner, repo_name, ref, github_token)

        # 8bis. Le code servi doit être exactement celui validé par le pipeline
        # (merkle root de la gate 7) : un tag déplacé/réécrit après validation
        # est refusé au lieu d'être déployé sur les VPS.
        merkle_root = await _verified_merkle(
            zip_data, target_obj.merkle_root, f"{slug}@{target_version}"
        )

        # 9. Signer avec la clé HMAC de l'utilisateur (CLI user)
        secret = await _get_signing_secret(user_id, db, master_key)
        signature = _sign_zip(zip_data, secret)

        logger.info("[install] %s@%s signé — %d octets", slug, target_version, len(zip_data))

        # 10. Incrémenter le compteur de téléchargements — jusqu'ici seul
        # GET /plugins/{slug} (une vue de détail publique) l'incrémentait ;
        # ce endpoint-ci est le vrai "quelqu'un a installé ce plugin" (via
        # xcore-agent), et ne le touchait pas du tout.
        async with db.session() as session:
            fresh = await session.get(Plugin, plugin.id)
            if fresh is not None:
                fresh.download_count = (fresh.download_count or 0) + 1
                await session.commit()

        return Response(
            content=zip_data,
            media_type="application/zip",
            headers={
                "X-Signature": f"hmac_sha256:{signature}",
                "X-Plugin": f"{plugin.name}@{target_version}",
                "X-Repo": f"{repo_owner}/{repo_name}@{ref}",
                "X-Merkle-Root": merkle_root,
                "Content-Disposition": f'attachment; filename="{slug}-{target_version}.zip"',
            },
        )

    @router.get("/{slug}/updates")
    async def check_plugin_update(
        slug: str,
        current: str | None = Query(None, max_length=64, description="Version installée sur le VPS"),
        x_api_key: str = Header(..., alias="X-API-Key", description="Clé API xcore (xdk_...)"),
    ) -> dict:
        """Endpoint agent/CLI — y a-t-il une mise à jour pour ce plugin ?

        Même authentification et mêmes règles de visibilité que /install, et
        même définition de « dernière version ». Contrairement à
        GET /plugins/{slug}, n'incrémente aucun compteur : l'agent peut
        interroger périodiquement sans fausser les statistiques. Le
        téléchargement passe toujours par /install (signé, merkle vérifié).
        """
        user_id = await _resolve_api_key_for_plugin(x_api_key, slug, ctx)
        async with db.session() as session:
            plugin = await PluginService(session).get_by_slug(slug)
            if not await _can_access(plugin, user_id, ctx):
                raise HTTPException(status_code=404, detail=f"Plugin '{slug}' introuvable ou non publié")
            return _update_info(plugin, current)

    @router.post("/updates")
    async def check_plugin_updates(
        body: UpdateCheckRequest,
        x_api_key: str = Header(..., alias="X-API-Key", description="Clé API xcore (xdk_...)"),
    ) -> dict:
        """Vérification groupée pour tous les plugins installés sur un VPS.

        Corps : {"plugins": [{"slug": "...", "version": "1.2.0"}, ...]}
        (100 au plus). Une entrée inaccessible n'échoue pas tout l'appel :
        elle porte `error` ("forbidden" pour une clé de projet d'un autre
        plugin, "not_found" sinon — un plugin privé n'est pas révélé).
        """
        response = await _authenticate_key(x_api_key, ctx)
        user_id = response["user_id"]
        results: list[dict] = []
        async with db.session() as session:
            svc = PluginService(session)
            for item in body.plugins:
                scope_error = _key_scope_error(response, item.slug)
                if scope_error is not None:
                    results.append({"slug": item.slug, "current": item.version,
                                    "error": "forbidden", "detail": scope_error})
                    continue
                plugin = await svc.get_by_slug(item.slug)
                if not await _can_access(plugin, user_id, ctx):
                    results.append({"slug": item.slug, "current": item.version,
                                    "error": "not_found"})
                    continue
                results.append(_update_info(plugin, item.version))
        return {
            "plugins": results,
            "updates_available": sum(1 for r in results if r.get("update_available")),
        }

    return router
