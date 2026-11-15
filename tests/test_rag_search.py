"""T7: rag/service 低风险重构单测。"""
from __future__ import annotations

import pytest

from rag.service.search import SearchService


class TestNormalizeQuery:
    def test_nfkc(self):
        # 全角 ＡＢＣ → 半角 ABC
        assert SearchService._normalize_query("ＡＢＣ") == "ABC"

    def test_empty(self):
        assert SearchService._normalize_query("") == ""
        assert SearchService._normalize_query(None) == ""


class TestTryRecord:
    def test_record_hit_returns_docs(self):
        class FakeSvc(SearchService):
            def __init__(self):
                self._record_search = lambda q, k: [{"chunk_id": "c1"}]
        svc = FakeSvc()
        docs, warn = svc._try_record("q", 5)
        assert docs is not None
        assert warn is None

    def test_record_miss_fallback(self):
        class FakeSvc(SearchService):
            def __init__(self):
                self._record_search = lambda q, k: []
        svc = FakeSvc()
        docs, warn = svc._try_record("q", 5)
        assert docs is None
        assert warn is not None
        assert warn["type"] == "record_empty_fallback"


class TestRewriteQuery:
    def test_disabled_returns_original(self, monkeypatch):
        import backend.config
        monkeypatch.setattr(backend.config, "RAG_QUERY_REWRITE_ENABLED", False, raising=False)
        svc = SearchService.__new__(SearchService)
        assert svc._rewrite_query("原始") == "原始"

    def test_rewriter_raises_returns_original(self, monkeypatch):
        import backend.config
        monkeypatch.setattr(backend.config, "RAG_QUERY_REWRITE_ENABLED", True, raising=False)
        monkeypatch.setattr(backend.config, "RAG_QUERY_REWRITE_TIMEOUT", 1.0, raising=False)

        class BadRewriter:
            def rewrite(self, q):
                raise RuntimeError("boom")
        import sys
        fake_mod = type(sys)("rag.service.query_rewriter")
        fake_mod.get_query_rewriter = lambda: BadRewriter()
        monkeypatch.setitem(sys.modules, "rag.service.query_rewriter", fake_mod)

        svc = SearchService.__new__(SearchService)
        assert svc._rewrite_query("原始") == "原始"

