"""TAI-1111: the near-text insert tools accept explicit nulls and do not style body text as a heading."""

from pathlib import Path

from docx import Document
import pytest


@pytest.fixture
def document_with_heading(document_path: Path) -> Path:
    doc = Document(document_path)
    doc.add_heading("Introduction", level=1)
    doc.add_paragraph("Opening quote.", style="Quote")
    doc.save(document_path)
    return document_path


def test_null_optionals_are_accepted(call_word_tool, document_with_heading, read_paragraphs):
    path = str(document_with_heading)

    calls = [
        ("insert_line_or_paragraph_near_text", dict(
            target_text="Introduction", line_text="Body text.", position="after",
            line_style=None, target_paragraph_index=None)),
        ("insert_header_near_text", dict(
            target_text=None, header_title="Results", position="after",
            target_paragraph_index=2)),
        ("insert_numbered_list_near_text", dict(
            target_text="Results", list_items=["First", "Second"], position="after",
            target_paragraph_index=None)),
    ]
    results = [call_word_tool(name, filename=path, **arguments) for name, arguments in calls]

    assert [is_error for is_error, _ in results] == [False, False, False], results
    assert [text for _, text in read_paragraphs(document_with_heading)] == [
        "Introduction", "Body text.", "Opening quote.", "Results", "First", "Second"]


def test_an_object_list_item_is_refused(call_word_tool, document_with_heading):
    before = document_with_heading.read_bytes()

    is_error, text = call_word_tool(
        "insert_numbered_list_near_text", filename=str(document_with_heading),
        target_text="Introduction", list_items=[{"text": "First"}])

    assert is_error
    assert "validation error" in text
    assert document_with_heading.read_bytes() == before


def test_text_inserted_after_a_heading_is_not_heading_styled(call_word_tool, document_with_heading, read_paragraphs):
    is_error, text = call_word_tool(
        "insert_line_or_paragraph_near_text", filename=str(document_with_heading),
        target_text="Introduction", line_text="Body text.", position="after")

    assert not is_error, text
    assert read_paragraphs(document_with_heading)[:2] == [("Heading 1", "Introduction"), ("Normal", "Body text.")]


def test_text_inserted_after_a_body_paragraph_keeps_its_style(call_word_tool, document_with_heading, read_paragraphs):
    is_error, text = call_word_tool(
        "insert_line_or_paragraph_near_text", filename=str(document_with_heading),
        target_text="Opening quote.", line_text="Second quote.", position="after")

    assert not is_error, text
    assert read_paragraphs(document_with_heading)[2] == ("Quote", "Second quote.")


def test_an_explicit_line_style_wins(call_word_tool, document_with_heading, read_paragraphs):
    is_error, text = call_word_tool(
        "insert_line_or_paragraph_near_text", filename=str(document_with_heading),
        target_text="Introduction", line_text="Background", position="after", line_style="Heading 2")

    assert not is_error, text
    assert read_paragraphs(document_with_heading)[1] == ("Heading 2", "Background")


def test_the_result_names_the_style(call_word_tool, document_with_heading):
    _, text = call_word_tool(
        "insert_line_or_paragraph_near_text", filename=str(document_with_heading),
        target_text="Introduction", line_text="Body text.", position="after")

    assert text.startswith("Line/paragraph inserted after ")
    assert text.endswith(" with style 'Normal'.")


@pytest.mark.parametrize("tool, argument", [
    ("insert_line_or_paragraph_near_text", "line_text"),
    ("insert_header_near_text", "header_title"),
])
@pytest.mark.parametrize("value", [None, "   "])
def test_a_null_or_blank_text_is_refused_and_writes_nothing(call_word_tool, document_with_heading, tool, argument, value):
    before = document_with_heading.read_bytes()

    is_error, text = call_word_tool(
        tool, filename=str(document_with_heading), target_text="Introduction", position="after", **{argument: value})

    assert (is_error, text) == (False, f"Invalid {argument}: a non-empty text is required")
    assert document_with_heading.read_bytes() == before


def test_text_inserted_after_the_title_is_not_title_styled(call_word_tool, document_path, read_paragraphs):
    doc = Document(document_path)
    doc.add_heading("My Title", level=0)
    doc.save(document_path)

    is_error, text = call_word_tool(
        "insert_line_or_paragraph_near_text", filename=str(document_path),
        target_text="My Title", line_text="After the title.", position="after")

    assert not is_error, text
    assert read_paragraphs(document_path) == [("Title", "My Title"), ("Normal", "After the title.")]


def test_text_inserted_after_the_subtitle_is_not_subtitle_styled(call_word_tool, document_path, read_paragraphs):
    doc = Document(document_path)
    doc.add_paragraph("My Subtitle", style="Subtitle")
    doc.save(document_path)

    is_error, text = call_word_tool(
        "insert_line_or_paragraph_near_text", filename=str(document_path),
        target_text="My Subtitle", line_text="After the subtitle.", position="after")

    assert not is_error, text
    assert read_paragraphs(document_path) == [("Subtitle", "My Subtitle"), ("Normal", "After the subtitle.")]
