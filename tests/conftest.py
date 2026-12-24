"""Shared pytest fixtures for hermetic test execution across local and CI runners."""

from __future__ import annotations

import pytest

_AMBIENT_GITHUB_ENV_VARS = (
    "GITHUB_ACTIONS",
    "GITHUB_EVENT_NAME",
    "GITHUB_EVENT_PATH",
    "GITHUB_TOKEN",
    "BCB_VERIFIED_EVENT_PATH",
)


@pytest.fixture(autouse=True)
def _clear_ambient_github_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent CI runner env vars (e.g. GITHUB_EVENT_NAME=pull_request) from leaking into CLI tests."""
    for var in _AMBIENT_GITHUB_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
