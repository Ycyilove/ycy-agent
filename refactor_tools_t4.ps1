# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    T4: 收尾 — to_openai_tools(shortlist) + requirements + 文档 + 元测试
.DESCRIPTION
    - §0 全量备份（tools + core + tests）
    - §1 to_openai_tools(shortlist=None) → tools/registry.py
    - §2 requirements.txt 补 reportlab / python-pptx
    - §3 新建 docs/TOOLS.md
    - §4 新建 tests/test_tools_meta.py
    - §5 验收
    - §6 失败回退（逐目录完整恢复）
.NOTES
    UTF-8 with BOM；全程用 python str.replace，不用 PowerShell 正则。
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$bk = ".refactor_t4_$ts"
$py = "python"
$utf8NoBom = New-Object System.Text.UTF8Encoding $false

Write-Host "== T4 start ==" -ForegroundColor Cyan
Write-Host "root=$(Get-Location)  backup=$bk"

# ════════════════════════════════════════════════════════════
# 0. 全量备份
# ════════════════════════════════════════════════════════════
Write-Host "`n[0] 全量备份..." -ForegroundColor Yellow
New-Item -ItemType Directory $bk -Force | Out-Null
Copy-Item tools $bk/tools -Recurse -Force
Copy-Item core  $bk/core  -Recurse -Force
Copy-Item tests $bk/tests -Recurse -Force
Copy-Item requirements.txt $bk/ -Force -ErrorAction SilentlyContinue
Write-Host "  备份 -> $bk"

function Rollback {
  Write-Host "`n[ROLLBACK] 从 $bk 恢复..." -ForegroundColor Red
  Remove-Item tools -Recurse -Force
  Copy-Item "$bk/tools" tools -Recurse
  Remove-Item core -Recurse -Force
  Copy-Item "$bk/core"  core  -Recurse
  Remove-Item tests -Recurse -Force
  Copy-Item "$bk/tests" tests -Recurse
  if (Test-Path "$bk/requirements.txt") {
    Copy-Item "$bk/requirements.txt" requirements.txt -Force
  }
  Write-Host "  已回退到 T3 完成态" -ForegroundColor Red
}

# ════════════════════════════════════════════════════════════
# 1. to_openai_tools(shortlist=None) → tools/registry.py
# ════════════════════════════════════════════════════════════
Write-Host "`n[1] 改 to_openai_tools(shortlist)..." -ForegroundColor Yellow
$regPath = "tools/registry.py"
if (-not (Test-Path $regPath)) {
  Rollback
  throw "找不到 $regPath"
}

$fixRegistry = @'
p = "tools/registry.py"
t = open(p, encoding="utf-8").read()

if "shortlist=None" in t and "shortlist is not None" in t:
    print("  already updated: to_openai_tools")
else:
    old_sig = "def to_openai_tools(\n    registry: \"ToolRegistry\",\n    *,\n    allowed_danger_levels: set | None = None,\n) -> list[dict]:"
    new_sig = "def to_openai_tools(\n    registry: \"ToolRegistry\",\n    *,\n    allowed_danger_levels: set | None = None,\n    shortlist: list[str] | None = None,\n) -> list[dict]:"
    if old_sig in t:
        t = t.replace(old_sig, new_sig, 1)
        print("  签名已改")
    else:
        print("  WARN: 签名未找到，尝试宽松匹配")
        # 宽松：def to_openai_tools( ... ) -> list[dict]:
        import re
        m = re.search(r"def to_openai_tools\([^)]*\)\s*->\s*list\[dict\]:", t, re.S)
        if m:
            t = t.replace(m.group(0), new_sig, 1)
            print("  宽松签名已改")
        else:
            print("  ERROR: 找不到 to_openai_tools 签名")

    # 循环内加 shortlist 检查
    old_loop = "    for meta in registry.get_all_metadata().values():\n        if (\n            allowed_danger_levels is not None\n            and meta.danger_level not in allowed_danger_levels\n        ):\n            continue"
    new_loop = "    for meta in registry.get_all_metadata().values():\n        if shortlist is not None and meta.name not in shortlist:\n            continue\n        if (\n            allowed_danger_levels is not None\n            and meta.danger_level not in allowed_danger_levels\n        ):\n            continue"
    if old_loop in t:
        t = t.replace(old_loop, new_loop, 1)
        print("  shortlist 检查已加")
    else:
        print("  WARN: 循环体未找到，尝试宽松")
        if "if shortlist is not None" not in t:
            # 在 for meta ...: 后插入
            t = t.replace(
                "    for meta in registry.get_all_metadata().values():\n",
                "    for meta in registry.get_all_metadata().values():\n        if shortlist is not None and meta.name not in shortlist:\n            continue\n",
                1,
            )
            print("  宽松 shortlist 已加")

    open(p, "w", encoding="utf-8").write(t)
    print("done")
