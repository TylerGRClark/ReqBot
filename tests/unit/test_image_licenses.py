"""Every package built on Red Hat's base carries Red Hat's agreement, and the licenses of what else is put into it."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
RECIPES = ["Dockerfile", "deploy/Dockerfile.wall-runner", "deploy/connect/Dockerfile.verify", "deploy/connect/Dockerfile.front", "deploy/qdrant/Dockerfile"]


@pytest.mark.parametrize("recipe", RECIPES)
def test_the_final_stage_copies_the_red_hat_agreement(recipe):
    final = (ROOT / recipe).read_text(encoding="utf-8").rsplit("\nFROM ", 1)[-1]
    assert "COPY --chmod=444 licenses/RedHat_UBI_EULA.pdf /licenses/" in final or "COPY --chmod=444 licenses/ /licenses/" in final


def test_the_database_folder_has_the_same_agreement_and_qdrants_license():
    here = ROOT / "deploy" / "qdrant" / "licenses"
    assert (here / "RedHat_UBI_EULA.pdf").read_bytes() == (ROOT / "licenses" / "RedHat_UBI_EULA.pdf").read_bytes()
    assert "Apache License" in (here / "qdrant.LICENSE").read_text(encoding="utf-8")
