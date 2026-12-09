"""TAI-1111: add_content_blocks writes headings, paragraphs, tables and page breaks in list order."""

import asyncio
import json
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from fastmcp import Client
import pytest

from word_document_server.tools import content_tools

RUN_3_SECTIONS = ("Introduction", "Results", "Next steps")


def _section_blocks(heading: str) -> list:
    return [
        {"type": "heading", "text": heading, "level": 1},
        {"type": "paragraph", "text": f"{heading} p1"},
        {"type": "paragraph", "text": f"{heading} p2"},
    ]


def _body_kinds(path: Path) -> list:
    """'p:<text>' or 'tbl' for every element of the document body, in order."""
    kinds = []
    for element in Document(path).element.body.iterchildren():
        if element.tag == qn("w:p"):
            kinds.append("p:" + "".join(node.text or "" for node in element.iter(qn("w:t"))))
        elif element.tag == qn("w:tbl"):
            kinds.append("tbl")
    return kinds


def test_blocks_are_written_in_list_order(call_word_tool, document_path, read_paragraphs):
    blocks = [block for heading in RUN_3_SECTIONS for block in _section_blocks(heading)]

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=blocks)

    assert not is_error, text
    assert text == f"Added 9 content blocks to {document_path} (3 headings, 6 paragraphs, 0 tables)"
    assert read_paragraphs(document_path) == [
        (style, f"{heading}{suffix}")
        for heading in RUN_3_SECTIONS
        for style, suffix in (("Heading 1", ""), ("Normal", " p1"), ("Normal", " p2"))
    ]


def test_a_heading_block_is_heading_styled_and_a_paragraph_block_is_not(call_word_tool, document_path, read_paragraphs):
    blocks = [
        {"type": "heading", "text": "Budget", "level": 2},
        {"type": "paragraph", "text": "Plain."},
        {"type": "paragraph", "text": "Quoted.", "style": "Quote"},
        {"type": "paragraph", "text": "Unknown style.", "style": "No Such Style"},
    ]

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=blocks)

    assert not is_error, text
    assert "style 'No Such Style' not found, Normal used" in text
    assert read_paragraphs(document_path) == [
        ("Heading 2", "Budget"), ("Normal", "Plain."), ("Quote", "Quoted."), ("Normal", "Unknown style.")]


def test_a_non_paragraph_style_falls_back_to_normal(call_word_tool, document_path, read_paragraphs):
    blocks = [{"type": "paragraph", "text": "Styled as a table.", "style": "Table Grid"}]

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=blocks)

    assert not is_error, text
    assert text.endswith("; style 'Table Grid' not found, Normal used")
    assert read_paragraphs(document_path) == [("Normal", "Styled as a table.")]


def test_a_table_block_sits_between_its_neighbours(call_word_tool, document_path):
    blocks = [
        {"type": "paragraph", "text": "Overview"},
        {"type": "table", "rows": [["Team", "Budget"], ["Marketing", "50000"]]},
        {"type": "heading", "text": "Summary"},
    ]

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=blocks)

    assert not is_error, text
    assert text.endswith("(1 headings, 1 paragraphs, 1 tables)")
    assert _body_kinds(document_path) == ["p:Overview", "tbl", "p:Summary"]
    assert len(Document(document_path).tables[0].columns) == 2


def test_numeric_table_cells_are_written_as_text(call_word_tool, document_path):
    rows = [["Marketing", 50000], ["Engineering", 120000.5], ["Approved", True], ["Owner", None]]

    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(document_path), blocks=[{"type": "table", "rows": rows}])

    assert not is_error, text
    table = Document(document_path).tables[0]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Marketing", "50000"], ["Engineering", "120000.5"], ["Approved", "True"], ["Owner", ""]]


def test_a_numeric_heading_text_is_accepted(call_word_tool, document_path, read_paragraphs):
    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(document_path), blocks=[{"type": "heading", "text": 2027}])

    assert not is_error, text
    assert read_paragraphs(document_path) == [("Heading 1", "2027")]


def test_a_null_level_is_level_one(call_word_tool, document_path, read_paragraphs):
    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(document_path),
        blocks=[{"type": "heading", "text": "Introduction", "level": None}])

    assert not is_error, text
    assert read_paragraphs(document_path) == [("Heading 1", "Introduction")]


def test_an_unknown_block_key_is_refused_and_writes_nothing(call_word_tool, document_path):
    before = document_path.read_bytes()

    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(document_path),
        blocks=[{"type": "paragraph", "text": "Bold text.", "bold": True}])

    assert is_error
    assert "validation error" in text
    assert document_path.read_bytes() == before


def test_a_page_break_block_keeps_its_position(call_word_tool, document_path):
    blocks = [{"type": "paragraph", "text": "Before"}, {"type": "page_break"}, {"type": "paragraph", "text": "After"}]

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=blocks)

    assert not is_error, text
    body = Document(document_path).paragraphs
    assert [paragraph.text for paragraph in body] == ["Before", "", "After"]
    assert body[1]._element.find(f".//{qn('w:br')}").get(qn("w:type")) == "page"


