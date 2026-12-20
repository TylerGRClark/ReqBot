"""Unit tests for WP-43's retrieve(rerank=True) wiring in core/ask.py.

core.reranker.rerank() itself is always mocked (patched as core.ask.rerank_
candidates, the name it's imported under) -- these tests must not require
the optional 'rerank' extra installed to run, same discipline as
tests/unit/test_reranker.py. All other external dependencies (Qdrant,
Ollama, fastembed) are mocked at their module-level import boundary in
core/ask.py, following tests/unit/test_ask_synthesis_model_selection.py's
established pattern.
"""
from unittest.mock import MagicMock, patch

import numpy as np

from core import ask as core_ask


def _fake_hit(requirement_id: str, score: float, **extra_payload):
    hit = MagicMock()
    hit.score = score
    hit.payload = {
        "requirement_id": requirement_id,
        "source_quote": f"Source quote for {requirement_id}.",
        "description": "",
        "embedding_text": "",
        **extra_payload,
    }
    return hit


def _run_retrieve(hits, **overrides):
    fake_qdrant_client = MagicMock()
    fake_qdrant_client.query_points.return_value.points = hits

    fake_ollama_client = MagicMock()
    fake_ollama_client.embed.return_value.embeddings = [[0.1, 0.2, 0.3]]

    fake_sparse_emb = MagicMock()
    fake_sparse_emb.indices = np.array([0, 1])
    fake_sparse_emb.values = np.array([0.5, 0.5])
    fake_sparse_model = MagicMock()
    fake_sparse_model.embed.side_effect = lambda *_a, **_k: iter([fake_sparse_emb])   # a fresh iterator per call: with the rewrite on there is a second, raw-question embedding

    kwargs = dict(top_k=5, no_rewrite=True, hyde=False)
    kwargs.update(overrides)

    with (
        patch("core.ask.QdrantClient", return_value=fake_qdrant_client),
        patch("core.ask.ollama.Client", return_value=fake_ollama_client),
        patch("core.ask.SparseTextEmbedding", return_value=fake_sparse_model),
    ):
        result = core_ask.retrieve("access control", **kwargs)

    return result, fake_qdrant_client


def test_rerank_false_default_never_calls_reranker():
    hits = [_fake_hit("REQ-1", score=0.5)]
    with patch("core.ask.rerank_candidates") as mock_rerank:
        result, _ = _run_retrieve(hits)
    mock_rerank.assert_not_called()
    assert result["results"][0]["requirement_id"] == "REQ-1"
    assert "rerank_score" not in result["results"][0]


def test_rerank_true_widens_fusion_limit_regardless_of_min_score():
    # min_score=0 would give fusion_limit=top_k (5) under the non-rerank
    # branch -- rerank=True must widen it to rerank_pool_size regardless.
    hits = [_fake_hit("REQ-1", score=0.5)]
    with patch("core.ask.rerank_candidates", return_value=[
        {"requirement_id": "REQ-1", "rerank_score": 0.9},
    ]):
        _, fake_client = _run_retrieve(
            hits, top_k=5, min_score=0.0, rerank=True, rerank_pool_size=50,
        )
    assert fake_client.query_points.call_args.kwargs["limit"] == 50
    prefetch_legs = fake_client.query_points.call_args.kwargs["prefetch"]
    assert all(leg.limit >= 50 for leg in prefetch_legs)


def test_rerank_true_skips_min_score_filter():
    # A high min_score that would normally filter out every low-scoring hit
    # must not apply when rerank=True -- the reranker's own ordering decides.
    hits = [_fake_hit("REQ-low", score=0.01)]
    with patch("core.ask.rerank_candidates", return_value=[
        {"requirement_id": "REQ-low", "rerank_score": 0.9},
    ]):
        result, _ = _run_retrieve(hits, min_score=0.99, rerank=True)
    assert len(result["results"]) == 1
    assert result["results"][0]["requirement_id"] == "REQ-low"


