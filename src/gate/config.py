"""Env-driven application settings.

Accessed only through :func:`get_settings`, which is ``lru_cache``d so the ``.env`` file and
process environment are read exactly once. ``tests/conftest.py`` calls
``get_settings.cache_clear()`` before any settings load so test env vars are honored.
"""

from __future__ import annotations

from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Reasoning effort, a closed set the API accepts. Each model tier carries its own, paired with
# the model id it applies to. Sonnet/Opus/Fable take it; Haiku has no effort control, so
# :func:`gate.llm.models.effort_for` withholds it there.
ModelEffort = Literal["low", "medium", "high", "xhigh", "max"]

# Ranges. A value outside stops the start, because in a review it would fail late or, like a limit
# of nothing, send every pull request to a person without saying why.
_Score = Annotated[int, Field(ge=0, le=100)]
_AtLeast0 = Annotated[int, Field(ge=0)]
_AtLeast1 = Annotated[int, Field(ge=1)]


class _Secrets(BaseSettings):
    """What a review without the page takes from ``.env``, and nothing else."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    anthropic_api_key: Annotated[str, StringConstraints(strip_whitespace=True)] = ""
    # A read-only PAT with `contents:read` + `pull_requests:read`. No write scopes: the gate never
    # comments, labels or merges. That is a security posture, not an omission.
    # Optional for public pull requests, where it only raises GitHub's rate limit.
    gate_github_token: Annotated[str, StringConstraints(strip_whitespace=True)] = ""


class Settings(_Secrets):
    """All runtime configuration for the compliance gate."""

    # Storage
    gate_db_path: Path = Path("checkpoints.db")
    # Schema generation of `ReviewState` as checkpointed. Bumped only by a *narrowing* change (a
    # removed or retyped field); purely additive fields with defaults still deserialize. The
    # lifespan refuses to start against a `checkpoints.db` recorded at a different version.
    gate_state_version: int = 2
    # Overrides the asset-resolved default (`gate.paths.POLICY_INDEX`) rather than replacing the
    # resolution, so an installed wheel still finds its bundled copy when this is unset.
    gate_policy_index: Path | None = None
    # A folder with the user's own rule files. They are checked next to the predefined ones, on
    # every change, with no entry in the index.
    gate_extra_policy_dir: Path | None = None

    # Model tiers
    gate_model_classifier: str = "claude-haiku-4-5"
    gate_model_classifier_effort: ModelEffort = "high"
    gate_model_specialist: str = "claude-sonnet-5"
    gate_model_specialist_effort: ModelEffort = "high"
    gate_model_investigator: str = "claude-sonnet-5"
    gate_model_investigator_effort: ModelEffort = "high"

    # Limits of the risk levels `low` and `high`. They label the score and decide nothing.
    gate_risk_threshold: _Score = 40
    gate_risk_high_bound: _Score = 75
    # Orchestration budgets
    gate_max_cycles: _AtLeast0 = 2
    gate_specialist_timeout_s: float = Field(450.0, gt=0, allow_inf_nan=False)
    gate_max_diff_chars: _AtLeast1 = 20_000

    # Tracing. `Settings` has no `env_prefix` — each field reads the env var matching its own
    # name — so the two `otel_*` fields read `OTEL_EXPORTER_OTLP_ENDPOINT` and
    # `OTEL_EXPORTER_OTLP_HEADERS` unprefixed, which is the OTel SDK's own convention. Anyone who
    # has configured OTel before sets those without reading this repo's docs.
    gate_otel_enabled: bool = True
    gate_otel_service_name: str = "pr-compliance-gate"
    # The `/v1/traces` suffix is required, not optional. `OTLPSpanExporter` posts to this URL
    # verbatim and appends nothing, and Langfuse 3.225.2 serves OTLP only at the signal-specific
    # path — a POST to the bare `/api/public/otel` its docs name returns a Next.js 404, which the
    # exporter reports as a dropped batch while the review completes perfectly. The `curl` line in
    # `docs/guide/operations/OP-01-install.md` probes it.
    #
    # Empty means that nothing is traced. The spans hold the diff, so they go only to an address
    # that somebody has set.
    otel_exporter_otlp_endpoint: str = ""
    otel_exporter_otlp_headers: str = ""
    # Used only to build the UI's trace deep-link; server config, never review state.
    gate_langfuse_ui_base: str = "http://localhost:3000"

    # Live GitHub intake.
    gate_gh_max_files: _AtLeast1 = 300
    # Clone cache. Resolved to a writable location, never inside `gate/_bundled/` — an installed
    # wheel's package directory may be read-only, and a clone cache does not belong in it.
    gate_workspace_dir: Path = Path("data/workspaces")
    gate_workspace_max_gb: float = Field(5.0, ge=0, allow_inf_nan=False)

    # Investigator sub-agent budgets
    gate_investigator_max_turns: _AtLeast1 = 8
    gate_investigator_max_tool_calls: _AtLeast1 = 15
    gate_investigator_max_file_chars: _AtLeast1 = 15_000

    # Semgrep, the investigator's fourth tool. Each run also counts against
    # GATE_INVESTIGATOR_MAX_TOOL_CALLS — it is not exempt just because it is deterministic.
    # Semgrep takes whole seconds, and 0 means no limit there.
    gate_semgrep_timeout_s: float = Field(60.0, ge=1, allow_inf_nan=False)
    gate_semgrep_max_results: _AtLeast1 = 50
    gate_semgrep_max_runs: _AtLeast0 = 2  # re-running an unchanged tree is pure waste
    gate_semgrep_rules_dir: Path | None = None  # overrides the asset-resolved default

    @field_validator("gate_risk_high_bound")
    @classmethod
    def _above_the_threshold(cls, value: int, info: ValidationInfo) -> int:
        # On the field, not the model: the error quotes its input, which would be every setting,
        # the key included.
        if value <= info.data.get("gate_risk_threshold", -1):
            raise ValueError("must be above GATE_RISK_THRESHOLD")
        return value

    @property
    def traces(self) -> bool:
        """Whether the page and the sample script send traces."""
        return self.gate_otel_enabled and bool(self.otel_exporter_otlp_endpoint)


def settings_without_dotenv() -> Settings:
    """The settings of a review without the page: only the key and the token may come from ``.env``.

    Such a review can run in a checkout of the pull request it reviews. A ``.env`` that the pull
    request brings must not pick the rules, the models or the address of the traces.
    """
    return Settings(_env_file=None, **_Secrets().model_dump())


@lru_cache
def _shared_settings() -> Settings:
    return Settings()


_own_settings: ContextVar[Settings | None] = ContextVar("gate_settings", default=None)


def use_settings(settings: Settings) -> None:
    """Let ``get_settings`` return ``settings`` in the running task and the tasks it starts, so that
    one review has settings of its own next to the page or to other reviews."""
    _own_settings.set(settings)


def get_settings() -> Settings:
    """The settings of this review if it has its own, else the process-wide ones (cached; cleared
    in tests)."""
    return _own_settings.get() or _shared_settings()


get_settings.cache_clear = _shared_settings.cache_clear  # type: ignore[attr-defined]
