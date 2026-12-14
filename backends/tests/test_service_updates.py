"""Endpoint de mise à jour des extensions (xservices) — miroir des plugins."""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.xservices.src.models.base import Base as SvcBase
from app.xservices.src.models.service import Service, ServiceVersion
from app.xservices.src.routes.install import service_install_router
from app.xservices.src.schemas.service import ServiceOut, ServiceSummary

from .http_utils import FakeDb

OWNER = "dev-1"
T0 = datetime(2026, 1, 1)

KEYS = {
    "xdk_personal": {"status": "ok", "user_id": "vps-user", "is_personal": True},
    "xdk_owner": {"status": "ok", "user_id": OWNER, "is_personal": True},
    "xdk_project_cache": {"status": "ok", "user_id": "vps-user", "project_id": "p1",
                          "project_kind": "service", "project_slug": "cache"},
    "xdk_project_plugin": {"status": "ok", "user_id": "vps-user", "project_id": "p2",
                           "project_kind": "plugin", "project_slug": "cache"},
}


async def fake_ctx(plugin: str, action: str, payload: dict) -> dict:
    if action == "devkeys.authenticate":
        return KEYS.get(payload["raw_key"], {"status": "error"})
    if action == "xauth.tenant_access":
        return {"status": "ok", "has_access": False}
    raise AssertionError(action)


def _v(version, minutes, status="auto_published", stable=True, yanked=False, **kw):
    return ServiceVersion(
        version=version, publish_status=status, is_stable=stable, is_yanked=yanked,
        created_at=T0 + timedelta(minutes=minutes), merkle_root=f"m-{version}", **kw,
    )


@pytest_asyncio.fixture()
async def svc_engine():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with eng.begin() as conn:
        await conn.run_sync(SvcBase.metadata.create_all)
    factory = async_sessionmaker(eng, expire_on_commit=False)
    async with factory() as s:
        s.add_all([
            Service(
                slug="cache", name="cache", developer_id=OWNER, is_published=True,
                visibility="public", repository="https://github.com/acme/cache",
                versions=[
                    _v("1.0.0", 0),
                    _v("1.1.0", 1, yanked=True, yanked_reason="fuite mémoire"),
                    _v("2.0.0", 2),
                    _v("1.0.1", 3),                         # correctif publié après 2.0.0
                    _v("2.1.0", 4, status="manual_review"),
                ],
            ),
            Service(
                slug="secret", name="secret", developer_id=OWNER, is_published=True,
                visibility="private", versions=[_v("1.0.0", 0)],
            ),
        ])
        await s.commit()
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture()
async def client(svc_engine):
    app = FastAPI()
    app.include_router(service_install_router(FakeDb(svc_engine), b"k" * 32, ctx=fake_ctx))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        yield c


async def test_service_detail_latest_uses_shared_rule(svc_engine):
    from app.xservices.src.services.service import ServiceService

    factory = async_sessionmaker(svc_engine, expire_on_commit=False)
    async with factory() as s:
        svc = await ServiceService(s).get_by_slug("cache")
        assert ServiceOut.from_orm_with_latest(svc).latest_version == "2.0.0"
        assert ServiceSummary.from_orm_with_latest(svc).latest_version == "2.0.0"


async def test_update_available(client):
    r = await client.get("/services/cache/updates", params={"current": "1.0.0"},
                         headers={"X-API-Key": "xdk_personal"})
    assert r.status_code == 200
    d = r.json()
    assert d["latest_version"] == "2.0.0" and d["latest_merkle_root"] == "m-2.0.0"
    assert d["update_available"] is True and d["must_update"] is False
    assert [v["version"] for v in d["newer_versions"]] == ["2.0.0", "1.0.1"]
    assert d["install_path"] == "/app/xservices/services/cache/install?version=2.0.0"


async def test_up_to_date(client):
    r = await client.get("/services/cache/updates", params={"current": "2.0.0"},
                         headers={"X-API-Key": "xdk_personal"})
    d = r.json()
    assert d["update_available"] is False and d["install_path"] is None


async def test_yanked_and_withdrawn(client):
    d = (await client.get("/services/cache/updates", params={"current": "1.1.0"},
                          headers={"X-API-Key": "xdk_personal"})).json()
    assert d["current_status"] == "yanked" and d["yanked_reason"] == "fuite mémoire"
    assert d["must_update"] is True

    d = (await client.get("/services/cache/updates", params={"current": "2.1.0"},
                          headers={"X-API-Key": "xdk_personal"})).json()
    assert d["current_status"] == "withdrawn"
    assert d["must_update"] is True and d["downgrade"] is True


@pytest.mark.parametrize("key,slug,code", [
    ("xdk_bad", "cache", 401),
    ("xdk_project_plugin", "cache", 403),   # clé de projet « plugin », pas « service »
    ("xdk_project_cache", "secret", 403),
    ("xdk_personal", "secret", 404),
    ("xdk_personal", "nope", 404),
    ("xdk_owner", "secret", 200),
    ("xdk_project_cache", "cache", 200),
])
async def test_update_access_rules(client, key, slug, code):
    r = await client.get(f"/services/{slug}/updates", headers={"X-API-Key": key})
    assert r.status_code == code


async def test_batch_check(client):
    r = await client.post("/services/updates", headers={"X-API-Key": "xdk_project_cache"}, json={
        "services": [{"slug": "cache", "version": "1.0.0"}, {"slug": "secret", "version": "1.0.0"}],
    })
    assert r.status_code == 200
    d = r.json()
    assert d["updates_available"] == 1
    assert d["services"][0]["latest_version"] == "2.0.0"
    assert d["services"][1]["error"] == "forbidden"

    r = await client.post("/services/updates", headers={"X-API-Key": "xdk_personal"},
                          json={"services": [{"slug": "secret"}, {"slug": "nope"}]})
    assert [s.get("error") for s in r.json()["services"]] == ["not_found", "not_found"]

    r = await client.post("/services/updates", headers={"X-API-Key": "xdk_personal"},
                          json={"services": [{"slug": "cache"}] * 101})
    assert r.status_code == 422
