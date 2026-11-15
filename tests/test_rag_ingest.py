"""T8: rag/service/ingest.py 低风险重构单测。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from rag.service.ingest import IngestService


class TestDetectFileType:
    def test_pdf(self):
        assert IngestService._detect_file_type("a.pdf") == ".pdf"

    def test_txt(self):
        assert IngestService._detect_file_type("a.txt") == ".txt"

    def test_no_ext_defaults_pdf(self):
        assert IngestService._detect_file_type("a") == ".pdf"


class TestAssignResourceIds:
    def test_page_match(self):
        resources = [
            SimpleNamespace(id="r1", page_no=1),
            SimpleNamespace(id="r2", page_no=2),
            SimpleNamespace(id="r3", page_no=None),
        ]
        metadata = [
            {"chunk_id": "c1", "page_numbers": [1]},
            {"chunk_id": "c2", "page_numbers": [2]},
            {"chunk_id": "c3", "page_numbers": []},
        ]
        IngestService._assign_resource_ids(metadata, resources)
        # c1 (页1) → r1 + r3（无页）
        assert "r1" in metadata[0]["resource_ids"]
        assert "r3" in metadata[0]["resource_ids"]
        # c2 (页2) → r2 + r3
        assert "r2" in metadata[1]["resource_ids"]
        # c3 (无页) → 空
        assert metadata[2]["resource_ids"] == []

    def test_no_duplicates(self):
        resources = [SimpleNamespace(id="r1", page_no=1)]
        metadata = [{"chunk_id": "c1", "page_numbers": [1, 1, 1]}]
        IngestService._assign_resource_ids(metadata, resources)
        assert metadata[0]["resource_ids"] == ["r1"]


class TestBuildMetadata:
    def test_basic(self):
        dc = SimpleNamespace(
            text="hello world",
            meta=SimpleNamespace(headings=[], heading_levels=[], page_numbers=[]),
        )
        parser = SimpleNamespace(
            get_enriched_text=lambda dc: dc.text,
        )
        indexed, meta = IngestService._build_metadata(
            [dc], None, parser, "doc1", "test.txt",
        )
        assert len(indexed) == 1
        assert indexed[0] == "hello world"
        assert meta[0]["document_id"] == "doc1"
        assert meta[0]["source_filename"] == "test.txt"

    def test_skip_empty(self):
        dc = SimpleNamespace(
            text="   ",
            meta=SimpleNamespace(headings=[], heading_levels=[], page_numbers=[]),
        )
        parser = SimpleNamespace(
            get_enriched_text=lambda dc: "   ",
        )
        indexed, meta = IngestService._build_metadata(
            [dc], None, parser, "doc1", "test.txt",
        )
        assert len(indexed) == 0