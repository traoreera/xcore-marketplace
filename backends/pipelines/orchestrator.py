"""
hub-marketplace/src/gates/orchestrator.py
=========================================
Orchestrateur asynchrone pour exécuter les gates en parallèle.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from .common import tracer
from .models import (
    SCORE_MAP,
    Finding,
    GateResult,
    GateStatus,
    Severity,
    SeveritySummary,
    SubmissionResult,
    SubmissionStatus,
    determine_status,
)
from .steps.behavioral import gate_6
from .steps.compliance import gate_8
from .steps.http_audit import gate_10
from .steps.intake import gate_1
from .steps.runtime_sandbox import gate_11
from .steps.sandbox import gate_5
from .steps.secrets import gate_4
from .steps.signing import gate_7
from .steps.static_analysis import gate_2
from .steps.supply_chain import gate_3
from .steps.supply_health import gate_9

logger = logging.getLogger("hub.marketplace.gates")


_PARALLEL_GATE_NAMES = (
    "gate_2_static_analysis",
    "gate_3_supply_chain",
    "gate_4_secrets",
    "gate_5_sandbox",
    "gate_6_behavioral",
    "gate_7_signing",
    "gate_8_compliance",
    "gate_9_supply_health",
    "gate_10_http_audit",
    "gate_11_runtime_sandbox",
)


def _crashed_gate_result(gate_name: str, exc: BaseException) -> GateResult:
    """Résultat d'une gate qui a levé une exception : rejet (fail-closed)."""
    return GateResult(
        gate=gate_name,
        status=GateStatus.BLOCKED,
        anomaly_score=SCORE_MAP[Severity.CRITICAL],
        findings=[
            Finding(
                message=f"La gate a échoué de manière inattendue : {type(exc).__name__}",
                severity=Severity.CRITICAL,
                remediation=(
                    "Erreur interne du pipeline. La soumission est rejetée par sécurité ; "
                    "resoumettez-la ou contactez un administrateur."
                ),
            )
        ],
    )


def _normalize_name(name: str) -> str:
    return name.strip().lower().replace(" ", "").replace("-", "").replace("_", "")


def _normalize_version(version: str) -> str:
    return version.strip().removeprefix("v")


def _check_declared_identity(
    source_dir: Path, plugin_name: str, plugin_version: str
) -> GateResult:
    """Contrôle le nom et la version SOUMIS, qui servent au slug et à la
    version publiée (et non ceux du manifeste, que la gate 1 vérifie déjà).

    - Le nom soumis ne doit pas être un nom réservé XCore, ni s'en approcher
      (sans ce contrôle, un nom de formulaire `xcore` contournait la gate 1).
      Il peut en revanche différer du nom du manifeste : les soumissions
      GitHub utilisent le nom du dépôt comme slug.
    - La version soumise doit être celle du manifeste (un `v` initial est
      ignoré) : `xcli plugin update` compare la version publiée à celle du
      plugin.yaml installé.
    """
    from .steps.intake import _PROTECTED_NAMES

    started = time.time()
    findings: list[Finding] = []

    submitted = _normalize_name(plugin_name)
    reserved = next(
        (p for p in _PROTECTED_NAMES if _normalize_name(p) == submitted), None
    )
    if reserved:
        findings.append(
            Finding(
                message=f"Nom réservé : `{plugin_name}` correspond au composant système `{reserved}`",
                severity=Severity.CRITICAL,
                remediation="Choisissez un autre nom de plugin.",
            )
        )

    manifest_version = None
    try:
        import yaml

        # BaseLoader : toutes les valeurs restent des chaînes (`version: 1.10`
        # ne devient pas le flottant 1.1).
        data = yaml.load(
            (source_dir / "plugin.yaml").read_text(encoding="utf-8", errors="replace"),
            Loader=yaml.BaseLoader,
        ) or {}
        manifest_version = str(data.get("version") or "")
    except Exception as exc:  # manifeste absent/illisible : déjà signalé par la gate 1
        findings.append(
            Finding(
                message=f"Impossible de lire plugin.yaml pour vérifier la version : {exc}",
                severity=Severity.CRITICAL,
            )
        )

    if manifest_version is not None and _normalize_version(
        manifest_version
    ) != _normalize_version(plugin_version):
        findings.append(
            Finding(
                message=(
                    f"La version soumise `{plugin_version}` ne correspond pas à la "
                    f"version du manifeste `{manifest_version}`"
                ),
                severity=Severity.CRITICAL,
                file="plugin.yaml",
                remediation="Soumettez la version déclarée dans plugin.yaml.",
            )
        )

    score = SCORE_MAP[Severity.CRITICAL] if findings else 0
    return GateResult(
        gate="gate_1b_identity",
        status=GateStatus.BLOCKED if findings else GateStatus.PASSED,
        anomaly_score=score,
        findings=findings,
        duration_seconds=round(time.time() - started, 4),
    )


