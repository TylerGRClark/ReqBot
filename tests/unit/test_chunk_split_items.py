"""A paragraph too long for one chunk is written once, whole, and the paragraphs HybridChunker merged with its tail are kept, with their numbers."""
from docling_core.types.doc import DoclingDocument
from docling_core.types.doc.document import DocItem

from pipeline.chunk_text import _chunk_raw_text, _own_items


class _Meta:
    def __init__(self, items):
        self.doc_items = items


class _Chunk:
    def __init__(self, items, text):
        self.meta = _Meta(items)
        self.text = text


def _generic(item):
    return DocItem(self_ref=item.self_ref, label=item.label)


def _doc():
    doc = DoclingDocument(name="d")
    group = doc.add_list_group()
    long = doc.add_list_item("The program office shall keep a long record.", marker="3.5.", parent=group)
    after = doc.add_list_item("Products must be certified.", marker="3.5.1.", parent=group)
    return doc, long, after


def test_tail_merged_with_next_paragraph_keeps_the_next_one_and_does_not_repeat():
    doc, long, after = _doc()
    written: set = set()
    out = []
    for chunk in (_Chunk([long], "The program office shall"), _Chunk([_generic(long), _generic(after)], "long record.\n- 3.5.1. Products must be certified.")):
        view, refs = _own_items(chunk, doc, written)
        out.append(_chunk_raw_text(view, doc))
        written |= refs
    assert "keep a long record" in out[0]
    assert "keep a long record" not in out[1]
    assert "3.5.1." in out[1] and "Products must be certified." in out[1]


def test_chunk_holding_only_an_already_written_paragraph_is_empty():
    doc, long, _ = _doc()
    view, _refs = _own_items(_Chunk([_generic(long)], "long record."), doc, {long.self_ref})
    assert _chunk_raw_text(view, doc) == ""


def test_without_a_document_the_chunk_is_left_alone():
    chunk = _Chunk([], "as written")
    assert _own_items(chunk, None, set())[0] is chunk
