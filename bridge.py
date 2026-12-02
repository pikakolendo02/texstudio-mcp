#!/usr/bin/env python3
"""TeXstudio MCP bridge daemon (plan B: in-process background macro).

Two independent channels share one localhost port:

  /mcp     MCP Streamable HTTP  <-- opencode
  /next    long-poll JSON       <-- TeXstudio background macro
  /result  result callback      <-- TeXstudio background macro

The daemon never talks to the AI provider, so TeXstudio's normal chat
(including an OpenAI-compatible custom provider) keeps working unchanged.

Security: binds 127.0.0.1 only and requires X-Bridge-Token on every route
except /health. The token is written to <state>/token (0600).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
import uuid
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp.server.fastmcp import FastMCP

HOST = os.environ.get("TXS_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("TXS_BRIDGE_PORT", "8766"))
STATE_DIR = Path(os.environ.get("TXS_BRIDGE_STATE", "/tmp/txs_bridge"))
PERSIST_DIR = Path(
    os.environ.get("TXS_BRIDGE_CONFIG_DIR", Path.home() / ".config" / "texstudio-bridge")
)
LONG_POLL_SECONDS = float(os.environ.get("TXS_BRIDGE_LONG_POLL", "20"))
CALL_TIMEOUT_SECONDS = float(os.environ.get("TXS_BRIDGE_CALL_TIMEOUT", "60"))

STATE_DIR.mkdir(parents=True, exist_ok=True)
os.chmod(STATE_DIR, 0o700)
PERSIST_DIR.mkdir(parents=True, exist_ok=True)
for stale in STATE_DIR.glob("res_*.json"):
    stale.unlink(missing_ok=True)
for stale in STATE_DIR.glob(".job.*.tmp"):
    stale.unlink(missing_ok=True)
for stale in STATE_DIR.glob(".res.*.tmp"):
    stale.unlink(missing_ok=True)

# A stable token across daemon restarts and reboots. Override with
# TXS_BRIDGE_TOKEN; otherwise reuse the persisted value or create one once.
PERSIST_TOKEN_FILE = PERSIST_DIR / "token"
TOKEN = os.environ.get("TXS_BRIDGE_TOKEN", "").strip()
if not TOKEN and PERSIST_TOKEN_FILE.exists():
    TOKEN = PERSIST_TOKEN_FILE.read_text(encoding="utf-8").strip()
if not TOKEN:
    TOKEN = secrets.token_hex(16)

for path in (PERSIST_TOKEN_FILE, STATE_DIR / "token"):
    path.write_text(TOKEN, encoding="utf-8")
    os.chmod(path, 0o600)
TOKEN_FILE = STATE_DIR / "token"
JOB_FILE = STATE_DIR / "job.json"

# One in-flight TeXstudio call at a time. TeXstudio's macro polls serially.
JOBS: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
CALL_LOCK = asyncio.Lock()

mcp = FastMCP(
    "texstudio-bridge",
    host=HOST,
    port=PORT,
    stateless_http=True,
    instructions=(
        "Tools execute inside the running TeXstudio instance and operate on the "
        "current editor buffer. They see unsaved changes, the current selection "
        "and the cursor. No AI provider is involved. If a call times out, check "
        "that TeXstudio is running and the 'MCP Bridge' macro is enabled."
    ),
)


async def call_texstudio(tool: str, args: dict[str, Any]) -> Any:
    """Write a job file, wait for the TeXstudio macro to write its result file.

    This is deliberately file-based rather than HTTP. The macro only does
    readFile()/writeFile(), so TeXstudio's Messages panel stays empty and
    there is no curl process to start or race with.
    """
    async with CALL_LOCK:
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "tool": tool,
            "args": args,
            # The macro refuses to run a call whose deadline has passed,
            # so a timed-out write cannot land minutes later.
            "deadline": time.time() + CALL_TIMEOUT_SECONDS,
        }

        # Atomic publish: the macro must never read a half-written job.json.
        tmp_file = STATE_DIR / f".job.{job_id}.tmp"
        tmp_file.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_file, JOB_FILE)

        # Transitional: the previous curl-based macro still polls /next.
        # The file-based macro ignores this queue and reads job.json.
        await JOBS.put(dict(job))

        res_file = STATE_DIR / f"res_{job_id}.json"
        timeout_at = time.time() + CALL_TIMEOUT_SECONDS
        try:
            while time.time() < timeout_at:
                if res_file.exists():
                    try:
                        payload = json.loads(res_file.read_text(encoding="utf-8"))
                    except Exception:
                        # The macro may still be writing; retry.
                        await asyncio.sleep(0.05)
                        continue
                    if payload.get("id") != job_id:
                        await asyncio.sleep(0.05)
                        continue
                    try:
                        res_file.unlink()
                        if JOB_FILE.exists():
                            current = json.loads(JOB_FILE.read_text(encoding="utf-8"))
                            if current.get("id") == job_id:
                                JOB_FILE.unlink()
                    except Exception:
                        pass
                    if payload.get("error"):
                        raise RuntimeError(str(payload["error"]))
                    return payload.get("result")
                await asyncio.sleep(0.05)

            raise RuntimeError(
                f"TeXstudio did not answer {tool!r} within {CALL_TIMEOUT_SECONDS:.0f}s. "
                "Is TeXstudio running with the 'MCP Bridge' script macro enabled?"
            )
        finally:
            # A timed-out job must not be executed later by a re-armed macro.
            try:
                if JOB_FILE.exists():
                    current = json.loads(JOB_FILE.read_text(encoding="utf-8"))
                    if current.get("id") == job_id:
                        JOB_FILE.unlink()
            except Exception:
                pass


@mcp.tool()
async def get_filename() -> str:
    """Get the absolute path of the file currently open in TeXstudio."""
    return await call_texstudio("get_filename", {})


@mcp.tool()
async def get_text() -> str:
    """Get the complete text of the current document, including unsaved changes."""
    return await call_texstudio("get_text", {})


@mcp.tool()
async def get_selection() -> str:
    """Get the currently selected text. Empty string when nothing is selected."""
    return await call_texstudio("get_selection", {})


@mcp.tool()
async def get_cursor_position() -> dict[str, int]:
    """Get the cursor and anchor position (0-based line/column)."""
    return await call_texstudio("get_cursor_position", {})


@mcp.tool()
async def get_number_lines() -> int:
    """Get the number of lines in the current document."""
    return await call_texstudio("get_number_lines", {})


@mcp.tool()
async def get_line_text(line: int) -> str:
    """Get the text of one 0-based line of the current document."""
    return await call_texstudio("get_line_text", {"line": line})


@mcp.tool()
async def get_line_length(line: int) -> int:
    """Get the character length of one 0-based line."""
    return await call_texstudio("get_line_length", {"line": line})


@mcp.tool()
async def set_cursor(line: int, column: int = 0) -> str:
    """Move the cursor to a 0-based line and column."""
    return await call_texstudio("set_cursor", {"line": line, "column": column})


@mcp.tool()
async def set_selection(
    start_line: int,
    end_line: int,
    start_column: int = 0,
    end_column: int | None = None,
) -> str:
    """Select a range. Omit end_column to select to the end of end_line."""
    args: dict[str, Any] = {
        "start_line": start_line,
        "start_column": start_column,
        "end_line": end_line,
    }
    if end_column is not None:
        args["end_column"] = end_column
    return await call_texstudio("set_selection", args)


@mcp.tool()
async def replace_selected_text(text: str) -> str:
    """Replace the current selection, or insert at the cursor when nothing is selected."""
    return await call_texstudio("replace_selected_text", {"text": text})


@mcp.tool()
async def insert_text(line: int, column: int, text: str) -> str:
    """Insert text at a 0-based line/column without replacing the current selection."""
    return await call_texstudio("insert_text", {"line": line, "column": column, "text": text})


@mcp.tool()
async def replace_range(
    start_line: int,
    end_line: int,
    text: str,
    start_column: int = 0,
    end_column: int | None = None,
) -> str:
    """Replace a 0-based line range without relying on the editor's current cursor."""
    args: dict[str, Any] = {
        "start_line": start_line,
        "start_column": start_column,
        "end_line": end_line,
        "text": text,
    }
    if end_column is not None:
        args["end_column"] = end_column
    return await call_texstudio("replace_range", args)


