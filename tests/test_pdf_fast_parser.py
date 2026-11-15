"""T9: rag/pdf_fast_parser.py 测试（parse_fast + FastChunk）。"""
from __future__ import annotations

import pytest

from rag.pdf_fast_parser import parse_fast, FastChunk


class TestFastChunk:
    def test_default(self):
        c = FastChunk(text="hello")
        assert c.text == "hello"
        assert c.headings == []
        assert c.heading_levels == []
        assert c.page_no is None
        assert c.page_numbers == []
        assert c.font_size == 0.0
        assert c.is_bold is False

    def test_with_meta(self):
        c = FastChunk(
            text="hello", page_no=1,
            headings=["A", "B"], heading_levels=[1, 2],
        )
        assert c.page_no == 1
        assert c.headings == ["A", "B"]
        assert c.heading_levels == [1, 2]


class TestParseFast:
    def test_empty_pdf(self, tmp_path):
        import fitz
        doc = fitz.open()
        doc.new_page()
        p = tmp_path / "empty.pdf"
        doc.save(str(p))
        doc.close()
        chunks = parse_fast(str(p))
        assert isinstance(chunks, list)

    def test_with_text(self, tmp_path):
        import fitz
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Hello world " * 50)
        p = tmp_path / "text.pdf"
        doc.save(str(p))
        doc.close()
        chunks = parse_fast(str(p))
        assert len(chunks) >= 1
        assert any("Hello" in c.text for c in chunks)