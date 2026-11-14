"""LLM Provider：在线（OpenAI 兼容）+ 本地 + 多模态。

重构点：
    - generate(messages, tools=None, tool_choice="auto")
        * tools 为空 → 返回字符串（兼容旧调用）
        * tools 非空 → 原生 function calling，返回 {"message": {...}}
    - stream_generate 错误抛异常，不 yield error data
    - 不在 _add_mode_prompt 里强制前置 system prompt
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from core import ports

logger = logging.getLogger(__name__)


def _cfg():
    cfg = ports.get_config()
    if cfg is None:
        raise RuntimeError("core.ports.config 未注入")
    return cfg


from .local_model import get_local_model_service, ModelSource


class ContextLengthExceeded(RuntimeError):
    pass


class ModelScopeLLM:
    def __init__(self, model: Optional[str] = None, temperature: float = 0.7, max_tokens: int = 2048):
        if model is None:
            model = _cfg().DEFAULT_MODEL
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.use_local = _cfg().MODEL_SOURCE == ModelSource.LOCAL
        self.is_rate_limited = self._is_rate_limited_model(model)
        self.llm = None
        self.local_service = None
        if self.use_local:
            self.local_service = get_local_model_service(_cfg().LOCAL_MODEL_CONFIG)

    @staticmethod
    def _is_rate_limited_model(model: str) -> bool:
        if not model:
            return False
        m = model.lower()
        return "qwen" in m


    def _ensure_llm(self):
        if self.llm is not None:
            return
        try:
            from infra.lazy_loader import ensure_module_loaded_sync
            ensure_module_loaded_sync("langchain_openai")
        except Exception:
            pass
        from langchain_openai import ChatOpenAI
        _cfg_obj = _cfg()
        _BAILIAN_MODELS = {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1017", "qwen3.8-flash", "qwen3.8-27b"}
        _use_bailian = self.model in _BAILIAN_MODELS
        _use_modelscope = (not _use_bailian) and (
            self.model.startswith("deepseek-ai/")
            or self.model.startswith("Qwen/Qwen3-235B")
            or self.model.startswith("Qwen/Qwen3.5")
        )
        if _use_bailian:
            _api_key = _cfg_obj.BAILIAN_API_KEY
            _base_url = _cfg_obj.BAILIAN_BASE_URL
        elif _use_modelscope:
            _api_key = _cfg_obj.MODESCOPE_API_KEY
            _base_url = _cfg_obj.MODESCOPE_BASE_URL
        else:
            _api_key = _cfg_obj.SILICONFLOW_API_KEY
            _base_url = _cfg_obj.SILICONFLOW_BASE_URL
        _route = "Bailian" if _use_bailian else ("ModelScope" if _use_modelscope else "SiliconFlow")
        logger.info("[provider] routing model=%s to %s", self.model, _route)
        self.llm = ChatOpenAI(
            model=self.model,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            api_key=_api_key,
            base_url=_base_url,
            max_retries=0,  # disabled; retries handled in Decider
            timeout=120,
        )

    # ── 新接口：有 tools 走 function calling ──

    def generate(
        self,
        messages: List[Dict[str, Any]],
        *,
        tools: Optional[List[Dict[str, Any]]] = None,
        tool_choice: str = "auto",
        mode: str = "quick",
        timeout: Optional[float] = None,
    ) -> Any:
        if tools:
            return self._generate_with_tools(
                messages, tools=tools, tool_choice=tool_choice, timeout=timeout
            )
        # 兼容旧调用：返回字符串
        processed = self._add_mode_prompt(messages, mode)
        if self.use_local:
            if not self.local_service or not self.local_service.is_loaded:
                raise RuntimeError("本地模型未加载")
            return self.local_service.generate(processed)
        self._ensure_llm()
        try:
            return self.llm.invoke(
                self._convert_to_langchain(processed),
                config=self._langchain_config(timeout=timeout),
            ).content
        except Exception as e:
            self._raise_if_context(e)
            raise

    def _generate_with_tools(self, messages, *, tools, tool_choice, timeout):
        self._ensure_llm()
        bound = self.llm.bind(tools=tools, tool_choice=tool_choice)
        try:
            resp = bound.invoke(
                self._convert_to_langchain(messages),
                config=self._langchain_config(timeout=timeout),
            )
        except Exception as e:
            self._raise_if_context(e)
            raise

        tool_calls = []
        for tc in (getattr(resp, "tool_calls", None) or []):
            tool_calls.append({
                "id": tc.get("id") or "",
                "type": "function",
                "function": {
                    "name": tc.get("name") or "",
                    "arguments": json.dumps(
                        tc.get("args") or {}, ensure_ascii=False
                    ),
                },
            })

        msg: Dict[str, Any] = {
            "role": "assistant",
            "content": resp.content or "",
        }
        if tool_calls:
            msg["tool_calls"] = tool_calls
        # extract token usage from LangChain AIMessage
        usage = {}
        meta = getattr(resp, "response_metadata", None) or {}
        tok = meta.get("token_usage") or meta.get("usage") or {}
        if isinstance(tok, dict) and tok:
            usage = {
                "prompt_tokens": int(tok.get("prompt_tokens") or 0),
                "completion_tokens": int(tok.get("completion_tokens") or 0),
                "total_tokens": int(tok.get("total_tokens") or 0),
            }
        result = {"message": msg}
        if usage:
            result["usage"] = usage
        return result

    def _raise_if_context(self, e: Exception):
        err = str(e).lower()
        if any(k in err for k in (
            "context_length", "maximum context", "too many tokens",
            "reduce the length", "prompt is too long",
        )):
            raise ContextLengthExceeded(f"prompt 超 context 上限：{str(e)[:200]}") from e

    # ── 流式（保留原样，错误抛异常）──

    def stream_generate(self, messages, mode="quick", timeout=None):
        processed = self._add_mode_prompt(messages, mode)
        if self.use_local:
            if not self.local_service or not self.local_service.is_loaded:
                raise RuntimeError("本地模型未加载")
            yield from self.local_service.stream_generate(processed)
            return
        self._ensure_llm()
        try:
            for chunk in self.llm.stream(
                self._convert_to_langchain(processed),
                config=self._langchain_config(timeout=timeout),
            ):
                if chunk.content:
                    yield f"data: {json.dumps({'text': chunk.content}, ensure_ascii=False)}\n\n"
        except Exception as error:
            self._raise_if_context(error)
            raise
        yield "data: [DONE]\n\n"

    def _add_mode_prompt(self, messages, mode="quick"):
        sys_prompt = (
            self.QUICK_RESPONSE_PROMPT if mode == "quick"
            else self.DEEP_THINKING_PROMPT
        )
        return [{"role": "system", "content": sys_prompt}, *messages]

    QUICK_RESPONSE_PROMPT = "你是一个高效的AI助手，请直接、简洁地回答用户问题。"
    DEEP_THINKING_PROMPT = (
        "你是一个善于深度思考的AI助手，请先分析问题再给出结论。"
    )

    @staticmethod
    def _langchain_config(timeout=None):
        cfg: dict = {}
        try:
            from infra.observability import get_callback_handler
            h = get_callback_handler()
            if h is not None:
                cfg["callbacks"] = [h]
        except Exception:
            pass
        if timeout is not None:
            cfg["timeout"] = float(timeout)
        return cfg or None

    @staticmethod
    def _convert_to_langchain(messages):
        from langchain_core.messages import (
            HumanMessage, SystemMessage, AIMessage, ToolMessage,
        )
        out = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")
            if role == "system":
                out.append(SystemMessage(content=content))
            elif role == "assistant":
                tc = m.get("tool_calls")
                if tc:
                    # LangChain 需要扁平的 {name, args, id}，而不是 OpenAI 原生的 {type, function}
                    lc_tool_calls = []
                    for c in tc:
                        fn = c.get("function", {})
                        args = fn.get("arguments", "{}")
                        if isinstance(args, str):
                            try:
                                import json
                                args = json.loads(args)
                            except Exception:
                                args = {}
                        lc_tool_calls.append({
                            "name": fn.get("name"),
                            "args": args,
                            "id": c.get("id")
                        })
                    out.append(AIMessage(content=content or "", tool_calls=lc_tool_calls))
                else:
                    out.append(AIMessage(content=content or ""))
            elif role == "tool":
                out.append(ToolMessage(
                    content=content or "",
                    tool_call_id=m.get("tool_call_id") or "",
                ))
            else:
                out.append(HumanMessage(content=content or ""))
        return out


class MultimodalClient:
    def __init__(self):
        self.client = None

    def _ensure_client(self):
        if self.client is not None:
            return
        try:
            from infra.lazy_loader import ensure_module_loaded_sync
            ensure_module_loaded_sync("anthropic")
        except Exception:
            pass
        import anthropic
        self.client = anthropic.Anthropic(
            base_url=_cfg().MODESCOPE_BASE_URL,
            api_key=_cfg().MODESCOPE_API_KEY,
        )

    def stream_analyze(self, messages, max_tokens=4096):
        self._ensure_client()
        with self.client.messages.stream(
            model="deepseek-ai/DeepSeek-V4.1-Flash",
            messages=messages,
            max_tokens=max_tokens,
        ) as stream:
            for event in stream:
                if getattr(event, "type", None) == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    if getattr(delta, "type", None) == "text_delta":
                        yield f"data: {json.dumps({'text': delta.text})}\n\n"

    def analyze(self, messages, max_tokens=2048):
        self._ensure_client()
        r = self.client.messages.create(
            model="deepseek-ai/DeepSeek-V4.1-Flash",
            messages=messages,
            max_tokens=max_tokens,
        )
        return r.content[0].text