"""Settings outside their range are refused, so a typing error stops the start and not a review."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from gate.config import Settings


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GATE_RISK_THRESHOLD", "-1"),
        ("GATE_RISK_HIGH_BOUND", "101"),
        ("GATE_MAX_CYCLES", "-1"),
        ("GATE_SPECIALIST_TIMEOUT_S", "0"),
        ("GATE_SPECIALIST_TIMEOUT_S", "inf"),
        ("GATE_MAX_DIFF_CHARS", "0"),
        ("GATE_GH_MAX_FILES", "0"),
        ("GATE_WORKSPACE_MAX_GB", "-1"),
        ("GATE_INVESTIGATOR_MAX_TURNS", "0"),
        ("GATE_INVESTIGATOR_MAX_TOOL_CALLS", "0"),
        ("GATE_INVESTIGATOR_MAX_FILE_CHARS", "0"),
        ("GATE_SEMGREP_TIMEOUT_S", "nan"),
        ("GATE_SEMGREP_MAX_RESULTS", "0"),
        ("GATE_SEMGREP_MAX_RUNS", "-1"),
    ],
)
def test_a_setting_out_of_its_range_is_refused_with_its_name(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError) as refused:
        Settings(_env_file=None)
    assert name in str(refused.value).upper()
    assert "sk-ant-secret" not in str(refused.value)


def test_the_limits_of_a_range_are_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GATE_RISK_THRESHOLD", "GATE_MAX_CYCLES", "GATE_WORKSPACE_MAX_GB"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setenv("GATE_SEMGREP_MAX_RUNS", "0")
    monkeypatch.setenv("GATE_RISK_HIGH_BOUND", "100")
    assert Settings(_env_file=None).gate_risk_high_bound == 100


def test_the_threshold_can_be_raised_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GATE_RISK_THRESHOLD", "90")  # over the high bound, and both only label
    assert Settings(_env_file=None).gate_risk_threshold == 90