@mcp.tool()
async def get_project_files() -> list[str]:
    """List the files that belong to the current document/project."""
    return await call_texstudio("get_project_files", {})


@mcp.tool()
async def save_current_document() -> str:
    """Save the current document (uses TeXstudio's own save action)."""
    return await call_texstudio("save", {})


@mcp.tool()
async def compile_current_document() -> str:
    """Trigger TeXstudio's Compile action. Fire-and-forget: poll the log yourself."""
    return await call_texstudio("compile", {})


async def health(request: Request) -> JSONResponse:
    return JSONResponse(
        {
            "ok": True,
            "job_file": str(JOB_FILE),
            "token_file": str(TOKEN_FILE),
        }
    )


async def next_job(request: Request) -> JSONResponse:
    """Long-poll endpoint used by the TeXstudio macro."""
    loop = asyncio.get_running_loop()
    end = loop.time() + LONG_POLL_SECONDS
    while True:
        remaining = end - loop.time()
        if remaining <= 0:
            return JSONResponse({"idle": True})
        try:
            job = await asyncio.wait_for(JOBS.get(), timeout=remaining)
        except asyncio.TimeoutError:
            return JSONResponse({"idle": True})
        return JSONResponse(job)


async def post_result(request: Request) -> JSONResponse:
    """Result callback used by the legacy HTTP-polling macro.

    Delivers through the same res_<id>.json file that call_texstudio watches,
    so both macro variants (file polling and HTTP) resolve calls the same way.
    """
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)

    job_id = str(payload.get("id", ""))
    if not job_id or any(
        c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
        for c in job_id
    ):
        return JSONResponse({"ok": False, "error": "bad id"}, status_code=400)

    res_file = STATE_DIR / f"res_{job_id}.json"
    tmp_file = STATE_DIR / f".res.{job_id}.tmp"
    tmp_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_file, res_file)
    return JSONResponse({"ok": True})