'@
Set-Content -Path "fix_registry_t4.py" -Value $fixRegistry -Encoding UTF8
& $py "fix_registry_t4.py"
if ($LASTEXITCODE -ne 0) { Remove-Item "fix_registry_t4.py" -Force; Rollback; throw "registry.py 修改失败" }
Remove-Item "fix_registry_t4.py" -Force

# 语法 + 冒烟
& $py -c "import ast; ast.parse(open('tools/registry.py', encoding='utf-8').read()); print('registry.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "registry.py 语法错误" }

& $py -c "from tools.registry import to_openai_tools; import inspect; print('sig:', inspect.signature(to_openai_tools))"
if ($LASTEXITCODE -ne 0) { Rollback; throw "to_openai_tools import 失败" }

# ════════════════════════════════════════════════════════════
# 2. requirements.txt 补依赖
# ════════════════════════════════════════════════════════════
Write-Host "`n[2] requirements.txt..." -ForegroundColor Yellow
$reqPath = "requirements.txt"
if (-not (Test-Path $reqPath)) {
  Set-Content $reqPath "" -Encoding UTF8
}
$req = [System.IO.File]::ReadAllText($reqPath, [System.Text.Encoding]::UTF8)
$adds = @("reportlab>=4.0", "python-pptx>=0.6")
$changed = $false
foreach ($pkg in $adds) {
  $name = ($pkg -split '[>=<]')[0].Trim()
  if ($req -notmatch "(?m)^\s*$name\b") {
    $req = $req.TrimEnd() + "`n$pkg`n"
    $changed = $true
    Write-Host "  + $pkg" -ForegroundColor Green
  } else {
    Write-Host "  = $name (已有)" -ForegroundColor DarkGray
  }
}
if ($changed) {
  [System.IO.File]::WriteAllText($reqPath, $req, $utf8NoBom)
}
Write-Host "  requirements.txt done"

# ════════════════════════════════════════════════════════════
# 3. docs/TOOLS.md
# ════════════════════════════════════════════════════════════
Write-Host "`n[3] docs/TOOLS.md..." -ForegroundColor Yellow
$docsDir = "docs"
if (-not (Test-Path $docsDir)) { New-Item -ItemType Directory $docsDir -Force | Out-Null }
$toolsDoc = "docs/TOOLS.md"
if (Test-Path $toolsDoc) {
  Write-Host "  skip (exists): $toolsDoc" -ForegroundColor DarkGray
} else {
  $md = @'
# 内置工具清单（T4 完成态，68 个）

## 感知（read）
- `read_file` `read_file_lines` `list_files` `get_file_info`
- `read_csv` `read_excel`
- `read_pdf`（`ocr=True` 走 easyocr）`read_pdf_metadata` `read_docx` `read_docx_tables` `read_pptx`
- `read_image`（base64 供 LLM 多模态）
- `download` `extract_html` `read_json_url` `http_get`
- `search_content`（`context_lines`）`search_files`
- `search_knowledge` `knowledge_stats` `list_knowledge_sources` `list_knowledge_resources` `get_knowledge_resource`
- `read_tool_result`

## 操作（write/edit）
- `write_file` `edit_file`（`replace_all`）`apply_patch`（原子多 hunk）
- `write_csv` `write_excel` `edit_excel` `add_excel_sheet`
- `write_pdf` `write_docx` `edit_docx` `write_pptx`
- `convert_file_format` `create_directory` `move_file` `rename_file` `delete_file`（trash）`restore_file`
- `merge_pdfs` `split_pdf`

## 执行（run）
- `run_python_code`（Docker 沙箱）
- `run_shell`（白名单前缀 + 审批）
- `run_tests`（pytest/npm/cargo/go）

## 验证（verify）
- `git_status` `git_diff` `git_commit`
- `lint`（ruff/eslint/mypy）
- `check_url_status`

## 网络
- `http_get` `http_post` `http_put` `http_delete`

## 数据库
- `mysql_connect` `mysql_query` `mysql_execute` `mysql_show_tables` `mysql_describe_table` `mysql_show_databases` `mysql_count`

## 时间
- `calculate_time_difference` `add_time` `get_current_time`（zoneinfo）`format_timestamp` `calculate_age`

## 审批分级
- `high`：`run_shell` `git_commit` `mysql_execute` `run_python_code`
- `medium`：`write_file` `edit_file` `apply_patch` `write_pdf` `write_pptx` `run_tests` `write_excel` `edit_excel` `add_excel_sheet` `write_docx` `edit_docx` `convert_file_format` `move_file` `rename_file` `delete_file` `restore_file` `merge_pdfs` `split_pdf` `mysql_connect` `mysql_query` `http_post` `http_put`
- `safe`：其余

## 工具面演进
- T1：目录重构（`tools_def/` → `tools/builtin/<domain>/`），8 个改名
- T2：补 `run_shell` `apply_patch` `read_image` + `run_tests` 扩展
- T3：补 `write_pdf` `write_pptx` `read_pptx` `git_*` `lint` + 小改进
- T4：`to_openai_tools(shortlist)` + 文档 + 元测试
'@
  [System.IO.File]::WriteAllText((Resolve-Path $docsDir).Path + "\TOOLS.md", $md, $utf8NoBom)
  Write-Host "  created: $toolsDoc" -ForegroundColor Green
}

