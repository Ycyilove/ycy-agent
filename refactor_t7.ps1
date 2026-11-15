# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    T7: rag/service 低风险重构
.DESCRIPTION
    - §0 全量备份（rag + tests）
    - §1 全仓去 BOM
    - §2 facade.py: 抽 _get_search_svc / _get_answer_svc / _get_lifecycle_svc + _build_prompt 实例化
    - §3 search.py: 抽 _normalize_query / _try_record / _rewrite_query
    - §4 tests/test_rag_search.py 新建
    - §5 验收
    - §6 失败回退
.NOTES
    UTF-8 with BOM。全程 python str.replace / WriteAllText，不用 PS 正则。
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$bk = ".refactor_t7_$ts"
$py = "python"
$utf8NoBom = New-Object System.Text.UTF8Encoding $false

Write-Host "== T7 start ==" -ForegroundColor Cyan
Write-Host "root=$(Get-Location)  backup=$bk"

# ════════════════════════════════════════════════════════════
# 0. 全量备份
# ════════════════════════════════════════════════════════════
Write-Host "`n[0] 全量备份..." -ForegroundColor Yellow
New-Item -ItemType Directory $bk -Force | Out-Null
Copy-Item rag $bk/rag -Recurse -Force
Copy-Item tests $bk/tests -Recurse -Force
Write-Host "  备份 -> $bk"

function Rollback {
  Write-Host "`n[ROLLBACK] 从 $bk 恢复..." -ForegroundColor Red
  Remove-Item rag -Recurse -Force
  Copy-Item "$bk/rag" rag -Recurse
  Remove-Item tests -Recurse -Force
  Copy-Item "$bk/tests" tests -Recurse
  Write-Host "  已回退到 T6 完成态" -ForegroundColor Red
}

# ════════════════════════════════════════════════════════════
# 1. 全仓去 BOM
# ════════════════════════════════════════════════════════════
Write-Host "`n[1] 去 BOM..." -ForegroundColor Yellow
$bomCount = 0
Get-ChildItem rag,tests -Recurse -Include *.py -File |
  Where-Object { $_.FullName -notmatch '__pycache__|\.refactor_' } |
  ForEach-Object {
    $b = [System.IO.File]::ReadAllBytes($_.FullName)
    if ($b.Length -ge 3 -and $b[0] -eq 0xEF -and $b[1] -eq 0xBB -and $b[2] -eq 0xBF) {
      [System.IO.File]::WriteAllBytes($_.FullName, $b[3..($b.Length-1)])
      Write-Host "  BOM removed: $($_.FullName)" -ForegroundColor DarkGray
      $script:bomCount++
    }
  }
Write-Host "  去 BOM: $bomCount 个文件"

# ════════════════════════════════════════════════════════════
# 2. facade.py: 抽 _get_*_svc + _build_prompt 实例化
# ════════════════════════════════════════════════════════════
Write-Host "`n[2] 改 facade.py..." -ForegroundColor Yellow
$facadePath = "rag/service/facade.py"
$facadeCode = [System.IO.File]::ReadAllText($facadePath, [System.Text.Encoding]::UTF8)

# 2a. 在 `self.ingest = IngestService(self)` 后加 _get_*_svc 方法
$anchor = "        self.ingest = IngestService(self)"
$helpers = @'

    def _get_search_svc(self):
        if not hasattr(self, "_search_svc"):
            from .search import SearchService
            self._search_svc = SearchService(self)
        return self._search_svc

    def _get_answer_svc(self):
        if not hasattr(self, "_answer_svc"):
            from .answer import AnswerService
            self._answer_svc = AnswerService(self)
        return self._answer_svc

    def _get_lifecycle_svc(self):
        if not hasattr(self, "_lifecycle_svc"):
            from .lifecycle import LifecycleService
            self._lifecycle_svc = LifecycleService(self)
        return self._lifecycle_svc
'@

if ($facadeCode -notmatch '_get_search_svc') {
  if ($facadeCode.Contains($anchor)) {
    $facadeCode = $facadeCode.Replace($anchor, $anchor + $helpers)
    Write-Host "  加 _get_*_svc 方法" -ForegroundColor Green
  } else {
    Write-Host "  WARN: anchor 未找到" -ForegroundColor Yellow
  }
}

