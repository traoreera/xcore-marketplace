"""Une clé API cesse d'authentifier dès que son propriétaire est banni."""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth.src.models.base import Base as AuthBase
from app.auth.src.models.user import User
from app.xdevkeys.src.models.base import Base as DevKeysBase
from app.xdevkeys.src.services.api_key import ApiKeyService


@pytest_asyncio.fixture()
async def session():
    eng = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with eng.begin() as conn:
        await conn.run_sync(AuthBase.metadata.create_all)
        await conn.run_sync(DevKeysBase.metadata.create_all)
    async with async_sessionmaker(eng, expire_on_commit=False)() as s:
        yield s
    await eng.dispose()


async def test_api_key_of_banned_user_is_rejected(session):
    user = User(email="dev@example.com", is_active=True)
    session.add(user)
    await session.flush()

    svc = ApiKeyService(session)
    _, raw = await svc.create_personal(user.id)
    await session.flush()
    assert await svc.authenticate(raw) is not None

    user.is_active = False
    await session.flush()
    assert await svc.authenticate(raw) is None
