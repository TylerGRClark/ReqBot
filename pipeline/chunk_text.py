#!/usr/bin/env python3
"""Step B: Chunk a Docling-parsed PDF into overlapping segments with hierarchy metadata.

DoclingDocument + ancestry map (from section_parser.py) → HybridChunker chunks with
breadcrumb injection and ToC filtering. Use run_structure_aware().

(WP-34.1: legacy pymupdf/pdfplumber fixed-size chunking removed — docling is now the
only ingestion path. See archive/PHASE34_REQUIREMENTS.md.)

Output schema (WP-14.2):
  {"chunk_id": int, "page_start": int, "page_end": int,
   "raw_text": str, "breadcrumb": str, "text": str,
   "section_ref_path": list[str], "section_title_path": list[str],
   "parent_header_text": str|null, "parent_context": str|null}
"""

import argparse
import json
import logging
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

# Ensure repo root is on sys.path when run as a standalone script from pipeline/.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# Strips leading numbering or common section-label prefixes from a heading before
# matching against skip_sections.  Examples removed: "Attachment 1 - ", "A. ", "1.2.3 ".
_HEADING_PREFIX_RE = re.compile(
    r"^(?:"
    r"(?:appendix|attachment|annex|section|chapter|part|addendum|enclosure|exhibit)"
    r"\s+[\w.-]+\s*[-–—:.]?\s*"  # named prefix + identifier
    r"|[\d]+(?:\.[\d]+)*\.?\s+"             # numeric: "1.2.3 "
    r"|[A-Za-z]\.\s+"                       # lettered: "A. "
    r")",
    re.IGNORECASE,
)

# WP-42: a single table's full markdown is now emitted once regardless of how
# many chunks HybridChunker split it across (see _chunk_raw_text's
# seen_table_refs). Clause labeling (pipeline/clause_labeling.py) sends each
# table line as its own clause (at most 1200 characters each, 4 per call), so a
# big table does not risk the model's context; the warning is a size signal for
# a human (Codex review, PR #189).
_TABLE_MARKDOWN_WARN_CHARS = 20000


def _normalize_heading(text: str) -> str:
    """Lowercase, collapse whitespace, and strip common numbering prefixes."""
    text = re.sub(r"\s+", " ", text.strip()).lower()
    text = _HEADING_PREFIX_RE.sub("", text).strip()
    return text


def _should_skip_section(section_title_path: list[str], skip_sections: list[str]) -> bool:
    """Return True if any heading in section_title_path matches a skip_sections entry.

    Checks every element in the path (parent and child headings) so nested glossary
    or reference sections are caught regardless of nesting depth.  Matching is
    case-insensitive, whitespace-normalized, and prefix-stripped; a heading matches
    if it equals or starts with a skip phrase.

    Known tradeoff (WP-34.3): prefix matching means a heading like "References to
    External Systems" would incorrectly match "REFERENCES", same as the genuinely
    skip-worthy "Abbreviations and Acronyms" matches "ABBREVIATIONS" -- both have
    the identical shape (skip-word + more free words), so there's no cheap
    syntactic rule that accepts one and rejects the other without real semantic
    understanding. A 6-document survey found no live instance of the bad case, and
    a stricter rule risks breaking the confirmed-real one -- left as-is on purpose,
    not an oversight. See archive/PHASE34_REQUIREMENTS.md's WP-34.3 section.
    """
    if not skip_sections or not section_title_path:
        return False
    normalized_skips = [v for v in (re.sub(r"\s+", " ", s.strip()).lower() for s in skip_sections) if v]
    if not normalized_skips:
        return False
    for heading in section_title_path:
        normalized = _normalize_heading(heading)
        for skip in normalized_skips:
            if normalized == skip or normalized.startswith(skip):
                return True
    return False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


