"""
Content tools for Word Document Server.

These tools add various types of content to Word documents,
including headings, paragraphs, tables, images, and page breaks.
"""
import os
import re
from typing import List, Literal, Optional, Dict, Any, Union
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from pydantic import BaseModel, ConfigDict, Field

from word_document_server.utils.file_utils import check_file_writeable, ensure_docx_extension
from word_document_server.utils.document_utils import find_and_replace_text, insert_header_near_text, insert_numbered_list_near_text, insert_line_or_paragraph_near_text, replace_paragraph_block_below_header, replace_block_between_manual_anchors
from word_document_server.core.styles import ensure_heading_style, ensure_table_style
# sanitize_document_name removed — path scrubbing handled centrally by agent-service

MAX_CONTENT_BLOCKS = 500
MAX_TABLE_COLUMNS = 63
MAX_TABLE_CELLS_PER_CALL = 10000

# Characters lxml refuses in a text node: C0 controls other than tab, newline and carriage return,
# lone surrogates and the two noncharacters.
_XML_ILLEGAL_CHARACTER = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

TableCell = Union[str, int, float, bool, None]


class ContentBlock(BaseModel):
    """One block of a document, written by add_content_blocks in list order.

    level applies to headings, style to paragraphs and rows to tables; a key that
    does not apply to the block's type is ignored.
    """

    model_config = ConfigDict(extra="forbid", coerce_numbers_to_str=True)

    type: Literal["heading", "paragraph", "table", "page_break"]
    text: Optional[str] = None
    level: Optional[int] = Field(default=None, ge=1, le=9)
    style: Optional[str] = None
    rows: Optional[List[List[TableCell]]] = None


def _append_heading(doc, text: str, level: int):
    """Append a heading; fall back to bold Normal text when the heading style cannot be used."""
    try:
        return doc.add_heading(text, level=level)
    except Exception:
        heading = doc.add_paragraph(text)
        heading.style = doc.styles['Normal']
        if heading.runs:
            run = heading.runs[0]
            run.bold = True
            run.font.size = Pt({1: 16, 2: 14}.get(level, 12))
        return heading


def _append_paragraph(doc, text: str, style: Optional[str]) -> Optional[str]:
    """Append a paragraph. Returns the requested style name when it does not exist (Normal is used)."""
    paragraph = doc.add_paragraph(text)
    if not style:
        return None
    try:
        paragraph.style = style
        return None
    except (KeyError, ValueError):
        paragraph.style = doc.styles['Normal']
        return style


def _append_table(doc, rows: int, cols: int, data: Optional[List[List[Any]]]):
    """Append a rows x cols grid table and fill it with str() of data, cut to the grid."""
    table = doc.add_table(rows=rows, cols=cols)
    try:
        table.style = 'Table Grid'
    except KeyError:
        pass
    for row, row_data in zip(table.rows, data or []):
        for cell, cell_value in zip(row.cells, row_data):
            cell.text = str(cell_value)
    return table


def _table_shape_problem(rows: List[List[TableCell]]) -> Optional[str]:
    """Why a table block's rows cannot form a table, or None when they can."""
    if not any(rows):
        return "a table block needs at least one row with at least one cell"
    columns = max(len(row) for row in rows)
    if columns > MAX_TABLE_COLUMNS:
        return f"a table block has at most {MAX_TABLE_COLUMNS} columns, got {columns}"
    return None


def _written_texts(block: ContentBlock) -> List[str]:
    """The texts a block writes into the document."""
    if block.type == "table":
        return [str(cell) for row in block.rows for cell in row if cell is not None]
    if block.type == "page_break":
        return []
    return [block.text]


def _illegal_character_problem(block: ContentBlock) -> Optional[str]:
    """Why a block's text cannot be stored in a Word document, or None when it can."""
    where = "a table cell" if block.type == "table" else "the text"
    for text in _written_texts(block):
        match = _XML_ILLEGAL_CHARACTER.search(text)
        if match:
            return (f"{where} holds the control character U+{ord(match.group()):04X}, "
                    "which a Word document cannot store; remove it")
    return None


def _content_block_problem(block: ContentBlock) -> Optional[str]:
    """Why a block cannot be written, or None when it can."""
    if block.type in ("heading", "paragraph") and not (block.text or "").strip():
        return f"a {block.type} block needs a non-empty text"
    if block.type == "table":
        problem = _table_shape_problem(block.rows or [])
        if problem:
            return problem
    return _illegal_character_problem(block)


