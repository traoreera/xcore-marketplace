from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text as sql_text
from xcore.kernel.api import AuthPayload
from xcore.sdk import require_permission

from ..schemas.admin import PageOut, SubmissionAdminOut

from app.marketplace.src.services.versions import is_stable_number


# Statut cible → statuts de départ acceptés.
ALLOWED_TRANSITIONS = {
    "approved": {"manual_review"},
    "manual_review": {"approved", "rejected"},
    "rejected": {"manual_review", "approved"},
}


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


def submissions_router(db: Any, events: Any = None) -> APIRouter:
    router = APIRouter(prefix="/submissions", tags=["admin:submissions"])

    @router.get("", response_model=PageOut[SubmissionAdminOut])
    async def list_submissions(
        status_filter: Optional[str] = Query(None, alias="status"),
        source: Optional[str] = Query(None, description="upload | github | ci"),
        search: Optional[str] = Query(None, description="Recherche par nom de plugin"),
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        current_user: AuthPayload = Depends(require_permission("submissions:review")),
    ) -> Any:
        async with db.session() as session:
            params = {
                "status": status_filter,
                "source": source,
                "search": search,
                "pattern": f"%{search}%" if search else None,
                "limit": limit,
                "offset": offset,
            }
            total_row = await session.execute(
                sql_text("""
                    SELECT COUNT(*) AS n FROM market_submissions s
                    WHERE (:status IS NULL OR s.status = :status)
                      AND (:source IS NULL OR s.source = :source)
                      AND (:search IS NULL OR s.plugin_name LIKE :pattern)
                """),
                params,
            )
            total = total_row.fetchone().n

            rows = await session.execute(
                sql_text("""
                    SELECT
                        s.id, s.developer_id, u.email AS developer_email,
                        s.plugin_name, s.plugin_version, s.status,
                        s.source, s.anomaly_score, s.created_at, s.completed_at
                    FROM market_submissions s
                    LEFT JOIN xauth_users u ON u.id = s.developer_id
                    WHERE (:status IS NULL OR s.status = :status)
                      AND (:source IS NULL OR s.source = :source)
                      AND (:search IS NULL OR s.plugin_name LIKE :pattern)
                    ORDER BY s.created_at DESC
                    LIMIT :limit OFFSET :offset
                """),
                params,
            )
            items = [
                SubmissionAdminOut(
                    id=r.id,
                    developer_id=r.developer_id,
                    developer_email=r.developer_email,
                    plugin_name=r.plugin_name,
                    plugin_version=r.plugin_version,
                    status=r.status,
                    source=r.source,
                    anomaly_score=r.anomaly_score,
                    created_at=r.created_at,
                    completed_at=r.completed_at,
                )
                for r in rows.fetchall()
            ]
            return PageOut(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
                has_more=offset + limit < total,
            )

    @router.get("/{submission_id}/report")
    async def get_submission_report(
        submission_id: str,
        current_user: AuthPayload = Depends(require_permission("submissions:review")),
    ) -> Any:
        import json

        async with db.session() as session:
            row = await session.execute(
                sql_text("SELECT report_json FROM market_submissions WHERE id = :id"),
                {"id": submission_id},
            )
            sub = row.fetchone()
            if sub is None:
                raise HTTPException(status_code=404, detail="Soumission introuvable")
            if sub.report_json is None:
                raise HTTPException(status_code=404, detail="Rapport non disponible")
            return json.loads(sub.report_json)

    @router.patch("/{submission_id}/status")
    async def set_status(
        submission_id: str,
        new_status: str = Query(..., description="approved | rejected | manual_review"),
        reason: Optional[str] = Query(None, max_length=1000),
        current_user: AuthPayload = Depends(require_permission("submissions:review")),
    ) -> Any:
        """Décision de modération sur UNE version.

        Transitions autorisées (la soumission ne bouge que si la version
        validée par le pipeline existe) :
          manual_review → approved | rejected
          approved      → manual_review | rejected   (dépublie la version)
          rejected      → manual_review             (seulement un rejet admin)
        Un rejet du pipeline (ou un dépôt manquant) n'a pas de version
        validée : il ne peut pas être approuvé, il faut resoumettre.
        """
        if new_status not in ALLOWED_TRANSITIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Statut invalide. Valeurs: {sorted(ALLOWED_TRANSITIONS)}",
            )
        if new_status == "rejected" and not (reason or "").strip():
            raise HTTPException(status_code=422, detail="Un motif est requis pour rejeter")

        async with db.session() as session:
            sub = (
                await session.execute(
                    sql_text(
                        "SELECT id, developer_id, plugin_name, plugin_version, status, report_json "
                        "FROM market_submissions WHERE id = :id"
                    ),
                    {"id": submission_id},
                )
            ).fetchone()
            if sub is None:
                raise HTTPException(status_code=404, detail="Soumission introuvable")
            if sub.status not in ALLOWED_TRANSITIONS[new_status]:
                raise HTTPException(
                    status_code=409,
                    detail=f"Transition {sub.status} → {new_status} non autorisée",
                )

            slug = sub.plugin_name.lower().replace(" ", "-")
            ver = (
                await session.execute(
                    sql_text(
                        "SELECT v.id, v.publish_status, v.is_yanked FROM market_plugin_versions v "
                        "JOIN market_plugins p ON p.id = v.plugin_id "
                        "WHERE p.slug = :slug AND v.version = :version"
                    ),
                    {"slug": slug, "version": sub.plugin_version},
                )
            ).fetchone()
            if ver is None:
                raise HTTPException(
                    status_code=409,
                    detail="Aucune version validée par le pipeline pour cette soumission : "
                    "le développeur doit resoumettre",
                )
            if ver.is_yanked:
                raise HTTPException(status_code=409, detail="Version retirée : décision impossible")
            if sub.status == "rejected" and ver.publish_status != "rejected":
                raise HTTPException(
                    status_code=409,
                    detail="Rejet du pipeline : la soumission ne peut pas être rouverte",
                )

            version_status = {
                "approved": "auto_published",
                "manual_review": "manual_review",
                "rejected": "rejected",
            }[new_status]
            await session.execute(
                sql_text(
                    "UPDATE market_plugin_versions SET publish_status = :st, is_stable = :stable "
                    "WHERE id = :id"
                ),
                {"st": version_status, "stable": is_stable_number(sub.plugin_version), "id": ver.id},
            )
            await session.execute(
                sql_text(
                    "UPDATE market_submissions SET status = :status, report_json = :report "
                    "WHERE id = :id"
                ),
                {
                    "status": new_status,
                    "report": _with_decision(sub.report_json, new_status, reason, current_user),
                    "id": submission_id,
                },
            )
            # Visible au catalogue tant qu'au moins une version est installable.
            await session.execute(
                sql_text(
                    "UPDATE market_plugins SET is_published = ("
                    " SELECT COUNT(*) FROM market_plugin_versions v"
                    " WHERE v.plugin_id = market_plugins.id"
                    " AND v.publish_status = 'auto_published' AND v.is_yanked = :no"
                    ") > 0 WHERE slug = :slug"
                ),
                {"slug": slug, "no": False},
            )
            await session.commit()

        if events:
            try:
                await events.emit(
                    "ext.notification.publish",
                    {
                        "channel": "notification",
                        "user_id": sub.developer_id,
                        "event": "SUBMISSION_STATUS_CHANGED",
                        "submission_id": submission_id,
                        "plugin_name": sub.plugin_name,
                        "plugin_version": sub.plugin_version,
                        "status": new_status,
                        "reason": reason,
                    },
                )
            except Exception:
                pass

        return {"submission_id": submission_id, "status": new_status}

    return router
