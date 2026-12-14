from __future__ import annotations

from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, update
from xcore.kernel.api import AuthPayload
from xcore.sdk import require_permission

from ..models.service import Service, ServiceSubmission, ServiceVersion
from ..schemas.service import ServiceOut
from ..schemas.submission import SubmissionOut

from app.marketplace.src.services.versions import is_installable, is_stable_number


def _with_decision(report_json: Optional[str], status: str, reason: Optional[str], user: Any) -> str:
    """Ajoute la décision admin au rapport : le développeur voit le motif."""
    import json
    from datetime import datetime, timezone

    try:
        report = json.loads(report_json) if report_json else {}
    except ValueError:
        report = {}
    if not isinstance(report, dict):
        report = {}
    report["admin_decision"] = {
        "status": status,
        "reason": (reason or "").strip() or None,
        "by": user.get("sub") if isinstance(user, dict) else getattr(user, "sub", None),
        "at": datetime.now(timezone.utc).isoformat(),
    }
    return json.dumps(report, ensure_ascii=False)


def admin_router(db: Any, events: Any = None) -> APIRouter:
    router = APIRouter(prefix="/admin", tags=["xservices-admin"])

    _admin = Depends(require_permission("admin:services"))

    @router.get("/submissions", response_model=List[SubmissionOut])
    async def list_all_submissions(
        status: Optional[str] = Query(None),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        user: AuthPayload = _admin,
    ) -> Any:
        async with db.session() as session:
            q = select(ServiceSubmission).order_by(ServiceSubmission.created_at.desc()).limit(limit).offset(offset)
            if status:
                q = q.where(ServiceSubmission.status == status)
            return list((await session.execute(q)).scalars().all())

    async def _load(session, submission_id: str):
        sub = await session.scalar(
            select(ServiceSubmission).where(ServiceSubmission.id == submission_id)
        )
        if sub is None:
            raise HTTPException(status_code=404, detail="Soumission introuvable")
        svc = await session.scalar(
            select(Service).where(
                Service.developer_id == sub.developer_id, Service.name == sub.service_name
            )
        )
        sv = None
        if svc is not None:
            sv = await session.scalar(
                select(ServiceVersion).where(
                    ServiceVersion.service_id == svc.id,
                    ServiceVersion.version == sub.service_version,
                )
            )
        return sub, svc, sv

    async def _sync_published(session, svc: Service) -> None:
        """Visible au catalogue tant qu'au moins une version est installable."""
        await session.flush()
        versions = (
            await session.execute(select(ServiceVersion).where(ServiceVersion.service_id == svc.id))
        ).scalars().all()
        svc.is_published = any(is_installable(v) for v in versions)

    @router.get("/submissions/{submission_id}/report")
    async def submission_report(
        submission_id: str,
        user: AuthPayload = _admin,
    ) -> Any:
        import json

        async with db.session() as session:
            sub = await session.get(ServiceSubmission, submission_id)
            if sub is None:
                raise HTTPException(status_code=404, detail="Soumission introuvable")
            if not sub.report_json:
                raise HTTPException(status_code=404, detail="Rapport non disponible")
            return json.loads(sub.report_json)

    def _snapshot(sub: ServiceSubmission) -> dict:
        # Copié avant le commit : hors session, l'objet peut être expiré.
        return {
            "submission_id": sub.id,
            "user_id": sub.developer_id,
            "service_name": sub.service_name,
            "service_version": sub.service_version,
        }

    async def _notify(snap: dict, status: str, reason: Optional[str] = None) -> None:
        if not events:
            return
        try:
            await events.emit(
                "ext.notification.publish",
                {
                    "channel": "notification",
                    "event": "SERVICE_SUBMISSION_STATUS_CHANGED",
                    **snap,
                    "status": status,
                    "reason": reason,
                },
            )
        except Exception:
            pass

    @router.post("/submissions/{submission_id}/approve")
    async def approve_submission(
        submission_id: str,
        user: AuthPayload = _admin,
    ) -> Any:
        async with db.session() as session:
            sub, svc, sv = await _load(session, submission_id)
            reopened = sub.status == "rejected" and sv is not None and sv.publish_status == "rejected"
            if sub.status != "manual_review" and not reopened:
                raise HTTPException(
                    status_code=409,
                    detail="Seules les soumissions en révision (ou rejetées par un admin) "
                    "peuvent être approuvées",
                )
            if sv is None or sv.is_yanked:
                raise HTTPException(
                    status_code=409,
                    detail="Aucune version validée par le pipeline pour cette soumission",
                )
            sub.status = "approved"
            sub.report_json = _with_decision(sub.report_json, "approved", None, user)
            sv.publish_status = "auto_published"
            sv.is_stable = is_stable_number(sv.version)
            await _sync_published(session, svc)
            snap = _snapshot(sub)
            await session.commit()
        await _notify(snap, "approved")
        return {"detail": "approuvé"}

    @router.post("/submissions/{submission_id}/reject")
    async def reject_submission(
        submission_id: str,
        reason: Optional[str] = Query(None, max_length=1000),
        user: AuthPayload = _admin,
    ) -> Any:
        if not (reason or "").strip():
            raise HTTPException(status_code=422, detail="Un motif est requis pour rejeter")
        async with db.session() as session:
            sub, svc, sv = await _load(session, submission_id)
            if sub.status not in ("manual_review", "approved"):
                raise HTTPException(
                    status_code=409,
                    detail=f"Une soumission « {sub.status} » ne peut pas être rejetée",
                )
            sub.status = "rejected"
            sub.report_json = _with_decision(sub.report_json, "rejected", reason, user)
            if sv is not None and not sv.is_yanked:
                sv.publish_status = "rejected"
            if svc is not None:
                await _sync_published(session, svc)
            snap = _snapshot(sub)
            await session.commit()
        await _notify(snap, "rejected", reason)
        return {"detail": "rejeté"}

    @router.get("/services", response_model=List[ServiceOut])
    async def list_all_services(
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        user: AuthPayload = _admin,
    ) -> Any:
        from sqlalchemy.orm import selectinload
        async with db.session() as session:
            q = (
                select(Service)
                .options(selectinload(Service.versions), selectinload(Service.categories))
                .order_by(Service.created_at.desc())
                .limit(limit).offset(offset)
            )
            return list((await session.execute(q)).scalars().all())

    @router.delete("/services/{service_id}")
    async def delete_service(
        service_id: str,
        user: AuthPayload = _admin,
    ) -> Any:
        async with db.session() as session:
            svc = await session.get(Service, service_id)
            if svc is None:
                raise HTTPException(status_code=404, detail="Extension introuvable")
            await session.delete(svc)
            await session.commit()
            return {"detail": "supprimé"}

    @router.post("/services/{service_id}/versions/{version}/yank")
    async def yank_version(
        service_id: str,
        version: str,
        reason: Optional[str] = Query(None),
        user: AuthPayload = _admin,
    ) -> Any:
        from ..services.service import ServiceService
        async with db.session() as session:
            svc_service = ServiceService(session)
            sv = await svc_service.yank_version(service_id, version, reason)
            if sv is None:
                raise HTTPException(status_code=404, detail="Version introuvable")
            svc = await session.get(Service, service_id)
            if svc is not None:
                await _sync_published(session, svc)
            await session.commit()
            return {"detail": "version retirée", "version": version}

    return router
