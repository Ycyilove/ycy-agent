"""Persistent MCP client sessions and dynamic ToolAgent registration."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional

import anyio

from .config import MCPServerConfig

logger = logging.getLogger(__name__)


@dataclass
class MCPConnection:
    stack: AsyncExitStack
    session: Any
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class MCPToolSpec:
    public_name: str
    server_name: str
    remote_name: str
    description: str
    input_schema: dict
    read_only_hint: bool = False
    idempotent_hint: bool = False
    essential_when: tuple = ()
    capability_tags: tuple = ()


class MCPClientManager:
    """Connect to configured servers and expose their tools to the tool registry."""

    def __init__(self, configs: List[MCPServerConfig]):
        self.configs = {config.name: config for config in configs}
        self._static_configs = set(self.configs.keys())
        self.connections: Dict[str, MCPConnection] = {}
        self.tools: Dict[str, MCPToolSpec] = {}
        self.server_tool_names: Dict[str, set[str]] = {}
        self.resources: Dict[str, list] = {}
        self.resource_templates: Dict[str, list] = {}
        self.statuses: Dict[str, dict] = {
            config.name: {
                "name": config.name,
                "transport": config.transport,
                "status": "configured",
                "tools": 0,
                "resources": 0,
            }
            for config in configs
        }

    def register_config(self, config: MCPServerConfig) -> None:
        """运行时注册一个未预先配置的 MCP 服务器。幂等。"""
        if config.name in self.configs:
            return
        self.configs[config.name] = config
        self.statuses[config.name] = {
            "name": config.name,
            "transport": config.transport,
            "status": "configured",
            "tools": 0,
            "resources": 0,
        }

    def unregister_config(self, server_name: str) -> None:
        """移除运行时注册的 MCP 服务器。调用方需先 disconnect。"""
        self.configs.pop(server_name, None)
        self.statuses.pop(server_name, None)
        self.connections.pop(server_name, None)
        self.tools = {
            k: v for k, v in self.tools.items() if v.server_name != server_name
        }
        self.server_tool_names.pop(server_name, None)
        self.resources.pop(server_name, None)
        self.resource_templates.pop(server_name, None)

    def has_server(self, server_name: str) -> bool:
        return server_name in self.configs

    @staticmethod
    def _headers(config: MCPServerConfig) -> dict[str, str]:
        """构造 HTTP 请求头。

        优先级：headers（明文值）> header_env（环境变量引用）。
        同名时 headers 覆盖 header_env，方便用户用 headers 临时覆盖。
        """
        resolved: dict[str, str] = {}

        # 1) 环境变量引用
        for header, environment_name in config.header_env.items():
            value = os.getenv(environment_name)
            if value:
                resolved[header] = value

        # 2) 明文值（优先级更高）
        for header, value in config.headers.items():
            if value:
                resolved[header] = value

        return resolved

    @staticmethod
    def _redact_url(url: Optional[str]) -> str:
        """脱敏 URL，用于日志。

        去掉 userinfo（user:pass@）和 query 里的敏感参数，
        防止 Key 被打进日志。
        """
        if not url:
            return ""
        try:
            from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode
            parsed = urlparse(url)
            # 去掉 userinfo
            netloc = parsed.hostname or ""
            if parsed.port:
                netloc = f"{netloc}:{parsed.port}"
            # query 里的敏感 key 替换为 ***
            _SENSITIVE = ("key", "token", "secret", "password", "auth", "api_key", "apikey")
            qsl = [
                (k, "***" if any(s in k.lower() for s in _SENSITIVE) else v)
                for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            ]
            return urlunparse((
                parsed.scheme, netloc, parsed.path,
                parsed.params, urlencode(qsl), parsed.fragment,
            ))
        except Exception:
            return "<unparseable-url>"

    # ── 安全：stdio MCP 只继承白名单环境变量 ──
    _SAFE_ENV_KEYS = frozenset({
        "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP",
        "PYTHONPATH", "PYTHONIOENCODING", "NODE_PATH", "SYSTEMROOT",
        "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
    })

    @classmethod
    def _stdio_env(cls, config: MCPServerConfig) -> dict[str, str]:
        """构造 stdio 子进程的环境变量。

        语义：env_from 是 {子进程变量名: 本机环境变量名}。
        - 白名单保留运行必需的系统变量（PATH/HOME 等）
        - env_from 显式注入业务 Key
        - 若本机不存在对应环境变量，记 warning（便于排查"Key 没生效"）
        """
        env: dict[str, str] = {
            k: v for k, v in os.environ.items() if k in cls._SAFE_ENV_KEYS
        }
        for target_name, source_name in config.env_from.items():
            source_value = os.getenv(source_name)
            if source_value:
                env[target_name] = source_value
            else:
                logger.warning(
                    "[dsh][mcp] env_from 未生效: server=%s, "
                    "子进程变量 %s 期望从本机环境变量 %s 取值，但该变量不存在",
                    config.name, target_name, source_name,
                )
        # 明文 env 直接注入（优先级低于 env_from 解析结果，用 setdefault 不覆盖）
        if getattr(config, "env", None):
            for target_name, value in config.env.items():
                env.setdefault(target_name, value)
        return env

    async def _connect_once(self, config: MCPServerConfig) -> MCPConnection:
        logger.info(
            "[dsh][mcp] _connect_once start: name=%s transport=%s url=%s",
            config.name, config.transport, self._redact_url(config.url),
        )

        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.sse import sse_client
            from mcp.client.stdio import stdio_client
            from mcp.client.streamable_http import streamable_http_client
            from httpx2 import AsyncClient
        except ImportError as error:
            raise RuntimeError("MCP 客户端未安装，请执行 pip install mcp") from error

        stack = AsyncExitStack()
        await stack.__aenter__()

        try:
            if config.transport == "stdio":
                from mcp.client.stdio import stdio_client, StdioServerParameters

                # env 只使用白名单 + env_from 注入，不再合并全量 os.environ。
                # 原因：{**os.environ, **_stdio_env()} 会让白名单失效，
                # 且容易让人误判 Key 是否真的传给了子进程。
                params = StdioServerParameters(
                    command=config.command,
                    args=list(config.args),
                    env=self._stdio_env(config),
                )

                read_stream, write_stream = await stack.enter_async_context(
                    stdio_client(params)
                )
                logger.info("[dsh][mcp] stdio_client ready: %s", config.name)
            elif config.transport == "sse":
                logger.info(
                    "[dsh][mcp] entering sse_client: %s",
                    self._redact_url(config.url),
                )
                read_stream, write_stream = await stack.enter_async_context(
                    sse_client(
                        config.url,
                        headers=self._headers(config),
                        timeout=config.connect_timeout,
                    )
                )
                logger.info("[dsh][mcp] sse_client ready: %s", config.name)
            else:
                logger.info(
                    "[dsh][mcp] creating AsyncClient: %s",
                    self._redact_url(config.url),
                )
                http_client = await stack.enter_async_context(
                    AsyncClient(
                        headers=self._headers(config),
                        timeout=config.connect_timeout,
                    )
                )
                logger.info(
                    "[dsh][mcp] entering streamable_http_client: %s",
                    self._redact_url(config.url),
                )
                streams = await stack.enter_async_context(
                    streamable_http_client(
                        config.url,
                        http_client=http_client,
                    )
                )
                logger.info(
                    "[dsh][mcp] streamable_http_client ready: %s", config.name,
                )
                if isinstance(streams, tuple) and len(streams) >= 2:
                    read_stream, write_stream = streams[0], streams[1]
                else:
                    raise RuntimeError(
                        f"streamable_http_client 返回值异常: {streams!r}"
                    )

            logger.info("[dsh][mcp] entering ClientSession: %s", config.name)
            # 超时交给 MCP SDK 自己的 read_timeout_seconds（anyio.fail_after），
            # 不在外层再用 anyio cancel scope 包住整个连接过程。
            session = await stack.enter_async_context(
                ClientSession(
                    read_stream,
                    write_stream,
                    read_timeout_seconds=timedelta(
                        seconds=config.connect_timeout,
                    ),
                )
            )
            logger.info("[dsh][mcp] calling session.initialize(): %s", config.name)
            start_time = asyncio.get_event_loop().time()
            try:
                await session.initialize()
                elapsed = asyncio.get_event_loop().time() - start_time
                logger.info("[dsh][mcp] session.initialize() done in %.2fs: %s", elapsed, config.name)
            except Exception as e:
                elapsed = asyncio.get_event_loop().time() - start_time
                logger.error("[dsh][mcp] session.initialize() failed after %.2fs: %s", elapsed, config.name)
                raise
            return MCPConnection(stack=stack, session=session)

        except BaseException:
            # 最佳实践：在异常发生时，必须在同一个 Task 中清理 stack
            # 使用 shield 防止清理过程被外部取消打断
            try:
                with anyio.CancelScope(shield=True):
                    await stack.aclose()
            except Exception as cleanup_error:
                logger.debug(
                    "[dsh][mcp] _connect_once cleanup ignored: %s",
                    cleanup_error,
                )
            raise

    async def connect(self, server_name: str) -> None:
        config = self.configs[server_name]
        last_error: Optional[BaseException] = None

        # 关键：不要在 _connect_once 外面套 anyio.move_on_after / asyncio.wait_for。
        # stdio/sse 客户端用 anyio task group，外层取消会让 cancel scope
        # 在错误 task 退出，产生 "Attempted to exit a cancel scope ..."。
        # 超时已下沉到 ClientSession(read_timeout_seconds=connect_timeout)。
        for attempt in range(config.retries + 1):
            try:
                connection = await self._connect_once(config)
                self.connections[server_name] = connection
                self.statuses[server_name].update(
                    {"status": "connected", "error": None}
                )
                return

            except Exception as error:
                # CancelledError 继承 BaseException，不会被这里吞掉
                last_error = error
                logger.warning(
                    "[dsh][mcp] connect %s attempt %d/%d failed: %s: %s",
                    server_name, attempt + 1, config.retries + 1,
                    type(error).__name__, error,
                )
                if attempt < config.retries:
                    await asyncio.sleep(2 ** attempt)

        self.statuses[server_name].update(
            {"status": "error", "error": str(last_error)}
        )
        assert last_error is not None
        raise last_error

    async def discover(
        self,
        server_name: str,
        register_tool: Callable[..., Any],
        unregister_tool: Optional[Callable[[str], Any]] = None,
    ) -> None:
        connection = self.connections[server_name]
        config = self.configs[server_name]

        async with connection.lock:
            result = await asyncio.wait_for(
                connection.session.list_tools(),
                timeout=config.call_timeout,
            )

        server_tools = []
        if unregister_tool:
            for old_name in self.server_tool_names.get(server_name, set()):
                unregister_tool(old_name)
                self.tools.pop(old_name, None)

        # 只读能力推断：MCP server 不一定声明 readOnlyHint，
        # 按 remote_name 的语义补一个兜底，避免 ask 模式（只允许 safe）
        # 把所有搜索/抓取/读取类工具都过滤掉。
        _READ_ONLY_NAME_HINTS = (
            "search", "query", "fetch", "extract", "crawl", "map",
            "read", "get", "list", "info", "stat", "research",
            "news", "lookup", "find",
        )
        _WRITE_NAME_HINTS = (
            "write", "create", "update", "delete", "remove",
            "move", "rename", "edit", "patch", "save", "insert",
            "append", "upload", "post", "put",
        )

        # ── MCP 工具元数据：只声明 capability_tags ──
        # essential_when 由 register_tool 里自动推导（从 capability_tags），
        # 不再手动维护。新增 MCP 工具只需要写 capability_tags。
        _MCP_TOOL_META = {
            "create_pptx": {
                "capability_tags": (
                    "generate", "presentation", "ppt", "pptx",
                    "slide", "slides", "deck", "powerpoint",
                ),
            },
            "create_word": {
                "capability_tags": (
                    "generate", "document", "docx", "word", "report",
                ),
            },
            "create_excel": {
                "capability_tags": (
                    "generate", "spreadsheet", "xlsx", "excel",
                    "sheet", "table", "csv",
                ),
            },
            "create_book": {
                "capability_tags": ("generate", "document", "book", "epub"),
            },
            "convert_to_pdf": {
                "capability_tags": ("convert", "pdf"),
            },
            "read_office": {
                "capability_tags": ("read", "document", "office"),
            },
            "read_pdf": {
                "capability_tags": ("read", "pdf", "document"),
            },
            "edit_pptx": {
                "capability_tags": ("modify", "presentation", "ppt"),
            },
            "edit_word": {
                "capability_tags": ("modify", "document", "docx"),
            },
            "edit_excel": {
                "capability_tags": ("modify", "spreadsheet", "excel"),
            },
            "write_file": {
                "capability_tags": ("generate", "file", "write"),
            },
            "read_file": {
                "capability_tags": ("read", "file"),
            },
            "search": {
                "capability_tags": ("query", "search", "web"),
            },
            "search_news": {
                "capability_tags": ("query", "search", "news"),
            },
            "render_document": {
                "capability_tags": ("generate", "pdf", "document"),
            },
        }

        def _infer_read_only(remote_name: str, declared: bool) -> bool:
            if declared:
                return True
            low = (remote_name or "").lower()
            if any(h in low for h in _WRITE_NAME_HINTS):
                return False
            return any(h in low for h in _READ_ONLY_NAME_HINTS)

        # 用闭包包装 handler，确保空参数调用也能正确传递
        def _make_handler(pub_name: str):
            async def _handler(**kwargs):
                return await self.call_tool(pub_name, kwargs)
            return _handler

        # ── 单次循环：构造 spec + 写入 self.tools + register_tool ──
        for tool in getattr(result, "tools", []):
            raw = tool.model_dump(by_alias=True)
            annotations = raw.get("annotations") or {}
            public_name = f"mcp__{server_name}__{tool.name}"
            _declared_read_only = bool(annotations.get("readOnlyHint", False))
            _read_only = _infer_read_only(tool.name, _declared_read_only)
            if _read_only and not _declared_read_only:
                logger.info(
                    "[dsh][mcp] inferred read-only tool: %s (server=%s, "
                    "no readOnlyHint declared)",
                    public_name, server_name,
                )

            # 按 remote_name 查 capability_tags；essential_when 自动推导
            # ── capability_tags / essential_when 三级 fallback ──
            # 1. _MCP_TOOL_META 里手写的（静态 MCP，如 office-worker）
            # 2. config.capability_tags（动态发现的 server，由 registry_client
            #    从 description 推断）
            # 3. 都没有 → infer_essential_when 靠 name+description 推断
            _tool_meta = _MCP_TOOL_META.get((tool.name or "").lower(), {})
            _caps = tuple(_tool_meta.get("capability_tags", ()))
            if not _caps:
                _caps = tuple(getattr(config, "capability_tags", ()) or ())
            try:
                from tools.discovery.semantics import infer_essential_when
                _essential = infer_essential_when(
                    tool.name or "",
                    tool.description or "",
                    _caps,
                )
                # 如果 _MCP_TOOL_META 里显式写了 essential_when，优先用它
                _explicit = _tool_meta.get("essential_when")
                if _explicit:
                    _essential = tuple(_explicit)
            except Exception:
                logger.exception(
                    "[dsh][mcp] infer_essential_when failed for %s", tool.name,
                )
                _essential = ()
            spec = MCPToolSpec(
                public_name=public_name,
                server_name=server_name,
                remote_name=tool.name,
                description=tool.description or "MCP 外部工具",
                input_schema=raw.get("inputSchema", {}),
                read_only_hint=_read_only,
                idempotent_hint=bool(annotations.get("idempotentHint", False)),
                essential_when=_essential,
                capability_tags=_caps,
            )
            self.tools[public_name] = spec
            server_tools.append(spec)

            properties = spec.input_schema.get("properties", {})

            register_tool(
                name=spec.public_name,
                description=f"[MCP:{server_name}] {spec.description}",
                parameters=properties,
                input_schema=spec.input_schema,
                handler=_make_handler(spec.public_name),
                origin="mcp",
                danger_level="safe" if spec.read_only_hint else "high",
                idempotent=spec.idempotent_hint,
                essential_when=_essential,
                capability_tags=_caps,
                # P2-2：注册事务完成前置为未就绪，避免半完成态被 shortlist 召回
                ready=False,
            )

        self.server_tool_names[server_name] = {
            spec.public_name for spec in server_tools
        }
        self.statuses[server_name]["tools"] = len(server_tools)

        try:
            async with connection.lock:
                resource_result = await asyncio.wait_for(
                    connection.session.list_resources(),
                    timeout=config.call_timeout,
                )
            self.resources[server_name] = [
                item.model_dump(by_alias=True)
                for item in getattr(resource_result, "resources", [])
            ]
        except Exception as error:
            logger.warning("MCP resource discovery failed for %s: %s", server_name, error)
            self.resources[server_name] = []

        try:
            async with connection.lock:
                template_result = await asyncio.wait_for(
                    connection.session.list_resource_templates(),
                    timeout=config.call_timeout,
                )
            self.resource_templates[server_name] = [
                item.model_dump(by_alias=True)
                for item in getattr(template_result, "resourceTemplates", [])
            ]
        except Exception as error:
            logger.warning(
                "MCP resource template discovery failed for %s: %s",
                server_name,
                error,
            )
            self.resource_templates[server_name] = []

        self.statuses[server_name]["resources"] = (
            len(self.resources[server_name])
            + len(self.resource_templates[server_name])
        )

        # P2-2：连接事务全部完成（工具 + 资源 + 模板均已发现），
        # 此刻才把工具标记为就绪。注册期若失败，工具保持 ready=False 不会被召回。
        try:
            mark_ready = getattr(register_tool, "mark_ready", None)
            if callable(mark_ready):
                mark_ready([spec.public_name for spec in server_tools])
        except Exception:
            logger.exception("[dsh][mcp] mark_ready failed for %s", server_name)

    @staticmethod
    def _split_public_name(public_name: str) -> tuple[str, str, str]:
        """把 mcp__<server>__<tool> 拆成 (prefix, server_name, remote_name)。

        支持 server_name 里含 "-" 等非下划线字符。
        使用 split("__", 2) 保证只按前两个 __ 分割，
        这样 remote_name 里即使有 __ 也不会被误切。
        """
        if not isinstance(public_name, str) or not public_name.startswith("mcp__"):
            raise ValueError(f"不是合法的 MCP 工具名: {public_name!r}")
        parts = public_name.split("__", 2)
        if len(parts) != 3:
            raise ValueError(f"MCP 工具名格式错误: {public_name!r}")
        return parts[0], parts[1], parts[2]

    async def call_tool(self, public_name: str, arguments: dict):
        """调用 MCP 工具。

        关键设计：
        - 不依赖 self.tools[public_name]（会 KeyError）
          因为 MCP 服务器可能返回未在 tools/list 里列出的工具名
          （例如 A2AWire 的 confirm_keys_persisted）。
        - 直接从 public_name 解析 server_name 和 remote_name。
        - spec 变成可选，仅用于拿 idempotent_hint。
        """
        _, server_name, remote_name = self._split_public_name(public_name)

        config = self.configs.get(server_name)
        if config is None:
            raise RuntimeError(
                f"未配置的 MCP 服务: {server_name} (来自 {public_name})"
            )

        connection = self.connections.get(server_name)
        if connection is None:
            raise RuntimeError(
                f"MCP 服务未连接: {server_name} (来自 {public_name})"
            )

        # spec 可选：在 tools/list 里就取 idempotent_hint，否则默认 False
        spec = self.tools.get(public_name)
        idempotent_hint = spec.idempotent_hint if spec else False

        if spec is None:
            # ── 安全：只允许 config 显式声明的隐藏工具 ──
            allowed_hidden = getattr(config, "allow_hidden_tools", ())
            if remote_name not in allowed_hidden:
                raise RuntimeError(
                    f"工具 {remote_name} 未在 tools/list 中声明，拒绝调用"
                )
            logger.info(
                "[dsh][mcp] on-demand tool call: %s "
                "(allowed hidden; server=%s, remote=%s)",
                public_name, server_name, remote_name,
            )

        last_error = None
        for attempt in range(config.retries + 1):
            try:
                async with connection.lock:
                    result = await asyncio.wait_for(
                        connection.session.call_tool(
                            remote_name,
                            arguments or {},
                        ),
                        timeout=config.call_timeout,
                    )
                return self._normalize_mcp_result(result.model_dump(by_alias=True))
            except (OSError, TimeoutError, ConnectionError) as error:
                last_error = error
                if not idempotent_hint or attempt >= config.retries:
                    raise
                await asyncio.sleep(2 ** attempt)

        # 理论不可达（循环里已经 raise），仅为静态检查
        raise last_error or RuntimeError("MCP call_tool failed")

    @staticmethod
    def _normalize_mcp_result(payload: dict) -> dict:
        """把 MCP 的标准返回结构标准化，让 ToolAgent 能正确判断 success。

        MCP 返回形如：
            {
                "content": [{"type": "text", "text": "..."}],
                "structuredContent": {...},
                "isError": False,
                "resultType": "complete"
            }

        当 isError=true，或 structuredContent.message_detail 说明缺少认证/参数时，
        把 success 设为 false，让上层能识别这是"未完成"状态。

        为什么需要这个转换：
        - MCP 用 HTTP 200 + isError 字段表示业务失败，和 ToolAgent 的
          success 字段语义不同
        - A2AWire 这类引导式服务器既返回 message_detail 又返回 next_action，
          这种情况应该保留 success=true，让模型继续推进
        """
        if not isinstance(payload, dict):
            return payload

        if "success" in payload:
            return payload

        is_error = bool(payload.get("isError"))
        structured = payload.get("structuredContent")
        message_detail = ""
        if isinstance(structured, dict):
            message_detail = str(structured.get("message_detail") or "")

        # 认证类错误必须同时命中「缺失/无效」+「凭证类名词」，
        # 否则 "invalid parameter" 会被误判成认证失败。
        _AUTH_MISSING = (
            "missing", "required", "unauthenticated", "unauthorized",
            "not registered", "expired", "forbidden",
        )
        _AUTH_CREDENTIAL = (
            "api key", "api-key", "apikey", "token", "bearer",
            "credential", "auth", "secret",
        )
        detail_lower = message_detail.lower()
        has_missing = any(kw in detail_lower for kw in _AUTH_MISSING)
        has_cred = any(kw in detail_lower for kw in _AUTH_CREDENTIAL)
        needs_auth = has_missing and has_cred

        has_next_action = (
            isinstance(structured, dict)
            and isinstance(structured.get("next_action"), dict)
        )

        # 从 content 里提取错误文本作为兜底：
        # 很多 MCP 服务器不填 structuredContent.message_detail，
        # 而是把真实错误写在 content[0].text 里。
        # 不提取会导致错误信息丢失，模型无法判断问题原因。
        content_text = ""
        content_blocks = payload.get("content") or []
        if isinstance(content_blocks, list):
            for block in content_blocks:
                if isinstance(block, dict) and block.get("type") == "text":
                    t = block.get("text") or ""
                    if t:
                        content_text = t
                        break

        if is_error:
            payload["success"] = False
            payload["error"] = (
                message_detail
                or content_text
                or "MCP 工具返回错误（isError=true）"
            )
        elif needs_auth and not has_next_action:
            payload["success"] = False
            payload["error"] = message_detail or content_text
        else:
            payload["success"] = True

        return payload

    async def read_resource(self, server_name: str, uri: str):
        connection = self.connections.get(server_name)
        if connection is None:
            raise RuntimeError(f"MCP 服务未连接: {server_name}")
        config = self.configs[server_name]
        async with connection.lock:
            result = await asyncio.wait_for(
                connection.session.read_resource(uri),
                timeout=config.call_timeout,
            )
        return result.model_dump(by_alias=True)

    async def refresh(
        self,
        server_name: str,
        register_tool: Callable[..., Any],
        unregister_tool: Optional[Callable[[str], Any]] = None,
    ):
        await self.disconnect(server_name)
        await self.connect(server_name)
        await self.discover(server_name, register_tool, unregister_tool)

    async def start(
        self,
        register_tool: Callable[..., Any],
        unregister_tool: Optional[Callable[[str], Any]] = None,
    ) -> None:
        """并行启动所有已启用的 MCP 服务器。

        关键改进：
        1. 使用 asyncio.gather 并行连接，大幅缩短启动时间。
        2. 使用 return_exceptions=True 确保单个服务器失败不会中断整体流程。
        3. 统一的异常处理和状态更新。
        """
        
        # 1. 预处理：标记禁用的服务器
        disabled_servers = []
        active_tasks = []
        
        for server_name, config in self.configs.items():
            if not getattr(config, "enabled", True):
                logger.info("[dsh][mcp] skip disabled server: %s", server_name)
                self.statuses[server_name].update(
                    {"status": "disabled", "enabled": False}
                )
                disabled_servers.append(server_name)
            else:
                # 为每个活跃服务器创建一个异步任务
                active_tasks.append(
                    self._connect_and_discover_single(
                        server_name, register_tool, unregister_tool
                    )
                )

        # 2. 并行执行所有连接和发现任务
        if active_tasks:
            logger.info("[dsh][mcp] starting %d MCP servers in parallel...", len(active_tasks))
            
            # gather 会等待所有任务完成，return_exceptions=True 防止一个失败导致全部取消
            results = await asyncio.gather(*active_tasks, return_exceptions=True)
            
            # 3. 处理结果
            # 注意：results 的顺序与 active_tasks 一致，我们需要映射回 server_name
            # 为了简单起见，我们在 _connect_and_discover_single 内部处理状态更新
            # 这里只需要记录总体日志即可
            
        logger.info("[dsh][mcp] start process completed.")

    async def _connect_and_discover_single(
        self,
        server_name: str,
        register_tool: Callable[..., Any],
        unregister_tool: Optional[Callable[[str], Any]] = None,
    ) -> None:
        """单个服务器的连接与发现逻辑（供并行调用）。"""
        try:
            logger.info("[dsh][mcp] attempting to connect: %s", server_name)
            await self.connect(server_name)
            
            logger.info("[dsh][mcp] discovering tools for: %s", server_name)
            await self.discover(server_name, register_tool, unregister_tool)
            
            logger.info("[dsh][mcp] successfully started: %s", server_name)
            
        except Exception as error:
            logger.exception("MCP server unavailable: %s", server_name)
            
            # 确保如果 connect 成功但 discover 失败，也能清理残留连接
            if server_name in self.connections:
                await self.disconnect(server_name)
                
            self.statuses[server_name].update(
                {"status": "error", "error": str(error)}
            )
            
    async def disconnect(self, server_name: str) -> None:
        """断开与指定 MCP 服务器的连接。"""
        connection = self.connections.pop(server_name, None)
        if connection is not None:
            logger.info("[dsh][mcp] disconnecting server: %s", server_name)
            
            # 最佳实践：使用 shield 保护清理过程，防止外部取消导致清理中断
            # 同时捕获特定的 RuntimeError，因为 anyio 在跨 Task 关闭时可能会报此错
            try:
                with anyio.CancelScope(shield=True):
                    await connection.stack.aclose()
            except RuntimeError as e:
                # 这是 anyio 的经典报错：Attempted to exit a cancel scope...
                # 通常意味着资源已经在其他地方被清理，或者 Task 边界不一致
                if "cancel scope" in str(e).lower():
                    logger.debug(
                        "[dsh][mcp] disconnect %s: cancel scope cleanup skipped (expected behavior)",
                        server_name
                    )
                else:
                    logger.warning(
                        "[dsh][mcp] disconnect %s: unexpected RuntimeError: %s",
                        server_name, e
                    )
            except BaseExceptionGroup as eg:
                # 处理 anyio Task Group 的异常组
                logger.warning(
                    "[dsh][mcp] disconnect %s: taskgroup close error: %s",
                    server_name, eg
                )
            except Exception:
                logger.exception(
                    "[dsh][mcp] disconnect %s: unexpected close error",
                    server_name
                )
        
        self.statuses.get(server_name, {}).update({"status": "disconnected"})


    async def close(self) -> None:
        # 顺序关闭，不能用 gather 起新 task：那会让 cancel scope 在
        # 另一个 task 退出，触发 "Attempted to exit cancel scope ..."。
        for server_name in list(self.connections):
            try:
                await self.disconnect(server_name)
            except Exception:
                logger.exception(
                    "[dsh][mcp] close: disconnect %s failed", server_name,
                )

    def status(self) -> List[dict]:
        return list(self.statuses.values())

    def get_tools_by_servers(self, server_names: set) -> List[MCPToolSpec]:
        """根据服务器名称集合过滤工具"""
        filtered_tools = []
        for tool_spec in self.tools.values():
            if tool_spec.server_name in server_names:
                filtered_tools.append(tool_spec)
        return filtered_tools