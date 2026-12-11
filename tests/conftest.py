"""Shared fixtures: the registered Word tools, called in memory through fastmcp.Client."""

import asyncio
from pathlib import Path
from typing import Any, Callable, List, Tuple

from docx import Document
from fastmcp import Client
from fastmcp.server import FastMCP
import pytest

from word_document_server import main

ToolCall = Callable[..., Tuple[bool, str]]


@pytest.fixture(scope="session")
def word_server() -> FastMCP:
    """The Word MCP server with every tool registered, as the gateway starts it."""
    main.register_tools()
    return main.mcp


@pytest.fixture
def call_word_tool(word_server: FastMCP) -> ToolCall:
    """Call a tool through the MCP protocol: arguments are validated against the tool schema."""

    def call(name: str, **arguments: Any) -> Tuple[bool, str]:
        async def run():
            async with Client(word_server) as client:
                return await client.call_tool(name, arguments, raise_on_error=False)

        result = asyncio.run(run())
        return result.is_error, result.content[0].text

    return call


@pytest.fixture
def document_path(tmp_path: Path) -> Path:
    """An empty Word document."""
    path = tmp_path / "report.docx"
    Document().save(path)
    return path


@pytest.fixture
def read_paragraphs() -> Callable[[Path], List[Tuple[str, str]]]:
    """Read the (style, text) of every body paragraph, in document order."""

    def read(path: Path) -> List[Tuple[str, str]]:
        return [(paragraph.style.name, paragraph.text) for paragraph in Document(path).paragraphs]

    return read
