"""CLI entrypoint for launching the multiplayer Uno server."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import socket
import sys

from uno_game.server import UnoServer


def get_lan_ip() -> str | None:
    """Best-effort detection of the host's LAN IPv4 address."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127.") and ip != "0.0.0.0":
                return ip
    except OSError:
        pass

    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127.") and ip != "0.0.0.0":
            return ip
    except OSError:
        pass

    return None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_host = os.environ.get("UNO_HOST", "0.0.0.0")
    default_port_raw = os.environ.get("UNO_PORT") or os.environ.get("PORT") or "8000"
    try:
        default_port = int(default_port_raw)
    except ValueError:
        default_port = 8000

    parser = argparse.ArgumentParser(
        prog="uno_game",
        description="Run the Uno Multiplayer Game HTTP + WebSocket server.",
    )
    parser.add_argument(
        "--host",
        default=default_host,
        help=f"Bind host address (default: {default_host}, or UNO_HOST env var)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help=f"Bind TCP port (default: {default_port}, or UNO_PORT/PORT env var)",
    )
    return parser.parse_args(argv)


async def _run_server(host: str, port: int) -> None:
    server = UnoServer(host=host, port=port)
    bound_host, bound_port = await server.start()

    print("Uno Multiplayer Server running!", flush=True)
    if bound_host in ("0.0.0.0", "::", ""):
        print(f"  Local:   http://localhost:{bound_port}", flush=True)
        lan_ip = get_lan_ip()
        if lan_ip:
            print(f"  Network: http://{lan_ip}:{bound_port}", flush=True)
        else:
            print(f"  Network: http://<your-lan-ip>:{bound_port}", flush=True)
    else:
        print(f"  URL:     http://{bound_host}:{bound_port}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    serve_task = asyncio.create_task(server.serve_forever())
    stop_task = asyncio.create_task(stop_event.wait())
    try:
        done, pending = await asyncio.wait(
            {serve_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            if task is serve_task and not task.cancelled():
                exc = task.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    raise exc
    finally:
        await server.stop()


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if not (0 <= args.port <= 65535):
        print(f"Invalid port: {args.port} (must be 0..65535)", file=sys.stderr)
        return 2
    try:
        asyncio.run(_run_server(args.host, args.port))
    except KeyboardInterrupt:
        pass
    print("\nServer stopped.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