def write_jsonl(records: list[dict], output_path: Path) -> None:
    """Write records to a JSONL file."""
    with open(output_path, "w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------
# Structure-aware path (WP-14.2) — Docling HybridChunker + ancestry injection
# ---------------------------------------------------------------------------

# ToC chunk filter: same dotted-leader heuristic as section_parser._is_toc_heading,
# applied at the chunk level.  If >40% of non-empty lines look like ToC entries, drop
# the chunk.  The 40% threshold matches the WP-14.1 Req 4 specification.
_TOC_LINE_RE = re.compile(r'\.{5,}')


def _is_toc_chunk(text: str) -> bool:
    """Return True if the chunk is predominantly Table of Contents content.

    Applies the WP-14.1 Req 4 specification: filter chunks where >40% of
    lines are dotted-line entries.  Uses the same dotted-leader regex as
    section_parser._is_toc_heading to stay in sync.
    """
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return False
    toc_lines = sum(1 for ln in lines if _TOC_LINE_RE.search(ln))
    return (toc_lines / len(lines)) > 0.40


def _chunk_page_range(chunk: object) -> tuple[int, int]:
    """Extract (page_start, page_end) from a DocChunk's doc_items provenance."""
    pages: list[int] = []
    for item in chunk.meta.doc_items:
        for prov in (getattr(item, "prov", None) or []):
            page_no = getattr(prov, "page_no", None)
            if page_no:
                pages.append(page_no)
    if not pages:
        return (1, 1)
    return (min(pages), max(pages))


def _best_ancestry(chunk: object, item_ancestry: dict) -> dict:
    """Return the deepest ancestry context for a chunk from its doc_items.

    Scans ALL doc_items and returns the ancestry with the longest
    section_title_path (most specific hierarchy).  Ties are broken by keeping
    the last match in document order.

    This full scan is required to handle chunks that span a section transition:
    an early break on the first non-empty title path can yield a shallower
    breadcrumb than items later in the same chunk.
    """
    empty: dict = {
        "section_ref_path": [],
        "section_title_path": [],
        "parent_header_text": None,
        "parent_context": None,
    }
    best = empty
    best_depth = -1
    for item in chunk.meta.doc_items:
        self_ref = getattr(item, "self_ref", None)
        if not self_ref:
            continue
        ancestry = item_ancestry.get(self_ref)
        if ancestry is None:
            continue
        depth = len(ancestry.get("section_title_path") or [])
        if depth >= best_depth:  # >= so last deepest item wins on tie
            best = ancestry
            best_depth = depth
    return best


def _format_breadcrumb(section_title_path: list[str], parent_header_text: str | None) -> str:
    """Format a human-readable breadcrumb from section_title_path.

    Uses " > " as the separator.  Falls back to parent_header_text if path is
    empty.  Returns empty string when no context is available.
    """
    if section_title_path:
        return " > ".join(section_title_path)
    if parent_header_text:
        return parent_header_text
    return ""


# Single-item cache: only the document currently being chunked is kept (the pipeline chunks one document at a time); another document just rebuilds the serializer.
_SERIALIZER_CACHE: dict = {}


def _chunk_serializer(doc: object):
    """HybridChunker's own default serializer for `doc` (the one that writes chunk.text), cached for the document being chunked."""
    cached = _SERIALIZER_CACHE.get("last")
    if cached and cached[0] is doc:
        return cached[1]
    from docling_core.transforms.chunker.hierarchical_chunker import ChunkingSerializerProvider

    serializer = ChunkingSerializerProvider().get_serializer(doc)
    _SERIALIZER_CACHE["last"] = (doc, serializer)
    return serializer


def _generic_tables(chunk: object, doc: object):
    """(tables, table_only) for a chunk whose doc_items are all generic `DocItem` references and include at least one table; None otherwise (then the
    caller keeps today's behavior exactly). `tables` are the real TableItems the references resolve to; `table_only` is True when nothing but tables and
    headings is in the chunk.

    WP-45.11 (T2): a chunk that HybridChunker made by merging several elements carries its doc_items as generic `DocItem` objects, so the isinstance()
    checks in _chunk_raw_text() never matched a table in it and the table reached Step C as the chunker's flat "Header = Value" text (9 of the 56 tables
    in the 13 pinned documents at the 256-token default; each has a proper cell grid in the converted document). A chunk with any real-typed item, or any
    reference that cannot be resolved, is left alone.
    """
    if doc is None:
        return None
    try:
        from docling_core.types.doc import SectionHeaderItem, TableItem, TitleItem
        from docling_core.types.doc.document import DocItem, RefItem
    except ImportError:
        return None
    tables, others = [], 0
    for item in chunk.meta.doc_items:
        if type(item) is not DocItem:
            return None
        ref = getattr(item, "self_ref", None)
        try:
            real = RefItem(cref=ref).resolve(doc) if ref else None
        except Exception:
            real = None
        if real is None:
            return None
        if isinstance(real, TableItem):
            tables.append(real)
        elif not isinstance(real, (TitleItem, SectionHeaderItem)):
            others += 1
    return (tables, others == 0) if tables else None


def _raw_text_with_table_grids(chunk: object, doc: object, tables: list, table_only: bool, seen_table_refs: set | None) -> str:
    """chunk.text with each generic table's flat block swapped for the markdown grid (once per table; later chunks that reference the same table lose the
    block), everything else exactly as the chunker wrote it. If a table's flat block is not in the text (a table split across chunks holds only some of its
    rows) the grid replaces the whole text of a table-only chunk and the chunk is left as it was otherwise."""
    text = chunk.text or ""
    serializer = _chunk_serializer(doc)
    for table in tables:
        ref = getattr(table, "self_ref", None)
        already = seen_table_refs is not None and ref is not None and ref in seen_table_refs
        grid = ""
        if not already:
            try:
                grid = table.export_to_markdown(doc).strip()
            except Exception:
                try:
                    grid = table.export_to_markdown().strip()
                except Exception:
                    grid = ""
            if not grid:
                continue  # no usable grid: keep the flat text, and do not mark the table seen
        try:
            flat = (serializer.serialize(item=table).text or "").strip()
        except Exception:
            continue  # cannot locate the flat block safely: keep the chunker's text for this table
        if flat and flat in text:
            text = text.replace(flat, grid, 1)
        elif table_only and len(tables) == 1:  # with several tables the whole-text swap would discard the others' grids
            text = grid
        else:
            continue
        if grid and seen_table_refs is not None and ref is not None:
            seen_table_refs.add(ref)
        if len(grid) > _TABLE_MARKDOWN_WARN_CHARS:  # the same warning the per-item path gives for a typed table
            log.warning(
                "Table markdown for %s is %d chars (~%d tokens) -- very large, "
                "approaching a size where its clause labels should be spot-checked.",
                ref, len(grid), len(grid) // 4,
            )
    return text.strip()


def _own_items(chunk: object, doc: object, written: set) -> tuple[object, set]:
    """(chunk as it should be written, refs of the text items it writes).

    When HybridChunker splits a long paragraph it often merges the tail with the paragraphs that follow, and the merged chunk's doc_items are generic
    `DocItem` references with no text of their own. Reading only the typed items then writes the long paragraph a second time, in full, and silently drops
    the ones after it. So every reference is resolved to its real item, and an item already in `written` is left out: each paragraph is written once, whole.
    A chunk that cannot be resolved, or that holds tables as generic references (see _generic_tables), is returned unchanged.
    """
    if doc is None or _generic_tables(chunk, doc):
        return chunk, set()
    try:
        from docling_core.types.doc import SectionHeaderItem, TableItem, TitleItem
        from docling_core.types.doc.document import DocItem, RefItem

        items, refs, dropped, as_chunker = [], set(), False, {}
        for item in chunk.meta.doc_items:
            if type(item) is DocItem:
                item = RefItem(cref=item.self_ref).resolve(doc)
                if not isinstance(item, (TitleItem, SectionHeaderItem, TableItem)):
                    # written the way HybridChunker writes it: `item.text` alone leaves out a list item's marker, which can be its paragraph number
                    as_chunker[item.self_ref] = (_chunk_serializer(doc).serialize(item=item).text or "").strip()
            if not isinstance(item, (TitleItem, SectionHeaderItem, TableItem)):  # tables have their own once-only set; headings are kept for ancestry
                ref = getattr(item, "self_ref", None)
                if ref is not None:
                    if ref in written or ref in refs:
                        dropped = True
                        continue
                    refs.add(ref)
            items.append(item)
    except Exception:
        return chunk, set()
    body = [i for i in items if not isinstance(i, (TitleItem, SectionHeaderItem))]
    text = "" if dropped and not body else chunk.text  # nothing new left: the chunk is empty and the caller drops it
    meta = SimpleNamespace(doc_items=items if body or not dropped else [])
    return SimpleNamespace(meta=meta, text=text, as_chunker=as_chunker), refs


def _chunk_raw_text(chunk: object, doc: object = None, *, seen_table_refs: set | None = None) -> str:
    """Extract body text from a DocChunk, excluding heading items.

    HybridChunker includes heading text in chunk.text as a prefix.  For
    raw_text we want only the non-heading body so that source_quote
    verification works against the original document text.

    TableItem has neither a `.text` attribute nor `export_to_text()` (WP-42
    investigation, archive/PHASE42_REQUIREMENTS.md) — it fell through both
    lookups to "", and when a chunk's only body item was a table, the whole
    function then fell back to chunk.text, which is HybridChunker's own
    default table serializer: a flat "Header = Value" triplet repeated once
    per cell, restating the table's full caption on every cell. Handled here
    via export_to_markdown() instead, which renders the table once as a
    normal grid. Passing `doc` lets Docling resolve the table's caption item;
    if that resolution itself raises (Gemini review, PR #189: a caption/
    cross-reference failure specific to one table must not sacrifice the
    whole grid), retry export_to_markdown() without `doc` before giving up —
    still a valid, clean table, just missing the caption line.

    `seen_table_refs` (Codex review, PR #189): when HybridChunker splits an
    oversized table across N chunks, every one of those N chunks references
    the *same* TableItem object in its doc_items — confirmed empirically
    against all 4 WP-42 documents, every table in every one of them is split
    this way (afi10-2402's largest table alone spans 11 chunks). Calling
    export_to_markdown() unconditionally on each would re-export the whole
    table N times, repeating the table's lines N times in the output. The caller threads one shared set across
    the whole per-document chunking loop; a table's self_ref is emitted in
    full exactly once, on the first chunk that references it, and skipped
    (contributes nothing, not even a fallback) on every subsequent chunk —
    the full table already appeared once, intact.

    Falls back to chunk.text when doc_items cannot be inspected, but NOT for
    a chunk whose only content was an already-emitted table: that chunk
    correctly ends up empty and is dropped by the caller's empty-chunk
    filter, rather than resurrecting the old per-chunk garbled duplicate.
    """
    try:
        from docling_core.types.doc import TableItem, TitleItem, SectionHeaderItem
    except ImportError:
        return chunk.text or ""

    generic = _generic_tables(chunk, doc)
    if generic:  # WP-45.11 (T2): tables in a merged chunk (all generic references) come out as grids, the rest of the chunk exactly as the chunker wrote it
        return _raw_text_with_table_grids(chunk, doc, generic[0], generic[1], seen_table_refs)

    parts: list[str] = []
    suppressed_duplicate_table = False
    for item in chunk.meta.doc_items:
        if isinstance(item, (TitleItem, SectionHeaderItem)):
            continue
        text = ""
        if isinstance(item, TableItem):
            self_ref = getattr(item, "self_ref", None)
            already_emitted = (
                seen_table_refs is not None and self_ref is not None and self_ref in seen_table_refs
            )
            if already_emitted:
                suppressed_duplicate_table = True
                continue
            if doc is not None:
                try:
                    text = item.export_to_markdown(doc)
                except Exception:
                    text = ""
            if not text:
                try:
                    text = item.export_to_markdown()
                except Exception:
                    text = ""
            # Codex review, PR #189: only mark this table "seen" once we actually
            # have usable markdown. Marking it beforehand meant a table whose
            # export genuinely fails would suppress every later chunk that also
            # references it, silently discarding their own chunk.text fallback
            # for content that was never actually emitted anywhere.
            if text and seen_table_refs is not None and self_ref is not None:
                seen_table_refs.add(self_ref)
            if len(text) > _TABLE_MARKDOWN_WARN_CHARS:
                log.warning(
                    "Table markdown for %s is %d chars (~%d tokens) -- very large, "
                    "approaching a size where its clause labels should be spot-checked.",
                    self_ref, len(text), len(text) // 4,
                )
        if not text and not isinstance(item, TableItem):
            text = getattr(chunk, "as_chunker", {}).get(getattr(item, "self_ref", None)) or getattr(item, "text", "") or ""
        if not text and not isinstance(item, TableItem):
            try:
                text = item.export_to_text() or ""
            except Exception:
                text = ""
        text = text.strip()
        if text:
            parts.append(text)

    if parts:
        return "\n".join(parts)
    if suppressed_duplicate_table:
        return ""
    return chunk.text or ""


def _chunk_body_items(chunk: object) -> list:
    """Return non-heading doc_items from a DocChunk.

    Excludes TitleItem and SectionHeaderItem so only content-bearing items
    are considered when deciding whether a chunk falls in a skipped section.
    Falls back to all items when docling_core is not importable.
    """
    try:
        from docling_core.types.doc import SectionHeaderItem, TitleItem
    except ImportError:
        return list(chunk.meta.doc_items)
    return [
        item for item in chunk.meta.doc_items
        if not isinstance(item, (TitleItem, SectionHeaderItem))
    ]


def _should_skip_chunk(chunk: object, item_ancestry: dict, skip_sections: list[str]) -> bool:
    """Return True only when every body item with known ancestry is in a skipped section.

    Conservative by design: if any body item is under a non-skipped heading, has
    no self_ref, or has no entry in item_ancestry, the chunk is kept.  This prevents
    silently discarding valid requirements from chunks that straddle a section boundary
    (e.g. the last paragraph of Access Control followed by the first line of Glossary).
    """
    if not skip_sections:
        return False
    body_items = _chunk_body_items(chunk)
    if not body_items:
        return False
    found_skippable = False
    for item in body_items:
        self_ref = getattr(item, "self_ref", None)
        if not self_ref:
            return False  # no ref → can't determine → keep
        ancestry = item_ancestry.get(self_ref)
        if ancestry is None:
            return False  # missing ancestry → keep (conservative)
        path = ancestry.get("section_title_path") or []
        if not _should_skip_section(path, skip_sections):
            return False  # at least one body item is in a non-skipped section → keep
        found_skippable = True
    return found_skippable  # True only if every body item was under a skipped heading


def run_structure_aware(
    output_path: str,
    *,
    ancestry_result: object,
    skip_sections: list[str] | None = None,
    item_references: dict[str, str] | None = None,
) -> str:
    """Chunk a DoclingDocument with HybridChunker and inject WP-14.1 ancestry breadcrumbs.

    Callable interface for run_pipeline.py (in-process).

    Args:
        output_path:     Path to write the output *_chunks.jsonl file.
        ancestry_result: AncestryResult from section_parser.run().  Must carry
                         a live DoclingDocument in .doc and the ancestry map in
                         .item_ancestry.
        item_references: {item self_ref: paragraph reference} from pipeline.reference_labels.label_document, when a document style with a reference grammar is in use.
                         Each chunk then also gets `reference_spans`, where its labeled items sit in raw_text. None leaves the chunk records exactly as before.

    Returns:
        output_path (str) — the file that was written.

    Output record schema:
        chunk_id, page_start, page_end,
        raw_text, breadcrumb, text,
        section_ref_path, section_title_path,
        parent_header_text, parent_context
        (and reference_spans, only when item_references is given and a span was found)
    """
    try:
        from docling.chunking import HybridChunker
    except ImportError as e:
        raise RuntimeError(
            "Docling is not installed or not importable. Run: pip install ."
        ) from e

    doc = ancestry_result.doc
    item_ancestry: dict = ancestry_result.item_ancestry

    if doc is None:
        raise RuntimeError(
            "ancestry_result.doc is None — section_parser.run() must return a live "
            "DoclingDocument for WP-14.2 chunking."
        )

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    log.info("Running HybridChunker on Docling document…")
    t0 = time.time()
    chunker = HybridChunker()
    all_chunks = list(chunker.chunk(doc))
    elapsed_chunk = round(time.time() - t0, 2)
    log.info("HybridChunker produced %d raw chunks in %.2fs", len(all_chunks), elapsed_chunk)

    skip_sections = skip_sections or []
    if skip_sections:
        log.info(
            "Skip-section filtering active: %d configured section(s): %s",
            len(skip_sections),
            ", ".join(repr(s) for s in skip_sections),
        )

    records: list[dict] = []
    toc_filtered = 0
    empty_filtered = 0
    skip_filtered = 0
    skip_examples: list[list[str]] = []
    chunk_id = 0
    seen_table_refs: set = set()

    written: set = set()  # refs of text items already in a kept chunk

    for source_chunk in all_chunks:
        chunk, refs = _own_items(source_chunk, doc, written)
        raw_text = _chunk_raw_text(chunk, doc, seen_table_refs=seen_table_refs)

        # Filter 1: drop ToC chunks (>40% dotted-leader lines)
        if _is_toc_chunk(chunk.text or ""):
            toc_filtered += 1
            log.debug("ToC chunk filtered: %r…", (chunk.text or "")[:60])
            continue

        # Filter 2: drop chunks with no body text (heading-only, empty)
        if not raw_text.strip():
            empty_filtered += 1
            log.debug("Empty-body chunk filtered (heading-only or whitespace)")
            continue

        page_start, page_end = _chunk_page_range(chunk)
        ancestry = _best_ancestry(chunk, item_ancestry)
        section_title_path = ancestry.get("section_title_path") or []

        # Filter 3: skip only when every body item is under a skipped heading.
        # Uses per-item ancestry rather than the single best-ancestry path so that
        # chunks straddling a section boundary (e.g. valid req + first line of
        # Glossary) are kept rather than silently dropped.
        if _should_skip_chunk(chunk, item_ancestry, skip_sections):
            skip_filtered += 1
            if len(skip_examples) < 5:
                skip_examples.append(section_title_path)
            continue

        breadcrumb = _format_breadcrumb(
            section_title_path,
            ancestry.get("parent_header_text"),
        )

        # Compose prompt-facing text: breadcrumb prefix + body
        if breadcrumb:
            text = f"[{breadcrumb}]\n\n{raw_text}"
        else:
            text = raw_text

        written |= refs
        records.append({
            "chunk_id": chunk_id,
            "page_start": page_start,
            "page_end": page_end,
            "raw_text": raw_text,
            "breadcrumb": breadcrumb,
            "text": text,
            "section_ref_path": ancestry.get("section_ref_path") or [],
            "section_title_path": section_title_path,
            "parent_header_text": ancestry.get("parent_header_text"),
            "parent_context": ancestry.get("parent_context"),
        })
        if item_references:
            from pipeline import reference_labels
            spans = reference_labels.spans_for_chunk(chunk, doc, raw_text, item_references)
            if spans:
                records[-1]["reference_spans"] = spans
        chunk_id += 1

    log.info(
        "Structure-aware chunking: %d chunks kept, %d ToC filtered, "
        "%d empty filtered, %d skip-section filtered",
        len(records), toc_filtered, empty_filtered, skip_filtered,
    )
    if skip_filtered and skip_examples:
        log.info(
            "Skip-section examples (first %d of %d skipped): %s",
            len(skip_examples), skip_filtered,
            "; ".join(str(p) for p in skip_examples),
        )

    if records:
        chunk_sizes = [len(r["raw_text"]) for r in records]
        log.info(
            "raw_text sizes — avg %.0f chars, min %d, max %d",
            sum(chunk_sizes) / len(chunk_sizes),
            min(chunk_sizes),
            max(chunk_sizes),
        )
        with_breadcrumb = sum(1 for r in records if r["breadcrumb"])
        log.info(
            "Breadcrumb coverage: %d/%d chunks (%.0f%%)",
            with_breadcrumb, len(records),
            100 * with_breadcrumb / len(records),
        )

    write_jsonl(records, out)
    log.info("Wrote %s (%d records)", out, len(records))
    return str(out)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Chunk a PDF with Docling HybridChunker + ancestry breadcrumbs.",
    )
    parser.add_argument("pdf_path", type=str, help="Path to the input PDF file")
    parser.add_argument(
        "-o", "--output",
        type=str,
        default=None,
        help="Output JSONL file path (default: <stem>_chunks.jsonl alongside input)",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=None,
        help="Output directory (default: same directory as input)",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="Limit Docling conversion to first N pages (testing only)",
    )
    args = parser.parse_args()

    input_path = Path(args.pdf_path).resolve()
    if not input_path.exists():
        log.error("Input file not found: %s", input_path)
        sys.exit(1)
    if input_path.suffix.lower() != ".pdf":
        log.error("Input must be a PDF, got: %s", input_path)
        sys.exit(1)

    out_dir = Path(args.output_dir).resolve() if args.output_dir else input_path.parent
    stem = input_path.stem
    if args.output:
        output_path = Path(args.output).resolve()
    else:
        output_path = out_dir / f"{stem}_chunks.jsonl"

    try:
        from pipeline import section_parser
    except ImportError:
        log.error("section_parser not found — ensure pipeline/ is a package and repo root is on sys.path")
        sys.exit(1)

    try:
        ancestry_result = section_parser.run(
            str(input_path), str(out_dir), max_pages=args.max_pages
        )
    except RuntimeError as e:
        log.error("section_parser failed: %s", e)
        sys.exit(1)

    try:
        run_structure_aware(str(output_path), ancestry_result=ancestry_result)
    except RuntimeError as e:
        log.error("%s", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
