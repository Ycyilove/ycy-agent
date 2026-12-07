# 本地 Docker 沙箱后端

> 起因：E2B 不可用时，原代码日志说"回退本地沙箱"，但实际 `get_backend()` 返回 None，
> **根本没有本地沙箱**。本文实现真正的本地 Docker 沙箱，并修复日志与实现不一致。

## 一、后端选择逻辑（infra/sandbox.py）

```text
SANDBOX_BACKEND=e2b + key 有效  → E2B 云端微 VM
E2B 初始化失败 / key 缺失       → 自动回退 Docker
SANDBOX_BACKEND=docker / local  → Docker 容器
都不可用                        → None（run_python_code 不注册）
```

启动时清晰打印后端状态：
```text
[sandbox] ✅ 后端已生效: Docker(image=python:3.11-slim, network=none, memory=512m, cpus=1.0)
[sandbox] ⚠ 无可用沙箱（Docker 不可用: ...）→ run_python_code 工具将不会注册。
[loader]  run_python_code 未注册：无可用沙箱后端（...）。可配置 E2B_API_KEY 或安装 Docker 后重启。
```

新增诊断 API：`get_backend_name()` / `get_backend_status()`（可供 /api 查询）。

## 二、Docker 沙箱安全设计

每次执行创建**临时容器**，执行完即销毁（无跨任务状态污染）：

| 安全维度 | 实现 | 参数 |
|---|---|---|
| 网络隔离 | `--network none` | 禁止所有网络访问 |
| 文件系统 | `--read-only` + `--tmpfs /tmp` | 根只读，仅临时目录可写 |
| 资源限制 | `--memory 512m --cpus 1.0 --pids-limit 100` | 防 DoS |
| 权限降级 | `--user 65534:65534` | 非 root 运行 |
| 生命周期 | `--rm` + 超时兜底清理 | 容器不残留 |

**绝不本地 exec()**：属性链逃逸等同 RCE。

## 三、机制完善点（本次修复）

| 问题 | 修复 |
|---|---|
| 日志说"回退本地沙箱"但无实现 | local 模式真正启用 Docker |
| E2B 失败回退 Docker 的代码路径被 `mode in (docker,local)` 漏掉 | 加入 `e2b` 到回退条件 |
| SDK 的 `attach_socket` 用私有属性 `sock._sock`，跨版本脆弱 | 统一走 CLI `docker run --rm -i`，SDK 仅用于检测 |
| 超时后容器可能残留 | `_cleanup_leftovers()` 按 `agent-sandbox-*` 前缀清理（不碰用户容器） |
| loader 日志说"E2B 后端可用"不准确 | 改为打印实际后端名 |

## 四、配置项（.env / backend/config.py）

```env
SANDBOX_BACKEND=local       # e2b / docker / local
DOCKER_IMAGE=python:3.11-slim
DOCKER_MEMORY=512m
DOCKER_CPU=1.0
DOCKER_NETWORK=none
DOCKER_TIMEOUT=30
```

## 五、验证（未跑完整套件）

- 语法编译 + 导入冒烟：通过
- 安全参数完整性：6 项安全参数全部存在
- CLI 执行路径（mock）：成功返回结果与容器名
- 超时兜底：`_cleanup_leftovers` 被正确调用
- 残留清理：只清理 `agent-sandbox-*` 容器
- E2B 失败 → Docker 回退：修复后生效
- 无 Docker 时优雅降级：打印清晰原因，工具不注册

## 六、使用建议

当前环境无 Docker CLI/SDK，如需启用本地沙箱：
1. 安装 Docker Desktop 并启动
2. `pip install docker`（可选，CLI 也支持）
3. 重启服务，观察日志 `[sandbox] ✅ 后端已生效: Docker(...)`
4. `run_python_code` 工具将自动出现在工具目录
