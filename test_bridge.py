#!/usr/bin/env python3
"""End-to-end test: fake TeXstudio macro + MCP client + bridge daemon."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

PORT = 8877
TOKEN = "test-token-123"
BASE = f"http://127.0.0.1:{PORT}"
HEADERS = {"X-Bridge-Token": TOKEN}
STATE_DIR = Path("/tmp/txs_bridge_test")

# Everything here talks to 127.0.0.1 only. Drop proxy variables so httpx
# (including the MCP client's internal client) never routes localhost through
# HTTP(S)_PROXY / ALL_PROXY, which would need extra optional dependencies.
for _var in (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
):
    os.environ.pop(_var, None)


def fake_exec(tool: str, args: dict):
    if tool == "get_filename":
        return "/home/pika/works/manuscripts/docking/main.tex"
    if tool == "get_text":
        return "line0\nline1\nline2"
    if tool == "get_selection":
        return "selected text"
    if tool == "get_cursor_position":
        return {"line": 1, "column": 2, "anchorLine": 1, "anchorColumn": 2}
    if tool == "get_number_lines":
        return 3
    if tool == "get_line_text":
        return ["line0", "line1", "line2"][args["line"]]
    if tool == "get_line_length":
        return len(["line0", "line1", "line2"][args["line"]])
    if tool in {"set_cursor", "set_selection", "replace_selected_text"}:
        return "ok"
    if tool in {"insert_text", "replace_range"}:
        return "ok"
    if tool == "get_project_files":
        return ["/a.tex", "/b.tex"]
    if tool == "save":
        return "saved"
    if tool == "compile":
        return "compile started"
    raise RuntimeError(f"unknown tool {tool}")


async def fake_texstudio(stop: asyncio.Event) -> None:
    """Mirror the shipped macro's file protocol: poll job.json, write res_*.json."""
    job_file = STATE_DIR / "job.json"
    last_id = None
    while not stop.is_set():
        job = None
        try:
            job = json.loads(job_file.read_text(encoding="utf-8"))
        except Exception:
            job = None

        if job and job.get("id") and job["id"] != last_id:
            response = {"id": job["id"], "result": None, "error": None}
            try:
                response["result"] = fake_exec(job["tool"], job.get("args") or {})
            except Exception as exc:
                response["error"] = str(exc)
            res_file = STATE_DIR / f"res_{job['id']}.json"
            res_file.write_text(json.dumps(response), encoding="utf-8")
            last_id = job["id"]

        await asyncio.sleep(0.05)


async def main() -> int:
    env = os.environ.copy()
    env["TXS_BRIDGE_PORT"] = str(PORT)
    env["TXS_BRIDGE_TOKEN"] = TOKEN
    env["TXS_BRIDGE_LONG_POLL"] = "1"
    env["TXS_BRIDGE_STATE"] = str(STATE_DIR)
    proc = subprocess.Popen(
        [sys.executable, "bridge.py"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        for _ in range(100):
            try:
                async with httpx.AsyncClient(trust_env=False) as c:
                    if (await c.get(f"{BASE}/health")).status_code == 200:
                        break
            except Exception:
                pass
            await asyncio.sleep(0.1)
        else:
            print("daemon did not start")
            return 1

        stop = asyncio.Event()
        poller = asyncio.create_task(fake_texstudio(stop))

        async with streamablehttp_client(f"{BASE}/mcp", headers=HEADERS) as (r, w, _):
            async with ClientSession(r, w) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = sorted(t.name for t in tools.tools)
                print("tools:", len(names), names)
                assert len(names) == 15, names

                res = await session.call_tool("get_filename", {})
                print("get_filename:", res.content[0].text)
                assert "docking" in res.content[0].text

                res = await session.call_tool("get_text", {})
                assert res.content[0].text == "line0\nline1\nline2"

                res = await session.call_tool("get_cursor_position", {})
                print("cursor:", res.content[0].text)
                assert "line" in res.content[0].text

                res = await session.call_tool("get_line_text", {"line": 1})
                assert res.content[0].text == "line1"

                res = await session.call_tool("set_cursor", {"line": 2, "column": 0})
                assert res.content[0].text == "ok"

                res = await session.call_tool("get_project_files", {})
                print("files:", res.content[0].text)

        stop.set()
        await poller
        print("PASS")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
