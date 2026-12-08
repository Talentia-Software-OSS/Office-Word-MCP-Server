"""TAI-1111: the block replace tools take a list of plain strings and refuse objects."""

from pathlib import Path

from docx import Document
import pytest


@pytest.fixture
def three_section_document(document_path: Path) -> Path:
    doc = Document(document_path)
    for heading in ("Introduction", "Results", "Next steps"):
        doc.add_heading(heading, level=1)
        doc.add_paragraph(f"{heading} p1")
        doc.add_paragraph(f"{heading} p2")
    doc.save(document_path)
    return document_path


@pytest.mark.parametrize("tool, anchor", [
    ("replace_paragraph_block_below_header", {"header_text": "Introduction"}),
    ("replace_block_between_manual_anchors", {"start_anchor_text": "Introduction"}),
])
def test_an_object_item_is_refused_and_writes_nothing(call_word_tool, three_section_document, tool, anchor):
    before = three_section_document.read_bytes()

    is_error, text = call_word_tool(
        tool, filename=str(three_section_document),
        new_paragraphs=[{"text": "P1 real"}, {"text": "P2 real"}], **anchor)

    assert is_error
    assert "validation error" in text
    assert three_section_document.read_bytes() == before


def test_a_list_of_strings_replaces_the_block_in_order(call_word_tool, three_section_document, read_paragraphs):
    path = str(three_section_document)

    inserted = call_word_tool(
        "insert_header_near_text", filename=path, target_text="Next steps", header_title="Risks", position="before")
    replaced = call_word_tool(
        "replace_paragraph_block_below_header", filename=path, header_text="Risks",
        new_paragraphs=["Risk one.", "Risk two."])

    assert not inserted[0] and not replaced[0], (inserted, replaced)
    assert read_paragraphs(three_section_document)[6:] == [
        ("Heading 1", "Risks"), ("Normal", "Risk one."), ("Normal", "Risk two."),
        ("Heading 1", "Next steps"), ("Normal", "Next steps p1"), ("Normal", "Next steps p2")]


def test_without_an_end_anchor_the_block_ends_at_the_next_heading(
        call_word_tool, three_section_document, read_paragraphs):
    is_error, text = call_word_tool(
        "replace_block_between_manual_anchors", filename=str(three_section_document),
        start_anchor_text="Results", new_paragraphs=["New result."],
        end_anchor_text=None, new_paragraph_style=None)

    assert not is_error, text
    assert "removed 2 elements" in text
    assert read_paragraphs(three_section_document)[3:] == [
        ("Heading 1", "Results"), ("Normal", "New result."),
        ("Heading 1", "Next steps"), ("Normal", "Next steps p1"), ("Normal", "Next steps p2")]


def test_the_block_between_two_anchors_is_replaced_in_order(
        call_word_tool, three_section_document, read_paragraphs):
    is_error, text = call_word_tool(
        "replace_block_between_manual_anchors", filename=str(three_section_document),
        start_anchor_text="Introduction", end_anchor_text="Next steps",
        new_paragraphs=["First.", "Second."])

    assert not is_error, text
    assert read_paragraphs(three_section_document) == [
        ("Heading 1", "Introduction"), ("Normal", "First."), ("Normal", "Second."),
        ("Heading 1", "Next steps"), ("Normal", "Next steps p1"), ("Normal", "Next steps p2")]


@pytest.mark.parametrize("anchors", [
    {"start_anchor_text": "Missing"},
    {"start_anchor_text": "Results", "end_anchor_text": "Missing"},
])
def test_a_missing_anchor_writes_nothing(call_word_tool, three_section_document, anchors):
    before = three_section_document.read_bytes()

    _, text = call_word_tool(
        "replace_block_between_manual_anchors", filename=str(three_section_document),
        new_paragraphs=["Unused."], **anchors)

    assert "anchor 'Missing' not found" in text
    assert three_section_document.read_bytes() == before