@pytest.mark.parametrize("blocks, problem", [
    ([{"type": "heading", "text": "Fine"}, {"type": "paragraph", "text": "  "}],
     "Invalid content block 1: a paragraph block needs a non-empty text"),
    ([{"type": "heading"}], "Invalid content block 0: a heading block needs a non-empty text"),
    ([{"type": "paragraph", "text": "Fine"}, {"type": "table", "rows": []}],
     "Invalid content block 1: a table block needs at least one row with at least one cell"),
    ([{"type": "table", "rows": [[]]}],
     "Invalid content block 0: a table block needs at least one row with at least one cell"),
    ([{"type": "paragraph", "text": "x"}] * 501, "Invalid content blocks: at most 500 blocks per call, got 501"),
    ([], "Invalid content blocks: at least one block is required"),
    ([{"type": "paragraph", "text": "Fine"}, {"type": "paragraph", "text": "Page\x0cbreak"}],
     "Invalid content block 1: the text holds the control character U+000C, "
     "which a Word document cannot store; remove it"),
    ([{"type": "table", "rows": [["Team", "Null\x00byte"]]}],
     "Invalid content block 0: a table cell holds the control character U+0000, "
     "which a Word document cannot store; remove it"),
    ([{"type": "table", "rows": [["x"] * 64]}], "Invalid content block 0: a table block has at most 63 columns, got 64"),
    ([{"type": "table", "rows": [["x"] * 10] * 600}] * 2,
     "Invalid content blocks: at most 10000 table cells per call, got 12000"),
])
def test_an_invalid_block_writes_nothing(call_word_tool, document_path, blocks, problem):
    before = document_path.read_bytes()

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=blocks)

    assert (is_error, text) == (False, problem)
    assert document_path.read_bytes() == before


@pytest.mark.parametrize("level", [0, 10])
def test_a_heading_level_outside_1_to_9_is_refused_and_writes_nothing(call_word_tool, document_path, level):
    before = document_path.read_bytes()

    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(document_path), blocks=[{"type": "heading", "text": "Intro", "level": level}])

    assert is_error
    assert "validation error" in text
    assert document_path.read_bytes() == before


def test_a_failure_mid_append_leaves_the_document_unchanged(call_word_tool, document_path, monkeypatch):
    append = content_tools._append_content_block
    calls = []

    def fail_on_the_second_block(doc, block):
        calls.append(block)
        if len(calls) == 2:
            raise RuntimeError("disk full")
        return append(doc, block)

    monkeypatch.setattr(content_tools, "_append_content_block", fail_on_the_second_block)
    before = document_path.read_bytes()

    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(document_path), blocks=_section_blocks("Introduction"))

    assert (is_error, text) == (False, "Failed to add content blocks: disk full")
    assert document_path.read_bytes() == before


def test_a_missing_document_is_reported_in_the_classified_shape(call_word_tool, tmp_path):
    missing = tmp_path / "missing.docx"

    is_error, text = call_word_tool(
        "add_content_blocks", filename=str(missing), blocks=[{"type": "paragraph", "text": "x"}])

    assert (is_error, text) == (False, f"Document {missing} does not exist")
    assert not missing.exists()


def test_two_calls_append_in_call_order(call_word_tool, document_path, read_paragraphs):
    first = call_word_tool("add_content_blocks", filename=str(document_path), blocks=_section_blocks("Introduction"))
    second = call_word_tool("add_content_blocks", filename=str(document_path), blocks=_section_blocks("Results"))

    assert not first[0] and not second[0], (first, second)
    assert [text for _, text in read_paragraphs(document_path)] == [
        "Introduction", "Introduction p1", "Introduction p2", "Results", "Results p1", "Results p2"]


def test_add_heading_and_add_table_behave_as_before(call_word_tool, document_path, read_paragraphs):
    heading = call_word_tool("add_heading", filename=str(document_path), text="Intro", level=2, bold=False)
    table = call_word_tool(
        "add_table", filename=str(document_path), rows=2, cols=2, data=[["a", 1, "dropped"], ["b", None]])
    refused = call_word_tool("add_heading", filename=str(document_path), text="Bad", level=10)

    assert heading == (False, f"Heading 'Intro' (level 2) added to {document_path}")
    assert table == (False, f"Table (2x2) added to {document_path}")
    assert refused == (False, "Invalid heading level: 10. Level must be between 1 and 9.")
    doc = Document(document_path)
    assert read_paragraphs(document_path) == [("Heading 2", "Intro")]
    assert doc.paragraphs[0].runs[0].font.bold is False
    assert [[cell.text for cell in row.cells] for row in doc.tables[0].rows] == [["a", "1"], ["b", "None"]]
    assert doc.tables[0].style.name == "Table Grid"


def test_the_tool_is_registered_with_an_inline_item_schema(word_server):
    async def list_tools():
        async with Client(word_server) as client:
            return {tool.name: tool for tool in await client.list_tools()}

    tools = asyncio.run(list_tools())

    schema = tools["add_content_blocks"].inputSchema
    items = schema["properties"]["blocks"]["items"]
    assert schema["required"] == ["filename", "blocks"]
    assert items["properties"]["type"]["enum"] == ["heading", "paragraph", "table", "page_break"]
    assert items["additionalProperties"] is False
    assert "$ref" not in json.dumps(schema)


def test_a_null_optional_field_in_a_block_is_accepted(call_word_tool, document_path, read_paragraphs):
    block = {"type": "paragraph", "text": "Plain.", "level": None, "style": None, "rows": None}

    is_error, text = call_word_tool("add_content_blocks", filename=str(document_path), blocks=[block])

    assert not is_error, text
    assert read_paragraphs(document_path) == [("Normal", "Plain.")]
