from __future__ import annotations

import asyncio
import json
import sys

import websockets
from rich.console import Console
from rich.markup import escape
from websockets.asyncio.client import ClientConnection, connect

console = Console()


class BroadcastClient:
    def __init__(self, uri: str = "ws://127.0.0.1:8080", username: str | None = None) -> None:
        self.uri = self._normalize_uri(uri)
        self.username = username.strip() if username else None
        self.model: str = "local-llm"
        self._streaming_public = False
        self._streaming_private = False

    @staticmethod
    def _normalize_uri(uri: str) -> str:
        cleaned = uri.strip()
        if cleaned.startswith("http://"):
            return "ws://" + cleaned[len("http://") :]
        if cleaned.startswith("https://"):
            return "wss://" + cleaned[len("https://") :]
        if not cleaned.startswith(("ws://", "wss://")):
            return "ws://" + cleaned
        return cleaned

    async def _authenticate(self, ws: ClientConnection) -> bool:
        candidate = self.username
        while True:
            if not candidate:
                try:
                    raw_name = await asyncio.to_thread(input, "Enter unique username: ")
                except (EOFError, KeyboardInterrupt):
                    return False
                candidate = raw_name.strip()

            await ws.send(json.dumps({"type": "join", "name": candidate}))

            while True:
                raw_reply = await ws.recv()
                msg = json.loads(str(raw_reply))
                msg_type = msg.get("type")

                if msg_type == "welcome":
                    self.username = str(msg.get("username", candidate))
                    self.model = str(msg.get("model", "local-llm"))
                    return True

                if msg_type == "join_error":
                    console.print(f"[red]✗ {escape(str(msg.get('text', 'Join rejected.')))}[/red]")
                    candidate = None
                    break

    def _print_banner(self) -> None:
        console.print(
            f"[bold cyan]Connected as {escape(self.username or '')}[/bold cyan] "
            f"[dim]→ {escape(self.uri)} (model: {escape(self.model)})[/dim]"
        )
        console.print(
            "[dim]Commands: /ask <prompt> (room) | /ai <prompt> (private) | "
            "/reset_memory | /nick <name> | /summarize | /stats | /quit[/dim]"
        )

    async def _receive_loop(self, ws: ClientConnection) -> None:
        try:
            async for raw in ws:
                msg = json.loads(str(raw))
                msg_type = msg.get("type")

                if msg_type == "welcome":
                    self.username = str(msg.get("username", self.username))
                    self.model = str(msg.get("model", self.model))
                elif msg_type == "presence":
                    continue
                elif msg_type == "system":
                    console.print(f"[dim italic]* {escape(str(msg.get('text', '')))}[/dim italic]")
                elif msg_type == "private":
                    console.print(f"[magenta]{escape(str(msg.get('text', '')))}[/magenta]")
                elif msg_type == "chat":
                    sender = escape(str(msg.get("sender", "unknown")))
                    text = escape(str(msg.get("text", "")))
                    console.print(f"[bold cyan]{sender}:[/bold cyan] {text}")
                elif msg_type == "ai_start":
                    sender = escape(str(msg.get("sender", "AI")))
                    self._streaming_public = True
                    console.print(f"[bold green][{sender}]:[/bold green] ", end="")
                    sys.stdout.flush()
                elif msg_type == "ai_chunk":
                    token = str(msg.get("text", ""))
                    console.print(token, style="green", end="", markup=False, highlight=False)
                    sys.stdout.flush()
                elif msg_type == "ai_end":
                    if self._streaming_public:
                        console.print()
                        self._streaming_public = False
                elif msg_type == "private_ai_start":
                    self._streaming_private = True
                    console.print("[bold magenta][Private AI]:[/bold magenta] ", end="")
                    sys.stdout.flush()
                elif msg_type == "private_ai_chunk":
                    token = str(msg.get("text", ""))
                    console.print(token, style="magenta", end="", markup=False, highlight=False)
                    sys.stdout.flush()
                elif msg_type == "private_ai_end":
                    if self._streaming_private:
                        console.print()
                        self._streaming_private = False
        except websockets.ConnectionClosed:
            if self._streaming_public or self._streaming_private:
                console.print()
            console.print("[yellow]Disconnected from server.[/yellow]")

    async def _send_loop(self, ws: ClientConnection) -> None:
        while True:
            try:
                line = await asyncio.to_thread(input, "")
            except (EOFError, KeyboardInterrupt):
                break

            text = line.strip()
            if not text:
                continue

            if text in ("/quit", "/exit"):
                break

            if text in ("/reset_memory", "/reset"):
                await ws.send(json.dumps({"type": "private_reset"}))
                continue

            if text == "/nick" or text.startswith("/nick "):
                await ws.send(json.dumps({"type": "nick", "name": text[5:].strip()}))
                continue

            if text.startswith("/ai "):
                prompt = text[4:].strip()
                if prompt:
                    await ws.send(json.dumps({"type": "private_ask", "text": prompt}))
                continue

            await ws.send(json.dumps({"type": "chat", "text": text}))

    async def run(self) -> None:
        try:
            async with connect(self.uri) as ws:
                if not await self._authenticate(ws):
                    return

                self._print_banner()
                recv_task = asyncio.create_task(self._receive_loop(ws))
                send_task = asyncio.create_task(self._send_loop(ws))

                _, pending = await asyncio.wait(
                    {recv_task, send_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
        except OSError as exc:
            console.print(f"[red]Could not connect to {escape(self.uri)}: {escape(str(exc))}[/red]")


async def run_client(uri: str = "ws://127.0.0.1:8080", username: str | None = None) -> None:
    await BroadcastClient(uri=uri, username=username).run()