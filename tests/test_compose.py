"""Checks on compose.yaml that a typo there would silently weaken security."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker compose")


def _compose_config(tmp_path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    # Run from an empty project directory so the developer's .env is never read: the
    # api service's `env_file: .env` resolves to an empty file there, and
    # --env-file /dev/null leaves only the variables the test sets for interpolation.
    (tmp_path / ".env").touch()
    return subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / "compose.yaml"),
            "--project-directory",
            str(tmp_path),
            "--env-file",
            "/dev/null",
            "config",
            "--quiet",
        ],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/tmp"), **env},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_redis_refuses_to_start_without_a_password(tmp_path: Path) -> None:
    """Finding 5: an unset REDIS_PASSWORD must not start Redis with no auth."""
    result = _compose_config(tmp_path, {})
    assert result.returncode != 0
    assert "REDIS_PASSWORD must be set" in result.stderr


def test_compose_is_valid_with_a_password(tmp_path: Path) -> None:
    result = _compose_config(tmp_path, {"REDIS_PASSWORD": "x" * 16})
    assert result.returncode == 0, result.stderr
