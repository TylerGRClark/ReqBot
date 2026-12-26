"""The database package is Qdrant's own program on Red Hat's base (deploy/qdrant/Dockerfile): every place that names its version must agree."""
import re
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent.parent
RECIPE = (ROOT / "deploy" / "qdrant" / "Dockerfile").read_text(encoding="utf-8")


def test_the_program_the_settings_and_the_client_are_the_same_version():
    version = re.search(r"^ARG VERSION=(\d+\.\d+\.\d+)$", RECIPE, re.M).group(1)
    assert re.search(rf"^FROM docker\.io/qdrant/qdrant:v{re.escape(version)}@sha256:[0-9a-f]{{64}} AS official$", RECIPE, re.M)
    service = yaml.safe_load((ROOT / "docker-compose.example.yml").read_text(encoding="utf-8"))["services"]["qdrant"]
    assert service["image"] == f"reqbot-qdrant:v{version}" and service["build"] == "./deploy/qdrant"
    assert f'"qdrant-client=={version}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_the_download_is_checked_and_the_base_is_pinned():
    assert "sha256sum -c -" in RECIPE and len(re.findall(r"sum=[0-9a-f]{64}", RECIPE)) == 2
    assert len(re.findall(r"^FROM registry\.access\.redhat\.com/ubi9/ubi-minimal@sha256:[0-9a-f]{64}", RECIPE, re.M)) == 2


def test_the_database_sends_no_usage_reports():
    assert re.search(r"^ENV .*QDRANT__TELEMETRY_DISABLED=true$", RECIPE, re.M)
