"""Modération admin : les décisions portent sur UNE version et ne publient
jamais une version que le pipeline n'a pas validée."""

from __future__ import annotations

import json

import httpx
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.marketplace.src.models.base import Base as MarketBase
from app.marketplace.src.models.plugin import Plugin, PluginVersion
from app.marketplace.src.models.submission import Submission
from app.xadmin.src.routes.plugins import plugins_router
from app.xadmin.src.routes.submissions import submissions_router
from app.xservices.src.models.base import Base as SvcBase
from app.xservices.src.models.service import Service, ServiceSubmission, ServiceVersion
from app.xservices.src.routes.admin import admin_router

from .http_utils import FakeDb, auth_header

DEV = "dev-1"


@pytest_asyncio.fixture()
async def engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(MarketBase.metadata.create_all)
        await conn.run_sync(SvcBase.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False)
    async with factory() as s:
        s.add_all([
            Plugin(
                slug="demo", name="demo", developer_id=DEV, is_published=True,
                repository="https://github.com/acme/demo",
                versions=[
                    PluginVersion(version="1.0.0", publish_status="auto_published", merkle_root="m1"),
                    PluginVersion(version="1.1.0", publish_status="manual_review", merkle_root="m2"),
                ],
            ),
            Plugin(slug="empty", name="empty", developer_id=DEV, is_published=False),
            Submission(id="s-ok", developer_id=DEV, plugin_name="demo", plugin_version="1.0.0",
                       status="approved", report_json=json.dumps({"status": "approved"})),
            Submission(id="s-review", developer_id=DEV, plugin_name="demo", plugin_version="1.1.0",
                       status="manual_review"),
            # Rejet du pipeline : aucune version validée n'existe.
            Submission(id="s-piperej", developer_id=DEV, plugin_name="demo", plugin_version="9.9.9",
                       status="rejected"),
            Submission(id="s-pending", developer_id=DEV, plugin_name="demo", plugin_version="1.2.0",
                       status="pending"),
            Service(slug="cache", name="cache", developer_id=DEV, is_published=False,
                    versions=[ServiceVersion(version="1.0.0", publish_status="manual_review",
                                             merkle_root="sm1")]),
            ServiceSubmission(id="x-review", developer_id=DEV, service_name="cache",
                              service_version="1.0.0", status="manual_review"),
            ServiceSubmission(id="x-pending", developer_id=DEV, service_name="cache",
                              service_version="1.1.0", status="pending"),
        ])
        await s.commit()
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture()
async def client(engine, fake_auth):
    fake_auth.register_user("admin", sub="admin-1",
                            roles=["submissions:review", "plugin:approve", "admin:services"])
    db = FakeDb(engine)
    app = FastAPI()
    app.include_router(submissions_router(db), prefix="/xadmin")
    app.include_router(plugins_router(db), prefix="/xadmin")
    app.include_router(admin_router(db))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        c.headers.update(auth_header("admin"))
        yield c


async def _version(engine, model, version):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        return await s.scalar(select(model).where(model.version == version))


async def _published(engine, model, slug):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        return (await s.scalar(select(model).where(model.slug == slug))).is_published


def _status(c, sid, status, reason=None):
    params = {"new_status": status}
    if reason:
        params["reason"] = reason
    return c.patch(f"/xadmin/submissions/{sid}/status", params=params)


# ── Plugins ────────────────────────────────────────────────────────────────


async def test_approve_review_makes_version_installable(client, engine):
    r = await _status(client, "s-review", "approved")
    assert r.status_code == 200
    v = await _version(engine, PluginVersion, "1.1.0")
    assert v.publish_status == "auto_published"
    # Approuvée à la main = stable comme une autre → devient la dernière.
    assert v.is_stable is True


def test_stability_comes_from_version_number():
    from app.marketplace.src.services.versions import is_stable_number

    assert is_stable_number("1.2.0") and is_stable_number("v2.0.0")
    assert not is_stable_number("2.0.0b1")
    assert not is_stable_number("2.0.0.dev3")
    assert not is_stable_number("not-a-version")


async def test_pipeline_rejection_cannot_be_approved(client):
    r = await _status(client, "s-piperej", "approved")
    assert r.status_code == 409


async def test_pending_cannot_be_moderated(client):
    assert (await _status(client, "s-pending", "approved")).status_code == 409
    assert (await _status(client, "s-pending", "pending")).status_code == 400


async def test_reject_requires_reason_and_only_hits_that_version(client, engine):
    assert (await _status(client, "s-ok", "rejected")).status_code == 422
    r = await _status(client, "s-ok", "rejected", "licence incompatible")
    assert r.status_code == 200
    assert (await _version(engine, PluginVersion, "1.0.0")).publish_status == "rejected"
    # Plus aucune version installable : la fiche quitte le catalogue …
    assert await _published(engine, Plugin, "demo") is False
    # … mais approuver la 1.1.0 la remet.
    await _status(client, "s-review", "approved")
    assert await _published(engine, Plugin, "demo") is True


async def test_reject_reason_is_kept_in_report(client, engine):
    await _status(client, "s-ok", "rejected", "licence incompatible")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        sub = await s.get(Submission, "s-ok")
    report = json.loads(sub.report_json)
    assert report["status"] == "approved"            # rapport du pipeline conservé
    assert report["admin_decision"]["reason"] == "licence incompatible"
    assert report["admin_decision"]["by"] == "admin-1"