def _table_cell_count(blocks: List[ContentBlock]) -> int:
    """Grid cells the table blocks create: rows times the widest row, per table."""
    return sum(len(block.rows) * max(len(row) for row in block.rows) for block in blocks if block.type == "table")


def _validate_content_blocks(blocks: List[ContentBlock]) -> Optional[str]:
    """The first problem of the block list, in the shape the gateway classifies, or None."""
    if not blocks:
        return "Invalid content blocks: at least one block is required"
    if len(blocks) > MAX_CONTENT_BLOCKS:
        return f"Invalid content blocks: at most {MAX_CONTENT_BLOCKS} blocks per call, got {len(blocks)}"
    for index, block in enumerate(blocks):
        problem = _content_block_problem(block)
        if problem:
            return f"Invalid content block {index}: {problem}"
    cells = _table_cell_count(blocks)
    if cells > MAX_TABLE_CELLS_PER_CALL:
        return f"Invalid content blocks: at most {MAX_TABLE_CELLS_PER_CALL} table cells per call, got {cells}"
    return None


def _append_content_block(doc, block: ContentBlock) -> Optional[str]:
    """Append one validated block. Returns a paragraph style name that was not found."""
    if block.type == "heading":
        _append_heading(doc, block.text, block.level or 1)
    elif block.type == "paragraph":
        return _append_paragraph(doc, block.text, block.style)
    elif block.type == "table":
        data = [["" if cell is None else cell for cell in row] for row in block.rows]
        _append_table(doc, len(data), max(len(row) for row in data), data)
    else:
        doc.add_page_break()
    return None


def _content_blocks_summary(filename: str, blocks: List[ContentBlock], missing_styles: List[str]) -> str:
    counts = {kind: sum(1 for block in blocks if block.type == kind) for kind in ("heading", "paragraph", "table")}
    summary = (f"Added {len(blocks)} content blocks to {filename} ({counts['heading']} headings, "
               f"{counts['paragraph']} paragraphs, {counts['table']} tables)")
    if missing_styles:
        names = ", ".join(f"'{name}'" for name in dict.fromkeys(missing_styles))
        summary += f"; style {names} not found, Normal used"
    return summary


async def add_content_blocks(filename: str, blocks: List[ContentBlock]) -> str:
    """Append headings, paragraphs, tables and page breaks at the end of a document, in list order.

    Every block is validated first; nothing is written when one is invalid. The
    document is opened once and saved once.

    Args:
        filename: Path to the Word document
        blocks: The blocks, top to bottom
    """
    filename = ensure_docx_extension(filename)

    problem = _validate_content_blocks(blocks)
    if problem:
        return problem

    if not os.path.exists(filename):
        return f"Document {filename} does not exist"

    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        return f"Cannot modify document: {error_message}. Consider creating a copy first or creating a new document."

    try:
        doc = Document(filename)
        ensure_heading_style(doc)
        missing_styles = []
        for block in blocks:
            missing_style = _append_content_block(doc, block)
            if missing_style:
                missing_styles.append(missing_style)
        doc.save(filename)
    except Exception as e:
        return f"Failed to add content blocks: {str(e)}"
    return _content_blocks_summary(filename, blocks, missing_styles)