def test_rerank_true_calls_reranker_with_fused_candidates():
    hits = [_fake_hit("REQ-1", score=0.5), _fake_hit("REQ-2", score=0.4)]
    with patch("core.ask.rerank_candidates", return_value=[
        {"requirement_id": "REQ-1", "rerank_score": 0.9},
        {"requirement_id": "REQ-2", "rerank_score": 0.1},
    ]) as mock_rerank:
        _run_retrieve(hits, top_k=5, rerank=True)

    call_args = mock_rerank.call_args
    query, candidates, pool = call_args[0]
    assert isinstance(query, str)
    assert {c["requirement_id"] for c in candidates} == {"REQ-1", "REQ-2"}
    assert pool == len(candidates)   # the whole pool is scored; retrieve() trims to top_k after bare headings are moved back
    assert call_args.kwargs["model_name"] == core_ask.DEFAULT_RERANK_MODEL


def test_rerank_model_override_passed_through():
    hits = [_fake_hit("REQ-1", score=0.5)]
    with patch("core.ask.rerank_candidates", return_value=[
        {"requirement_id": "REQ-1", "rerank_score": 0.9},
    ]) as mock_rerank:
        _run_retrieve(hits, rerank=True, rerank_model="ms-marco-MiniLM-L-12-v2")
    assert mock_rerank.call_args.kwargs["model_name"] == "ms-marco-MiniLM-L-12-v2"


def test_rerank_score_flows_through_to_result_dict():
    hits = [_fake_hit("REQ-1", score=0.5), _fake_hit("REQ-2", score=0.9)]
    with patch("core.ask.rerank_candidates", return_value=[
        # Reranker deliberately inverts the original RRF order.
        {"requirement_id": "REQ-1", "rerank_score": 0.99},
        {"requirement_id": "REQ-2", "rerank_score": 0.01},
    ]):
        result, _ = _run_retrieve(hits, rerank=True)

    results_by_id = {r["requirement_id"]: r for r in result["results"]}
    assert results_by_id["REQ-1"]["rerank_score"] == 0.99
    assert results_by_id["REQ-1"]["score"] == 0.5  # original RRF score preserved
    assert results_by_id["REQ-2"]["rerank_score"] == 0.01
    # Final order follows the reranker's order, not the original RRF order.
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-1", "REQ-2"]


def test_rerank_true_result_order_and_trim_follows_reranker():
    hits = [_fake_hit(f"REQ-{i}", score=1.0 - i * 0.1) for i in range(4)]
    # Reranker returns only 2 of the 4 candidates (top_k trim already applied
    # inside the real rerank(), simulated here), in a specific order.
    with patch("core.ask.rerank_candidates", return_value=[
        {"requirement_id": "REQ-3", "rerank_score": 0.9},
        {"requirement_id": "REQ-0", "rerank_score": 0.8},
    ]):
        result, _ = _run_retrieve(hits, top_k=2, rerank=True)

    assert [r["requirement_id"] for r in result["results"]] == ["REQ-3", "REQ-0"]
    assert result["total"] == 2


def test_an_unreachable_reranker_service_falls_back_to_the_original_order_with_a_warning():
    hits = [_fake_hit("REQ-1", score=0.5), _fake_hit("REQ-2", score=0.4), _fake_hit("REQ-3", score=0.3)]
    with patch("core.ask.rerank_candidates", side_effect=OSError("connection refused")):
        result, _ = _run_retrieve(hits, rerank=True, rerank_model="http://reranker:8732", top_k=2)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-1", "REQ-2"]
    assert any("re-ranker" in w for w in result["warnings"])


def test_a_local_model_failure_is_not_swallowed():
    import pytest
    hits = [_fake_hit("REQ-1", score=0.5)]
    with patch("core.ask.rerank_candidates", side_effect=ImportError("needs the rerank extra")):
        with pytest.raises(ImportError):
            _run_retrieve(hits, rerank=True)


def test_a_reranker_outage_still_applies_min_score_before_trimming():
    """Codex review, PR #385: the rerank=True fallback path used to skip min_score
    entirely on a reranker outage (unlike the normal rerank=False path right below
    it), letting low-relevance hits through and, with synthesis on, into answer
    evidence."""
    hits = [
        _fake_hit("REQ-high", score=0.9),
        _fake_hit("REQ-low", score=0.01),  # below the min_score used below
    ]
    with patch("core.ask.rerank_candidates", side_effect=OSError("connection refused")):
        result, _ = _run_retrieve(hits, rerank=True, rerank_model="http://reranker:8732", top_k=5, min_score=0.5)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-high"]


