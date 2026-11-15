# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    T6: mcp_client 连接/关闭可靠性修复
.DESCRIPTION
    - §0 全量备份（mcp_client + tests）
    - §1 全仓去 BOM
    - §2 config.py: connect_timeout 10 → 30
    - §3 worker.py: stop 竞态修复 + __stop__ 30s + call 去 done() 检查
    - §4 manager.py: connect 用 anyio.move_on_after + _connect_once CancelledError 不 aclose + close 加 wait_for
    - §5 tests/test_mcp_worker.py 新建
    - §6 验收
    - §7 失败回退
.NOTES
    UTF-8 with BOM。anyio 无 __version__，但 move_on_after 可用。
#>

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$bk = ".refactor_t6_$ts"
$py = "python"
$utf8NoBom = New-Object System.Text.UTF8Encoding $false

Write-Host "== T6 start ==" -ForegroundColor Cyan
Write-Host "root=$(Get-Location)  backup=$bk"

# ════════════════════════════════════════════════════════════
# 0. 全量备份
# ════════════════════════════════════════════════════════════
Write-Host "`n[0] 全量备份..." -ForegroundColor Yellow
New-Item -ItemType Directory $bk -Force | Out-Null
Copy-Item mcp_client $bk/mcp_client -Recurse -Force
Copy-Item tests $bk/tests -Recurse -Force
Write-Host "  备份 -> $bk"

function Rollback {
  Write-Host "`n[ROLLBACK] 从 $bk 恢复..." -ForegroundColor Red
  Remove-Item mcp_client -Recurse -Force
  Copy-Item "$bk/mcp_client" mcp_client -Recurse
  Remove-Item tests -Recurse -Force
  Copy-Item "$bk/tests" tests -Recurse
  Write-Host "  已回退到 T5 完成态" -ForegroundColor Red
}

# ════════════════════════════════════════════════════════════
# 1. 全仓去 BOM
# ════════════════════════════════════════════════════════════
Write-Host "`n[1] 去 BOM..." -ForegroundColor Yellow
$bomCount = 0
Get-ChildItem mcp_client,tests -Recurse -Include *.py -File |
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
# 2. config.py: connect_timeout 10 → 30
# ════════════════════════════════════════════════════════════
Write-Host "`n[2] 改 config.py..." -ForegroundColor Yellow
$fixConfig = @'
p = "mcp_client/config.py"
t = open(p, encoding="utf-8").read()
changed = False
if "connect_timeout: float = 10.0" in t:
    t = t.replace("connect_timeout: float = 10.0", "connect_timeout: float = 30.0", 1)
    changed = True
if 'connect_timeout", 10)' in t:
    t = t.replace('connect_timeout", 10)', 'connect_timeout", 30)', 1)
    changed = True
if changed:
    open(p, "w", encoding="utf-8").write(t)
    print("  config.py connect_timeout 10 -> 30")
else:
    print("  config.py 已是 30 或格式不同")
'@
Set-Content -Path "fix_config_t6.py" -Value $fixConfig -Encoding UTF8
& $py "fix_config_t6.py"
Remove-Item "fix_config_t6.py" -Force

# ════════════════════════════════════════════════════════════
# 3. worker.py: stop 竞态修复 + __stop__ 30s + call 去 done() 检查
# ════════════════════════════════════════════════════════════
Write-Host "`n[3] 改 worker.py..." -ForegroundColor Yellow
$workerPath = "mcp_client/worker.py"
$workerCode = [System.IO.File]::ReadAllText($workerPath, [System.Text.Encoding]::UTF8)

# 3a. call: 去掉 self._task.done() 检查（竞态）
$oldCall = 'if self._task is None or self._task.done():
            raise RuntimeError("MCP worker 未运行")'
if ($oldCall -notmatch 'not_use') {
  $newCall = 'if self._task is None:
            raise RuntimeError("MCP worker 未运行")'
  if ($workerCode.Contains('if self._task is None or self._task.done():')) {
    $workerCode = $workerCode.Replace('if self._task is None or self._task.done():', 'if self._task is None:')
    Write-Host "  call: 去 done() 检查" -ForegroundColor Green
  }
}

