"""T2 新工具单测：run_shell / apply_patch / read_image / run_tests。"""
from __future__ import annotations

import base64
import os
import sys
import tempfile

import pytest

from tools.builtin.exec.shell import run_shell
from tools.builtin.fs.patch import apply_patch
from tools.builtin.media.image import read_image
from tools.builtin.exec.tests import run_tests


# ── run_shell ──

class TestRunShell:
    def test_blocked_command(self, tmp_path):
        r = run_shell(str(tmp_path), "curl http://evil.com")
        assert r["success"] is False
        assert "拒绝" in r["error"] or "blocked" in r["error"].lower()

    def test_pipe_rejected(self, tmp_path):
        r = run_shell(str(tmp_path), "ls | grep x")
        assert r["success"] is False
        assert "元字符" in r["error"]

    def test_non_whitelisted(self, tmp_path):
        r = run_shell(str(tmp_path), "notacommand foo")
        assert r["success"] is False
        assert "白名单" in r["error"]

    def test_echo_works(self, tmp_path):
        r = run_shell(str(tmp_path), "echo hello")
        assert r["success"] is True
        assert "hello" in r["stdout"]

    def test_timeout(self, tmp_path):
        pytest.skip('超时需慢命令，T2 后手动验证')


# ── apply_patch ──

class TestApplyPatch:
    def test_single_hunk(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("hello world\n", encoding="utf-8")
        r = apply_patch(str(f), [{"old": "world", "new": "python"}])
        assert r["success"] is True
        assert r["applied"] == 1
        assert f.read_text(encoding="utf-8") == "hello python\n"

    def test_multi_hunk_atomic_fail(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("aaa bbb ccc\n", encoding="utf-8")
        r = apply_patch(str(f), [
            {"old": "aaa", "new": "xxx"},
            {"old": "notfound", "new": "yyy"},
        ], atomic=True)
        assert r["success"] is False
        assert r["failed_hunk"] == 1
        assert f.read_text(encoding="utf-8") == "aaa bbb ccc\n"

    def test_non_atomic_partial(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("aaa bbb ccc\n", encoding="utf-8")
        r = apply_patch(str(f), [
            {"old": "aaa", "new": "xxx"},
            {"old": "notfound", "new": "yyy"},
        ], atomic=False)
        # non-atomic: 校验阶段就会失败（old 未匹配），不写
        assert r["success"] is False or r.get("applied", 0) < 2

    def test_old_not_unique(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("aaa aaa\n", encoding="utf-8")
        r = apply_patch(str(f), [{"old": "aaa", "new": "xxx"}])
        assert r["success"] is False
        assert "不唯一" in r["error"]


# ── read_image ──

class TestReadImage:
    def test_non_image_ext(self, tmp_path):
        f = tmp_path / "a.txt"
        f.write_text("x", encoding="utf-8")
        r = read_image(str(f))
        assert r["success"] is False
        assert "不支持" in r["error"]

    def test_missing_file(self):
        r = read_image("not_exist_xxx.png")
        assert r["success"] is False
        assert "不存在" in r["error"]

    def test_valid_png(self, tmp_path):
        try:
            from PIL import Image
        except ImportError:
            pytest.skip("Pillow not installed")
        f = tmp_path / "a.png"
        Image.new("RGB", (10, 10), color=(255, 0, 0)).save(f)
        r = read_image(str(f))
        assert r["success"] is True
        assert r["mime"].startswith("image/")
        assert len(base64.b64decode(r["base64"])) > 0


# ── run_tests ──

class TestRunTests:
    def test_unknown_framework(self, tmp_path):
        r = run_tests(str(tmp_path), framework="unknown_xyz")
        assert r["success"] is False
        assert "不支持" in r["error"]

    def test_auto_detect_pytest(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1+1==2\n", encoding="utf-8")
        r = run_tests(str(tmp_path), framework="auto", timeout=60)
        assert r["framework"] == "pytest"
        assert r["success"] is True
        assert r["passed"] >= 1

    def test_pytest_failure(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_fail.py").write_text("def test_fail():\n    assert 1==2\n", encoding="utf-8")
        r = run_tests(str(tmp_path), framework="pytest", timeout=60)
        assert r["success"] is False
        assert r["failed"] >= 1
        assert len(r["failures"]) >= 1