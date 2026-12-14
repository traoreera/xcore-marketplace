"""Extraction des ZIP soumis : nettoyage complet et limites."""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from sandbox import extractor


def _zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return path


def test_cleanup_removes_whole_extraction_dir(tmp_path):
    archive = _zip(
        tmp_path / "p.zip",
        {"my-plugin/plugin.yaml": "name: x\n", "my-plugin/src/main.py": "", "README.md": ""},
    )
    source = extractor.extract_plugin(archive)
    root = next(p for p in (source, *source.parents) if p.name.startswith("xcore_sandbox_"))
    assert source != root  # plugin.yaml est dans un sous-dossier
    extractor.cleanup(source)
    assert not root.exists()


def test_too_many_members_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(extractor, "MAX_MEMBERS", 3)
    archive = _zip(tmp_path / "p.zip", {f"f{i}.txt": "" for i in range(5)})
    with pytest.raises(extractor.ExtractionError):
        extractor.extract_plugin(archive)
