"""T4 元测试：工具数 / 改名 / danger 分级 / shortlist。"""
from __future__ import annotations

import pytest

from tools import get_registry, to_openai_tools
from tools.loader import load_all_tools


@pytest.fixture(scope="module", autouse=True)
def _load():
    load_all_tools()


class TestToolCount:
    def test_total_at_least_68(self):
        m = get_registry().get_all_metadata()
        assert len(m) >= 68, f"expected >= 68, got {len(m)}"


class TestRenames:
    @pytest.mark.parametrize("old,new", [
        ("read_text_file", "read_file"),
        ("read_file_range", "read_file_lines"),
        ("read_pdf_text", "read_pdf"),
        ("read_docx_text", "read_docx"),
        ("export_to_csv", "write_csv"),
        ("fetch_url", "download"),
        ("fetch_json", "read_json_url"),
        ("parse_html", "extract_html"),
    ])
    def test_renamed(self, old, new):
        m = get_registry().get_all_metadata()
        assert new in m, f"新名缺失: {new}"
        assert old not in m, f"旧名残留: {old}"


class TestDangerLevels:
    @pytest.mark.parametrize("name,expected", [
        ("run_shell", "high"),
        ("git_commit", "high"),
        ("apply_patch", "medium"),
        ("write_pdf", "medium"),
        ("write_pptx", "medium"),
        ("run_tests", "medium"),
        ("read_image", "safe"),
        ("git_status", "safe"),
        ("git_diff", "safe"),
        ("lint", "safe"),
        ("read_pdf", "safe"),
    ])
    def test_danger(self, name, expected):
        m = get_registry().get_all_metadata()
        assert name in m, f"工具不存在: {name}"
        assert m[name].danger_level == expected, (
            f"{name}: expected {expected}, got {m[name].danger_level}"
        )


class TestToOpenAITools:
    def test_no_shortlist_returns_all(self):
        reg = get_registry()
        total = len(reg.get_all_metadata())
        out = to_openai_tools(reg)
        assert len(out) == total

    def test_shortlist_filters(self):
        reg = get_registry()
        names = ["read_file", "write_file", "run_shell"]
        out = to_openai_tools(reg, shortlist=names)
        assert len(out) == len(names)
        got = {t["function"]["name"] for t in out}
        assert got == set(names)

    def test_allowed_danger_levels(self):
        reg = get_registry()
        out = to_openai_tools(reg, allowed_danger_levels={"safe"})
        for t in out:
            name = t["function"]["name"]
            meta = reg.get_metadata(name)
            assert meta.danger_level == "safe"

    def test_shortlist_and_danger(self):
        reg = get_registry()
        names = ["run_shell", "read_file"]
        out = to_openai_tools(reg, shortlist=names, allowed_danger_levels={"safe"})
        # run_shell high 被过滤，只剩 read_file
        got = {t["function"]["name"] for t in out}
        assert got == {"read_file"}


class TestT3ToolsPresent:
    @pytest.mark.parametrize("name", [
        "write_pdf", "write_pptx", "read_pptx",
        "git_status", "git_diff", "git_commit", "lint",
    ])
    def test_present(self, name):
        assert name in get_registry().get_all_metadata()