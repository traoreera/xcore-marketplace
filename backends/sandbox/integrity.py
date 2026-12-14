"""sandbox/integrity.py — Empreinte (merkle root) d'une archive à l'installation.

Le pipeline (gate 7) enregistre dans `PluginVersion.merkle_root` /
`ServiceVersion.merkle_root` l'empreinte du code qu'il a validé. À
l'installation, le code est re-téléchargé depuis GitHub au tag : un tag
déplacé ou ré-écrit depuis la validation livrerait aux VPS un code que
personne n'a vérifié. On recalcule donc l'empreinte de l'archive servie, avec
exactement la même extraction (même dossier racine) et le même algorithme que
le pipeline, pour la comparer à celle enregistrée.
"""

from __future__ import annotations

import hmac
import tempfile
from pathlib import Path

from .extractor import ExtractionError, cleanup, extract_plugin


class IntegrityError(Exception):
    pass


def pristine_merkle_root(source_dir: Path) -> str | None:
    """Empreinte de référence, calculée juste après l'extraction.

    Les gates écrivent dans le dossier (stub d'env de `envconfiguration.env_file`,
    plugin.sig…) : l'empreinte de la gate 7 dépendait donc de ces fichiers et
    n'aurait jamais correspondu au code téléchargé depuis GitHub. On fige
    l'empreinte du code tel que soumis, avant toute gate.
    """
    from pipelines.steps.signing import _merkle_root

    try:
        return _merkle_root(source_dir)
    except Exception:
        return None


def merkle_root_of_zip(zip_data: bytes) -> str:
    """Merkle root du code contenu dans l'archive, calculé comme la gate 7.

    Raises:
        IntegrityError: archive illisible ou suspecte.
    """
    from pipelines.steps.signing import _merkle_root

    with tempfile.NamedTemporaryFile(prefix="xcore_integrity_", suffix=".zip") as tmp:
        tmp.write(zip_data)
        tmp.flush()
        try:
            source_dir = extract_plugin(tmp.name)
        except ExtractionError as exc:
            raise IntegrityError(str(exc)) from exc
    try:
        return _merkle_root(source_dir)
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
    actual = merkle_root_of_zip(zip_data)
    if not hmac.compare_digest(actual, expected):
        raise IntegrityError(
            "Le code du tag GitHub ne correspond plus au code validé par le "
            "pipeline (tag déplacé ou modifié depuis la validation). "
            "Publiez une nouvelle version."
        )
    return actual
