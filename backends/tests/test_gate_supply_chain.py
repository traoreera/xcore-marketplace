"""Gate 3 : pip-audit ne doit jamais installer les dépendances du développeur
et un audit impossible doit compter comme une anomalie (fail-closed)."""

from __future__ import annotations

import asyncio
import json

import pytest

from pipelines.models import Severity
from pipelines.steps import supply_chain


@pytest.fixture()
def fake_run(monkeypatch):
    calls: list[list[str]] = []
    response = {"value": (0, json.dumps({"dependencies": []}), "")}

    def _fake(cmd, timeout=60):
        calls.append(cmd)
        return response["value"]

    monkeypatch.setattr(supply_chain, "_run", _fake)
    return calls, response


def _gate(path):
    return asyncio.run(supply_chain.gate_3(path))


def test_pip_audit_never_installs(tmp_path, fake_run):
    calls, _ = fake_run
    (tmp_path / "requirements.txt").write_text("requests==2.32.3\n")
    res = _gate(tmp_path)
    assert res.anomaly_score == 0
    assert "--no-deps" in calls[0] and "--disable-pip" in calls[0]


def test_audit_failure_is_not_a_pass(tmp_path, fake_run):
    _, response = fake_run
    response["value"] = (1, "", "ERROR:pip_audit._cli:requirement requests is not pinned")
    (tmp_path / "requirements.txt").write_text("requests\n")
    res = _gate(tmp_path)
    assert res.anomaly_score >= 20
    assert any(f.severity == Severity.MEDIUM for f in res.findings)


def test_pyproject_only_is_not_audited_by_install(tmp_path, fake_run):
    calls, _ = fake_run
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    res = _gate(tmp_path)
    assert calls == []
    assert res.anomaly_score >= 20


@pytest.mark.parametrize(
    "line",
    ["--index-url https://evil.example/simple", "-e git+https://evil.example/x.git", "-r other.txt"],
)
def test_pip_options_are_flagged(tmp_path, fake_run, line):
    (tmp_path / "requirements.txt").write_text(f"{line}\nrequests==2.32.3\n")
    res = _gate(tmp_path)
    assert any(f.severity == Severity.HIGH and f.line == 1 for f in res.findings)
