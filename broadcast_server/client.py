from __future__ import annotations

import asyncio
import json
import sys

import websockets
from rich.console import Console
from websockets.asyncio.client import ClientConnection, connect

console = Console()


async def _receive_loop(ws: ClientConnection) -> None:
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                console.print(str(raw))
                continue

            msg_type = msg.get("type")
            if msg_type == "system":
                console.print(f"[dim italic]* {msg.get('text', '')}[/dim italic]")
            elif msg_type == "private":
                console.print(f"[magenta]{msg.get('text', '')}[/magenta]")
            elif msg_type == "chat":
                sender = msg.get("sender", "unknown")
                text = msg.get("text", "")
                console.print(f"[bold cyan]{sender}[/bold cyan]: {text}")
            elif msg_type == "ai_start":
                sys.stdout.write("\n[Qwen 3.5]: ")
                sys.stdout.flush()
            elif msg_type == "ai_chunk":
                sys.stdout.write(msg.get("text", ""))
                sys.stdout.flush()
            elif msg_type == "ai_end":
                sys.stdout.write("\n")
                sys.stdout.flush()
    except websockets.ConnectionClosed:
        console.print("\n[yellow]Disconnected from server.[/yellow]")


async def _input_loop(ws: ClientConnection) -> None:
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            break
        text = line.strip()
        if not text:
            continue
        if text == "/exit":
            await ws.close(1000, "Client exited")
            break
        await ws.send(json.dumps({"type": "chat", "text": text}))


async def run_client(host: str, port: int, name: str) -> None:
    uri = f"ws://{host}:{port}"
    console.print(f"[cyan]Connecting to {uri} as [bold]{name}[/bold]...[/cyan]")
    console.print("[dim]Commands: /ask <prompt>, /summarize, /stats, /exit[/dim]")

    try:
        async with connect(uri) as ws:
            await ws.send(json.dumps({"type": "join", "name": name}))

            recv_task = asyncio.create_task(_receive_loop(ws))
            input_task = asyncio.create_task(_input_loop(ws))

            done, pending = await asyncio.wait(
                {recv_task, input_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
    except (OSError, websockets.WebSocketException) as exc:
        console.print(f"[bold red]Connection error:[/bold red] {exc}")