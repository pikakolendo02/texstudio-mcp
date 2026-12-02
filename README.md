# TeXstudio MCP bridge

**English** | [简体中文](README.zh-CN.md)

Expose a running **TeXstudio** editor to MCP clients (OpenCode, Claude Desktop,
or anything speaking [Model Context Protocol](https://modelcontextprotocol.io/)
over Streamable HTTP) — **without patching or recompiling TeXstudio**, and
**without touching your AI provider**.

The tools execute **inside the editor**, so they see the live buffer: unsaved
changes, the current selection, the cursor. Plain file tools only see what is
on disk.

## How it works

```
MCP client (OpenCode, ...)
     │  MCP Streamable HTTP  +  X-Bridge-Token
     ▼
 bridge.py  ───── job.json ─────▶  TeXstudio "MCP Bridge" macro
 daemon                                 background script
 127.0.0.1:8766                        polls job.json every 100 ms
     ◀──── res_<id>.json ────────  readFile() / writeFile() only
```

- **`bridge.py`** — a small Python daemon. It serves the MCP endpoint and
  brokers one tool call at a time through JSON files in the state directory
  (`/tmp/txs_bridge` by default).
- **`texstudio_bridge.js`** — an ordinary TeXstudio **script macro** with the
  special trigger `?txs-start`, so it starts automatically with TeXstudio and
  keeps polling. It only reads and writes local files: no network access, no
  `curl`, nothing in TeXstudio's Messages panel.

The daemon never talks to your AI provider, so TeXstudio's own chat (including
an OpenAI-compatible custom provider) keeps working exactly as before. Two
legacy HTTP endpoints (`/next`, `/result`) are kept for older polling macros;
the macro shipped here uses the file protocol only.

## Tools

| Tool | Arguments | Description |
|---|---|---|
| `get_filename` | — | absolute path of the current file |
| `get_text` | — | whole current buffer, **including unsaved changes** |
| `get_selection` | — | current selection (empty string when nothing is selected) |
| `get_cursor_position` | — | `{line, column, anchorLine, anchorColumn}`, 0-based |
| `get_number_lines` | — | line count |
| `get_line_text` | `line` | text of one 0-based line |
| `get_line_length` | `line` | character length of one 0-based line |
| `set_cursor` | `line`, `column=0` | move the cursor |
| `set_selection` | `start_line`, `end_line`, `start_column=0`, `end_column` | select a range; omit `end_column` to select to the end of `end_line` |
| `replace_selected_text` | `text` | replace the selection, or insert at the cursor |
| `insert_text` | `line`, `column`, `text` | insert at a position without touching the selection |
| `replace_range` | `start_line`, `end_line`, `text`, `start_column=0`, `end_column` | replace a range without relying on the current cursor |
| `get_project_files` | — | files of the current project |
| `save_current_document` | — | trigger TeXstudio's Save action |
| `compile_current_document` | — | trigger TeXstudio's Compile action (fire-and-forget) |

`find_text` / `find_regexp` are not implemented; use `get_text`, search on the
agent side, then `set_selection`.

## Requirements

