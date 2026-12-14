"""sandbox/integrity.py — Empreinte (merkle root) d'une archive à l'installation.

Le pipeline (gate 7) enregistre dans `PluginVersion.merkle_root` /
`ServiceVersion.merkle_root` l'empreinte du code qu'il a validé. À
l'installation, le code est re-téléchargé depuis GitHub au tag : un tag
déplacé ou ré-écrit depuis la validation livrerait aux VPS un code que
personne n'a vérifié. On recalcule donc l'empreinte de l'archive servie, avec
exactement la même extraction (même dossier racine) et le même algorithme que
le pipeline, pour la comparer à celle enregistrée.

Algorithme `tree1-sha256` : chemin relatif + contenu de chaque fichier, seul
`.git/` exclu — même spécification et même vecteur de référence que
`xcore.kernel.security.hashing.hash_tree` (xcoreruntime ≥ la version qui
l'introduit ; réimplémenté ici pour ne pas dépendre de la version installée).
Les empreintes plus anciennes, sans préfixe, ont été calculées avec
`hash_dir` (chemins, bytecode et fichiers cachés ignorés) : elles restent
vérifiables, mais avec cette garantie plus faible.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import tempfile
from pathlib import Path

from .extractor import ExtractionError, cleanup, extract_plugin


logger = logging.getLogger("hub.sandbox.integrity")

TREE_PREFIX = "tree1-sha256:"
_TREE_SKIP_DIRS = frozenset({".git"})


class IntegrityError(Exception):
    pass


def _file_digest(path: Path) -> bytes:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.digest()


def tree_root(directory: Path) -> str:
    """Empreinte stricte `tree1-sha256:<hex>` d'un dossier (voir le module)."""
    root = Path(directory)
    entries: list[tuple[str, Path]] = []
    stack = [root]
    while stack:
        current = stack.pop()
        for child in current.iterdir():
            rel = child.relative_to(root).as_posix()
            if child.is_symlink():
                entries.append((rel, child))
            elif child.is_dir():
                if child.name not in _TREE_SKIP_DIRS:
                    stack.append(child)
            else:
                entries.append((rel, child))
    entries.sort(key=lambda e: e[0].encode("utf-8"))

    h = hashlib.sha256(b"xcore-tree-v1\0")
    for rel, path in entries:
        rel_b = rel.encode("utf-8")
        if path.is_symlink():
            kind, payload = b"L", str(path.readlink()).encode("utf-8")
        else:
            kind, payload = b"F", _file_digest(path)
        h.update(kind)
        h.update(len(rel_b).to_bytes(4, "big"))
        h.update(rel_b)
        h.update(len(payload).to_bytes(4, "big"))
        h.update(payload)
    return TREE_PREFIX + h.hexdigest()


def _root_like(source_dir: Path, reference: str | None) -> str:
    """Empreinte de `source_dir` calculée avec l'algorithme de `reference`."""
    if reference and not reference.startswith(TREE_PREFIX):
        from pipelines.steps.signing import _merkle_root  # empreinte héritée

        return _merkle_root(source_dir)
    return tree_root(source_dir)


def pristine_merkle_root(source_dir: Path) -> str | None:
    """Empreinte de référence, calculée juste après l'extraction.

    Les gates écrivent dans le dossier (stub d'env de `envconfiguration.env_file`,
    plugin.sig…) : l'empreinte de la gate 7 dépendait donc de ces fichiers et
    n'aurait jamais correspondu au code téléchargé depuis GitHub. On fige
    l'empreinte du code tel que soumis, avant toute gate.
    """
    try:
        return tree_root(source_dir)
    except Exception:
        logger.exception("Empreinte de référence impossible pour %s", source_dir)
        return None


def merkle_root_of_zip(zip_data: bytes, reference: str | None = None) -> str:
    """Empreinte du code contenu dans l'archive, avec l'algorithme de
    `reference` (strict par défaut, hérité si `reference` n'a pas de préfixe).

    Raises:
        IntegrityError: archive illisible ou suspecte.
    """

    with tempfile.NamedTemporaryFile(prefix="xcore_integrity_", suffix=".zip") as tmp:
        tmp.write(zip_data)
        tmp.flush()
        try:
            source_dir = extract_plugin(tmp.name)
        except ExtractionError as exc:
            raise IntegrityError(str(exc)) from exc
    try:
        return _root_like(source_dir, reference)
    finally:
        cleanup(source_dir)


def check_merkle_root(zip_data: bytes, expected: str | None) -> str:
    """Vérifie que l'archive correspond au code validé ; retourne l'empreinte.

    Raises:
        IntegrityError: aucune empreinte enregistrée, archive illisible, ou
            empreinte différente de celle validée.
    """
    if not expected:
        raise IntegrityError(
            "Aucune empreinte de validation enregistrée pour cette version : "
            "impossible de garantir que le code servi est celui qui a été vérifié."
        )
    if not expected.startswith(TREE_PREFIX):
        logger.warning(
            "Empreinte héritée (hash_dir) : vérification moins stricte — "
            "chemins, bytecode et fichiers cachés non couverts. Republier la "
            "version pour une empreinte tree1."
        )
    actual = merkle_root_of_zip(zip_data, reference=expected)
    if not hmac.compare_digest(actual, expected):
        raise IntegrityError(
            "Le code du tag GitHub ne correspond plus au code validé par le "
            "pipeline (tag déplacé ou modifié depuis la validation). "
            "Publiez une nouvelle version."
        )
    return actual
