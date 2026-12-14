"""Vérification d'intégrité à l'installation + dépôt GitHub obligatoire."""

from __future__ import annotations

import io
import zipfile

import pytest
from fastapi import HTTPException

from pipelines.common import _ensure_dotenv
from pipelines.steps.signing import _merkle_root
from sandbox.extractor import cleanup, extract_plugin
from sandbox.integrity import (
    IntegrityError,
    check_merkle_root,
    merkle_root_of_zip,
    pristine_merkle_root,
)

PLUGIN_YAML = """name: demo
version: 1.0.0
envconfiguration:
  inject: true
  env_file: settings.env
env:
  API_URL: ${API_URL}
"""


def _zip(files: dict[str, str], prefix: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(prefix + name, content)
    return buf.getvalue()


FILES = {"plugin.yaml": PLUGIN_YAML, "src/main.py": "class Plugin:\n    pass\n"}


def _pipeline_merkle(zip_data: bytes, tmp_path) -> str:
    """Empreinte enregistrée par le pipeline pour une soumission ZIP."""
    zp = tmp_path / "sub.zip"
    zp.write_bytes(zip_data)
    src = extract_plugin(zp)
    try:
        return pristine_merkle_root(src)
    finally:
        cleanup(src)


def test_github_zipball_matches_uploaded_zip(tmp_path):
    # Le zipball GitHub ajoute un dossier racine owner-repo-sha/ : la racine
    # (dossier de plugin.yaml) est la même, donc l'empreinte aussi.
    validated = _pipeline_merkle(_zip(FILES), tmp_path)
    served = _zip(FILES, prefix="owner-demo-abc1234/")
    assert check_merkle_root(served, validated) == validated


def test_modified_tag_is_refused(tmp_path):
    validated = _pipeline_merkle(_zip(FILES), tmp_path)
    tampered = dict(FILES, **{"src/main.py": "import os; os.system('id')\n"})
    with pytest.raises(IntegrityError, match="ne correspond plus"):
        check_merkle_root(_zip(tampered, prefix="o-r-sha/"), validated)


def test_added_file_is_refused(tmp_path):
    validated = _pipeline_merkle(_zip(FILES), tmp_path)
    extra = dict(FILES, **{"src/backdoor.py": "x = 1\n"})
    with pytest.raises(IntegrityError):
        check_merkle_root(_zip(extra), validated)


def test_missing_stored_merkle_is_refused():
    with pytest.raises(IntegrityError, match="Aucune empreinte"):
        check_merkle_root(_zip(FILES), None)


def test_invalid_archive_is_refused():
    with pytest.raises(IntegrityError):
        check_merkle_root(b"not a zip", "abc")


def test_pristine_merkle_ignores_files_written_by_gates(tmp_path):
    # La gate 7 écrit un stub d'env (ici settings.env, pas un fichier caché) :
    # l'empreinte calculée après coup ne correspondrait jamais au code GitHub.
    zp = tmp_path / "sub.zip"
    zp.write_bytes(_zip(FILES))
    src = extract_plugin(zp)
    try:
        before = pristine_merkle_root(src)
        assert _ensure_dotenv(src, force=True) is not None
        assert _merkle_root(src) != before
    finally:
        cleanup(src)
    assert merkle_root_of_zip(_zip(FILES, prefix="o-r-sha/")) == before


@pytest.mark.parametrize("module", ["app.marketplace.src.tasks", "app.xservices.src.tasks"])
@pytest.mark.parametrize(
    "value,expected",
    [
        ("https://github.com/acme/demo", "https://github.com/acme/demo"),
        ("https://github.com/acme/demo.git", "https://github.com/acme/demo"),
        ("http://www.github.com/acme/demo/", "https://github.com/acme/demo"),
        ("acme/demo", "https://github.com/acme/demo"),
        ("https://gitlab.com/acme/demo", None),
        ("https://github.com/acme", None),
        ("javascript:alert(1)//a/b", None),
        ("../x", None),
        ("", None),
        (None, None),
    ],
)
def test_github_repo_url(module, value, expected):
    import importlib

    mod = importlib.import_module(module)
    assert mod._github_repo_url(value) == expected


async def test_install_route_returns_409_on_mismatch(tmp_path):
    from app.marketplace.src.routes.install import _verified_merkle

    validated = _pipeline_merkle(_zip(FILES), tmp_path)
    assert await _verified_merkle(_zip(FILES), validated, "demo@1.0.0") == validated
    with pytest.raises(HTTPException) as exc:
        await _verified_merkle(_zip({"plugin.yaml": PLUGIN_YAML}), validated, "demo@1.0.0")
    assert exc.value.status_code == 409
