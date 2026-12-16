"""Command-line launcher for Course Planner AI Agent (`serve`, `plan`, `generate-demos`)."""

from __future__ import annotations

import argparse
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

_ROOT_DIR = Path(__file__).resolve().parent
if str(_ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(_ROOT_DIR))

from services.config import config
from services.demos_generator import ensure_all_demo_files


def _open_browser_when_ready(url: str, timeout_seconds: float = 90.0) -> None:
    """Wait until /api/health returns HTTP 200 before opening the user's browser."""
    health_url = f"{url}/api/health"
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    print(f"  Server is READY! Opening {url} in your browser...\n", flush=True)
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.35)
    print(f"  Note: Open {url} manually once Uvicorn shows 'Application startup complete'.", flush=True)


def _cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    ensure_all_demo_files(config, force=False)
    host = args.host or config.app_host
    port = args.port or config.app_port
    browser_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
    url = f"http://{browser_host}:{port}"

    try:
        with urllib.request.urlopen(f"{url}/api/health", timeout=1.0) as resp:
            if resp.status == 200:
                print(f"\n  Course Planner AI Agent is already running at {url}!", flush=True)
                if not args.no_browser:
                    webbrowser.open(url)
                return 0
    except Exception:
        pass

    print(f"\n  Starting Course Planner AI Agent server at {url} ...", flush=True)
    print("  Waiting for server to initialize before opening browser...", flush=True)
    print("  (Press Ctrl+C to stop.)\n", flush=True)

    if not args.no_browser:
        threading.Thread(target=_open_browser_when_ready, args=(url,), daemon=True).start()

    uvicorn.run("gui.server:app", host=host, port=port, reload=args.reload)
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    from agent_core import _cli_main

    ensure_all_demo_files(config, force=False)
    forwarded = list(args.files)
    if args.api_key:
        forwarded.extend(["--api-key", args.api_key])
    if args.model:
        forwarded.extend(["--model", args.model])
    if args.mode:
        forwarded.extend(["--mode", args.mode])
    if args.one_min:
        forwarded.append("--one-min")
    if args.prompt:
        forwarded.extend(["--prompt", args.prompt])
    return _cli_main(forwarded)


def _cmd_generate_demos(args: argparse.Namespace) -> int:
    files = ensure_all_demo_files(config, force=True)
    print("Generated demo & edge-case files in demos/:")
    for name, path in files.items():
        print(f"  - {name}: {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="course-planner",
        description="Course Planner AI Agent — Autonomous Gemini Multi-Tool Syllabus Scheduler",
    )
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="Start the local Web UI & API server (default).")
    p_serve.add_argument("--host", default=None, help="Bind host (default: 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=None, help="Bind port (default: 8000)")
    p_serve.add_argument("--no-browser", action="store_true", help="Do not auto-open browser tab.")
    p_serve.add_argument("--reload", action="store_true", help="Enable hot reload for development.")

    p_plan = sub.add_parser("plan", help="Run the AI agent directly from the terminal on one or more PDF/Word files.")
    p_plan.add_argument("files", nargs="+", help="Path(s) to .pdf, .docx, or .doc course plan(s).")
    p_plan.add_argument("--api-key", default=None, help="Google AI Studio API key (or set GEMINI_API_KEY).")
    p_plan.add_argument("--model", default=None, help="Gemini model name (default: gemini-3.5-flash-lite).")
    p_plan.add_argument("--mode", choices=["auto", "google", "sandbox"], default="auto", help="Calendar backend mode.")
    p_plan.add_argument("--one-min", action="store_true", help="Compress / anchor schedule over 1 minute for live testing.")
    p_plan.add_argument("--prompt", default="", help="Optional custom planning instructions.")

    sub.add_parser("generate-demos", help="Regenerate demo syllabi and edge-case test files.")

    args = parser.parse_args(argv)
    if args.command in (None, "serve"):
        if args.command is None:
            args = p_serve.parse_args([])
        return _cmd_serve(args)
    if args.command == "plan":
        return _cmd_plan(args)
    if args.command == "generate-demos":
        return _cmd_generate_demos(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