async def add_heading(filename: str, text: str, level: int = 1,
                      font_name: Optional[str] = None, font_size: Optional[int] = None,
                      bold: Optional[bool] = None, italic: Optional[bool] = None,
                      border_bottom: bool = False) -> str:
    """Add a heading to a Word document with optional formatting.

    Args:
        filename: Path to the Word document
        text: Heading text
        level: Heading level (1-9, where 1 is the highest level)
        font_name: Font family (e.g., 'Helvetica')
        font_size: Font size in points (e.g., 14)
        bold: True/False for bold text
        italic: True/False for italic text
        border_bottom: True to add bottom border (for section headers)
    """
    filename = ensure_docx_extension(filename)

    # Ensure level is converted to integer
    try:
        level = int(level)
    except (ValueError, TypeError):
        return "Invalid parameter: level must be an integer between 1 and 9"

    # Validate level range
    if level < 1 or level > 9:
        return f"Invalid heading level: {level}. Level must be between 1 and 9."

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        # Suggest creating a copy
        return f"Cannot modify document: {error_message}. Consider creating a copy first or creating a new document."

    try:
        doc = Document(filename)

        # Ensure heading styles exist
        ensure_heading_style(doc)

        heading = _append_heading(doc, text, level)

        # Apply formatting to all runs in the heading
        if any([font_name, font_size, bold is not None, italic is not None]):
            for run in heading.runs:
                if font_name:
                    run.font.name = font_name
                if font_size:
                    run.font.size = Pt(font_size)
                if bold is not None:
                    run.font.bold = bold
                if italic is not None:
                    run.font.italic = italic

        # Add bottom border if requested
        if border_bottom:
            from docx.oxml import OxmlElement
            from docx.oxml.ns import qn

            pPr = heading._element.get_or_add_pPr()
            pBdr = OxmlElement('w:pBdr')

            bottom = OxmlElement('w:bottom')
            bottom.set(qn('w:val'), 'single')
            bottom.set(qn('w:sz'), '4')  # 0.5pt border
            bottom.set(qn('w:space'), '0')
            bottom.set(qn('w:color'), '000000')

            pBdr.append(bottom)
            pPr.append(pBdr)

        doc.save(filename)
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Heading '{text}' (level {level}) added to {filename}"
    except Exception as e:
        return f"Failed to add heading: {str(e)}"


async def add_paragraph(filename: str, text: str, style: Optional[str] = None,
                        font_name: Optional[str] = None, font_size: Optional[int] = None,
                        bold: Optional[bool] = None, italic: Optional[bool] = None,
                        color: Optional[str] = None) -> str:
    """Add a paragraph to a Word document with optional formatting.

    Args:
        filename: Path to the Word document
        text: Paragraph text
        style: Optional paragraph style name
        font_name: Font family (e.g., 'Helvetica', 'Times New Roman')
        font_size: Font size in points (e.g., 14, 36)
        bold: True/False for bold text
        italic: True/False for italic text
        color: RGB color as hex string (e.g., '000000' for black)
    """
    filename = ensure_docx_extension(filename)

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        # Suggest creating a copy
        return f"Cannot modify document: {error_message}. Consider creating a copy first or creating a new document."

    try:
        doc = Document(filename)
        paragraph = doc.add_paragraph(text)

        if style:
            try:
                paragraph.style = style
            except KeyError:
                # Style doesn't exist, use normal and report it
                paragraph.style = doc.styles['Normal']
                doc.save(filename)
                # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
                return f"Style '{style}' not found, paragraph added with default style to {filename}"

        # Apply formatting to all runs in the paragraph
        if any([font_name, font_size, bold is not None, italic is not None, color]):
            for run in paragraph.runs:
                if font_name:
                    run.font.name = font_name
                if font_size:
                    run.font.size = Pt(font_size)
                if bold is not None:
                    run.font.bold = bold
                if italic is not None:
                    run.font.italic = italic
                if color:
                    # Remove any '#' prefix if present
                    color_hex = color.lstrip('#')
                    run.font.color.rgb = RGBColor.from_string(color_hex)

        doc.save(filename)
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Paragraph added to {filename}"
    except Exception as e:
        return f"Failed to add paragraph: {str(e)}"


async def add_table(filename: str, rows: int, cols: int, data: Optional[List[List[str]]] = None) -> str:
    """Add a table to a Word document.

    Args:
        filename: Path to the Word document
        rows: Number of rows in the table
        cols: Number of columns in the table
        data: Optional 2D array of data to fill the table
    """
    filename = ensure_docx_extension(filename)

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        # Suggest creating a copy
        return f"Cannot modify document: {error_message}. Consider creating a copy first or creating a new document."

    try:
        doc = Document(filename)
        _append_table(doc, rows, cols, data)
        doc.save(filename)
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Table ({rows}x{cols}) added to {filename}"
    except Exception as e:
        return f"Failed to add table: {str(e)}"


