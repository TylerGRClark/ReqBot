"""pipeline/docling_models.py: Docling's models are fetched once, at first start, and never half-installed."""
import pytest

from pipeline import docling_models as dm


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.delenv(dm.ENV_PATH, raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("REQBOT_SEALED_WALL_DIR", raising=False)
    monkeypatch.setattr(dm, "default_dir", lambda: tmp_path / "cache" / "reqbot" / "docling-models-test")


def _fake_download(calls):
    def download(dest):
        calls.append(dest)
        (dest / "layout").mkdir(parents=True)
        (dest / "layout" / "model.bin").write_text("x")
    return download


def test_the_first_start_downloads_once_and_later_starts_reuse_it(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(dm, "_download", _fake_download(calls))
    first = dm.ensure()
    assert first == dm.default_dir() and (first / "layout" / "model.bin").is_file() and (first / dm.MARKER).is_file()
    assert first.parent.glob("*.part-*") and not list(first.parent.glob("*.part-*"))
    import os
    assert os.environ[dm.ENV_PATH] == str(first)
    monkeypatch.delenv(dm.ENV_PATH)
    assert dm.ensure() == first and len(calls) == 1          # nothing downloaded the second time


def test_a_folder_the_operator_chose_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv(dm.ENV_PATH, str(tmp_path / "mine"))
    monkeypatch.setattr(dm, "_download", lambda dest: pytest.fail("must not download"))
    assert dm.ensure() == tmp_path / "mine"


def test_the_container_wall_needs_nothing_here_because_the_image_has_the_models(tmp_path, monkeypatch):
    monkeypatch.setenv("REQBOT_SEALED_WALL_DIR", str(tmp_path / "wall"))
    monkeypatch.setattr(dm, "_download", lambda dest: pytest.fail("must not download"))
    assert dm.ensure() is None


def test_a_failed_download_leaves_nothing_half_installed_and_a_retry_works(tmp_path, monkeypatch):
    def broken(dest):
        (dest / "x").mkdir(parents=True)
        raise OSError("network down")

    monkeypatch.setattr(dm, "_download", broken)
    with pytest.raises(RuntimeError, match="could not be downloaded.*DOCLING_ARTIFACTS_PATH"):
        dm.ensure()
    assert not dm.default_dir().exists() and not list(dm.default_dir().parent.glob("*.part-*"))
    calls = []
    monkeypatch.setattr(dm, "_download", _fake_download(calls))
    assert dm.ensure() == dm.default_dir() and len(calls) == 1


def test_an_earlier_unfinished_folder_without_the_marker_is_not_trusted(tmp_path, monkeypatch):
    stale = dm.default_dir()
    stale.mkdir(parents=True)
    (stale / "partial.bin").write_text("half")
    calls = []
    monkeypatch.setattr(dm, "_download", _fake_download(calls))
    assert dm.ensure() == stale and len(calls) == 1 and not (stale / "partial.bin").exists()


def test_staging_folders_left_by_an_interrupted_download_are_removed_on_the_next_start(tmp_path, monkeypatch):
    dead = dm.default_dir().with_name(dm.default_dir().name + ".part-99999")
    (dead / "layout").mkdir(parents=True)
    (dead / "layout" / "model.bin").write_text("x" * 100)
    monkeypatch.setattr(dm, "_download", _fake_download([]))
    dm.ensure()
    assert not dead.exists() and (dm.default_dir() / dm.MARKER).is_file()
