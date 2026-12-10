from __future__ import annotations

import asyncio
import json
import signal
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import websockets
from rich.console import Console
from websockets.asyncio.server import ServerConnection, serve

from broadcast_server.llm import LlmEngine

console = Console()


@dataclass
class ClientMeta:
    username: str
    joined_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class BroadcastServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        model_id: str | None = "mlx-community/Qwen3.5-4B-4bit",
        moderate: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.model_id = model_id
        self.moderate = moderate

        self.clients: set[ServerConnection] = set()
        self.client_meta: dict[ServerConnection, ClientMeta] = {}
        self.history: deque[str] = deque(maxlen=50)
        self.started_at: float = time.monotonic()
        self.llm: LlmEngine | None = LlmEngine(model_id) if model_id else None
        self._stop_event = asyncio.Event()

    def get_stats(self) -> dict[str, Any]:
        uptime_seconds = int(time.monotonic() - self.started_at)
        return {
            "active_clients": len(self.clients),
            "usernames": sorted(meta.username for meta in self.client_meta.values()),
            "uptime_seconds": uptime_seconds,
            "llm_enabled": self.llm is not None and self.llm.is_loaded,
            "moderation_enabled": self.moderate,
        }

    async def _send_json(self, ws: ServerConnection, payload: dict[str, Any]) -> None:
        try:
            await ws.send(json.dumps(payload))
        except websockets.ConnectionClosed:
            pass

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self.clients:
            return
        websockets.broadcast(self.clients, json.dumps(payload))

    async def _handle_client(self, ws: ServerConnection) -> None:
        username = f"user-{id(ws) % 10000}"
        try:
            raw_hello = await asyncio.wait_for(ws.recv(), timeout=10.0)
            hello = json.loads(raw_hello)
            if isinstance(hello, dict) and hello.get("type") == "join" and hello.get("name"):
                username = str(hello["name"]).strip()[:32]
        except Exception:
            pass

        self.clients.add(ws)
        self.client_meta[ws] = ClientMeta(username=username)
        join_text = f"{username} joined the room ({len(self.clients)} online)."
        console.print(f"[green]+ {join_text}[/green]")
        await self.broadcast({"type": "system", "text": join_text})

        try:
            async for raw in ws:
                await self._dispatch_message(ws, username, str(raw))
        except websockets.ConnectionClosed:
            pass
        finally:
            self.clients.discard(ws)
            self.client_meta.pop(ws, None)
            leave_text = f"{username} left the room ({len(self.clients)} online)."
            console.print(f"[yellow]- {leave_text}[/yellow]")
            await self.broadcast({"type": "system", "text": leave_text})

    async def _dispatch_message(self, ws: ServerConnection, username: str, raw: str) -> None:
        try:
            data = json.loads(raw)
            text = str(data.get("text", "")).strip()
        except json.JSONDecodeError:
            text = raw.strip()

        if not text:
            return

        # 1. /stats command (works both with and without LLM)
        if text == "/stats":
            stats = self.get_stats()
            summary = (
                f"Active clients: {stats['active_clients']} | "
                f"Online: {', '.join(stats['usernames']) or 'none'} | "
                f"Uptime: {stats['uptime_seconds']}s"
            )
            await self._send_json(ws, {"type": "private", "text": f"[Server Stats] {summary}"})
            return

        # 2. /summarize command (private 3-bullet catch-up)
        if text == "/summarize":
            if not self.llm or not self.llm.is_loaded:
                await self._send_json(
                    ws,
                    {"type": "private", "text": "[System] LLM is disabled (--no-llm)."},
                )
                return
            await self._send_json(
                ws,
                {"type": "private", "text": "[Qwen 3.5] Generating private catch-up summary..."},
            )
            try:
                summary = await self.llm.summarize_history(list(self.history))
                await self._send_json(
                    ws,
                    {"type": "private", "text": f"[Qwen 3.5 Summary]\n{summary}"},
                )
            except Exception as exc:
                await self._send_json(ws, {"type": "private", "text": f"[LLM Error] {exc}"})
            return

        # 3. /ask <prompt> command (real-time token streaming to all clients)
        if text.startswith("/ask "):
            prompt = text[5:].strip()
            if not prompt:
                return
            if not self.llm or not self.llm.is_loaded:
                await self._send_json(
                    ws,
                    {"type": "private", "text": "[System] LLM is disabled (--no-llm)."},
                )
                return

            self.history.append(f"{username}: /ask {prompt}")
            await self.broadcast({"type": "chat", "sender": username, "text": f"/ask {prompt}"})
            await self.broadcast({"type": "ai_start", "sender": "Qwen 3.5"})

            full_reply: list[str] = []
            try:
                async for token in self.llm.stream_ask(prompt, stats_provider=self.get_stats):
                    full_reply.append(token)
                    await self.broadcast({"type": "ai_chunk", "text": token})
            except Exception as exc:
                await self.broadcast({"type": "ai_chunk", "text": f"\n[LLM Error: {exc}]"})
            finally:
                await self.broadcast({"type": "ai_end"})
                self.history.append(f"[Qwen 3.5]: {''.join(full_reply)}")
            return

        # 4. Regular chat message (with optional structured JSON moderation)
        final_text = text
        if self.moderate and self.llm and self.llm.is_loaded:
            verdict = await self.llm.moderate_message(text)
            if not verdict.is_safe:
                await self._send_json(
                    ws,
                    {
                        "type": "private",
                        "text": f"[Moderation] Message blocked: {verdict.reason}",
                    },
                )
                return
            final_text = verdict.redacted_text

        self.history.append(f"{username}: {final_text}")
        await self.broadcast({"type": "chat", "sender": username, "text": final_text})

    async def run(self) -> None:
        if self.llm is not None:
            console.print(f"[cyan]Loading MLX model:[/cyan] {self.model_id} ...")
            await self.llm.load()
            console.print("[green]MLX model loaded and ready.[/green]")
        else:
            console.print("[yellow]Starting in --no-llm mode.[/yellow]")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop_event.set)
            except NotImplementedError:
                pass

        async with serve(self._handle_client, self.host, self.port):
            console.print(
                f"[bold green]Broadcast server listening on ws://{self.host}:{self.port}[/bold green]"
            )
            await self._stop_event.wait()

            console.print("\n[yellow]Shutting down gracefully...[/yellow]")
            await self.broadcast({"type": "system", "text": "Server is shutting down."})
            if self.clients:
                await asyncio.gather(
                    *(ws.close(1001, "Server shutting down") for ws in list(self.clients)),
                    return_exceptions=True,
                )

        if self.llm is not None:
            self.llm.close()
        console.print("[green]Server stopped cleanly.[/green]")