- TeXstudio 4.x with scripting enabled (default) — tested on **4.9.10**
- Python **3.10+** — tested on 3.14
- Linux or macOS (the macro's state path is `/tmp/txs_bridge`)
- Any MCP client that supports Streamable HTTP transport

## Install

```bash
git clone https://github.com/pikakolendo02/texstudio-mcp.git
cd texstudio-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

| File | Role |
|---|---|
| `bridge.py` | the daemon (MCP server + job broker) |
| `texstudio_bridge.js` | the TeXstudio macro to paste |
| `test_bridge.py` | end-to-end test (daemon + MCP client + fake macro) |
| `start.sh` | idempotent launcher (refuses to start a second instance) |
| `opencode.json.example` | OpenCode registration snippet |
| `requirements.txt` | Python dependencies |

## 1. Start the daemon

```bash
./start.sh
# or: .venv/bin/python bridge.py
```

It prints the MCP URL and the token. The token is generated **once** and
persisted at `~/.config/texstudio-bridge/token` (mode 0600), so restarting the
daemon does not change it. Keep the daemon running. For autostart on Linux, use
a systemd user unit (adjust the paths):

```ini
[Unit]
Description=TeXstudio MCP bridge
After=graphical-session.target

[Service]
ExecStart=%h/texstudio-mcp/.venv/bin/python %h/texstudio-mcp/bridge.py
Restart=on-failure

[Install]
WantedBy=default.target
```

## 2. Install the TeXstudio macro

1. `Macros -> Edit Macros -> Add`
2. Name: `MCP Bridge`
3. Type: `Script`
4. Trigger: `?txs-start`
5. Paste the whole of [`texstudio_bridge.js`](texstudio_bridge.js)
6. Make sure the macro is checked/enabled.
7. Restart TeXstudio (or run the macro once from the Macros menu).

On first run TeXstudio asks for read/write/command privileges. Choose
**"Yes, allow all calls it will ever make"** for both read and write. The
permission is tied to the script hash, so editing the script asks again.

The macro polls `job.json` every 100 ms (idle CPU is negligible). If TeXstudio
starts before the daemon, it simply finds no job file and waits.

## 3. Register the MCP server with your client

Do **not** paste the token. OpenCode can read it from the persisted file
([`opencode.json.example`](opencode.json.example)):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "texstudio": {
      "type": "remote",
      "url": "http://127.0.0.1:8766/mcp",
      "headers": {
        "X-Bridge-Token": "{file:~/.config/texstudio-bridge/token}"
      },
      "enabled": true
    }
  }
}
```

`{file:...}` is substituted when OpenCode loads its config, so restart
OpenCode once after adding or changing this entry. After that, restarting the
daemon does not require any config edit.

```bash
opencode mcp list
```

Ask the agent to call `get_filename` or `get_selection` to verify. Other MCP
clients work the same way: point them at `http://127.0.0.1:8766/mcp` with the
header `X-Bridge-Token: <token>`.

To rotate the token deliberately, delete `~/.config/texstudio-bridge/token`,
restart the daemon, and restart OpenCode once. To pin a token instead, start
the daemon with `TXS_BRIDGE_TOKEN=...`.

## Verify without TeXstudio

```bash
.venv/bin/python test_bridge.py
```

It starts a daemon on port 8877, connects a real MCP client, and simulates the
TeXstudio macro through the file protocol. Expected output ends with `PASS`.

## Configuration

| Environment variable | Default | Meaning |
|---|---|---|
| `TXS_BRIDGE_PORT` | `8766` | daemon port |
| `TXS_BRIDGE_HOST` | `127.0.0.1` | bind address (keep it local) |
| `TXS_BRIDGE_STATE` | `/tmp/txs_bridge` | job/result directory — must match `STATE_DIR` in the macro |
| `TXS_BRIDGE_CONFIG_DIR` | `~/.config/texstudio-bridge` | where the stable token is persisted |
| `TXS_BRIDGE_TOKEN` | generated once | pin an explicit token instead of the persisted one |
| `TXS_BRIDGE_CALL_TIMEOUT` | `60` | seconds to wait for TeXstudio before failing a call |
| `TXS_BRIDGE_LONG_POLL` | `20` | hold time of the legacy `/next` endpoint |

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `401 unauthorized` | token mismatch. The token is stable; make sure the daemon and the client read the same file. If you replaced the token file, restart both the daemon and OpenCode. |
| `TeXstudio did not answer ...` | TeXstudio is not running, the macro is disabled, or it never got script permissions. Check `Macros -> Edit Macros`. |
| `no editor is open` | focus/open a document; the bridge only works on the current editor. |
| `compile started` but nothing happens | TeXstudio may ask for a master file or a save; `compile` is fire-and-forget. |
| client hangs or errors on connect | your HTTP client is routing `127.0.0.1` through a proxy. Bypass proxies for localhost (e.g. set `NO_PROXY=127.0.0.1,localhost`, or `trust_env=False` with httpx). |
| `Address already in use` | a daemon is already running — `start.sh` checks the port before starting another one. |
| MCP tools missing in the client | restart the client after editing its config; `{file:...}` is only resolved at load time. |

## Limits and safety

- The bridge sees the **current buffer**, including unsaved changes. This is
  the whole point; plain file tools cannot do it.
- It does **not** see a second TeXstudio instance, nor a document other than
  the one `app.currentEditor()` resolves to (with fallbacks when another
  window has focus).
- `compile_current_document` does not wait for completion and does not return
  the log. Read the `.log` file through the agent's own file tools.
- The daemon binds `127.0.0.1` and requires `X-Bridge-Token` on every route
  except `/health`.
- The macro itself is privileged: it can read/write files and run commands.
  Only install it if you trust this repository. The daemon only forwards the
  whitelisted tools above.
- The macro runs at TeXstudio startup. To stop it, disable the macro and
  restart TeXstudio (there is no clean unregister API).

## License

[MIT](LICENSE)
