"""
hub-marketplace/src/gates/common.py
====================================
Helpers communs partagés entre les différentes gates.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger("hub.marketplace.gates")


def tool_path(name: str) -> str:
    """Resolve a console-script tool (pip-audit, detect-secrets, ...) to an
    absolute path next to the current interpreter first, falling back to the
    bare name for PATH-based lookup.

    Gates invoke these by bare name via subprocess, which only resolves
    through the PATH the worker process happened to inherit at launch —
    `celery -A ... worker` started as `.venv/bin/python3 -m celery ...`
    (the documented dev command, and the common Docker/systemd pattern) does
    NOT add .venv/bin to PATH the way an activated shell would, even though
    the tool is correctly pip-installed in that same venv. sys.executable is
    always correct for that venv regardless of how the process was launched,
    so check there first instead of silently depending on the launch
    environment happening to have the right PATH.
    """
    candidate = Path(sys.executable).parent / name
    return str(candidate) if candidate.exists() else name


def _run(cmd: list[str], timeout: int = 60) -> tuple[int, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"Timeout {timeout}s"
    except FileNotFoundError as e:
        return 1, "", f"Outil absent : {e}"
    except Exception as e:
        return 1, "", str(e)


async def _run_async(
    cmd: list[str],
    timeout: int,
    cwd: str | None = None,
) -> tuple[int, str, str]:
    """Lance un subprocess async et retourne (returncode, stdout, stderr)."""
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )
    except asyncio.TimeoutError:
        proc.kill()
        return -1, "", f"Timeout après {timeout}s"
    except Exception as e:
        return 1, "", str(e)


# ── Exécution de code non fiable (gates 5 et 11) ─────────────────────────────
#
# Le code d'un plugin soumis ne doit jamais tourner avec les privilèges du
# worker. Ce n'est PAS une sandbox complète (pas de conteneur, même uid), mais
# chaque exécution :
#   - travaille sur une COPIE du code (le plugin ne peut pas réécrire les
#     fichiers que les autres gates analysent en parallèle) ;
#   - reçoit un environnement vidé (pas de DATABASE_URL, REDIS_URL, clés…) ;
#   - lance python en mode isolé (-I : ni le cwd ni PYTHON* dans sys.path, un
#     `json.py` du plugin ne peut donc plus remplacer le module du harnais) ;
#   - a des rlimits (mémoire, CPU, taille de fichier, descripteurs, pas de core) ;
#   - tourne dans son propre groupe de processus, tué entièrement au timeout ;
#   - n'a pas de réseau si les namespaces utilisateur sont disponibles.

import os as _os
import secrets as _secrets
import shutil as _shutil
import tempfile as _tempfile

_SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"
_unshare_ok: bool | None = None


def _network_isolation_prefix() -> list[str]:
    """Préfixe `unshare` coupant le réseau, si le noyau le permet (sinon [])."""
    global _unshare_ok
    if _unshare_ok is None:
        exe = _shutil.which("unshare")
        _unshare_ok = False
        if exe:
            try:
                probe = subprocess.run(
                    [exe, "--user", "--map-root-user", "--net", "true"],
                    capture_output=True,
                    timeout=5,
                )
                _unshare_ok = probe.returncode == 0
            except Exception:
                _unshare_ok = False
        if not _unshare_ok:
            logger.warning(
                "[sandbox] namespaces indisponibles : le code des plugins garde "
                "l'accès réseau pendant la validation"
            )
    return ["unshare", "--user", "--map-root-user", "--net"] if _unshare_ok else []


def _limits_preexec(memory_mb: int, cpu_seconds: int):
    def _apply() -> None:
        import resource

        mem = memory_mb * 1024 * 1024
        for res, value in (
            (resource.RLIMIT_AS, mem),
            (resource.RLIMIT_CPU, cpu_seconds),
            (resource.RLIMIT_FSIZE, 50 * 1024 * 1024),
            (resource.RLIMIT_NOFILE, 256),
            (resource.RLIMIT_CORE, 0),
        ):
            resource.setrlimit(res, (value, value))

    return _apply


def new_sandbox_nonce() -> str:
    """Marqueur aléatoire préfixant la ligne de résultat du harnais."""
    return _secrets.token_hex(16)


async def run_untrusted_python(
    script: str,
    source_dir: Path,
    timeout: int,
    nonce: str,
    memory_mb: int = 1024,
) -> tuple[int, str, str]:
    """Exécute `script` (qui importe le plugin) dans un environnement restreint.

    Le script lit dans son environnement XCORE_SANDBOX_PLUGIN_DIR (la copie du
    code à importer) et XCORE_SANDBOX_NONCE, qu'il doit retirer de os.environ
    avant d'importer le plugin et utiliser comme préfixe de sa ligne de résultat.
    Retourne (returncode, stdout, stderr) ; rc == -1 en cas de timeout.
    """
    import signal

    workdir = Path(_tempfile.mkdtemp(prefix="xcore_exec_"))
    try:
        plugin_copy = workdir / "plugin"
        _shutil.copytree(source_dir, plugin_copy, symlinks=True)
        home = workdir / "home"
        home.mkdir()

        env = {
            "PATH": _SAFE_PATH,
            "HOME": str(home),
            "TMPDIR": str(home),
            "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "XCORE_SANDBOX_NONCE": nonce,
            "XCORE_SANDBOX_PLUGIN_DIR": str(plugin_copy),
        }
        cmd = _network_isolation_prefix() + [
            sys.executable,
            "-I",
            "-c",
            script,
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            stdin=asyncio.subprocess.DEVNULL,
            cwd=str(home),
            env=env,
            start_new_session=True,
            preexec_fn=_limits_preexec(memory_mb, timeout + 2),
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                _os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.wait()
            return -1, "", f"Timeout après {timeout}s"
        return (
            proc.returncode,
            stdout.decode("utf-8", errors="replace"),
            stderr.decode("utf-8", errors="replace"),
        )
    finally:
        _shutil.rmtree(workdir, ignore_errors=True)


def parse_sandbox_result(stdout: str, nonce: str) -> dict | None:
    """Dernière ligne de stdout portant le nonce, décodée ; None si absente."""
    import json

    prefix = f"{nonce} "
    for line in reversed(stdout.splitlines()):
        if line.startswith(prefix):
            try:
                data = json.loads(line[len(prefix):])
            except json.JSONDecodeError:
                return None
            return data if isinstance(data, dict) else None
    return None


import re as _re

# Valeurs mock par défaut selon le nom de la variable.
# Permet au plugin de démarrer sans crasher pendant la validation pipeline.
_ENV_MOCK_RULES: list[tuple[_re.Pattern, str]] = [
    # Base de données
    (_re.compile(r'(?i)database_url|db_url'),          'sqlite+aiosqlite:///validation_stub.db'),
    (_re.compile(r'(?i)postgres(?:ql)?_?(?:url|dsn)'), 'postgresql+asyncpg://user:pass@localhost/stub'),
    (_re.compile(r'(?i)mysql_?(?:url|dsn)'),           'mysql+aiomysql://user:pass@localhost/stub'),
    # Redis
    (_re.compile(r'(?i)redis_?url'),                   'redis://localhost:6379/0'),
    (_re.compile(r'(?i)redis_?host'),                  'localhost'),
    (_re.compile(r'(?i)redis_?port'),                  '6379'),
    # SMTP / Mail
    (_re.compile(r'(?i)smtp_?host|mail_?host'),        'localhost'),
    (_re.compile(r'(?i)smtp_?port|mail_?port'),        '25'),
    (_re.compile(r'(?i)smtp_?user|mail_?user|mail_?from'), 'noreply@example.com'),
    (_re.compile(r'(?i)smtp_?pass|mail_?pass'),        'stub_smtp_password'),
    (_re.compile(r'(?i)smtp_?from|mail_?from'),        'noreply@example.com'),
    (_re.compile(r'(?i)smtp_?tls|mail_?tls'),          'false'),
    # Ports génériques
    (_re.compile(r'(?i).*_port$'),                     '8080'),
    (_re.compile(r'(?i).*_host$'),                     'localhost'),
    # Secrets / Clés
    (_re.compile(r'(?i)secret_?key|app_?secret'),      'stub-secret-key-validation-only'),
    (_re.compile(r'(?i)jwt_?secret|jwt_?key'),         'stub-jwt-secret-validation-only'),
    (_re.compile(r'(?i)api_?key|api_?token'),          'stub-api-key-validation-only'),
    (_re.compile(r'(?i).*_?token$'),                   'stub-token-validation-only'),
    (_re.compile(r'(?i).*_?key$'),                     'stub-key-validation-only'),
    (_re.compile(r'(?i).*_?secret$'),                  'stub-secret-validation-only'),
    (_re.compile(r'(?i).*_?password$|.*_?passwd$'),    'stub_password'),
    # URLs génériques
    (_re.compile(r'(?i).*_url$'),                      'http://localhost:8080'),
    # Booléens
    (_re.compile(r'(?i)debug'),                        'false'),
    (_re.compile(r'(?i).*_?enabled$'),                 'false'),
    (_re.compile(r'(?i).*_?tls$|.*_?ssl$'),            'false'),
]


def _mock_value_for(key: str, declared_default: str) -> str:
    """Renvoie une valeur mock utilisable pour la clé donnée."""
    # Si le plugin a déjà déclaré une default dans ${VAR:-default}, on l'utilise.
    if declared_default:
        return declared_default
    # Sinon on cherche dans les règles par nom de variable.
    for pattern, mock in _ENV_MOCK_RULES:
        if pattern.search(key):
            return mock
    return "stub_value"


def _ensure_dotenv(source_dir: Path, force: bool = False) -> Path | None:
    """
    Crée un fichier .env stub avec des valeurs mock utilisables si le plugin en a besoin.

    Comportement :
    - Toujours actif si `envconfiguration.inject=true` dans plugin.yaml.
    - Actif aussi si `force=True` (gates qui appellent ManifestValidator indépendamment
      du flag inject, ex: gate_5, gate_7) — crée le stub dès qu'une section `env:` existe.

    Les valeurs générées sont des mocks (pas de vraies credentials) qui permettent au
    plugin de passer la validation sans crasher au démarrage.

    Retourne le chemin du fichier créé, ou None si rien n'a été fait.
    """
    yaml_path = source_dir / "plugin.yaml"
    if not yaml_path.exists():
        return None
    try:
        import yaml as _yaml

        data = _yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None

    envcfg = data.get("envconfiguration") or {}
    inject_required = envcfg.get("inject", False)
    env_section: dict = data.get("env", {}) or {}

    # On crée le stub seulement si inject=true OU si force=True et qu'il y a des vars.
    if not inject_required and not (force and env_section):
        return None

    env_file = envcfg.get("env_file", ".env")
    env_path = (source_dir / env_file).resolve()

    # Sécurité : pas de traversal
    try:
        env_path.relative_to(source_dir.resolve())
    except ValueError:
        return None

    if env_path.exists():
        return None  # Déjà présent

    # Génère les clés depuis la section `env:` avec des valeurs mock utilisables.
    lines = [
        "# Généré automatiquement par le pipeline de validation.",
        "# Valeurs mock — le plugin peut démarrer mais ne se connecte à rien de réel.",
        "# Remplacez par vos vraies valeurs en production.",
        "",
    ]
    for key, declared in env_section.items():
        declared_str = ""
        stub_key = key  # par défaut : la clé de la section env
        if isinstance(declared, str) and declared.startswith("${") and declared.endswith("}"):
            # ${VAR_NAME} → pas de default   |   ${VAR:-default} → on prend le default
            inner = declared[2:-1].split(":-", 1)
            declared_str = inner[1] if len(inner) > 1 else ""
            # Le validator résout ${VAR_NAME} via os.environ.get("VAR_NAME"),
            # donc le stub doit utiliser VAR_NAME comme clé, pas la clé de section.
            stub_key = inner[0]
        elif declared is not None:
            declared_str = str(declared)

        val = _mock_value_for(stub_key, declared_str)
        lines.append(f"{stub_key}={val}")

    if len(lines) == 4:  # seulement le header, section env vide
        lines.append("# Aucune variable d'environnement déclarée dans plugin.yaml")

    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    logger.info(
        f"[pipeline] .env stub créé : {env_path.relative_to(source_dir)} "
        f"({len(env_section)} var(s))"
    )
    return env_path


def _xcore_manifest(source_dir: Path):
    _ensure_dotenv(source_dir)
    try:
        from xcore.kernel.security.validation import ManifestValidator

        manifest, _, _ = ManifestValidator().load_and_validate(source_dir)
        return manifest
    except Exception:
        return None


class Tracer:
    """Lightweight tracing helper (OpenTelemetry ready)."""

    def __init__(self, name: str):
        self.name = name
        try:
            from opentelemetry import trace
            self.tracer = trace.get_tracer(name)
        except ImportError:
            self.tracer = None

    def start_span(self, span_name: str):
        if self.tracer:
            return self.tracer.start_as_current_span(span_name)
        
        # Fallback to a dummy context manager if OTel is missing
        class DummySpan:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def set_attribute(self, key, value): pass
        
        return DummySpan()

tracer = Tracer("hub.marketplace.gates")


_BYTECODE_SUFFIXES = (".pyc", ".pyo")


def bytecode_finding(source_dir: Path):
    """Finding HIGH si l'archive contient du bytecode Python.

    Un `.pyc` sans source est importé par Python, et un `__pycache__` en mode
    « unchecked-hash » (PEP 552) est exécuté sans être comparé au `.py` : ce
    code échappe à l'analyse statique (gates 2 et 4), qui ne lit que les
    sources. Le bytecode est aussi couvert par l'empreinte vérifiée à
    l'installation : un `__pycache__` absent du dépôt GitHub ferait refuser
    toute installation. None s'il n'y en a pas.
    """
    from .models import Finding, Severity

    found = sorted(
        p.relative_to(source_dir).as_posix()
        for p in source_dir.rglob("*")
        if (p.is_file() and p.suffix in _BYTECODE_SUFFIXES)
        or (p.is_dir() and p.name == "__pycache__")
    )
    if not found:
        return None
    shown = ", ".join(found[:5]) + (f" (+{len(found) - 5})" if len(found) > 5 else "")
    return Finding(
        f"Bytecode Python présent dans l'archive : {shown}",
        Severity.HIGH,
        file=found[0],
        remediation=(
            "Retirez les dossiers __pycache__ et les fichiers .pyc/.pyo (ajoutez-les "
            "à .gitignore) : seul le code source est analysé, et l'archive doit "
            "correspondre exactement au dépôt GitHub au tag de la version."
        ),
    )