async def test_back_to_review_unpublishes_version(client, engine):
    r = await _status(client, "s-ok", "manual_review")
    assert r.status_code == 200
    assert (await _version(engine, PluginVersion, "1.0.0")).publish_status == "manual_review"


async def test_admin_rejection_can_be_reopened_not_pipeline_one(client):
    await _status(client, "s-review", "rejected", "à revoir")
    assert (await _status(client, "s-review", "manual_review")).status_code == 200
    assert (await _status(client, "s-piperej", "manual_review")).status_code == 409


async def test_publish_toggle_requires_installable_version(client, engine):
    assert (await client.patch("/xadmin/plugins/empty/publish",
                               params={"published": True})).status_code == 409
    assert (await client.patch("/xadmin/plugins/demo/publish",
                               params={"published": False})).status_code == 204
    assert (await client.patch("/xadmin/plugins/demo/publish",
                               params={"published": True})).status_code == 204


async def test_yanking_last_version_unpublishes(client, engine):
    r = await client.post("/xadmin/plugins/demo/versions/1.0.0/yank", params={"reason": "CVE"})
    assert r.status_code == 204
    assert await _published(engine, Plugin, "demo") is False


# ── Extensions (xservices) ─────────────────────────────────────────────────


async def test_service_pending_cannot_be_approved(client):
    r = await client.post("/admin/submissions/x-pending/approve")
    assert r.status_code == 409


async def test_service_approve_then_reject(client, engine):
    assert (await client.post("/admin/submissions/x-review/approve")).status_code == 200
    assert (await _version(engine, ServiceVersion, "1.0.0")).publish_status == "auto_published"
    assert await _published(engine, Service, "cache") is True

    assert (await client.post("/admin/submissions/x-review/reject")).status_code == 422
    r = await client.post("/admin/submissions/x-review/reject", params={"reason": "abus"})
    assert r.status_code == 200
    assert (await _version(engine, ServiceVersion, "1.0.0")).publish_status == "rejected"
    assert await _published(engine, Service, "cache") is False

    # Un rejet admin peut être réapprouvé.
    assert (await client.post("/admin/submissions/x-review/approve")).status_code == 200


async def test_service_report_visible_to_admin_with_decision(client):
    assert (await client.get("/admin/submissions/x-review/report")).status_code == 404
    await client.post("/admin/submissions/x-review/reject", params={"reason": "abus"})
    r = await client.get("/admin/submissions/x-review/report")
    assert r.status_code == 200
    assert r.json()["admin_decision"]["reason"] == "abus"


# ── Résumé public de sécurité ──────────────────────────────────────────────


async def test_public_security_summary_hides_finding_details(engine, fake_auth):
    from app.marketplace.src.routes.plugins import plugins_router as public_plugins_router

    report = {
        "status": "approved", "anomaly_score": 12,
        "gates": [{"gate": "gate_1_intake", "status": "passed", "findings": [
            {"severity": "medium", "message": "eval()", "code": "eval(x)", "file": "src/main.py"},
        ]}],
    }
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        sub = await s.get(Submission, "s-ok")
        sub.report_json = json.dumps(report)
        await s.commit()

    app = FastAPI()
    app.include_router(public_plugins_router(FakeDb(engine), ctx=None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/plugins/demo/versions/1.0.0/security")
        assert r.status_code == 200
        d = r.json()
        assert d["merkle_root"] == "m1" and d["anomaly_score"] == 12
        assert d["gates"][0]["findings"]["medium"] == 1
        assert "eval" not in r.text and "src/main.py" not in r.text
        # Version en révision : pas de résumé public.
        assert (await c.get("/plugins/demo/versions/1.1.0/security")).status_code == 404


async def test_moderation_notifies_developer(engine, fake_auth):
    fake_auth.register_user("admin", sub="admin-1",
                            roles=["submissions:review", "admin:services"])

    class Events:
        def __init__(self):
            self.sent = []

        async def emit(self, name, payload):
            self.sent.append(payload)

    ev = Events()
    db = FakeDb(engine)
    app = FastAPI()
    app.include_router(submissions_router(db, ev), prefix="/xadmin")
    app.include_router(admin_router(db, ev))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t",
                                 headers=auth_header("admin")) as c:
        await c.patch("/xadmin/submissions/s-review/status",
                      params={"new_status": "rejected", "reason": "licence"})
        await c.post("/admin/submissions/x-review/approve")
    assert [(e["event"], e["user_id"], e["status"]) for e in ev.sent] == [
        ("SUBMISSION_STATUS_CHANGED", DEV, "rejected"),
        ("SERVICE_SUBMISSION_STATUS_CHANGED", DEV, "approved"),
    ]
    assert ev.sent[0]["reason"] == "licence"


# ── Dépôt GitHub obligatoire ───────────────────────────────────────────────


def test_repository_field_is_github_only():
    import pytest
    from pydantic import ValidationError

    from app.marketplace.src.schemas.plugin import PluginUpdate
    from app.xservices.src.schemas.service import ServiceUpdate

    for schema in (PluginUpdate, ServiceUpdate):
        assert schema(repository="acme/demo").repository == "https://github.com/acme/demo"
        assert schema(repository="https://github.com/acme/demo.git").repository == "https://github.com/acme/demo"
        assert schema(repository="").repository is None
        for bad in ("https://gitlab.com/acme/demo", "javascript:alert(1)//a/b"):
            with pytest.raises(ValidationError):
                schema(repository=bad)