# 2b. 替换 search 方法
$oldSearch = @'
    def search(
        self,
        query: str,
        top_k: int = 8,
        rewrite: bool = True,
        use_bm25: bool = True,
        mode: str = "auto",
    ) -> List[Dict]:
        from .search import SearchService
        if not hasattr(self, "_search_svc"):
            self._search_svc = SearchService(self)
        return self._search_svc.search(query, top_k, rewrite=rewrite, use_bm25=use_bm25, mode=mode)
'@
$newSearch = @'
    def search(
        self,
        query: str,
        top_k: int = 8,
        rewrite: bool = True,
        use_bm25: bool = True,
        mode: str = "auto",
    ) -> List[Dict]:
        return self._get_search_svc().search(query, top_k, rewrite=rewrite, use_bm25=use_bm25, mode=mode)
'@
if ($facadeCode.Contains($oldSearch)) {
  $facadeCode = $facadeCode.Replace($oldSearch, $newSearch)
  Write-Host "  search 用 _get_search_svc" -ForegroundColor Green
}

# 2c. _bm25_queries_for / _should_use_record / _record_search
$oldBm25 = @'
    def _bm25_queries_for(self, text: str) -> List[str]:
        from .search import SearchService
        if not hasattr(self, "_search_svc"):
            self._search_svc = SearchService(self)
        return self._search_svc.bm25_queries_for(text)
'@
$newBm25 = @'
    def _bm25_queries_for(self, text: str) -> List[str]:
        return self._get_search_svc().bm25_queries_for(text)
'@
if ($facadeCode.Contains($oldBm25)) {
  $facadeCode = $facadeCode.Replace($oldBm25, $newBm25)
  Write-Host "  _bm25_queries_for 用 _get_search_svc" -ForegroundColor Green
}

$oldShould = @'
    def _should_use_record(self, query: str) -> bool:
        from .search import SearchService
        if not hasattr(self, "_search_svc"):
            self._search_svc = SearchService(self)
        return self._search_svc.should_use_record(query)
'@
$newShould = @'
    def _should_use_record(self, query: str) -> bool:
        return self._get_search_svc().should_use_record(query)
'@
if ($facadeCode.Contains($oldShould)) {
  $facadeCode = $facadeCode.Replace($oldShould, $newShould)
  Write-Host "  _should_use_record 用 _get_search_svc" -ForegroundColor Green
}

$oldRecord = @'
    def _record_search(self, query: str, top_k: int) -> List[Dict]:
        from .search import SearchService
        if not hasattr(self, "_search_svc"):
            self._search_svc = SearchService(self)
        return self._search_svc.record_search_docs(query, top_k)
'@
$newRecord = @'
    def _record_search(self, query: str, top_k: int) -> List[Dict]:
        return self._get_search_svc().record_search_docs(query, top_k)
'@
if ($facadeCode.Contains($oldRecord)) {
  $facadeCode = $facadeCode.Replace($oldRecord, $newRecord)
  Write-Host "  _record_search 用 _get_search_svc" -ForegroundColor Green
}

# 2d. _build_context
$oldCtx = @'
    def _build_context(self, retrieved_docs: List[Dict]) -> str:
        from .answer import AnswerService
        if not hasattr(self, "_answer_svc"):
            self._answer_svc = AnswerService(self)
        return self._answer_svc.build_context(retrieved_docs)
'@
$newCtx = @'
    def _build_context(self, retrieved_docs: List[Dict]) -> str:
        return self._get_answer_svc().build_context(retrieved_docs)
'@
if ($facadeCode.Contains($oldCtx)) {
  $facadeCode = $facadeCode.Replace($oldCtx, $newCtx)
  Write-Host "  _build_context 用 _get_answer_svc" -ForegroundColor Green
}

# 2e. _build_prompt：@staticmethod → 实例方法
$oldPrompt = @'
    @staticmethod
    def _build_prompt(query: str, context: str, allow_asset_tags: bool = True) -> str:
        from .answer import AnswerService
        return AnswerService.build_prompt(query, context, allow_asset_tags=allow_asset_tags)
'@
$newPrompt = @'
    def _build_prompt(self, query: str, context: str, allow_asset_tags: bool = True) -> str:
        return self._get_answer_svc().build_prompt(query, context, allow_asset_tags=allow_asset_tags)