class PipelineOrchestrator:
    def __init__(self, source_dir: Path, developer_id: str, secret_key: bytes):
        self.source_dir = source_dir
        self.developer_id = developer_id
        self.secret_key = secret_key

    async def run_all(
        self, submission_id: str, plugin_name: str, plugin_version: str
    ) -> SubmissionResult:
        with tracer.start_span("run_all") as span:
            span.set_attribute("submission_id", submission_id)
            span.set_attribute("plugin_name", plugin_name)

            started = time.time()
            logger.info(f"Démarrage du pipeline pour {plugin_name} v{plugin_version}")

            # 1. Gate 1 (Bloquante)
            with tracer.start_span("gate_1_intake"):
                g1_res = await gate_1(self.source_dir, known_names=set())

            # Gate 1 bloquante : on s'arrête dès qu'elle bloque (statut BLOCKED)
            # ou que son score atteint le seuil de rejet. Auparavant seul le score
            # était testé : un plugin.yaml manquant (BLOCKED, score 40) laissait
            # quand même tourner les gates suivantes.
            if g1_res.status == GateStatus.BLOCKED or g1_res.anomaly_score >= 80:
                return self._make_submission_result(
                    submission_id, plugin_name, plugin_version, [g1_res], started
                )

            # Le nom/la version soumis (formulaire) servent au slug et à la version
            # publiée : ils doivent correspondre au manifeste analysé par les gates,
            # sinon le contrôle des noms réservés de la gate 1 est contournable.
            identity_res = _check_declared_identity(
                self.source_dir, plugin_name, plugin_version
            )
            if identity_res.status == GateStatus.BLOCKED:
                return self._make_submission_result(
                    submission_id,
                    plugin_name,
                    plugin_version,
                    [g1_res, identity_res],
                    started,
                )

            # 2. Gates Parallèles (2 à 9)
            with tracer.start_span("parallel_gates"):
                tasks = [
                    gate_2(self.source_dir),
                    gate_3(self.source_dir),
                    gate_4(self.source_dir),
                    gate_5(self.source_dir),
                    gate_6(self.source_dir),
                    gate_7(self.source_dir, self.secret_key),
                    gate_8(self.source_dir),
                    gate_9(self.source_dir),
                    gate_10(self.source_dir),
                    gate_11(self.source_dir),
                ]

                results = await asyncio.gather(*tasks, return_exceptions=True)

            all_gate_results = [g1_res, identity_res]
            merkle = None
            sig_bundle = None

            for task_name, res in zip(_PARALLEL_GATE_NAMES, results):
                if isinstance(res, BaseException):
                    # Fail-closed : une gate qui plante ne doit jamais compter
                    # comme réussie (avant : exception ignorée → score 0).
                    logger.error("Erreur fatale dans %s : %r", task_name, res)
                    all_gate_results.append(_crashed_gate_result(task_name, res))
                    continue

                if isinstance(res, tuple):  # Gate 7 (signing)
                    gate_res, m_root, s_bundle = res
                    all_gate_results.append(gate_res)
                    merkle = m_root
                    sig_bundle = s_bundle
                else:
                    all_gate_results.append(res)

            return self._make_submission_result(
                submission_id,
                plugin_name,
                plugin_version,
                all_gate_results,
                started,
                merkle,
                sig_bundle,
            )

    def _make_submission_result(
        self,
        sub_id: str,
        name: str,
        version: str,
        gates: list[GateResult],
        started: float,
        merkle: str | None = None,
        sig_bundle: dict | None = None,
    ) -> SubmissionResult:
        total_score = sum(g.anomaly_score for g in gates)

        # Calcul du résumé des sévérités
        summary = SeveritySummary()
        for g in gates:
            for f in g.findings:
                if f.severity == Severity.CRITICAL:
                    summary.critical += 1
                elif f.severity == Severity.HIGH:
                    summary.high += 1
                elif f.severity == Severity.MEDIUM:
                    summary.medium += 1
                elif f.severity == Severity.LOW:
                    summary.low += 1
                elif f.severity == Severity.INFO:
                    summary.info += 1

        status = determine_status(total_score)

        # Recommandation automatique
        rec = "Plugin sécurisé. Approbation recommandée."
        if status == SubmissionStatus.REJECTED:
            rec = "Plugin dangereux ou non conforme. Rejet immédiat."
        elif status == SubmissionStatus.MANUAL_REVIEW:
            rec = "Anomalies détectées. Une revue manuelle est nécessaire avant publication."

        return SubmissionResult(
            submission_id=sub_id,
            developer_id=self.developer_id,
            plugin_name=name,
            plugin_version=version,
            status=status,
            anomaly_score=total_score,
            summary=summary,
            merkle_root=merkle,
            sig_bundle=sig_bundle,
            gates=gates,
            recommendation=rec,
        )
