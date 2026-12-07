# C 端通用工具集（系统 / 桌面）

> 起因：用户请求"关闭微信程序"，但工具目录中只有文件/网络/数据类工具，
> 没有任何系统进程管理能力，导致 Agent 无法执行该需求。
> 本文记录新增的 8 个通用工具及健壮性、安全设计。

## 一、工具清单

| 工具 | 类别 | 危险等级 | 说明 | 中文别名支持 |
|---|---|---|---|---|
| `list_processes` | system | safe | 列出进程，可按名称过滤、按内存排序 | ✅ 微信/QQ/Chrome... |
| `find_process` | system | safe | 按名查找进程，返回 PID 列表 | ✅ |
| `kill_process` | system | medium | 终止进程（按 PID 或名称），带白名单保护 | ✅ |
| `launch_app` | system | medium | 启动应用/打开文件/URL | ✅ |
| `get_system_info` | system | safe | 查询 OS/CPU/内存/磁盘 | — |
| `get_clipboard` | desktop | medium | 读取剪贴板（含敏感信息，需审批） | — |
| `set_clipboard` | desktop | safe | 写入剪贴板 | — |
| `send_notification` | desktop | safe | 发送系统通知 | — |

覆盖率：工具总数从 58 → 66，补齐"系统控制/桌面交互"两大类别。

## 二、健壮性设计

### 2.1 依赖降级链（关键）

| 能力 | 首选 | 降级路径 1 | 降级路径 2 | 全失败 |
|---|---|---|---|---|
| 进程列举 | psutil | Windows `tasklist` / Unix `ps` | — | 返回空列表 |
| 进程终止 | psutil.Process.terminate | `taskkill` / `kill` | — | 结构化失败 |
| 剪贴板 | pyperclip | PowerShell `Get/Set-Clipboard` / pbcopy / xclip | — | 明确错误提示 |
| 系统通知 | plyer | Windows Toast / osascript / notify-send | 服务端 print | 明确错误提示 |
| 启动应用 | os.startfile | shutil.which / xdg-open | 中文别名映射 | 明确错误提示 |

**所有工具永不抛异常**，统一返回 `{"success": bool, ...}`。

验证：当前环境未装 psutil，进程列举通过 `tasklist` 成功返回 448 个进程；
剪贴板通过 PowerShell 成功读写；通知通过 Windows Toast 成功弹出。

### 2.2 中文应用名映射

`_APP_ALIASES` 覆盖 20+ 高频应用：微信、QQ、支付宝、Chrome、Edge、钉钉、企业微信、
飞书、网易云音乐、腾讯会议、VS Code、资源管理器、记事本等。
用户说"关闭微信"→ 自动展开为 `WeChat.exe` / `WeChatAppEx.exe` / `wechat` 候选。

### 2.3 白名单保护（防误杀）

`_PROTECTED_NAMES` 禁止终止：
- Windows 系统核心进程（System / smss / csrss / svchost / explorer 等）
- Python / uvicorn 运行时（含 Agent 自身）
- 通用系统进程（init / systemd / kernel 等）

实测：`kill_process(name="python")` 被拒绝，返回 `protected=True`。

## 三、安全设计（与统一策略层一致）

### 3.1 危险分级

- 查询类（list/find/system_info）→ `safe`，无需确认
- 终止/启动类（kill/launch）→ `medium`，需审批
- 读剪贴板 → `medium`（可能含敏感信息）
- 写剪贴板/通知 → `safe`

### 3.2 策略层对齐

统一策略层 `tools/security/policy.py` 新增：
- `_BENIGN_WRITE_TOOLS` 豁免集：`set_clipboard` / `send_notification`
  虽含写语义（set/send）但无持久副作用，不触发审批。
- 这修复了"写剪贴板被误判为需审批"的策略噪声。

意图标签 `tools/semantics/tags.py` 补充 8 个工具标签
（process_read / process_kill / app_launch / system_info / clipboard_* / notify），
使 `find_tools_by_intent("process_kill")` 能命中 `kill_process`。

## 四、端到端验证（关闭微信场景）

```text
用户："关闭微信程序"
  1. 意图标签 process_kill → 命中 kill_process          ✅
  2. find_process(name='微信') → 找到 7 个进程          ✅
  3. 安全画像: danger=medium, needs_confirmation=True   ✅
  4. gateway.check → needs_approval=True（触发弹框）    ✅
  5. 用户批准后 → kill_process 执行（mock 验证调用链）  ✅
  6. 误杀保护: kill_process(name='python') → 拒绝       ✅
```

## 五、改动文件

| 文件 | 改动 |
|---|---|
| `tools/tools_def/system.py`（新增） | 5 个系统工具（进程/应用/系统信息） |
| `tools/tools_def/desktop.py`（新增） | 3 个桌面工具（剪贴板/通知） |
| `tools/loader.py` | 注册 8 个新工具 + 更新 `__all__` |
| `tools/security/policy.py` | 良性写豁免集 |
| `tools/semantics/tags.py` | 8 个意图标签 + 工具映射 |
| `requirements.txt` | psutil / pyperclip / plyer（均可选，有 fallback） |

## 六、验证结果

- 语法编译：全部通过
- 导入冒烟：9 个模块全部 OK
- 端到端"关闭微信"链路：全部通过
- 未执行完整测试套件（按用户偏好）

## 七、后续建议

- 若要终端命令执行能力（run_command），需配合沙箱——当前 E2B 不可用，
  本地 exec 有 RCE 风险，暂不提供。
- 更强的 GUI 自动化（窗口切换、点击）可考虑 pyautogui，但需沙箱与审批策略配套。