def _scored(*ids):
    return [{"requirement_id": rid, "rerank_score": 1.0 - i / 100} for i, rid in enumerate(ids)]


def test_a_bare_heading_that_the_reranker_puts_first_is_ranked_after_the_real_requirements():
    hits = [
        _fake_hit("REQ-head", score=0.9, source_quote="13. PROTECTION REQUIREMENTS."),
        _fake_hit("REQ-real1", score=0.5, source_quote="Passwords must be at least 15 characters. (T-1)."),
        _fake_hit("REQ-real2", score=0.4, source_quote="Service account passwords must be changed every 60 days."),
    ]
    with patch("core.ask.rerank_candidates", return_value=_scored("REQ-head", "REQ-real1", "REQ-real2")):
        result, _ = _run_retrieve(hits, rerank=True, top_k=5)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-real1", "REQ-real2", "REQ-head"]   # moved back, not dropped


def test_headings_fill_the_list_when_there_is_nothing_better_and_top_k_still_applies():
    hits = [_fake_hit(f"REQ-h{i}", score=0.9 - i / 10, source_quote=f"{i}. SECTION TITLE.") for i in range(3)]
    hits.append(_fake_hit("REQ-real", score=0.1, source_quote="Units must report incidents within 24 hours."))
    with patch("core.ask.rerank_candidates", return_value=_scored("REQ-h0", "REQ-h1", "REQ-h2", "REQ-real")):
        result, _ = _run_retrieve(hits, rerank=True, top_k=3)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-real", "REQ-h0", "REQ-h1"]


def test_a_short_item_that_has_its_parent_sentence_is_not_treated_as_a_heading():
    item = _fake_hit("REQ-item", score=0.9, source_quote="Copy of DD Form 214.", explained_text="Applications must include at a minimum: Copy of DD Form 214.")
    real = _fake_hit("REQ-real", score=0.5, source_quote="Applicants must submit the form within 30 days.")
    with patch("core.ask.rerank_candidates", return_value=_scored("REQ-item", "REQ-real")):
        result, _ = _run_retrieve([item, real], rerank=True)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-item", "REQ-real"]


def test_headings_are_also_ranked_last_without_the_reranker_and_when_it_is_down():
    hits = [
        _fake_hit("REQ-head", score=0.9, source_quote="e. Incident Reporting."),
        _fake_hit("REQ-real", score=0.5, source_quote="Report incidents to the wing CSA within 24 hours."),
    ]
    result, _ = _run_retrieve(hits, rerank=False, min_score=0.0)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-real", "REQ-head"]
    with patch("core.ask.rerank_candidates", side_effect=RuntimeError("down")):
        result, _ = _run_retrieve(hits, rerank=True, rerank_model="http://reranker:8732", min_score=0.0)
    assert [r["requirement_id"] for r in result["results"]] == ["REQ-real", "REQ-head"]


def test_the_reranker_judges_against_the_users_question_not_the_rewrite():
    """The rewrite widens what is found; the re-ranker must still read the question as asked (measured: first-result rate 59% -> 79% on 29 answer keys)."""
    hits = [_fake_hit("REQ-1", score=0.5, source_quote="Units must report incidents within 24 hours.")]
    rewritten = {"expanded_query": "incident reporting timelines cyber incident notification deadlines", "control_ids": [], "domain_tags": []}
    with patch("core.ask.rewrite_query", return_value=rewritten), patch("core.ask.rerank_candidates", return_value=_scored("REQ-1")) as mock_rerank:
        result, _ = _run_retrieve(hits, rerank=True, no_rewrite=False)
    assert mock_rerank.call_args[0][0] == "access control"            # the question _run_retrieve asks
    assert result["expanded_query"] == rewritten["expanded_query"]     # the rewrite is still what is reported and used to find candidates
