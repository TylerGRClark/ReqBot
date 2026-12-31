"""Ask service — thin orchestration wrapper over core/ask.retrieve().

Calls retrieve() and returns the canonical API response shape. No retrieval
logic lives here; all search/embedding/synthesis logic stays in core/ask.py.

Returns structured data; all display/rendering stays in cli/reqbot.py.
"""
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

log = logging.getLogger(__name__)


# Measured 2026-12-31: 200 over 50 on 172 reworded questions raised recall@20 from 0.436 to 0.535 (19 better, 2 worse), 78 plain ones 0.936 to 0.962. A right rule worded unlike the question often
# misses the first 50, and the re-ranker can only promote what it is given.
RERANK_POOL_SIZE = 200


def ask(
    question: str,
    qdrant_url: str,
    ollama_url: str,
    *,
    top_k: int = 20,
    min_score: float = 0.02,
    synthesize: bool = False,
    model: str = "",
    synthesis_model: str = "",
    remote_model: str = "",
    rewrite_model: str = "",
    embedding_model: str = "",
    domain_tags: list | None = None,
    requirement_types: list | None = None,
    document_ids: list | None = None,
    no_rewrite: bool = False,
    context: bool = False,
    context_collection: str = "grc_context",
    hyde: bool = True,
    synthesis_backend: str = "local",
    synthesis_provider: str = "anthropic",
    synthesis_api_key: str = "",
) -> dict:
    """Search requirements and return the canonical API response shape.

    Returns a dict with keys:
      query:    str    — original question
      filters:  dict   — active filters (None when not applied)
      results:  list   — score + payload fields per result; context_text included when context=True
      metadata: dict   — top_k, result_count, retrieval_ms, synthesis (str | None)
                         retrieval_ms is the pure retrieval wall-time (ms) from entry to just
                         before synthesis; synthesis latency is excluded even when synthesize=True.
      warnings: list[str] — e.g. embedding-model mismatch between config and indexed
                         results (WP-25.6c); never blocks the query.

    Does not raise ValueError for empty results — returns result_count=0 instead.
    Raises ValueError if document_ids contains a value not found in the corpus
    (Phase 27, WP-27.1) — propagated from retrieve().
    Raises RuntimeError on connection or embedding failure (propagated from retrieve()).

    model is an explicit caller override and always wins when set; synthesis_model/
    remote_model are passed through unresolved -- retrieve() selects between them
    based on synthesis_backend (Phase 27, WP-27.4), mirroring evidence_service.build().
    """
    from core import ask as _ask
    from core import config as _config

    rerank_url = _config.load().rerank_url
    data = _ask.retrieve(
        question,
        top_k=top_k,
        min_score=min_score,
        synthesize=synthesize,
        model=model,
        synthesis_model=synthesis_model or _ask.DEFAULT_SYNTHESIS_MODEL,
        remote_model=remote_model,
        domain_tags=domain_tags,
        requirement_types=requirement_types,
        document_ids=document_ids,
        no_rewrite=no_rewrite,
        rewrite_model=rewrite_model or _ask.DEFAULT_REWRITE_MODEL,
        embedding_model=embedding_model or _ask.EMBEDDING_MODEL,
        qdrant_url=qdrant_url,
        ollama_url=ollama_url,
        context=context,
        context_collection=context_collection,
        hyde=hyde,
        synthesis_backend=synthesis_backend,
        synthesis_provider=synthesis_provider,
        synthesis_api_key=synthesis_api_key,
        rerank=bool(rerank_url),
        rerank_model=rerank_url or _ask.DEFAULT_RERANK_MODEL,
        rerank_pool_size=RERANK_POOL_SIZE,
    )
    return {
        "query": question,
        "filters": {
            "document_id": document_ids or None,
            "domain_tag": None,  # retrieve() ignores tag and type filters, so they are not reported as active
            "requirement_type": None,
        },
        "results": data["results"],
        "metadata": {
            "top_k": top_k,
            "result_count": data["total"],
            "retrieval_ms": data["retrieval_ms"],
            "synthesis": data["synthesis_text"] or None,
        },
        "warnings": data.get("warnings", []),
    }