# 3b. stop: __stop__ 30s + 用 _queue.put 直接
$oldStop = @'
    async def stop(self) -> None:
        if self._task is None:
            return

        # 1) 尽量优雅：发 __stop__ 让 worker 自己 close 所有连接。
        #    硬超时 8s，避免 worker 正在处理长 connect 时排队等太久。
        try:
            await asyncio.wait_for(self.call("__stop__"), timeout=8.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker stop: __stop__ did not complete in 8s, "
                "forcing cancel"
            )
        except Exception:
            logger.exception("停止 MCP worker 失败")

        # 2) 等 worker task 退出，硬超时 5s。
        try:
            await asyncio.wait_for(self._task, timeout=5.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker task did not exit in 5s, cancelling"
            )
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception) as e:
            logger.warning("[dsh][mcp] worker task 退出异常（忽略）: %r", e)

        self._task = None
        await asyncio.sleep(0)   # 让 event loop 处理残留的 cancel scope 回调
'@
$newStop = @'
    async def stop(self) -> None:
        if self._task is None:
            return

        # 1) 发 __stop__ 让 worker 自己 close 所有连接。
        #    硬超时 30s，给 close 足够时间（disconnect 并发 5s/个）。
        #    用 _queue.put 直接，不调 self.call（避免 done() 竞态）。
        try:
            future = asyncio.get_running_loop().create_future()
            await asyncio.wait_for(
                self._queue.put(("__stop__", (), {}, future)),
                timeout=5.0,
            )
            await asyncio.wait_for(future, timeout=30.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker stop: __stop__ did not complete in 30s, "
                "forcing cancel"
            )
        except Exception:
            logger.exception("停止 MCP worker 失败")

        # 2) 等 worker task 退出，硬超时 10s。
        try:
            await asyncio.wait_for(self._task, timeout=10.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker task did not exit in 10s, cancelling"
            )
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception) as e:
            logger.warning("[dsh][mcp] worker task 退出异常（忽略）: %r", e)

        self._task = None
        await asyncio.sleep(0)