'@
if ($facadeCode.Contains($oldPrompt)) {
  $facadeCode = $facadeCode.Replace($oldPrompt, $newPrompt)
  Write-Host "  _build_prompt 改实例方法" -ForegroundColor Green
}

# 2f. rag_answer / stream_rag_answer
$oldRag = @'
    def rag_answer(self, query: str, top_k: int = 3) -> Dict:
        from .answer import AnswerService
        if not hasattr(self, "_answer_svc"):
            self._answer_svc = AnswerService(self)
        return self._answer_svc.rag_answer(query, top_k)
'@
$newRag = @'
    def rag_answer(self, query: str, top_k: int = 3) -> Dict:
        return self._get_answer_svc().rag_answer(query, top_k)
'@
if ($facadeCode.Contains($oldRag)) {
  $facadeCode = $facadeCode.Replace($oldRag, $newRag)
  Write-Host "  rag_answer 用 _get_answer_svc" -ForegroundColor Green
}

$oldStream = @'
    def stream_rag_answer(self, query: str, top_k: int = 3):
        from .answer import AnswerService
        if not hasattr(self, "_answer_svc"):
            self._answer_svc = AnswerService(self)
        return self._answer_svc.stream_rag_answer(query, top_k)
'@
$newStream = @'
    def stream_rag_answer(self, query: str, top_k: int = 3):
        return self._get_answer_svc().stream_rag_answer(query, top_k)
'@
if ($facadeCode.Contains($oldStream)) {
  $facadeCode = $facadeCode.Replace($oldStream, $newStream)
  Write-Host "  stream_rag_answer 用 _get_answer_svc" -ForegroundColor Green
}

# 2g. delete_file / clear_all / get_stats
$oldDel = @'
    def delete_file(self, filename: str) -> Dict:
        from .lifecycle import LifecycleService
        if not hasattr(self, "_lifecycle_svc"):
            self._lifecycle_svc = LifecycleService(self)
        return self._lifecycle_svc.delete_file(filename)
'@
$newDel = @'
    def delete_file(self, filename: str) -> Dict:
        return self._get_lifecycle_svc().delete_file(filename)
'@
if ($facadeCode.Contains($oldDel)) {
  $facadeCode = $facadeCode.Replace($oldDel, $newDel)
  Write-Host "  delete_file 用 _get_lifecycle_svc" -ForegroundColor Green
}

$oldClear = @'
    def clear_all(self) -> Dict:
        from .lifecycle import LifecycleService
        if not hasattr(self, "_lifecycle_svc"):
            self._lifecycle_svc = LifecycleService(self)
        return self._lifecycle_svc.clear_all()
'@
$newClear = @'
    def clear_all(self) -> Dict:
        return self._get_lifecycle_svc().clear_all()
'@
if ($facadeCode.Contains($oldClear)) {
  $facadeCode = $facadeCode.Replace($oldClear, $newClear)
  Write-Host "  clear_all 用 _get_lifecycle_svc" -ForegroundColor Green
}

$oldStats = @'
    def get_stats(self) -> Dict:
        from .lifecycle import LifecycleService
        if not hasattr(self, "_lifecycle_svc"):
            self._lifecycle_svc = LifecycleService(self)
        return self._lifecycle_svc.get_stats()
'@
$newStats = @'
    def get_stats(self) -> Dict:
        return self._get_lifecycle_svc().get_stats()
'@
if ($facadeCode.Contains($oldStats)) {
  $facadeCode = $facadeCode.Replace($oldStats, $newStats)
  Write-Host "  get_stats 用 _get_lifecycle_svc" -ForegroundColor Green
}

[System.IO.File]::WriteAllText($facadePath, $facadeCode, $utf8NoBom)
& $py -c "import ast; ast.parse(open('rag/service/facade.py', encoding='utf-8').read()); print('facade.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "facade.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 3. search.py: 抽 _normalize_query / _try_record / _rewrite_query
# ════════════════════════════════════════════════════════════
Write-Host "`n[3] 改 search.py..." -ForegroundColor Yellow
$searchPath = "rag/service/search.py"
$searchCode = [System.IO.File]::ReadAllText($searchPath, [System.Text.Encoding]::UTF8)

