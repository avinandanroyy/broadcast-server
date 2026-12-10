from __future__ import annotations

import asyncio

import typer

from broadcast_server.client import run_client
from broadcast_server.server import BroadcastServer

app = typer.Typer(
    name="broadcast-server",
    help="Real-time WebSocket broadcast server & client with local MLX Qwen 3.5.",
    no_args_is_help=True,
)


@app.command()
def start(
    host: str = typer.Option("127.0.0.1", help="Host interface to bind."),
    port: int = typer.Option(8080, help="Port to listen on."),
    model: str = typer.Option(
        "mlx-community/Qwen3.5-4B-4bit",
        help="Hugging Face MLX model ID.",
    ),
    no_llm: bool = typer.Option(
        False,
        "--no-llm",
        help="Run the broadcast server without loading the local LLM.",
    ),
    moderate: bool = typer.Option(
        False,
        "--moderate",
        help="Enable structured JSON moderation on regular chat messages.",
    ),
) -> None:
    """Start the WebSocket broadcast server."""
    server = BroadcastServer(
        host=host,
        port=port,
        model_id=None if no_llm else model,
        moderate=moderate,
    )
    asyncio.run(server.run())


@app.command()
def connect(
    host: str = typer.Option("127.0.0.1", help="Server host."),
    port: int = typer.Option(8080, help="Server port."),
    name: str = typer.Option(..., "--name", "-n", help="Your display username."),
) -> None:
    """Connect to the broadcast server as an interactive CLI client."""
    asyncio.run(run_client(host=host, port=port, name=name))


if __name__ == "__main__":
    app()