async def add_picture(filename: str, image_path: str, width: Optional[float] = None) -> str:
    """Add an image to a Word document.

    Args:
        filename: Path to the Word document
        image_path: Path to the image file
        width: Optional width in inches (proportional scaling)
    """
    filename = ensure_docx_extension(filename)

    # Validate document existence
    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Get absolute paths for better diagnostics
    abs_filename = os.path.abspath(filename)
    abs_image_path = os.path.abspath(image_path)

    # Validate image existence with improved error message
    if not os.path.exists(abs_image_path):
        return f"Image file not found: {abs_image_path}"

    # Check image file size
    try:
        image_size = os.path.getsize(abs_image_path) / 1024  # Size in KB
        if image_size <= 0:
            return f"Image file appears to be empty: {abs_image_path} (0 KB)"
    except Exception as size_error:
        return f"Error checking image file: {str(size_error)}"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(abs_filename)
    if not is_writeable:
        return f"Cannot modify document: {error_message}. Consider creating a copy first or creating a new document."

    try:
        doc = Document(abs_filename)
        # Additional diagnostic info
        diagnostic = f"Attempting to add image ({abs_image_path}, {image_size:.2f} KB) to document ({abs_filename})"

        try:
            if width:
                doc.add_picture(abs_image_path, width=Inches(width))
            else:
                doc.add_picture(abs_image_path)
            doc.save(abs_filename)
            # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
            return f"Picture {image_path} added to {filename}"
        except Exception as inner_error:
            # More detailed error for the specific operation
            error_type = type(inner_error).__name__
            error_msg = str(inner_error)
            return f"Failed to add picture: {error_type} - {error_msg or 'No error details available'}\nDiagnostic info: {diagnostic}"
    except Exception as outer_error:
        # Fallback error handling
        error_type = type(outer_error).__name__
        error_msg = str(outer_error)
        return f"Document processing error: {error_type} - {error_msg or 'No error details available'}"


async def add_page_break(filename: str) -> str:
    """Add a page break to the document.

    Args:
        filename: Path to the Word document
    """
    filename = ensure_docx_extension(filename)

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        return f"Cannot modify document: {error_message}. Consider creating a copy first."

    try:
        doc = Document(filename)
        doc.add_page_break()
        doc.save(filename)
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Page break added to {filename}."
    except Exception as e:
        return f"Failed to add page break: {str(e)}"


async def add_table_of_contents(filename: str, title: str = "Table of Contents", max_level: int = 3) -> str:
    """Add a table of contents to a Word document based on heading styles.

    Args:
        filename: Path to the Word document
        title: Optional title for the table of contents
        max_level: Maximum heading level to include (1-9)
    """
    filename = ensure_docx_extension(filename)

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        return f"Cannot modify document: {error_message}. Consider creating a copy first."

    try:
        # Ensure max_level is within valid range
        max_level = max(1, min(max_level, 9))

        doc = Document(filename)

        # Collect headings and their positions
        headings = []
        for i, paragraph in enumerate(doc.paragraphs):
            # Check if paragraph style is a heading
            if paragraph.style and paragraph.style.name.startswith('Heading '):
                try:
                    # Extract heading level from style name
                    level = int(paragraph.style.name.split(' ')[1])
                    if level <= max_level:
                        headings.append({
                            'level': level,
                            'text': paragraph.text,
                            'position': i
                        })
                except (ValueError, IndexError):
                    # Skip if heading level can't be determined
                    pass

        if not headings:
            # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
            return f"No headings found in document {filename}. Table of contents not created."

        # Create a new document with the TOC
        toc_doc = Document()

        # Add title
        if title:
            toc_doc.add_heading(title, level=1)

        # Add TOC entries
        for heading in headings:
            # Indent based on level (using tab characters)
            indent = '    ' * (heading['level'] - 1)
            toc_doc.add_paragraph(f"{indent}{heading['text']}")

        # Add page break
        toc_doc.add_page_break()

        # Get content from original document
        for paragraph in doc.paragraphs:
            p = toc_doc.add_paragraph(paragraph.text)
            # Copy style if possible
            try:
                if paragraph.style:
                    p.style = paragraph.style.name
            except:
                pass

        # Copy tables
        for table in doc.tables:
            # Create a new table with the same dimensions
            new_table = toc_doc.add_table(rows=len(table.rows), cols=len(table.columns))
            # Copy cell contents
            for i, row in enumerate(table.rows):
                for j, cell in enumerate(row.cells):
                    for paragraph in cell.paragraphs:
                        new_table.cell(i, j).text = paragraph.text

        # Save the new document with TOC
        toc_doc.save(filename)

        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Table of contents with {len(headings)} entries added to {filename}"
    except Exception as e:
        return f"Failed to add table of contents: {str(e)}"


