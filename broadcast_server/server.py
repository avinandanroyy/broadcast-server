from __future__ import annotations

import asyncio
import json
import signal
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import websockets
from rich.console import Console
from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from broadcast_server.llm import LlmEngine

console = Console()

PRIMARY_STATIC_DIR = Path(__file__).resolve().parent / "static"

STATIC_ROUTES: dict[str, tuple[str, str]] = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def _resolve_static_dir() -> Path | None:
    for directory in (
        PRIMARY_STATIC_DIR,
        Path.cwd() / "broadcast_server" / "static",
        Path.cwd() / "static",
    ):
        if directory.is_dir():
            return directory
    return None


@dataclass
class ClientMeta:
    username: str
    joined_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    private_history: deque[tuple[str, str]] = field(default_factory=lambda: deque(maxlen=12))


class BroadcastServer:
    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = 8080,
        model_id: str | None = "ollama:qwen3.5:9b-mlx",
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
        self._llm_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()

    def _is_username_taken(
        self, candidate: str, exclude_ws: ServerConnection | None = None
    ) -> bool:
        normalized = candidate.casefold()
        return any(
            meta.username.casefold() == normalized
            for client_ws, meta in self.client_meta.items()
            if client_ws is not exclude_ws
        )

    def _validate_username(
        self, candidate: str, exclude_ws: ServerConnection | None = None
    ) -> str | None:
        if not candidate:
            return "Username cannot be empty."
        if any(ch.isspace() for ch in candidate) or candidate.startswith("/"):
            return "Username cannot contain spaces or start with '/'."
        if self._is_username_taken(candidate, exclude_ws=exclude_ws):
            return f"Username '{candidate}' is already taken. Choose another one."
        return None

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return None

        path = request.path.split("?", 1)[0]
        if path == "/healthz":
            return connection.respond(200, "OK\n")

        if path in STATIC_ROUTES:
            static_dir = _resolve_static_dir()
            filename, content_type = STATIC_ROUTES[path]
            file_path = static_dir / filename if static_dir else None
            if file_path is None or not file_path.is_file():
                return connection.respond(
                    500,
                    f"Missing static file '{filename}' (expected in {PRIMARY_STATIC_DIR})\n",
                )
            body = file_path.read_bytes()
            return Response(
                200,
                "OK",
                Headers(
                    {
                        "Content-Type": content_type,
                        "Content-Length": str(len(body)),
                        "Cache-Control": "no-cache",
                    }
                ),
                body,
            )

        return connection.respond(404, "Not Found\n")

    def get_stats(self) -> dict[str, Any]:
        uptime_seconds = int(time.monotonic() - self.started_at)
        return {
            "active_clients": len(self.clients),
            "usernames": sorted(meta.username for meta in self.client_meta.values()),
            "uptime_seconds": uptime_seconds,
            "model": self.model_id or "disabled",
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

    async def _broadcast_presence(self) -> None:
        usernames = sorted(meta.username for meta in self.client_meta.values())
        await self.broadcast(
            {
                "type": "presence",
                "count": len(self.clients),
                "usernames": usernames,
            }
        )

    def _build_private_prompt(self, meta: ClientMeta, new_prompt: str) -> str:
        if not meta.private_history:
            return new_prompt
        turns = [
            f"User: {user_msg}\nAssistant: {ai_msg}"
            for user_msg, ai_msg in meta.private_history
        ]
        turns.append(f"User: {new_prompt}\nAssistant:")
        return (
            "Continue this private 1-on-1 conversation concisely and helpfully.\n\n"
            + "\n\n".join(turns)
        )

    async def _handle_private_llm(self, ws: ServerConnection, prompt: str) -> None:
        if not self.llm or not self.llm.is_loaded:
            await self._send_json(
                ws,
                {"type": "private", "text": "LLM backend is disabled (--no-llm)."},
            )
            return

        meta = self.client_meta.get(ws)
        if meta is None:
            return

        if self._llm_lock.locked():
            await self._send_json(
                ws,
                {"type": "private", "text": "Another user is querying the model — queued..."},
            )

        async with self._llm_lock:
            contextual_prompt = self._build_private_prompt(meta, prompt)
            await self._send_json(ws, {"type": "private_ai_start"})

            full_reply: list[str] = []
            try:
                async for token in self.llm.stream_ask(
                    contextual_prompt, stats_provider=self.get_stats
                ):
                    full_reply.append(token)
                    await self._send_json(ws, {"type": "private_ai_chunk", "text": token})
            except Exception as exc:
                await self._send_json(
                    ws, {"type": "private_ai_chunk", "text": f"\n[LLM Error: {exc}]"}
                )
            finally:
                await self._send_json(ws, {"type": "private_ai_end"})
                reply_text = "".join(full_reply).strip()
                if reply_text:
                    meta.private_history.append((prompt, reply_text))

    async def _handle_client(self, ws: ServerConnection) -> None:
        username: str | None = None
        try:
            async for raw_hello in ws:
                try:
                    hello = json.loads(str(raw_hello))
                except json.JSONDecodeError:
                    await self._send_json(
                        ws, {"type": "join_error", "text": "Invalid join payload."}
                    )
                    continue

                if not isinstance(hello, dict) or hello.get("type") != "join":
                    await self._send_json(
                        ws, {"type": "join_error", "text": "Please enter a username first."}
                    )
                    continue

                candidate = str(hello.get("name", "")).strip()[:32]
                error = self._validate_username(candidate)
                if error:
                    await self._send_json(ws, {"type": "join_error", "text": error})
                    continue

                username = candidate
                self.clients.add(ws)
                self.client_meta[ws] = ClientMeta(username=username)
                break
        except websockets.ConnectionClosed:
            return

        if username is None:
            return

        try:
            await self._send_json(
                ws,
                {
                    "type": "welcome",
                    "model": self.model_id or "disabled",
                    "username": username,
                },
            )

            join_text = f"{username} joined the room ({len(self.clients)} online)."
            console.print(f"[green]+ {join_text}[/green]")
            await self.broadcast({"type": "system", "text": join_text})
            await self._broadcast_presence()

            async for raw in ws:
                await self._dispatch_message(ws, str(raw))
        except websockets.ConnectionClosed:
            pass
        finally:
            meta = self.client_meta.pop(ws, None)
            self.clients.discard(ws)
            left_name = meta.username if meta else username
            leave_text = f"{left_name} left the room ({len(self.clients)} online)."
            console.print(f"[yellow]- {leave_text}[/yellow]")
            await self.broadcast({"type": "system", "text": leave_text})
            await self._broadcast_presence()

    async def _dispatch_message(self, ws: ServerConnection, raw: str) -> None:
        meta = self.client_meta.get(ws)
        if meta is None:
            return
        username = meta.username

        msg_type = "chat"
        data: dict[str, Any] = {}
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
                msg_type = str(data.get("type", "chat"))
                text = str(data.get("text", "")).strip()
            else:
                text = str(parsed).strip()
        except json.JSONDecodeError:
            text = raw.strip()

        if msg_type == "nick" or text == "/nick" or text.startswith("/nick "):
            new_name = (
                str(data.get("name", "")).strip() if msg_type == "nick" else text[5:].strip()
            )[:32]
            error = self._validate_username(new_name, exclude_ws=ws)
            if error:
                await self._send_json(ws, {"type": "private", "text": error})
                return
            if new_name != meta.username:
                old_name = meta.username
                meta.username = new_name
                await self._send_json(
                    ws,
                    {
                        "type": "welcome",
                        "model": self.model_id or "disabled",
                        "username": new_name,
                    },
                )
                await self.broadcast(
                    {"type": "system", "text": f"{old_name} is now known as {new_name}."}
                )
                await self._broadcast_presence()
            return

        if msg_type == "private_reset" or text in ("/reset_memory", "/reset"):
            meta.private_history.clear()
            await self._send_json(
                ws, {"type": "private", "text": "Private AI conversation memory cleared."}
            )
            return

        if msg_type == "private_ask":
            if text:
                await self._handle_private_llm(ws, text)
            return

        if not text:
            return

        if text.startswith("/ai "):
            prompt = text[4:].strip()
            if prompt:
                await self._handle_private_llm(ws, prompt)
            return

        if text == "/stats":
            stats = self.get_stats()
            summary = (
                f"Model: {stats['model']} | "
                f"Online ({stats['active_clients']}): {', '.join(stats['usernames']) or 'none'} | "
                f"Uptime: {stats['uptime_seconds']}s"
            )
            await self._send_json(ws, {"type": "private", "text": summary})
            return

        if text == "/summarize":
            if not self.llm or not self.llm.is_loaded:
                await self._send_json(
                    ws,
                    {"type": "private", "text": "LLM backend is disabled (--no-llm)."},
                )
                return
            await self._send_json(
                ws,
                {"type": "private", "text": "Generating private summary of Broadcast Room..."},
            )
            try:
                async with self._llm_lock:
                    summary = await self.llm.summarize_history(list(self.history))
                await self._send_json(ws, {"type": "private", "text": summary})
            except Exception as exc:
                await self._send_json(ws, {"type": "private", "text": f"[LLM Error] {exc}"})
            return

        if text.startswith("/ask "):
            prompt = text[5:].strip()
            if not prompt:
                return
            if not self.llm or not self.llm.is_loaded:
                await self._send_json(
                    ws,
                    {"type": "private", "text": "LLM backend is disabled (--no-llm)."},
                )
                return

            self.history.append(f"{username}: /ask {prompt}")
            await self.broadcast({"type": "chat", "sender": username, "text": f"/ask {prompt}"})

            async with self._llm_lock:
                await self.broadcast({"type": "ai_start", "sender": "AI"})
                full_reply: list[str] = []
                try:
                    async for token in self.llm.stream_ask(
                        prompt, stats_provider=self.get_stats
                    ):
                        full_reply.append(token)
                        await self.broadcast({"type": "ai_chunk", "text": token})
                except Exception as exc:
                    await self.broadcast({"type": "ai_chunk", "text": f"\n[LLM Error: {exc}]"})
                finally:
                    await self.broadcast({"type": "ai_end"})
                    self.history.append(f"[AI]: {''.join(full_reply)}")
            return

        final_text = text
        if self.moderate and self.llm and self.llm.is_loaded:
            async with self._llm_lock:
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
            console.print(f"[cyan]Loading LLM backend:[/cyan] {self.model_id} ...")
            await self.llm.load()
            console.print("[green]LLM backend ready.[/green]")
        else:
            console.print("[yellow]Starting in --no-llm mode.[/yellow]")

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._stop_event.set)
            except NotImplementedError:
                pass

        async with serve(
            self._handle_client,
            self.host,
            self.port,
            process_request=self._process_request,
        ):
            console.print(
                f"[bold green]Broadcast server listening on http://{self.host}:{self.port}[/bold green]"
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