"""LLM backends. The agent loop only needs: complete() and tool_results()."""

import json
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from .tools import Tool


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Completion:
    assistant_message: dict
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)


class AnthropicProvider:
    """Claude via the official SDK. Credentials: ANTHROPIC_API_KEY or `ant auth login`."""

    # Server-side refusal fallback is supported on these; others just stop on refusal.
    FALLBACK_MODELS = (
        "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-6", "claude-sonnet-5-5",
        "claude-fable-5-2", "claude-fable-5-1",
    )

    def __init__(self, model: str, effort: str = "low"):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def complete(self, system: tuple[str, str], messages: list, tools: list[Tool]) -> Completion:
        stable, dynamic = system
        kwargs: dict[str, Any] = {}
        if self.model in self.FALLBACK_MODELS:
            kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        resp = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            # Stable instructions first and cached; per-request facts (time, user) after.
            system=[
                {"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": dynamic},
            ],
            tools=[{"name": t.name, "description": t.description, "input_schema": t.schema()} for t in tools],
            messages=messages,
            output_config={"effort": self.effort},
            **kwargs,
        )
        if resp.stop_reason == "refusal":
            return Completion({"role": "assistant", "content": "Sorry, I can't help with that."},
                              "Sorry, I can't help with that.")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        # Any other stop reason (e.g. max_tokens) can leave a half-written tool call: don't run it.
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"] \
            if resp.stop_reason == "tool_use" else []
        return Completion({"role": "assistant", "content": resp.content}, text, calls)

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        return [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": cid, "content": content, "is_error": err}
            for cid, content, err in results
        ]}]


class OpenAICompatProvider:
    """Local or self-hosted models through an OpenAI-compatible /chat/completions endpoint:
    Ollama (http://localhost:11434/v1), LM Studio (http://localhost:1234/v1), llama.cpp server, vLLM."""

    def __init__(self, model: str, base_url: str, api_key: str = "local", reasoning: str = "none",
                 timeout: float = 300.0):
        self.model = model
        # Thinking makes local CPU models ~50x slower for little gain on tool picking.
        self.reasoning = reasoning
        self.http = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    def complete(self, system: tuple[str, str], messages: list, tools: list[Tool]) -> Completion:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": "\n\n".join(system)}, *messages],
            "tools": [
                {"type": "function", "function": {
                    "name": t.name, "description": t.description, "parameters": t.schema()}}
                for t in tools
            ],
            "temperature": 0.2,
        }
        if self.reasoning:
            body["reasoning_effort"] = self.reasoning
        r = self.http.post("/chat/completions", json=body)
        r.raise_for_status()
        msg = r.json()["choices"][0]["message"]
        # Reasoning models (qwen3, deepseek-r1) may inline their thoughts; never show them to users.
        content = re.sub(r"<think>.*?</think>", "", msg.get("content") or "", flags=re.S).strip()
        calls = []
        for c in msg.get("tool_calls") or []:
            raw = c["function"].get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except json.JSONDecodeError:
                args = {"__invalid_json__": raw}  # run_tool rejects it and the model retries
            calls.append(ToolCall(c.get("id") or c["function"]["name"], c["function"]["name"], args))
        assistant = {"role": "assistant", "content": content}
        if msg.get("tool_calls"):
            assistant["tool_calls"] = msg["tool_calls"]
        return Completion(assistant, content, calls)

    def tool_results(self, results: list[tuple[str, str, bool]]) -> list[dict]:
        return [{"role": "tool", "tool_call_id": cid, "content": content} for cid, content, _ in results]
