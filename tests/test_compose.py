"""Checks on compose.yaml that a typo there would silently weaken security."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker compose")


def _compose_config(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # --env-file /dev/null: ignore the developer's .env, use only what the test sets.
    return subprocess.run(
        ["docker", "compose", "--env-file", "/dev/null", "config", "--quiet"],
        cwd=ROOT,
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_redis_refuses_to_start_without_a_password() -> None:
    """Finding 5: an unset REDIS_PASSWORD must not start Redis with no auth."""
    result = _compose_config({})
    assert result.returncode != 0
    assert "REDIS_PASSWORD must be set" in result.stderr


def test_compose_is_valid_with_a_password() -> None:
    result = _compose_config({"REDIS_PASSWORD": "x" * 16})
    assert result.returncode == 0, result.stderr
