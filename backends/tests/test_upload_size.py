"""Limite de taille des uploads : vérifiée sur les octets reçus, pas
seulement sur Content-Length."""

from __future__ import annotations

import io

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from middleware.upload_size import UploadSizeLimitMiddleware, save_upload_limited


@pytest.fixture()
def client():
    app = FastAPI()

    @app.post("/echo")
    async def echo(request: Request):
        return {"size": len(await request.body())}

    app.add_middleware(UploadSizeLimitMiddleware, max_bytes=1000)
    return TestClient(app)


def test_small_body_passes(client):
    assert client.post("/echo", content=b"x" * 500).json() == {"size": 500}


def test_declared_too_large_is_rejected(client):
    assert client.post("/echo", content=b"x" * 2000).status_code == 413


def test_chunked_body_without_content_length_is_rejected(client):
    def chunks():
        for _ in range(10):
            yield b"x" * 300

    resp = client.post("/echo", content=chunks())
    assert resp.status_code == 413


def test_invalid_content_length_is_a_400(client):
    resp = client.post("/echo", content=b"abc", headers={"Content-Length": "abc"})
    assert resp.status_code == 400


class _Upload:
    def __init__(self, data: bytes):
        self.file = io.BytesIO(data)


def test_save_upload_limited_unique_names(tmp_path):
    a = save_upload_limited(_Upload(b"a"), tmp_path, "u1", 10)
    b = save_upload_limited(_Upload(b"b"), tmp_path, "u1", 10)
    assert a != b and a.read_bytes() == b"a" and b.read_bytes() == b"b"


def test_save_upload_limited_rejects_and_cleans_up(tmp_path):
    with pytest.raises(ValueError):
        save_upload_limited(_Upload(b"x" * 20), tmp_path, "u1", 10)
    assert list(tmp_path.iterdir()) == []
