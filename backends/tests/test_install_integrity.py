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


# ── Empreinte stricte tree1 (même spécification que xcore hash_tree) ─────────

from sandbox.integrity import TREE_PREFIX, tree_root  # noqa: E402

# Vecteur de référence partagé avec traoreera/xcore
# (tests/unit/security/test_hash_tree.py) : les deux implémentations doivent
# produire exactement cette valeur.
REFERENCE_FILES = {
    "plugin.yaml": b"name: demo\nversion: 1.0.0\n",
    "src/main.py": b"class Plugin:\n    pass\n",
    "src/__pycache__/main.cpython-312.pyc": b"\x00\x01bytecode",
    ".env": b"API_URL=https://example.test\n",
    "README.md": b"# demo\n",
}
REFERENCE_DIGEST = "tree1-sha256:205b7c3af8b8c0ceabc2d55d4e9cec350560513802acdcae443c1536fef4a1d1"


def _tree(root, files):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def test_tree_reference_vector(tmp_path):
    assert tree_root(_tree(tmp_path, REFERENCE_FILES)) == REFERENCE_DIGEST


def test_new_versions_get_strict_fingerprint(tmp_path):
    validated = _pipeline_merkle(_zip(FILES), tmp_path)
    assert validated.startswith(TREE_PREFIX)


@pytest.mark.parametrize("extra", [
    # Ce que l'ancienne empreinte (hash_dir) ne voyait pas :
    {"src/__pycache__/main.cpython-312.pyc": "evil bytecode"},   # bytecode
    {"src/helper.pyc": "sourceless bytecode"},
    {".pth": "import os"},                                         # fichier caché
    {"temp/payload.py": "import os"},
    {"NOTES.md": "x"},
])
def test_strict_fingerprint_catches_what_hash_dir_missed(tmp_path, extra):
    validated = _pipeline_merkle(_zip(FILES), tmp_path)
    with pytest.raises(IntegrityError):
        check_merkle_root(_zip(dict(FILES, **extra), prefix="o-r-sha/"), validated)


def test_moved_file_is_refused(tmp_path):
    files = dict(FILES, **{"src/util/helpers.py": "x = 1\n"})
    validated = _pipeline_merkle(_zip(files), tmp_path)
    moved = dict(FILES, **{"src/lib/helpers.py": "x = 1\n"})
    with pytest.raises(IntegrityError):
        check_merkle_root(_zip(moved), validated)


def test_legacy_fingerprint_still_verifiable(tmp_path):
    # Versions publiées avant tree1 : empreinte hash_dir sans préfixe.
    zp = tmp_path / "old.zip"
    zp.write_bytes(_zip(FILES))
    src = extract_plugin(zp)
    try:
        legacy = _merkle_root(src)
    finally:
        cleanup(src)
    assert not legacy.startswith(TREE_PREFIX)
    assert check_merkle_root(_zip(FILES, prefix="o-r-sha/"), legacy) == legacy
    with pytest.raises(IntegrityError):
        check_merkle_root(_zip(dict(FILES, **{"src/main.py": "evil"})), legacy)


# ── Bytecode refusé à l'entrée du pipeline ──────────────────────────────────


@pytest.mark.parametrize("files,flagged", [
    ({"src/main.py": "x"}, False),
    ({"src/main.py": "x", "src/__pycache__/main.cpython-312.pyc": "b"}, True),
    ({"src/helper.pyc": "b"}, True),
    ({"lib/x.pyo": "b"}, True),
])
def test_bytecode_finding(tmp_path, files, flagged):
    from pipelines.common import bytecode_finding
    from pipelines.models import Severity

    finding = bytecode_finding(_tree(tmp_path, {k: v.encode() for k, v in files.items()}))
    assert (finding is not None) is flagged
    if flagged:
        assert finding.severity == Severity.HIGH


async def test_intake_gate_scores_bytecode(tmp_path):
    from pipelines.steps.intake import gate_1

    _tree(tmp_path, {
        "plugin.yaml": PLUGIN_YAML.encode(),
        "requirements.txt": b"",
        "src/main.py": b"x",
        "src/__pycache__/main.cpython-312.pyc": b"b",
    })
    result = await gate_1(tmp_path, set())
    assert any("Bytecode" in f.message for f in result.findings)
