from __future__ import annotations

import typer
from rich.console import Console

app = typer.Typer(
    name="broadcast-server",
    help="Real-time WebSocket broadcast server & client with local MLX Qwen 3.5.",
    no_args_is_help=True,
)
console = Console()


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
    llm_status = "disabled (--no-llm)" if no_llm else model
    console.print(f"[bold green]Server CLI ready[/bold green] -> ws://{host}:{port}")
    console.print(f"Model: [cyan]{llm_status}[/cyan] | Moderation: [cyan]{moderate}[/cyan]")


@app.command()
def connect(
    host: str = typer.Option("127.0.0.1", help="Server host."),
    port: int = typer.Option(8080, help="Server port."),
    name: str = typer.Option(..., "--name", "-n", help="Your display username."),
) -> None:
    """Connect to the broadcast server as an interactive CLI client."""
    console.print(f"[bold cyan]Client CLI ready[/bold cyan] -> ws://{host}:{port} as [bold]{name}[/bold]")


if __name__ == "__main__":
    app()