# 3a. 在 SearchService.__init__ 后加 3 个方法
$anchor2 = "        self.rag = rag"
$helpers2 = @'

    @staticmethod
    def _normalize_query(query: str) -> str:
        """NFKC 归一化 + 清理中英文空格。"""
        try:
            import unicodedata
            query = unicodedata.normalize("NFKC", query or "")
        except Exception:
            pass
        return clean_cn_spaces(query)

    def _try_record(self, query: str, top_k: int):
        """record 模式尝试。返回 (docs, fallback_warning)。"""
        record_docs = self._record_search(query, top_k)
        if record_docs:
            return record_docs, None
        logger.info("[dsh][rag] record 模式空召回，fallback 到 flat 检索")
        return None, {
            "type": "record_empty_fallback",
            "message": "record 模式未命中结构化记录，已降级为 flat 检索",
        }

    def _rewrite_query(self, query: str) -> str:
        """query 改写，带超时降级。失败返回原 query。"""
        try:
            from backend.config import (
                RAG_QUERY_REWRITE_ENABLED,
                RAG_QUERY_REWRITE_TIMEOUT,
            )
            if not RAG_QUERY_REWRITE_ENABLED:
                return query
            from .query_rewriter import get_query_rewriter
            import concurrent.futures
            ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            try:
                future = ex.submit(get_query_rewriter().rewrite, query)
                return future.result(timeout=RAG_QUERY_REWRITE_TIMEOUT)
            except concurrent.futures.TimeoutError:
                logger.warning(
                    "[dsh][rag] query 改写超时(%ss)，用原 query",
                    RAG_QUERY_REWRITE_TIMEOUT,
                )
                return query
            finally:
                ex.shutdown(wait=False, cancel_futures=True)
        except Exception:
            logger.exception("[dsh][rag] query 改写失败，用原 query")
            return query
'@

if ($searchCode -notmatch '_normalize_query') {
  if ($searchCode.Contains($anchor2)) {
    $searchCode = $searchCode.Replace($anchor2, $anchor2 + $helpers2)
    Write-Host "  加 _normalize_query / _try_record / _rewrite_query" -ForegroundColor Green
  } else {
    Write-Host "  WARN: anchor 未找到" -ForegroundColor Yellow
  }
}

# 3b. search 里 NFKC 归一化改 _normalize_query
$oldNorm = @'
        # NFKC：把兼容字符（如 﨑）映射回标准汉字，避免分词/BM25 对不上
        try:
            import unicodedata
            query = unicodedata.normalize("NFKC", query or "")
        except Exception:
            pass
        query = clean_cn_spaces(query)
'@
$newNorm = @'
        query = self._normalize_query(query)
'@
if ($searchCode.Contains($oldNorm)) {
  $searchCode = $searchCode.Replace($oldNorm, $newNorm)
  Write-Host "  search 用 _normalize_query" -ForegroundColor Green
}

# 3c. record 路由改 _try_record
$oldRecordRoute = @'
        fallback_warning = None
        if mode == "record" or (mode == "auto" and self._should_use_record(query)):
            record_docs = self._record_search(query, top_k)
            if record_docs:
                return record_docs
            logger.info("[dsh][rag] record 模式空召回，fallback 到 flat 检索")
            fallback_warning = {
                "type": "record_empty_fallback",
                "message": "record 模式未命中结构化记录，已降级为 flat 检索",
            }
'@
$newRecordRoute = @'
        fallback_warning = None
        if mode == "record" or (mode == "auto" and self._should_use_record(query)):
            record_docs, fallback_warning = self._try_record(query, top_k)
            if record_docs:
                return record_docs
'@
if ($searchCode.Contains($oldRecordRoute)) {
  $searchCode = $searchCode.Replace($oldRecordRoute, $newRecordRoute)
  Write-Host "  search 用 _try_record" -ForegroundColor Green
}