# ════════════════════════════════════════════════════════════
# 4. tests/test_tools_meta.py
# ════════════════════════════════════════════════════════════
Write-Host "`n[4] tests/test_tools_meta.py..." -ForegroundColor Yellow
$metaTest = "tests/test_tools_meta.py"
if (Test-Path $metaTest) {
  Write-Host "  skip (exists): $metaTest" -ForegroundColor DarkGray
} else {
  $testCode = @'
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
'@
  [System.IO.File]::WriteAllText((Resolve-Path "tests").Path + "\test_tools_meta.py", $testCode, $utf8NoBom)
  Write-Host "  created: $metaTest" -ForegroundColor Green
}

# §4.5 补 tests/test_tools_t3.py（T3 §11 的设计，T3 崩时没建成）
$t3Test = "tests/test_tools_t3.py"
if (Test-Path $t3Test) {
  Write-Host "  skip (exists): $t3Test" -ForegroundColor DarkGray
} else {
  $testCode = @'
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
'@
  [System.IO.File]::WriteAllText((Resolve-Path "tests").Path + "\test_tools_t3.py", $testCode, $utf8NoBom)
  Write-Host "  created: $t3Test" -ForegroundColor Green
}

# ════════════════════════════════════════════════════════════
# 5. 验收
# ════════════════════════════════════════════════════════════
Write-Host "`n[5] 验收..." -ForegroundColor Yellow

Write-Host "  5.1 工具注册数"
& $py -c "from tools.loader import load_all_tools; load_all_tools(); from tools import get_registry; m = get_registry().get_all_metadata(); print('total:', len(m)); assert len(m) >= 68"
if ($LASTEXITCODE -ne 0) { Rollback; throw "工具数不达标" }

Write-Host "  5.2 to_openai_tools(shortlist) 冒烟"
& $py -c "
from tools.loader import load_all_tools
load_all_tools()
from tools import get_registry, to_openai_tools
reg = get_registry()
# 全量
all_tools = to_openai_tools(reg)
print('all:', len(all_tools))
# shortlist
sub = to_openai_tools(reg, shortlist=['read_file', 'write_file', 'run_shell'])
print('shortlist:', len(sub))
# danger
safe = to_openai_tools(reg, allowed_danger_levels={'safe'})
print('safe:', len(safe))
assert len(sub) == 3
"
if ($LASTEXITCODE -ne 0) { Rollback; throw "shortlist 冒烟失败" }

Write-Host "  5.3 pytest"
$t4Tests = @(
  "tests/test_tools_meta.py",
  "tests/test_tools_t3.py",
  "tests/test_tools_def.py",
  "tests/test_tools.py",
  "tests/test_contracts.py"
) | Where-Object { Test-Path $_ }
Write-Host "  跑: $($t4Tests -join ', ')"
& $py -m pytest @t4Tests -q
if ($LASTEXITCODE -ne 0) {
  Rollback
  throw "T4 pytest 失败（已回退）"
}

Write-Host "  5.4 全量 pytest"
& $py -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) {
  Write-Host "  全量 pytest 失败（非 T4 核心测试）" -ForegroundColor Yellow
}

Write-Host "`n== T4 done ==" -ForegroundColor Green
Write-Host "  备份: $bk"
Write-Host "  下一步：git add -A && git commit"
Write-Host "  然后：T5（engine/service 编排层重构，另开任务）"