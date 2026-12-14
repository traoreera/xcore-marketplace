"""Endpoint de mise à jour des plugins (agent VPS / xcli plugin update)."""

from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI

from app.marketplace.src.models.plugin import Plugin, PluginVersion
from app.marketplace.src.routes.install import install_router
from app.marketplace.src.schemas.plugin import PluginOut
from app.marketplace.src.services.versions import latest_installable, version_key

from .http_utils import FakeDb

OWNER = "dev-1"
T0 = datetime(2026, 1, 1)

KEYS = {
    "xdk_personal": {"status": "ok", "user_id": "vps-user", "is_personal": True},
    "xdk_owner": {"status": "ok", "user_id": OWNER, "is_personal": True},
    "xdk_project_demo": {"status": "ok", "user_id": "vps-user", "project_id": "p1",
                         "project_kind": "plugin", "project_slug": "demo"},
}


async def fake_ctx(plugin: str, action: str, payload: dict) -> dict:
    if action == "devkeys.authenticate":
        return KEYS.get(payload["raw_key"], {"status": "error"})
    if action == "xauth.tenant_access":
        return {"status": "ok", "has_access": False}
    raise AssertionError(action)


def _v(version, minutes, status="auto_published", stable=True, yanked=False, **kw):
    return PluginVersion(
        version=version, publish_status=status, is_stable=stable, is_yanked=yanked,
        created_at=T0 + timedelta(minutes=minutes), merkle_root=f"m-{version}", **kw,
    )


@pytest_asyncio.fixture()
async def client(engine, session):
    session.add_all([
        Plugin(
            slug="demo", name="demo", developer_id=OWNER, is_published=True,
            visibility="public", repository="https://github.com/acme/demo",
            versions=[
                _v("1.0.0", 0),
                _v("1.1.0", 1, yanked=True, yanked_reason="CVE-2026-0001"),
                _v("2.0.0", 2, changelog="Nouvelle API"),
                _v("1.0.1", 3),                         # correctif publié APRÈS 2.0.0
                _v("2.1.0", 4, status="manual_review"),  # pas encore approuvée
                _v("2.2.0b1", 5, stable=False),          # pré-version
            ],
        ),
        Plugin(
            slug="secret", name="secret", developer_id=OWNER, is_published=True,
            visibility="private", versions=[_v("1.0.0", 0)],
        ),
    ])
    await session.commit()

    app = FastAPI()
    app.include_router(install_router(FakeDb(engine), b"k" * 32, ctx=fake_ctx))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as c:
        yield c


# ── Règles de version ──────────────────────────────────────────────────────


def test_version_key_is_semantic():
    assert version_key("1.10.0") > version_key("1.9.0")
    assert version_key("v2.0.0") == version_key("2.0.0")
    assert version_key("2.0.0") > version_key("2.0.0b1")
    assert version_key("not-a-version") < version_key("0.0.1")


def test_latest_is_highest_stable_number_not_newest_date():
    versions = [_v("2.0.0", 0), _v("1.0.1", 5), _v("3.0.0a1", 9, stable=False)]
    assert latest_installable(versions).version == "2.0.0"


def test_plugin_detail_latest_matches_install_rule():
    out = PluginOut.model_construct(latest_version=None, versions=[
        _v("2.0.0", 0), _v("1.0.1", 5), _v("2.5.0", 6, status="manual_review"),
    ])
    assert out.compute_latest_version().latest_version == "2.0.0"


# ── GET /plugins/{slug}/updates ────────────────────────────────────────────


async def test_update_available(client):
    r = await client.get("/plugins/demo/updates", params={"current": "1.0.0"},
                         headers={"X-API-Key": "xdk_personal"})
    assert r.status_code == 200
    d = r.json()
    assert d["latest_version"] == "2.0.0"
    assert d["latest_merkle_root"] == "m-2.0.0"
    assert d["update_available"] is True and d["must_update"] is False
    assert d["current_status"] == "installable"
    # Seules les versions installables plus récentes, de la plus haute à la plus basse
    assert [v["version"] for v in d["newer_versions"]] == ["2.2.0b1", "2.0.0", "1.0.1"]
    assert d["install_path"] == "/app/marketplace/plugins/demo/install?version=2.0.0"


async def test_up_to_date_and_no_downgrade_to_later_hotfix(client):
    r = await client.get("/plugins/demo/updates", params={"current": "v2.0.0"},
                         headers={"X-API-Key": "xdk_personal"})
    d = r.json()
    assert d["update_available"] is False and d["install_path"] is None
    assert d["downgrade"] is False


async def test_yanked_version_must_update(client):
    r = await client.get("/plugins/demo/updates", params={"current": "1.1.0"},
                         headers={"X-API-Key": "xdk_personal"})
    d = r.json()
    assert d["current_status"] == "yanked"
    assert d["yanked_reason"] == "CVE-2026-0001"
    assert d["must_update"] is True and d["update_available"] is True


async def test_withdrawn_newer_version_forces_downgrade(client):
    # 2.1.0 a été installée puis est repassée en revue : retour à 2.0.0
    r = await client.get("/plugins/demo/updates", params={"current": "2.1.0"},
                         headers={"X-API-Key": "xdk_personal"})
    d = r.json()
    assert d["current_status"] == "withdrawn"
    assert d["must_update"] is True and d["downgrade"] is True
    assert d["latest_version"] == "2.0.0"


async def test_update_check_does_not_count_downloads(client, engine):
    from sqlalchemy import text

    for _ in range(3):
        await client.get("/plugins/demo/updates", headers={"X-API-Key": "xdk_personal"})
    async with engine.connect() as conn:
        count = await conn.scalar(text("SELECT download_count FROM market_plugins WHERE slug='demo'"))
    assert not count


@pytest.mark.parametrize("key,slug,code", [
    ("xdk_bad", "demo", 401),
    ("xdk_project_demo", "secret", 403),  # clé de projet d'un autre plugin
    ("xdk_personal", "secret", 404),      # plugin privé d'un autre
    ("xdk_personal", "nope", 404),
    ("xdk_owner", "secret", 200),         # propriétaire
    ("xdk_project_demo", "demo", 200),
])
async def test_update_access_rules(client, key, slug, code):
    r = await client.get(f"/plugins/{slug}/updates", headers={"X-API-Key": key})
    assert r.status_code == code


# ── POST /plugins/updates ──────────────────────────────────────────────────


async def test_batch_check(client):
    r = await client.post("/plugins/updates", headers={"X-API-Key": "xdk_project_demo"}, json={
        "plugins": [{"slug": "demo", "version": "1.0.0"}, {"slug": "secret", "version": "1.0.0"}],
    })
    assert r.status_code == 200
    d = r.json()
    assert d["updates_available"] == 1
    assert d["plugins"][0]["latest_version"] == "2.0.0"
    assert d["plugins"][1]["error"] == "forbidden"

    r = await client.post("/plugins/updates", headers={"X-API-Key": "xdk_personal"}, json={
        "plugins": [{"slug": "secret", "version": "1.0.0"}, {"slug": "nope"}],
    })
    assert [p.get("error") for p in r.json()["plugins"]] == ["not_found", "not_found"]


async def test_batch_limits_and_auth(client):
    r = await client.post("/plugins/updates", headers={"X-API-Key": "xdk_bad"},
                          json={"plugins": []})
    assert r.status_code == 401
    r = await client.post("/plugins/updates", headers={"X-API-Key": "xdk_personal"},
                          json={"plugins": [{"slug": "demo"}] * 101})
    assert r.status_code == 422