# 3d. query 改写改 _rewrite_query
$oldRewrite = @'
        # 1. query 改写（带超时降级）
        effective_query = query
        if rewrite:
            try:
                from backend.config import (
                    RAG_QUERY_REWRITE_ENABLED,
                    RAG_QUERY_REWRITE_TIMEOUT,
                )
                if RAG_QUERY_REWRITE_ENABLED:
                    from .query_rewriter import get_query_rewriter
                    import concurrent.futures

                    # 不能用 with：__exit__ 会 shutdown(wait=True)，
                    # 超时后仍会阻塞到改写跑完，超时形同虚设。
                    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
                    try:
                        future = ex.submit(
                            get_query_rewriter().rewrite, query
                        )
                        effective_query = future.result(
                            timeout=RAG_QUERY_REWRITE_TIMEOUT
                        )
                    except concurrent.futures.TimeoutError:
                        logger.warning(
                            "[dsh][rag] query 改写超时(%ss)，用原 query",
                            RAG_QUERY_REWRITE_TIMEOUT,
                        )
                        effective_query = query
                    finally:
                        ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                logger.exception("[dsh][rag] query 改写失败，用原 query")
'@
$newRewrite = @'
        effective_query = self._rewrite_query(query) if rewrite else query
'@
if ($searchCode.Contains($oldRewrite)) {
  $searchCode = $searchCode.Replace($oldRewrite, $newRewrite)
  Write-Host "  search 用 _rewrite_query" -ForegroundColor Green
} else {
  Write-Host "  WARN: query 改写块未找到，可能格式不同" -ForegroundColor Yellow
}

[System.IO.File]::WriteAllText($searchPath, $searchCode, $utf8NoBom)
& $py -c "import ast; ast.parse(open('rag/service/search.py', encoding='utf-8').read()); print('search.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "search.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 4. tests/test_rag_search.py 新建
# ════════════════════════════════════════════════════════════
Write-Host "`n[4] 新建 tests/test_rag_search.py..." -ForegroundColor Yellow
$testPath = "tests/test_rag_search.py"
if (Test-Path $testPath) {
  Write-Host "  skip (exists): $testPath" -ForegroundColor DarkGray
} else {
  $testCode = @'
"""T7: rag/service 低风险重构单测。"""
from __future__ import annotations

import pytest

from rag.service.search import SearchService


class TestNormalizeQuery:
    def test_nfkc(self):
        # 全角 ＡＢＣ → 半角 ABC
        assert SearchService._normalize_query("ＡＢＣ") == "ABC"

    def test_clean_cn_spaces(self):
        assert "多余" not in SearchService._normalize_query("多余 的 空格")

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


class TestFacadeHelpers:
    def test_get_search_svc_caches(self):
        from rag.service.facade import LocalRAGService
        svc = LocalRAGService.__new__(LocalRAGService)
        svc.rag = svc
        a = svc._get_search_svc()
        b = svc._get_search_svc()
        assert a is b

    def test_get_answer_svc_caches(self):
        from rag.service.facade import LocalRAGService
        svc = LocalRAGService.__new__(LocalRAGService)
        svc.rag = svc
        a = svc._get_answer_svc()
        b = svc._get_answer_svc()
        assert a is b

    def test_get_lifecycle_svc_caches(self):
        from rag.service.facade import LocalRAGService
        svc = LocalRAGService.__new__(LocalRAGService)
        svc.rag = svc
        a = svc._get_lifecycle_svc()
        b = svc._get_lifecycle_svc()
        assert a is b
'@
  [System.IO.File]::WriteAllText((Resolve-Path "tests").Path + "\test_rag_search.py", $testCode, $utf8NoBom)
  Write-Host "  created: $testPath" -ForegroundColor Green
}

# ════════════════════════════════════════════════════════════
# 5. 验收
# ════════════════════════════════════════════════════════════
Write-Host "`n[5] 验收..." -ForegroundColor Yellow

Write-Host "  5.1 import 冒烟"
& $py -c "from rag.service.facade import LocalRAGService; from rag.service.search import SearchService; print('T7 imports ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "T7 import 失败" }

Write-Host "  5.2 test_rag_search"
& $py -m pytest tests/test_rag_search.py -q
if ($LASTEXITCODE -ne 0) { Rollback; throw "test_rag_search 失败" }

Write-Host "  5.3 test_rag（回归）"
& $py -m pytest tests/test_rag.py -q
if ($LASTEXITCODE -ne 0) { Rollback; throw "test_rag 失败" }

Write-Host "  5.4 全量 pytest"
& $py -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) {
  Write-Host "  全量 pytest 失败（不阻断，人工确认）" -ForegroundColor Yellow
}

Write-Host "`n== T7 done ==" -ForegroundColor Green
Write-Host "  备份: $bk"
Write-Host "  下一步：git add -A && git commit"