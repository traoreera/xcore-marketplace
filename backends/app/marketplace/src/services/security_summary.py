"""Résumé public du rapport de pipeline d'une version installable.

Le rapport complet (extraits de code, chemins, remédiations) reste réservé au
propriétaire et aux admins : il décrit précisément les faiblesses trouvées.
Le public n'a que le verdict de chaque étape, le nombre d'alertes par
sévérité et l'empreinte que les VPS vérifient à l'installation.
"""

from __future__ import annotations

import json
from typing import Any, Optional

SEVERITIES = ("critical", "high", "medium", "low", "info")


def public_security_summary(
    report_json: Optional[str], *, version: str, merkle_root: Optional[str]
) -> dict[str, Any]:
    try:
        report = json.loads(report_json) if report_json else {}
    except ValueError:
        report = {}
    if not isinstance(report, dict):
        report = {}

    gates = []
    for gate in report.get("gates") or []:
        if not isinstance(gate, dict):
            continue
        counts = {sev: 0 for sev in SEVERITIES}
        for finding in gate.get("findings") or []:
            sev = (finding or {}).get("severity")
            if sev in counts:
                counts[sev] += 1
        gates.append({"gate": gate.get("gate"), "status": gate.get("status"), "findings": counts})

    decision = report.get("admin_decision") or {}
    return {
        "version": version,
        "merkle_root": merkle_root,
        "pipeline_status": report.get("status"),
        "anomaly_score": report.get("anomaly_score"),
        "manually_approved": decision.get("status") == "approved",
        "gates": gates,
    }
