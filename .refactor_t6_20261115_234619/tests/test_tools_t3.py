"""T3 工具单测：write_pdf / pptx / git / lint / 小改进。"""
from __future__ import annotations

import os
import subprocess

import pytest

from tools.builtin.docs.pdf import write_pdf, read_pdf
from tools.builtin.docs.pptx import write_pptx, read_pptx
from tools.builtin.verify.git import git_status, git_diff, git_commit
from tools.builtin.verify.lint import lint
from tools.builtin.fs.file import list_files, edit_file
from tools.builtin.fs.search import search_content
from tools.builtin.time import get_current_time


class TestWritePdf:
    def test_basic(self, tmp_path):
        f = tmp_path / "a.pdf"
        r = write_pdf(content=["第一段", "第二段"], file_path=str(f), title="测试")
        assert r["success"] is True, r.get("error")
        assert f.exists() and f.stat().st_size > 1000

    def test_str_content(self, tmp_path):
        f = tmp_path / "b.pdf"
        r = write_pdf(content="第一段\n第二段", file_path=str(f))
        assert r["success"] is True

    def test_empty(self, tmp_path):
        f = tmp_path / "c.pdf"
        r = write_pdf(content=[], file_path=str(f))
        assert r["success"] is False


class TestPptx:
    def test_roundtrip(self, tmp_path):
        f = tmp_path / "a.pptx"
        w = write_pptx(slides=[
            {"title": "标题1", "bullets": ["a", "b"]},
            {"title": "标题2", "bullets": ["c"]},
        ], file_path=str(f))
        assert w["success"] is True, w.get("error")
        r = read_pptx(str(f))
        assert r["success"] is True
        assert r["slide_count"] == 2

    def test_read_missing(self):
        r = read_pptx("not_exist_xxx.pptx")
        assert r["success"] is False


class TestGit:
    def _init_repo(self, tmp_path):
        subprocess.run(["git", "init"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, capture_output=True)
        (tmp_path / "a.txt").write_text("hello\n", encoding="utf-8")

    def test_status(self, tmp_path):
        self._init_repo(tmp_path)
        r = git_status(str(tmp_path))
        assert r["success"] is True
        assert "a.txt" in r["untracked"]

    def test_diff(self, tmp_path):
        self._init_repo(tmp_path)
        subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=tmp_path, capture_output=True)
        (tmp_path / "a.txt").write_text("hello world\n", encoding="utf-8")
        r = git_diff(str(tmp_path))
        assert r["success"] is True
        assert "hello world" in r["diff"]

    def test_commit(self, tmp_path):
        self._init_repo(tmp_path)
        r = git_commit(str(tmp_path), "init")
        assert r["success"] is True, r.get("error")
        assert len(r["commit_hash"]) >= 7


class TestLint:
    def test_no_tool(self, tmp_path):
        (tmp_path / "x.txt").write_text("x", encoding="utf-8")
        r = lint(str(tmp_path))
        assert r["success"] is False
        assert "未找到" in r["error"] or "未安装" in r["error"] or "不支持的" in r["error"]


class TestListFiles:
    def test_max_entries(self, tmp_path):
        for i in range(20):
            (tmp_path / f"f{i}.txt").write_text("x", encoding="utf-8")
        r = list_files(str(tmp_path), max_entries=5)
        assert r["success"] is True
        assert len(r["files"]) <= 5


class TestSearchContext:
    def test_context(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("l1\nl2\nMATCH\nl4\nl5\n", encoding="utf-8")
        r = search_content("MATCH", path=str(tmp_path), context_lines=1)
        assert r["success"] is True
        assert r["match_count"] >= 1
        m = r["matches"][0]
        assert "before" in m and "after" in m
        assert "l2" in m["before"][0]
        assert "l4" in m["after"][0]


class TestEditReplaceAll:
    def test_replace_all(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("aaa aaa\n", encoding="utf-8")
        r = edit_file(str(f), old_text="aaa", new_text="bbb", replace_all=True)
        assert r["success"] is True
        assert f.read_text(encoding="utf-8") == "bbb bbb\n"

    def test_no_replace_all(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("aaa aaa\n", encoding="utf-8")
        r = edit_file(str(f), old_text="aaa", new_text="bbb", replace_all=False)
        assert r["success"] is False


class TestGetCurrentTime:
    def test_zoneinfo(self):
        r = get_current_time(timezone="Asia/Shanghai")
        assert r["success"] is True

    def test_invalid_tz(self):
        r = get_current_time(timezone="Invalid/Zone")
        assert r["success"] is False


class TestReadPdfOcr:
    def test_ocr_no_easyocr(self, tmp_path):
        f = tmp_path / "a.pdf"
        write_pdf(content=["x"], file_path=str(f))
        r = read_pdf(str(f), ocr=True)
        assert r["success"] is False
        assert "easyocr" in r["error"]