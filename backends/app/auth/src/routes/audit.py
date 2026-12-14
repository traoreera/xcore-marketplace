from typing import Any, List

from fastapi import APIRouter, Depends, HTTPException, Query
from xcore.kernel.api import AuthPayload
from xcore.sdk import require_permission

from ..schemas.audit import AuditLogResponse
from ..services.audit import AuditService
from ._scope import is_platform_admin, payload_field, require_tenant_scope


def audit_router(db: Any) -> APIRouter:
    router = APIRouter(prefix="/audit", tags=["audit"])

    @router.get("/tenants/{tenant_id}", response_model=List[AuditLogResponse])
    async def list_tenant_audit(
        tenant_id: str,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        payload: AuthPayload = Depends(require_permission("audit:read")),
    ) -> Any:
        async with db.session() as session:
            # `audit:read` vient du rôle tenant_admin, calculé pour le tenant
            # actif du jeton : il ne vaut que pour CE tenant, dont l'appelant
            # doit être membre (sauf admin plateforme).
            if not is_platform_admin(payload):
                active_tenant = (payload_field(payload, "user", {}) or {}).get("tenant_id")
                if active_tenant != tenant_id:
                    raise HTTPException(
                        status_code=403,
                        detail="Accès refusé : audit limité à votre tenant actif",
                    )
            await require_tenant_scope(session, payload, tenant_id)
            svc = AuditService(session)
            return await svc.list_for_tenant(tenant_id, limit=limit, offset=offset)

    @router.get("/users/{user_id}", response_model=List[AuditLogResponse])
    async def list_user_audit(
        user_id: str,
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        payload: AuthPayload = Depends(require_permission("audit:read")),
    ) -> Any:
        # Historique d'un utilisateur : le sien, ou n'importe lequel pour un
        # admin plateforme.
        if not is_platform_admin(payload) and payload_field(payload, "sub") != user_id:
            raise HTTPException(status_code=403, detail="Accès refusé")
        async with db.session() as session:
            svc = AuditService(session)
            return await svc.list_for_user(user_id, limit=limit, offset=offset)

    return router