'@
if ($workerCode.Contains("await asyncio.wait_for(self.call(`"__stop__`"), timeout=8.0)")) {
  # 用 Python 精确替换整段 stop
  $fixWorkerStop = @'
p = "mcp_client/worker.py"
t = open(p, encoding="utf-8").read()
import re
m = re.search(r"    async def stop\(self\) -> None:.*?(?=\n    async def |\nclass |\Z)", t, re.S)
if m:
    old = m.group(0)
    new = '''    async def stop(self) -> None:
        if self._task is None:
            return

        # 1) 发 __stop__ 让 worker 自己 close 所有连接。
        #    硬超时 30s，给 close 足够时间（disconnect 并发 5s/个）。
        #    用 _queue.put 直接，不调 self.call（避免 done() 竞态）。
        try:
            future = asyncio.get_running_loop().create_future()
            await asyncio.wait_for(
                self._queue.put(("__stop__", (), {}, future)),
                timeout=5.0,
            )
            await asyncio.wait_for(future, timeout=30.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker stop: __stop__ did not complete in 30s, "
                "forcing cancel"
            )
        except Exception:
            logger.exception("停止 MCP worker 失败")

        # 2) 等 worker task 退出，硬超时 10s。
        try:
            await asyncio.wait_for(self._task, timeout=10.0)
        except asyncio.TimeoutError:
            logger.warning(
                "[dsh][mcp] worker task did not exit in 10s, cancelling"
            )
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        except (asyncio.CancelledError, Exception) as e:
            logger.warning("[dsh][mcp] worker task 退出异常（忽略）: %r", e)

        self._task = None
        await asyncio.sleep(0)
'''
    t = t.replace(old, new, 1)
    open(p, "w", encoding="utf-8").write(t)
    print("  worker.stop 已替换")
else:
    print("  WARN: stop 方法未找到")
'@
  Set-Content -Path "fix_worker_t6.py" -Value $fixWorkerStop -Encoding UTF8
  & $py "fix_worker_t6.py"
  if ($LASTEXITCODE -ne 0) { Remove-Item "fix_worker_t6.py" -Force; Rollback; throw "worker.py stop 替换失败" }
  Remove-Item "fix_worker_t6.py" -Force
}

& $py -c "import ast; ast.parse(open('mcp_client/worker.py', encoding='utf-8').read()); print('worker.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "worker.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 4. manager.py: connect anyio.move_on_after + _connect_once CancelledError 不 aclose + close wait_for
# ════════════════════════════════════════════════════════════
Write-Host "`n[4] 改 manager.py..." -ForegroundColor Yellow
$fixManager = @'
p = "mcp_client/manager.py"
t = open(p, encoding="utf-8").read()
import re

# 4a. connect: asyncio.wait_for → anyio.move_on_after（同 task）
old_connect_body = '''        for attempt in range(config.retries + 1):
            try:
                connection = await asyncio.wait_for(
                    self._connect_once(config),
                    timeout=per_attempt_timeout,
                )
                self.connections[server_name] = connection
                self.statuses[server_name].update(
                    {"status": "connected", "error": None}
                )
                return

            except asyncio.TimeoutError:
                last_error = RuntimeError(
                    f"MCP 连接整体超时 ({per_attempt_timeout}s) "
                    f"于第 {attempt + 1} 次尝试"
                )
                logger.warning(
                    "[dsh][mcp] connect %s attempt %d/%d hard timeout after %.1fs",
                    server_name, attempt + 1, config.retries + 1,
                    per_attempt_timeout,
                )
                if attempt < config.retries:
                    await asyncio.sleep(2 ** attempt)

            except (OSError, TimeoutError, ConnectionError, RuntimeError) as error:
                last_error = error
                logger.warning(
                    "[dsh][mcp] connect %s attempt %d/%d failed: %s: %s",
                    server_name, attempt + 1, config.retries + 1,
                    type(error).__name__, error,
                )
                if attempt < config.retries:
                    await asyncio.sleep(2 ** attempt)'''
new_connect_body = '''        import anyio

        for attempt in range(config.retries + 1):
            try:
                with anyio.move_on_after(per_attempt_timeout) as scope:
                    connection = await self._connect_once(config)
                if scope.cancel_called:
                    last_error = RuntimeError(
                        f"MCP 连接整体超时 ({per_attempt_timeout}s) "
                        f"于第 {attempt + 1} 次尝试"
                    )
                    logger.warning(
                        "[dsh][mcp] connect %s attempt %d/%d hard timeout after %.1fs",
                        server_name, attempt + 1, config.retries + 1,
                        per_attempt_timeout,
                    )
                    if attempt < config.retries:
                        await asyncio.sleep(2 ** attempt)
                    continue
                self.connections[server_name] = connection
                self.statuses[server_name].update(
                    {"status": "connected", "error": None}
                )
                return

            except (OSError, TimeoutError, ConnectionError, RuntimeError) as error:
                last_error = error
                logger.warning(
                    "[dsh][mcp] connect %s attempt %d/%d failed: %s: %s",
                    server_name, attempt + 1, config.retries + 1,
                    type(error).__name__, error,
                )
                if attempt < config.retries:
                    await asyncio.sleep(2 ** attempt)'''
if old_connect_body in t:
    t = t.replace(old_connect_body, new_connect_body, 1)
    print("  connect: asyncio.wait_for -> anyio.move_on_after")
else:
    print("  WARN: connect 的 for 循环未找到")

# 4b. _connect_once CancelledError 分支：不 aclose
old_cancel = '''        except asyncio.CancelledError as error:
            logger.warning(
                "[dsh][mcp] _connect_once cancelled: %s (%s)",
                config.name, error,
            )
            try:
                await stack.aclose()
            except BaseException:
                pass
            raise RuntimeError(
                f"MCP 连接被内部取消（通常是连接失败）：{error}"
            ) from error'''
new_cancel = '''        except asyncio.CancelledError as error:
            logger.warning(
                "[dsh][mcp] _connect_once cancelled: %s (%s)",
                config.name, error,
            )
            # 不 aclose：cancel scope 可能跨 task，aclose 会抛
            # "Attempted to exit cancel scope in a different task"。
            # 资源由 disconnect 统一处理。
            raise RuntimeError(
                f"MCP 连接被内部取消（通常是连接失败）：{error}"
            ) from error'''
if old_cancel in t:
    t = t.replace(old_cancel, new_cancel, 1)
    print("  _connect_once CancelledError: 不 aclose")
else:
    print("  WARN: _connect_once CancelledError 分支未找到")

# 4c. close: 每个 disconnect 加 wait_for(10s)
old_close = '''    async def close(self) -> None:
        # 并发断开所有 server，避免串行 5s × N 超时（worker stop 的 8s 超时不够）
        if not self.connections:
            return
        await asyncio.gather(
            *(self.disconnect(name) for name in list(self.connections)),
            return_exceptions=True,
        )'''
new_close = '''    async def close(self) -> None:
        # 并发断开所有 server，每个 disconnect 10s 硬超时
        if not self.connections:
            return
        async def _disconnect_one(name):
            try:
                await asyncio.wait_for(self.disconnect(name), timeout=10.0)
            except asyncio.TimeoutError:
                logger.warning(
                    "[dsh][mcp] close: disconnect %s timed out (10s)", name,
                )
        await asyncio.gather(
            *(_disconnect_one(name) for name in list(self.connections)),
            return_exceptions=True,
        )'''
if old_close in t:
    t = t.replace(old_close, new_close, 1)
    print("  close: 加 wait_for(10s)")
else:
    print("  WARN: close 未找到")

open(p, "w", encoding="utf-8").write(t)
print("done")
'@
Set-Content -Path "fix_manager_t6.py" -Value $fixManager -Encoding UTF8
& $py "fix_manager_t6.py"
if ($LASTEXITCODE -ne 0) { Remove-Item "fix_manager_t6.py" -Force; Rollback; throw "manager.py 修改失败" }
Remove-Item "fix_manager_t6.py" -Force

& $py -c "import ast; ast.parse(open('mcp_client/manager.py', encoding='utf-8').read()); print('manager.py syntax ok')"
if ($LASTEXITCODE -ne 0) { Rollback; throw "manager.py 语法错误" }

# ════════════════════════════════════════════════════════════
# 5. tests/test_mcp_worker.py 新建
# ════════════════════════════════════════════════════════════
Write-Host "`n[5] 新建 tests/test_mcp_worker.py..." -ForegroundColor Yellow
$testPath = "tests/test_mcp_worker.py"
if (Test-Path $testPath) {
  Write-Host "  skip (exists)" -ForegroundColor DarkGray
} else {
  $testCode = @'
"""T6: MCP worker 竞态 + 超时单测。"""
from __future__ import annotations

import asyncio

import pytest

from mcp_client.worker import MCPWorker


class FakeManager:
    def __init__(self, close_delay=0.0, close_raises=None):
        self._close_delay = close_delay
        self._close_raises = close_raises
        self.closed = False

    async def close(self):
        if self._close_delay > 0:
            await asyncio.sleep(self._close_delay)
        if self._close_raises:
            raise self._close_raises
        self.closed = True


class TestWorkerStop:
    def test_stop_clean(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.start()
            await w.stop()
            assert mgr.closed is True
            assert w._task is None
        asyncio.run(run())

    def test_stop_close_raises(self):
        async def run():
            mgr = FakeManager(close_raises=RuntimeError("boom"))
            w = MCPWorker(mgr)
            await w.start()
            await w.stop()
            assert w._task is None
        asyncio.run(run())

    def test_stop_after_stop(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.start()
            await w.stop()
            await w.stop()  # 第二次 stop 应直接 return
            assert w._task is None
        asyncio.run(run())

    def test_stop_not_started(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.stop()  # 未 start，直接 return
            assert w._task is None
        asyncio.run(run())

    def test_call_when_stopped_raises(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            with pytest.raises(RuntimeError, match="未运行"):
                await w.call("close")
        asyncio.run(run())


class TestWorkerCall:
    def test_call_ok(self):
        async def run():
            mgr = FakeManager()
            w = MCPWorker(mgr)
            await w.start()
            result = await w.call("close")
            assert result is None
            await w.stop()
        asyncio.run(run())
'@
  [System.IO.File]::WriteAllText((Resolve-Path "tests").Path + "\test_mcp_worker.py", $testCode, $utf8NoBom)
  Write-Host "  created: $testPath" -ForegroundColor Green
}

# ════════════════════════════════════════════════════════════
# 6. 验收
# ════════════════════════════════════════════════════════════
Write-Host "`n[6] 验收..." -ForegroundColor Yellow

Write-Host "  6.1 import 冒烟"
& $py -c "from mcp_client.worker import MCPWorker, MCPManagerProxy; from mcp_client.manager import MCPClientManager; from mcp_client.config import MCPServerConfig; import anyio; print('T6 imports ok, anyio.move_on_after:', hasattr(anyio, 'move_on_after'))"
if ($LASTEXITCODE -ne 0) { Rollback; throw "T6 import 失败" }

Write-Host "  6.2 worker 单测"
& $py -m pytest tests/test_mcp_worker.py -q
if ($LASTEXITCODE -ne 0) { Rollback; throw "test_mcp_worker 失败" }

Write-Host "  6.3 全量 pytest"
& $py -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) {
  Write-Host "  全量 pytest 失败（不阻断，人工确认）" -ForegroundColor Yellow
}

Write-Host "`n== T6 done ==" -ForegroundColor Green
Write-Host "  备份: $bk"
Write-Host "  下一步：重启后端验证 MCP 日志"