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
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from broadcast_server.llm import LlmEngine

console = Console()

WEB_UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>broadcast-server — zsh</title>
  <style>
    :root {
      --bg: #0b0f14;
      --panel: #11161d;
      --bar: #19202a;
      --border: #26303d;
      --text: #d8dee9;
      --dim: #6b7888;
      --cyan: #56b6c2;
      --green: #98c379;
      --magenta: #c678dd;
      --yellow: #e5c07b;
      --red: #e06c75;
    }

    * { box-sizing: border-box; }

    body {
      margin: 0;
      min-height: 100vh;
      background: #06090d;
      color: var(--text);
      font-family: "JetBrains Mono", "SF Mono", "Fira Code", Menlo, Consolas, monospace;
      font-size: 14px;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 1rem;
    }

    .terminal {
      width: 100%;
      max-width: 880px;
      height: 84vh;
      background: var(--bg);
      border: 1px solid var(--border);
      border-radius: 10px;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.65);
      display: flex;
      flex-direction: column;
      overflow: hidden;
    }

    .titlebar {
      background: var(--bar);
      border-bottom: 1px solid var(--border);
      padding: 0.6rem 0.9rem;
      display: flex;
      align-items: center;
      justify-content: space-between;
      user-select: none;
    }

    .dots {
      display: flex;
      gap: 0.45rem;
      align-items: center;
    }

    .dot {
      width: 12px;
      height: 12px;
      border-radius: 50%;
    }
    .dot.red { background: #ff5f56; }
    .dot.yellow { background: #ffbd2e; }
    .dot.green { background: #27c93f; }

    .title {
      color: var(--dim);
      font-size: 12px;
    }

    .status {
      font-size: 11px;
      padding: 0.15rem 0.5rem;
      border-radius: 4px;
      border: 1px solid var(--border);
      color: var(--yellow);
    }
    .status.online {
      color: var(--green);
      border-color: rgba(152, 195, 121, 0.35);
    }
    .status.offline {
      color: var(--red);
      border-color: rgba(224, 108, 117, 0.35);
    }

    #log {
      flex: 1;
      padding: 1rem 1.15rem;
      overflow-y: auto;
      line-height: 1.55;
      white-space: pre-wrap;
      word-break: break-word;
    }

    .line { margin-bottom: 0.2rem; }
    .banner { color: var(--cyan); }
    .sys { color: var(--dim); font-style: italic; }
    .priv { color: var(--magenta); }
    .sender { color: var(--cyan); font-weight: 700; }
    .ai { color: var(--green); }

    .streaming::after {
      content: "█";
      margin-left: 2px;
      color: var(--green);
      animation: blink 0.9s steps(1) infinite;
    }

    @keyframes blink {
      50% { opacity: 0; }
    }

    .quickbar {
      background: var(--panel);
      border-top: 1px solid var(--border);
      padding: 0.4rem 1rem;
      display: flex;
      gap: 0.5rem;
      flex-wrap: wrap;
    }

    .chip {
      background: transparent;
      border: 1px solid var(--border);
      color: var(--dim);
      font-family: inherit;
      font-size: 12px;
      padding: 0.15rem 0.5rem;
      border-radius: 4px;
      cursor: pointer;
    }
    .chip:hover {
      color: var(--cyan);
      border-color: var(--cyan);
    }

    .prompt-row {
      background: var(--panel);
      border-top: 1px solid var(--border);
      padding: 0.7rem 1rem;
      display: flex;
      align-items: center;
      gap: 0.5rem;
    }

    #prompt-label {
      color: var(--green);
      font-weight: 700;
      white-space: nowrap;
    }

    #input {
      flex: 1;
      background: transparent;
      border: none;
      outline: none;
      color: var(--text);
      font-family: inherit;
      font-size: 14px;
      caret-color: var(--green);
    }
  </style>
