from __future__ import annotations

import asyncio

import httpx

from litmus.config import settings
from litmus.generation.providers.base import ProviderError
from litmus.observability.logs import get_structured_logger
from litmus.observability.tracing import instrument
from litmus.observability.tracing.spans import span

logger = get_structured_logger(__name__)


async def generate(*, model: str, prompt: str, max_tokens: int = 1024) -> str:
    result = await generate_with_usage(model=model, prompt=prompt, max_tokens=max_tokens)
    return result["text"]


async def generate_with_usage(
    *,
    model: str,
    prompt: str,
    max_tokens: int = 1024,
    system: str | None = None,
    temperature: float | None = None,
    response_format: dict | None = None,
) -> dict:
    """Generate with Ollama and report token usage.

    Returns:
        Dict with ``text``, ``input_tokens`` and ``output_tokens`` (Ollama's
        ``prompt_eval_count`` / ``eval_count``; 0 when it omits them).

    Raises:
        ProviderError: If Ollama is unreachable or returns an error.
    """
    options: dict = {"num_predict": max_tokens}
    if temperature is not None:
        options["temperature"] = temperature
    payload: dict = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": options,
    }
    if system:
        payload["system"] = system
    if response_format is not None:
        payload.update(format=response_format, think=False)
    data = await _request("generate", payload)
    return {
        "text": (data.get("response") or "").strip(),
        **_usage(data),
        **({"truncated": True} if data.get("done_reason") == "length" else {}),
    }


def _usage(data: dict) -> dict[str, int]:
    return {
        "input_tokens": int(data.get("prompt_eval_count") or 0),
        "output_tokens": int(data.get("eval_count") or 0),
    }


async def _request(endpoint: str, payload: dict) -> dict:
    url = f"{settings.ollama_host.rstrip('/')}/api/{endpoint}"
    model = payload["model"]
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0)) as client:
            resp = await client.post(url, json=payload)
            if resp.status_code in (500, 502, 503):
                logger.warning(
                    "Retrying one transient Ollama server error",
                    extra_fields={"status": resp.status_code, "model": model, "endpoint": endpoint},
                )
                await asyncio.sleep(1)
                resp = await client.post(url, json=payload)
            resp.raise_for_status()
    except httpx.HTTPError as e:
        logger.warning(
            f"Ollama call failed: {type(e).__name__}: {e}",
            extra_fields={"error_type": type(e).__name__, "model": model},
        )
        raise ProviderError(
            "The local model server (Ollama) is unreachable or slow to respond; "
            "the first call cold-loads weights and can take 60s+. Check that the "
            "model is pulled and OLLAMA_HOST is reachable."
        ) from e
    try:
        data = resp.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        # A proxy error page or another service on OLLAMA_HOST, answering 200.
        logger.warning(
            "Ollama reply is not a JSON object",
            extra_fields={"error_type": "invalid_response", "model": model},
        )
        raise ProviderError(
            "The local model server returned a reply that is not a JSON object. "
            "Check that OLLAMA_HOST points at Ollama."
        )
    return data


async def tool_use_loop(
    *,
    model: str,
    system: str,
    user_message: str,
    tools: list[dict],
    tool_handlers: dict,
    max_iters: int,
    max_tokens: int,
    terminal_tools: set[str],
) -> dict:
    """Use Ollama's chat tool protocol with the same handlers as Anthropic."""
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user_message}]
    functions = [
        {"type": "function", "function": {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": tool["input_schema"],
        }}
        for tool in tools
    ]
    total = {"input_tokens": 0, "output_tokens": 0}
    trace: list[dict] = []
    for iteration in range(1, max_iters + 1):
        with span("agent_step", as_type="generation") as step:
            data = await _request("chat", {
                "model": model, "messages": messages, "tools": functions,
                "stream": False, "think": False,
                "options": {"num_predict": max_tokens, "temperature": 0},
            })
            usage = _usage(data)
            instrument.record_usage(step, model=model, provider="local", **usage)
        for key in total:
            total[key] += usage[key]
        message = data.get("message")
        if not isinstance(message, dict):
            raise ProviderError("Ollama tool response is missing its chat message.")
        calls = message.get("tool_calls") or []
        if not isinstance(calls, list):
            raise ProviderError("Ollama tool response has invalid tool calls.")
        result = {**total, "iterations": iteration, "trace": trace, "error": False}
        if data.get("done_reason") == "length":
            return {**result, "text": "", "stop_reason": "max_tokens", "error": True}
        if not calls:
            return {**result, "text": message.get("content") or "", "stop_reason": "end_turn"}
        messages.append(message)
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                raise ProviderError("Ollama returned a tool call without a function name.")
            name = function["name"]
            arguments = function.get("arguments")
            handler = tool_handlers.get(name)
            if handler is None or not isinstance(arguments, dict):
                reply = "Unknown tool or invalid arguments."
            else:
                reply = await handler(arguments)
                trace.append({"step": "tool", "tool": name, "iteration": iteration})
                if name in terminal_tools:
                    return {**result, "text": "", "stop_reason": "terminal_tool"}
            messages.append({"role": "tool", "tool_name": name, "content": reply})
    return {**total, "trace": trace, "iterations": max_iters, "text": "",
            "stop_reason": "max_iters", "error": True}
