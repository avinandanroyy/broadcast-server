from __future__ import annotations

import asyncio
import json
import re
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import BaseModel, Field


class ModerationResult(BaseModel):
    is_safe: bool = Field(description="False if the message is abusive or should be blocked.")
    reason: str = Field(default="", description="Short explanation for the decision.")
    redacted_text: str = Field(description="Original text, or text with secrets/API keys redacted.")


class LlmEngine:
    """Thread-isolated inference engine supporting in-process MLX and local Ollama."""

    def __init__(self, model_id: str, ollama_base_url: str = "http://127.0.0.1:11434") -> None:
        self.model_id = model_id
        self.is_ollama = model_id.startswith("ollama:")
        self.ollama_model = model_id.removeprefix("ollama:")
        self.ollama_base_url = ollama_base_url.rstrip("/")

        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="llm-worker")
        self._model: Any = None
        self._tokenizer: Any = None
        self._loaded = False

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    def _load_sync(self) -> None:
        if self.is_ollama:
            req = urllib.request.Request(f"{self.ollama_base_url}/api/tags", method="GET")
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except urllib.error.URLError as exc:
                raise RuntimeError(
                    f"Cannot reach local Ollama at {self.ollama_base_url}. "
                    "Make sure the Ollama app or `ollama serve` is running."
                ) from exc

            installed = {m.get("name", "") for m in payload.get("models", [])}
            if self.ollama_model not in installed and f"{self.ollama_model}:latest" not in installed:
                raise RuntimeError(
                    f"Model '{self.ollama_model}' not found in local Ollama. "
                    f"Available models: {', '.join(sorted(installed)) or 'none'}"
                )
            self._loaded = True
            return

        from mlx_lm import load

        self._model, self._tokenizer = load(self.model_id)
        self._loaded = True

    async def load(self) -> None:
        """Load MLX weights or verify local Ollama availability in the worker thread."""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self._load_sync)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _format_chat_prompt(self, system_prompt: str, user_prompt: str) -> str:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if hasattr(self._tokenizer, "apply_chat_template"):
            return self._tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
        return f"System: {system_prompt}\nUser: {user_prompt}\nAssistant:"

    def _ollama_chat_sync(self, system_prompt: str, user_prompt: str, max_tokens: int) -> str:
        body = json.dumps(
            {
                "model": self.ollama_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "stream": False,
                "options": {"num_predict": max_tokens},
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            f"{self.ollama_base_url}/v1/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data["choices"][0]["message"]["content"]

    def _generate_sync(self, system_prompt: str, user_prompt: str, max_tokens: int = 256) -> str:
        if self.is_ollama:
            return self._ollama_chat_sync(system_prompt, user_prompt, max_tokens)

        from mlx_lm import generate

        prompt = self._format_chat_prompt(system_prompt, user_prompt)
        return generate(
            self._model,
            self._tokenizer,
            prompt=prompt,
            max_tokens=max_tokens,
            verbose=False,
        )

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 256,
    ) -> str:
        if not self._loaded:
            raise RuntimeError("LLM is not loaded.")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            self._generate_sync,
            system_prompt,
            user_prompt,
            max_tokens,
        )

    async def stream_ask(
        self,
        user_prompt: str,
        stats_provider: Callable[[], dict[str, Any]],
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        """Stream tokens for /ask, with lightweight tool calling for live server stats."""
        if not self._loaded:
            raise RuntimeError("LLM is not loaded.")

        tool_system = (
            "You are a concise assistant in a live terminal chat room. "
            "If the user asks about live server status, uptime, active user count, or who is online, "
            "respond ONLY with the exact token: [[TOOL:get_server_stats]]\n"
            "Otherwise, answer the user directly and concisely."
        )

        buffer = ""
        tool_marker = "[[TOOL:get_server_stats]]"
        is_tool_call = False

        async for chunk in self._stream_prompt(tool_system, user_prompt, max_tokens=max_tokens):
            if len(buffer) < len(tool_marker) + 4 and not is_tool_call:
                buffer += chunk
                if tool_marker in buffer:
                    is_tool_call = True
                    break
                if not tool_marker.startswith(buffer.strip()) and len(buffer) >= 8:
                    yield buffer
                    buffer = ""
            else:
                yield chunk

        if is_tool_call:
            stats = stats_provider()
            followup_system = (
                "You are an assistant in a live terminal chat room. "
                "Use the provided live server telemetry JSON to answer the user concisely."
            )
            followup_user = (
                f"User question: {user_prompt}\n"
                f"Live server telemetry: {json.dumps(stats)}"
            )
            async for chunk in self._stream_prompt(followup_system, followup_user, max_tokens=256):
                yield chunk
        elif buffer:
            yield buffer

    async def _stream_prompt(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 512,
    ) -> AsyncIterator[str]:
        """Bridge MLX or Ollama streaming tokens from the worker thread to an asyncio.Queue."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str | Exception | None] = asyncio.Queue()

        def _worker() -> None:
            try:
                if self.is_ollama:
                    body = json.dumps(
                        {
                            "model": self.ollama_model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt},
                            ],
                            "stream": True,
                            "options": {"num_predict": max_tokens},
                        }
                    ).encode("utf-8")
                    req = urllib.request.Request(
                        f"{self.ollama_base_url}/v1/chat/completions",
                        data=body,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=120) as resp:
                        for raw_line in resp:
                            line = raw_line.decode("utf-8").strip()
                            if not line.startswith("data: "):
                                continue
                            payload_str = line[6:]
                            if payload_str == "[DONE]":
                                break
                            chunk = json.loads(payload_str)
                            delta = chunk["choices"][0].get("delta", {}).get("content", "")
                            if delta:
                                loop.call_soon_threadsafe(queue.put_nowait, delta)
                else:
                    from mlx_lm import stream_generate

                    prompt = self._format_chat_prompt(system_prompt, user_prompt)
                    for response in stream_generate(
                        self._model,
                        self._tokenizer,
                        prompt=prompt,
                        max_tokens=max_tokens,
                    ):
                        text = getattr(response, "text", str(response))
                        if text:
                            loop.call_soon_threadsafe(queue.put_nowait, text)
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        loop.run_in_executor(self._executor, _worker)

        while True:
            item = await queue.get()
            if item is None:
                break
            if isinstance(item, Exception):
                raise item
            yield item

    async def summarize_history(self, history: list[str]) -> str:
        """Generate a 3-bullet private catch-up summary from recent chat history."""
        if not history:
            return "• No recent messages to summarize."

        system_prompt = (
            "Summarize the following chat room transcript in exactly 3 concise bullet points. "
            "Focus on key topics, decisions, and questions."
        )
        transcript = "\n".join(history)
        return await self.generate_text(system_prompt, transcript, max_tokens=256)

    async def moderate_message(self, text: str) -> ModerationResult:
        """Run fast structured JSON moderation to redact secrets or block abuse."""
        system_prompt = (
            "You are a strict chat moderator. Inspect the message for:\n"
            "1. Abusive, harassing, or unsafe content (set is_safe=false).\n"
            "2. Leaked secrets, passwords, tokens, or API keys (set is_safe=true, "
            "replace the secret with [REDACTED] in redacted_text).\n"
            "Respond ONLY with valid JSON matching this schema:\n"
            '{"is_safe": true, "reason": "short reason", "redacted_text": "final message"}'
        )
        raw = await self.generate_text(system_prompt, text, max_tokens=160)

        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            return ModerationResult(is_safe=True, reason="fallback", redacted_text=text)

        try:
            return ModerationResult.model_validate_json(match.group(0))
        except Exception:
            return ModerationResult(is_safe=True, reason="parse_fallback", redacted_text=text)