</head>
<body>
  <div class="terminal" id="terminal">
    <div class="titlebar">
      <div class="dots">
        <span class="dot red"></span>
        <span class="dot yellow"></span>
        <span class="dot green"></span>
      </div>
      <div class="title" id="win-title">broadcast-server — zsh</div>
      <div class="status" id="status">LOGIN</div>
    </div>

    <div id="log"></div>

    <div class="quickbar">
      <button type="button" class="chip" data-cmd="/ask ">/ask</button>
      <button type="button" class="chip" data-cmd="/stats">/stats</button>
      <button type="button" class="chip" data-cmd="/summarize">/summarize</button>
      <button type="button" class="chip" data-cmd="/clear">/clear</button>
    </div>

    <form class="prompt-row" id="form" autocomplete="off">
      <span id="prompt-label">login as:</span>
      <input id="input" type="text" placeholder="enter username and press Enter..." autofocus />
    </form>
  </div>

  <script>
    const log = document.getElementById("log");
    const form = document.getElementById("form");
    const input = document.getElementById("input");
    const promptLabel = document.getElementById("prompt-label");
    const statusBadge = document.getElementById("status");
    const winTitle = document.getElementById("win-title");

    let ws = null;
    let username = null;
    let currentAiDiv = null;
    const cmdHistory = [];
    let historyIdx = -1;

    function appendLine(cls, text) {
      const div = document.createElement("div");
      div.className = cls ? `line ${cls}` : "line";
      div.textContent = text;
      log.appendChild(div);
      log.scrollTop = log.scrollHeight;
      return div;
    }

    function printBanner() {
      appendLine("banner", "broadcast-server — Real-Time WebSocket & Local LLM Terminal");
      appendLine("sys", "Commands: /ask <prompt> | /summarize | /stats | /clear");
      appendLine("sys", "------------------------------------------------------------");
    }

    function connectWs(name) {
      username = name;
      promptLabel.textContent = `${username}@broadcast ~ %`;
      input.placeholder = "type a message or command...";
      winTitle.textContent = `${username}@broadcast — ${location.host}`;

      const proto = location.protocol === "https:" ? "wss://" : "ws://";
      ws = new WebSocket(proto + location.host);

      ws.onopen = () => {
        statusBadge.textContent = "CONNECTED";
        statusBadge.className = "status online";
        ws.send(JSON.stringify({ type: "join", name: username }));
      };

      ws.onclose = () => {
        statusBadge.textContent = "DISCONNECTED";
        statusBadge.className = "status offline";
        if (currentAiDiv) {
          currentAiDiv.classList.remove("streaming");
          currentAiDiv = null;
        }
        appendLine("sys", "* Disconnected from server. Refresh page to reconnect.");
      };

      ws.onmessage = (e) => {
        const msg = JSON.parse(e.data);
        if (msg.type === "system") {
          appendLine("sys", `* ${msg.text}`);
        } else if (msg.type === "private") {
          appendLine("priv", msg.text);
        } else if (msg.type === "chat") {
          const div = document.createElement("div");
          div.className = "line";
          const span = document.createElement("span");
          span.className = "sender";
          span.textContent = `${msg.sender}: `;
          div.appendChild(span);
          div.appendChild(document.createTextNode(msg.text));
          log.appendChild(div);
        } else if (msg.type === "ai_start") {
          currentAiDiv = appendLine("ai streaming", `[${msg.sender}]: `);
        } else if (msg.type === "ai_chunk" && currentAiDiv) {
          currentAiDiv.textContent += msg.text;
        } else if (msg.type === "ai_end" && currentAiDiv) {
          currentAiDiv.classList.remove("streaming");
          currentAiDiv = null;
        }
        log.scrollTop = log.scrollHeight;
      };
    }

    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const raw = input.value.trim();
      input.value = "";

      if (!username) {
        const chosen = (raw || `web-${Math.floor(1000 + Math.random() * 9000)}`).slice(0, 32);
        appendLine("sys", `login as: ${chosen}`);
        connectWs(chosen);
        return;
      }

      if (!raw) return;
      cmdHistory.push(raw);
      historyIdx = cmdHistory.length;

      if (raw === "/clear") {
        log.innerHTML = "";
        return;
      }

      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "chat", text: raw }));
      } else {
        appendLine("sys", "* Not connected to server.");
      }
    });

    input.addEventListener("keydown", (e) => {
      if (!cmdHistory.length) return;
      if (e.key === "ArrowUp") {
        e.preventDefault();
        historyIdx = Math.max(0, historyIdx - 1);
        input.value = cmdHistory[historyIdx] || "";
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        historyIdx = Math.min(cmdHistory.length, historyIdx + 1);
        input.value = cmdHistory[historyIdx] || "";
      }
    });

    document.querySelectorAll(".chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cmd = btn.getAttribute("data-cmd");
        if (cmd === "/clear") {
          log.innerHTML = "";
          input.focus();
          return;
        }
        input.value = cmd;
        input.focus();
      });
    });

    document.getElementById("terminal").addEventListener("click", (e) => {
      if (window.getSelection().toString() === "" && e.target.tagName !== "BUTTON") {
        input.focus();
      }
    });

    printBanner();
  </script>
</body>
</html>
"""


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

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return None
        if request.path == "/healthz":
            return connection.respond(200, "OK\n")
        if request.path == "/":
            body = WEB_UI_HTML.encode("utf-8")
            return Response(
                200,
                "OK",
                Headers(
                    {
                        "Content-Type": "text/html; charset=utf-8",
                        "Content-Length": str(len(body)),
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

        if text == "/stats":
            stats = self.get_stats()
            summary = (
                f"Active clients: {stats['active_clients']} | "
                f"Online: {', '.join(stats['usernames']) or 'none'} | "
                f"Uptime: {stats['uptime_seconds']}s"
            )
            await self._send_json(ws, {"type": "private", "text": f"[Server Stats] {summary}"})
            return

        if text == "/summarize":
            if not self.llm or not self.llm.is_loaded:
                await self._send_json(
                    ws,
                    {"type": "private", "text": "[System] LLM is disabled (--no-llm)."},
                )
                return
            await self._send_json(
                ws,
                {"type": "private", "text": "[AI] Generating private catch-up summary..."},
            )
            try:
                summary = await self.llm.summarize_history(list(self.history))
                await self._send_json(
                    ws,
                    {"type": "private", "text": f"[AI Summary]\n{summary}"},
                )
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
                    {"type": "private", "text": "[System] LLM is disabled (--no-llm)."},
                )
                return

            self.history.append(f"{username}: /ask {prompt}")
            await self.broadcast({"type": "chat", "sender": username, "text": f"/ask {prompt}"})
            await self.broadcast({"type": "ai_start", "sender": "AI"})

            full_reply: list[str] = []
            try:
                async for token in self.llm.stream_ask(prompt, stats_provider=self.get_stats):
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