class TokenMiddleware:
    """Require X-Bridge-Token on all routes except /health."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (
            scope["type"] == "http"
            and path != "/health"
            and not path.startswith("/.well-known/")
        ):
            supplied = (Headers(scope=scope).get("x-bridge-token") or "").strip()
            if supplied != self.token:
                print(
                    f"[txs-bridge] unauthorized token len={len(supplied)} "
                    f"prefix={supplied[:4]!r}",
                    flush=True,
                )
                response = JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app() -> Starlette:
    app = mcp.streamable_http_app()
    # Our cheap JSON endpoints must not be shadowed by the MCP mount.
    app.routes.insert(0, Route("/health", health, methods=["GET"]))
    app.routes.insert(0, Route("/next", next_job, methods=["GET"]))
    app.routes.insert(0, Route("/result", post_result, methods=["POST"]))
    app.add_middleware(TokenMiddleware, token=TOKEN)
    return app


def main() -> None:
    print(f"[txs-bridge] listening on http://{HOST}:{PORT}")
    print(f"[txs-bridge] MCP endpoint: http://{HOST}:{PORT}/mcp")
    print(f"[txs-bridge] token file:   {TOKEN_FILE}")
    print(f"[txs-bridge] stable token: {PERSIST_TOKEN_FILE}")
    print(f"[txs-bridge] token:        {TOKEN}")
    uvicorn.run(create_app(), host=HOST, port=PORT, log_level="info")


if __name__ == "__main__":
    main()