async def delete_paragraph(filename: str, paragraph_index: int) -> str:
    """Delete a paragraph from a document.

    Args:
        filename: Path to the Word document
        paragraph_index: Index of the paragraph to delete (0-based)
    """
    filename = ensure_docx_extension(filename)

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        return f"Cannot modify document: {error_message}. Consider creating a copy first."

    try:
        doc = Document(filename)

        # Validate paragraph index
        if paragraph_index < 0 or paragraph_index >= len(doc.paragraphs):
            return f"Invalid paragraph index. Document has {len(doc.paragraphs)} paragraphs (0-{len(doc.paragraphs)-1})."

        # Delete the paragraph (by removing its content and setting it empty)
        # Note: python-docx doesn't support true paragraph deletion, this is a workaround
        paragraph = doc.paragraphs[paragraph_index]
        p = paragraph._p
        p.getparent().remove(p)

        doc.save(filename)
        return f"Paragraph at index {paragraph_index} deleted successfully."
    except Exception as e:
        return f"Failed to delete paragraph: {str(e)}"


async def search_and_replace(filename: str, find_text: str, replace_text: str) -> str:
    """Search for text and replace all occurrences.

    Args:
        filename: Path to the Word document
        find_text: Text to search for
        replace_text: Text to replace with
    """
    filename = ensure_docx_extension(filename)

    if not os.path.exists(filename):
        # sanitize_document_name removed — agent-service sanitizer handles path scrubbing
        return f"Document {filename} does not exist"

    # Check if file is writeable
    is_writeable, error_message = check_file_writeable(filename)
    if not is_writeable:
        return f"Cannot modify document: {error_message}. Consider creating a copy first."

    try:
        doc = Document(filename)

        # Perform find and replace
        count = find_and_replace_text(doc, find_text, replace_text)

        if count > 0:
            doc.save(filename)
            return f"Replaced {count} occurrence(s) of '{find_text}' with '{replace_text}'."
        else:
            return f"No occurrences of '{find_text}' found."
    except Exception as e:
        return f"Failed to search and replace: {str(e)}"

def _blank_text_problem(argument_name: str, text: Optional[str]) -> Optional[str]:
    """The classified failure for a missing or blank text argument, or None when it has text."""
    if text is None or not str(text).strip():
        return f"Invalid {argument_name}: a non-empty text is required"
    return None


async def insert_header_near_text_tool(filename: str, target_text: str = None, header_title: str = "", position: str = 'after', header_style: str = 'Heading 1', target_paragraph_index: int = None) -> str:
    """Insert a header (with specified style) before or after the target paragraph. Specify by text or paragraph index."""
    problem = _blank_text_problem("header_title", header_title)
    if problem:
        return problem
    filename = ensure_docx_extension(filename)
    return insert_header_near_text(filename, target_text, header_title, position, header_style, target_paragraph_index)

async def insert_numbered_list_near_text_tool(filename: str, target_text: str = None, list_items: list = None, position: str = 'after', target_paragraph_index: int = None, bullet_type: str = 'bullet') -> str:
    """Insert a bulleted or numbered list before or after the target paragraph. Specify by text or paragraph index."""
    filename = ensure_docx_extension(filename)
    return insert_numbered_list_near_text(filename, target_text, list_items, position, target_paragraph_index, bullet_type)

async def insert_line_or_paragraph_near_text_tool(filename: str, target_text: str = None, line_text: str = "", position: str = 'after', line_style: str = None, target_paragraph_index: int = None) -> str:
    """Insert a new line or paragraph (with specified or matched style) before or after the target paragraph. Specify by text or paragraph index."""
    problem = _blank_text_problem("line_text", line_text)
    if problem:
        return problem
    filename = ensure_docx_extension(filename)
    return insert_line_or_paragraph_near_text(filename, target_text, line_text, position, line_style, target_paragraph_index)

async def replace_paragraph_block_below_header_tool(filename: str, header_text: str, new_paragraphs: list, detect_block_end_fn=None) -> str:
    """Reemplaza el bloque de párrafos debajo de un encabezado, evitando modificar TOC."""
    filename = ensure_docx_extension(filename)
    return replace_paragraph_block_below_header(filename, header_text, new_paragraphs, detect_block_end_fn)

async def replace_block_between_manual_anchors_tool(filename: str, start_anchor_text: str, new_paragraphs: list, end_anchor_text: str = None, match_fn=None, new_paragraph_style: str = None) -> str:
    """Replace all content between start_anchor_text and end_anchor_text (or next logical header if not provided)."""
    filename = ensure_docx_extension(filename)
    return replace_block_between_manual_anchors(filename, start_anchor_text, new_paragraphs, end_anchor_text, match_fn, new_paragraph_style)
