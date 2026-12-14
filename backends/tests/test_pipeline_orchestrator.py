"""Orchestrateur : fail-closed sur les gates qui plantent, arrêt sur gate 1
bloquante, et cohérence nom/version soumis vs plugin.yaml."""

from __future__ import annotations

from pathlib import Path

import pytest

from pipelines import orchestrator as orch
from pipelines.models import GateResult, GateStatus, SubmissionStatus


def _ok(name: str) -> GateResult:
    return GateResult(gate=name, status=GateStatus.PASSED, anomaly_score=0)


@pytest.fixture()
def plugin_dir(tmp_path: Path) -> Path:
    (tmp_path / "plugin.yaml").write_text("name: demo-plugin\nversion: 1.2.0\n")
    return tmp_path


@pytest.fixture()
def passing_gates(monkeypatch):
    """Toutes les gates passent ; renvoie un dict pour en surcharger certaines."""
    overrides: dict[str, object] = {}

    def make(gate_name: str, attr: str):
        async def _gate(*_a, **_k):
            if attr in overrides:
                value = overrides[attr]
                if isinstance(value, BaseException):
                    raise value
                return value
            if attr == "gate_7":
                return _ok(gate_name), None, None
            return _ok(gate_name)

        monkeypatch.setattr(orch, attr, _gate)

    make("gate_1_intake", "gate_1")
    for i, name in enumerate(orch._PARALLEL_GATE_NAMES, start=2):
        make(name, f"gate_{i}")
    return overrides


def _run(source: Path, name="demo-plugin", version="1.2.0"):
    import asyncio

    return asyncio.run(
        orch.PipelineOrchestrator(source, "dev-1", b"k").run_all("sub-1", name, version)
    )


def test_all_gates_pass_is_approved(plugin_dir, passing_gates):
    res = _run(plugin_dir)
    assert res.status == SubmissionStatus.APPROVED
    assert res.anomaly_score == 0


def test_crashing_gate_rejects(plugin_dir, passing_gates):
    passing_gates["gate_4"] = RuntimeError("boom")
    res = _run(plugin_dir)
    assert res.status == SubmissionStatus.REJECTED
    crashed = [g for g in res.gates if g.gate == "gate_4_secrets"]
    assert crashed and crashed[0].status == GateStatus.BLOCKED


def test_blocked_gate_1_stops_pipeline(plugin_dir, passing_gates):
    passing_gates["gate_1"] = GateResult(
        gate="gate_1_intake", status=GateStatus.BLOCKED, anomaly_score=40
    )
    res = _run(plugin_dir)
    assert [g.gate for g in res.gates] == ["gate_1_intake"]


@pytest.mark.parametrize(
    ("name", "version"),
    [("xcore", "1.2.0"), ("XCore_SDK", "1.2.0"), ("demo-plugin", "9.9.9")],
)
def test_reserved_name_or_version_mismatch_rejects(plugin_dir, passing_gates, name, version):
    res = _run(plugin_dir, name=name, version=version)
    assert res.status == SubmissionStatus.REJECTED
    assert res.gates[-1].gate == "gate_1b_identity"


@pytest.mark.parametrize(
    ("name", "version"),
    [("Demo Plugin", "1.2.0"), ("my-github-repo", "1.2.0"), ("demo-plugin", "v1.2.0")],
)
def test_identity_accepts_repo_name_and_v_prefix(plugin_dir, passing_gates, name, version):
    res = _run(plugin_dir, name=name, version=version)
    assert res.status == SubmissionStatus.APPROVED


def test_unquoted_yaml_version_is_kept_as_text(tmp_path, passing_gates):
    (tmp_path / "plugin.yaml").write_text("name: demo\nversion: 1.10\n")
    assert _run(tmp_path, name="demo", version="1.10").status == SubmissionStatus.APPROVED
