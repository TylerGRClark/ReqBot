"""The app image carries every model file ingest needs, so an isolated host (no internet) works out of the box (found by the zero-egress lab, 2026-12-21)."""
from pathlib import Path

DOCKERFILE = (Path(__file__).resolve().parent.parent.parent / "Dockerfile").read_text(encoding="utf-8")


def test_the_chunker_tokenizer_is_downloaded_at_build_time_and_checked_offline():
    assert "snapshot_download('sentence-transformers/all-MiniLM-L6-v2'" in DOCKERFILE
    assert "HF_HUB_OFFLINE=1 python -c" in DOCKERFILE and "AutoTokenizer.from_pretrained('sentence-transformers/all-MiniLM-L6-v2')" in DOCKERFILE


def test_the_tokenizer_is_fetched_before_the_cache_is_handed_to_the_unprivileged_user():
    assert DOCKERFILE.index("all-MiniLM-L6-v2") < DOCKERFILE.index("useradd")


def test_the_keyword_search_model_is_bundled_in_a_fixed_folder_and_checked_offline():
    assert "ENV FASTEMBED_CACHE_PATH=/opt/reqbot/fastembed" in DOCKERFILE
    assert "SparseTextEmbedding(model_name='Qdrant/bm25')" in DOCKERFILE and "HF_HUB_OFFLINE=1 python -c \"from fastembed" in DOCKERFILE
    assert DOCKERFILE.index("FASTEMBED_CACHE_PATH") < DOCKERFILE.index("useradd")


def test_the_libraries_are_told_to_stay_offline_after_the_model_files_are_downloaded():
    assert "ENV HF_HUB_OFFLINE=1" in DOCKERFILE and "TRANSFORMERS_OFFLINE=1" in DOCKERFILE
    assert DOCKERFILE.index("ENV HF_HUB_OFFLINE=1") > DOCKERFILE.index("FASTEMBED_CACHE_PATH")   # downloads first, then the switch
    assert DOCKERFILE.index("ENV HF_HUB_OFFLINE=1") < DOCKERFILE.index("useradd")
